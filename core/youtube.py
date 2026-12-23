# -*- coding: utf-8 -*-
"""
core/youtube.py — YouTube data extraction via yt-dlp for Music Bot V3.

V3 Changes:
  - Periodic cache cleanup: prune_cache() called by background task (every 30 min)
  - Semaphore is now instance-level (not module-level) for cleaner lifecycle
  - All public methods fully type-annotated

Provides:
  - Single track extraction from URL
  - Text search with Track-level LRU cache
  - YouTube playlist extraction
  - Predictive stream prefetch (stores on Track object)
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

import yt_dlp

import config
from models.track import Track

logger = logging.getLogger(__name__)

_YOUTUBE_DOMAINS = frozenset([
    "youtube.com", "www.youtube.com", "m.youtube.com",
    "music.youtube.com", "youtu.be",
])

_TRANSIENT_YT_ERRORS: tuple[str, ...] = (
    "the page needs to be reloaded",
    "sign in to confirm you",
    "http error 429",
    "too many requests",
    "failed to extract any player response",
)

_STRIP_YT_QUERY_PARAMS: frozenset[str] = frozenset({
    "list", "index", "start_radio", "si",
})


def _is_transient_yt_error(exc: Exception) -> bool:
    """Return True for transient YouTube extraction errors worth auto-retrying."""
    msg = str(exc).lower()
    return any(token in msg for token in _TRANSIENT_YT_ERRORS)

# ── Cookie & PO-Token resolution (Feature 1.6 + Render Secret / Env support) ─

def resolve_cookie_file() -> Optional[str]:
    """
    Resolve a usable Netscape cookies.txt path for yt-dlp.

    Search order:
      1. Explicit YTDL_COOKIE_FILE path (default: cookies.txt)
      2. Render Secret File mount (/etc/secrets/cookies.txt)
      3. Base64-encoded YTDL_COOKIES_B64 env var -> written to data/cookies.runtime.txt
    """
    candidates = [Path(config.YTDL_COOKIE_FILE), Path("/etc/secrets/cookies.txt")]
    for candidate in candidates:
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return str(candidate)
        except OSError:
            continue

    raw_b64 = getattr(config, "YTDL_COOKIES_B64", "").strip()
    if raw_b64:
        try:
            import base64
            decoded = base64.b64decode(raw_b64)
            out_path = Path("data") / "cookies.runtime.txt"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(decoded)
            try:
                out_path.chmod(0o600)
            except OSError:
                pass
            return str(out_path)
        except Exception as exc:
            logger.warning("yt-dlp: failed decoding YTDL_COOKIES_B64: %s", exc)
    return None


# ── yt-dlp option presets ─────────────────────────────────────────────────────

_YTDL_CACHE_DIR = Path("data") / "ytdl_cache"
try:
    _YTDL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _YTDL_CACHEDIR_OPT: str | bool = str(_YTDL_CACHE_DIR)
except OSError:
    _YTDL_CACHEDIR_OPT = False

# Ensure format selector always falls back to any playable audio/combined stream
_raw_fmt = (config.YTDL_AUDIO_FORMAT or "bestaudio/best").strip()
_SAFE_AUDIO_FORMAT: str = (
    _raw_fmt if ("/best" in _raw_fmt or _raw_fmt == "best") else f"{_raw_fmt}/bestaudio*/best"
)

# Resolve cookies first so we pick compatible YouTube player clients.
# Avoid 'default' (which expands to 'android_vr' / 'visionos' in yt-dlp 2026+)
# because googlevideo.com frequently returns HTTP 403 Forbidden on direct FFmpeg
# requests for ANDROID_VR / VISIONOS signed URLs.
_resolved_cookie = resolve_cookie_file()
_DEFAULT_CLIENTS = (
    ["tv", "web_safari", "mweb", "web"]
    if _resolved_cookie
    else ["web_safari", "tv_simply", "tv", "web"]
)
_BLOCKED_FFMPEG_CLIENT_TOKENS: tuple[str, ...] = (
    "c=ANDROID_VR",
    "c=VISIONOS",
)

_SHOW_YTDL_WARNINGS: bool = getattr(config, "FFMPEG_LOG_ERRORS", False)

_COMMON_OPTS: dict = {
    "js_runtimes":       {"deno": {}, "node": {}},
    "remote_components": ["ejs:github"],
    "extractor_args": {
        "youtube": {
            "player_client": _DEFAULT_CLIENTS,
        }
    },
}

# Inject cookiefile, PO-Token & optional residential proxy into _COMMON_OPTS
# *before* building preset dicts so shallow copies inherit them!
if _resolved_cookie:
    _COMMON_OPTS["cookiefile"] = _resolved_cookie
    logger.info("yt-dlp: cookiefile loaded from '%s'", _resolved_cookie)
else:
    logger.debug("yt-dlp: no cookiefile found at '%s' — running without cookies", config.YTDL_COOKIE_FILE)

if config.YTDL_PO_TOKEN:
    _COMMON_OPTS.setdefault("extractor_args", {})\
               .setdefault("youtube", {})["po_token"] = [config.YTDL_PO_TOKEN]
    logger.info("yt-dlp: PO-Token configured")

if getattr(config, "YTDL_PROXY", "").strip():
    _COMMON_OPTS["proxy"] = config.YTDL_PROXY.strip()
    logger.info("yt-dlp: proxy configured")


def build_ytdl_base_opts() -> dict[str, Any]:
    """
    Return a fresh copy of shared yt-dlp extractor options (safe player_client
    list excluding android/android_vr/visionos, deno+node JS runtimes, ejs:github,
    resolved cookiefile, PO-Token, and optional proxy) for auxiliary extractors
    such as autoplay, chapters, and lyrics.
    """
    return copy.deepcopy(_COMMON_OPTS)

_META_OPTS: dict = {
    **_COMMON_OPTS,
    "format":             _SAFE_AUDIO_FORMAT,
    "quiet":              not _SHOW_YTDL_WARNINGS,
    "no_warnings":        not _SHOW_YTDL_WARNINGS,
    "ignoreerrors":       True,
    "default_search":     "ytsearch",
    "nocheckcertificate": True,
    "source_address":     "0.0.0.0",
    "noplaylist":         True,
    "extract_flat":       True,
    "geo_bypass":         True,
    "cachedir":           _YTDL_CACHEDIR_OPT,
    "retries":            config.YTDL_RETRIES,
    "socket_timeout":     10,
    "skip_download":      True,
}

_STREAM_OPTS: dict = {
    **_COMMON_OPTS,
    "format":             _SAFE_AUDIO_FORMAT,
    "quiet":              not _SHOW_YTDL_WARNINGS,
    "no_warnings":        not _SHOW_YTDL_WARNINGS,
    "ignoreerrors":       False,
    "nocheckcertificate": True,
    "source_address":     "0.0.0.0",
    "noplaylist":         True,
    "extract_flat":       False,
    "geo_bypass":         True,
    "cachedir":           _YTDL_CACHEDIR_OPT,
    "retries":            1,
    "socket_timeout":     10,
    "skip_download":      True,
}

_PLAYLIST_OPTS: dict = {
    **_COMMON_OPTS,
    "format":             _SAFE_AUDIO_FORMAT,
    "quiet":              True,
    "no_warnings":        True,
    "ignoreerrors":       True,
    "nocheckcertificate": True,
    "source_address":     "0.0.0.0",
    "noplaylist":         False,
    "extract_flat":       "in_playlist",
    "geo_bypass":         True,
    "cachedir":           _YTDL_CACHEDIR_OPT,
    "retries":            config.YTDL_RETRIES,
    "socket_timeout":     20,
    "skip_download":      True,
}


class YouTubeExtractor:
    """Thread-safe, cached YouTube extractor wrapping yt-dlp."""

    def __init__(self) -> None:
        # Raw metadata LRU cache: {cache_key: (data, timestamp)}
        self._cache:      OrderedDict[str, tuple[dict, float]] = OrderedDict()
        self._cache_lock: asyncio.Lock = asyncio.Lock()

        # Search track LRU cache: {query::maxresults: (tracks, timestamp)}
        self._search_cache:      OrderedDict[str, tuple[list[Track], float]] = OrderedDict()
        self._search_cache_lock: asyncio.Lock = asyncio.Lock()

        # Instance-level semaphore for extraction concurrency
        self._extract_sem: asyncio.Semaphore | None = None

        # Perf-1: outer semaphore limiting concurrent playlist extraction jobs
        self._playlist_sem: asyncio.Semaphore | None = None

        # Dedicated bounded thread pool so slow yt-dlp extractions never starve
        # the default asyncio executor used by DB, DNS, or FFmpeg helpers.
        self._executor: ThreadPoolExecutor | None = None

    def _get_executor(self) -> ThreadPoolExecutor:
        executor = getattr(self, "_executor", None)
        if executor is None:
            max_workers = max(4, int(getattr(config, "EXTRACT_CONCURRENCY", 4)) + 2)
            executor = ThreadPoolExecutor(
                max_workers=max_workers,
                thread_name_prefix="ytdl-extract",
            )
            self._executor = executor
        return executor

    def close(self) -> None:
        """Shut down the dedicated yt-dlp extraction thread pool."""
        executor = getattr(self, "_executor", None)
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    def _get_sem(self) -> asyncio.Semaphore:
        if self._extract_sem is None:
            self._extract_sem = asyncio.Semaphore(config.EXTRACT_CONCURRENCY)
        return self._extract_sem

    def _get_playlist_sem(self) -> asyncio.Semaphore:
        """Perf-1: Outer semaphore that limits concurrent playlist extraction jobs."""
        if self._playlist_sem is None:
            # Allow at most 2 playlist jobs simultaneously across all guilds.
            self._playlist_sem = asyncio.Semaphore(
                getattr(config, "PLAYLIST_EXTRACT_CONCURRENCY", 2)
            )
        return self._playlist_sem

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _clean_url(url: str) -> str:
        if "youtube.com" in url or "youtu.be" in url:
            parsed = urlsplit(url)
            if parsed.query:
                filtered = [
                    (k, v)
                    for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                    if k.lower() not in _STRIP_YT_QUERY_PARAMS
                ]
                return urlunsplit(parsed._replace(query=urlencode(filtered)))
        return url

    @staticmethod
    def _run_ytdl(opts: dict[str, Any], query: str) -> dict[str, Any] | None:
        ydl_cls: Any = yt_dlp.YoutubeDL
        with ydl_cls(opts) as ydl:
            try:
                info: Any = ydl.extract_info(query, download=False)
                if info is not None:
                    return dict(info) if isinstance(info, dict) else info
            except Exception as exc:
                err_text = str(exc)
                if "Requested format is not available" not in err_text and not _is_transient_yt_error(exc):
                    raise
                logger.warning("yt-dlp primary error for %r (%s) — retrying single fast fallback", query[:60], err_text[:80])

        # Single fast fallback (bounded to avoid blocking 0.1 vCPU hosts like Render Free).
        # Skips fallback for flat search/playlist calls.
        if opts.get("extract_flat"):
            return None

        fb_opts: dict[str, Any] = {
            **opts,
            "format": "bestaudio*/best/best",
            "ignoreerrors": False,
            "retries": 1,
            "socket_timeout": 8,
        }
        # If cookies were set and primary failed, try cookie-less web_safari/tv_simply/web
        if "cookiefile" in fb_opts:
            fb_opts.pop("cookiefile", None)
            fb_clients = ["web_safari", "tv_simply", "web"]
        else:
            fb_clients = ["tv_simply", "web_safari", "web"]

        yt_args = {**copy.deepcopy(opts.get("extractor_args", {})), "youtube": {"player_client": fb_clients}}
        if config.YTDL_PO_TOKEN:
            yt_args["youtube"]["po_token"] = [config.YTDL_PO_TOKEN]
        fb_opts["extractor_args"] = yt_args

        try:
            with ydl_cls(fb_opts) as ydl_fb:
                fb_info: Any = ydl_fb.extract_info(query, download=False)
                return dict(fb_info) if isinstance(fb_info, dict) else fb_info
        except Exception as fb_exc:
            logger.warning("yt-dlp fallback failed for %r: %s", query[:60], fb_exc)
            if not opts.get("ignoreerrors") or _is_transient_yt_error(fb_exc):
                raise
            return None

    async def _extract(
        self,
        query:     str,
        *,
        opts:      dict | None = None,
        use_cache: bool         = True,
        timeout:   float | None = None,
    ) -> dict | None:
        """
        Extract info with optional caching, retry, and concurrency control.
        Exponential backoff: 1s → 2s → 4s (capped at 8s).
        """
        if opts is None:
            opts = _META_OPTS
        if timeout is None:
            timeout = config.YTDL_TIMEOUT

        flat_val = bool(opts.get("extract_flat")) if opts else False
        cache_key = f"{query}::flat={flat_val}"

        if use_cache:
            async with self._cache_lock:
                if cache_key in self._cache:
                    data, ts = self._cache[cache_key]
                    if time.monotonic() - ts < config.YTDL_CACHE_TIMEOUT:
                        if hasattr(self._cache, "move_to_end"):
                            self._cache.move_to_end(cache_key)
                        return data
                    del self._cache[cache_key]

        loop = asyncio.get_running_loop()
        last_exc: Exception | None = None

        # Singleflight deduplication: coalesce concurrent extractions for the same cache_key
        inflight = getattr(self, "_inflight_extract", None)
        if inflight is None:
            inflight = {}
            self._inflight_extract = inflight
        existing_fut = inflight.get(cache_key) if use_cache else None
        if existing_fut is not None and not existing_fut.done():
            try:
                return await asyncio.shield(existing_fut)
            except Exception:
                pass

        fut: Optional[asyncio.Future] = loop.create_future() if use_cache else None
        if fut is not None:
            inflight[cache_key] = fut

        try:
            for attempt in range(1, config.YTDL_RETRIES + 1):
                try:
                    # Acquire semaphore per attempt so backoff sleep never starves other guilds
                    async with self._get_sem():
                        result = await asyncio.wait_for(
                            loop.run_in_executor(self._get_executor(), self._run_ytdl, opts, query),
                            timeout=timeout,
                        )
                    if result and use_cache:
                        async with self._cache_lock:
                            self._cache[cache_key] = (result, time.monotonic())
                            if hasattr(self._cache, "move_to_end"):
                                self._cache.move_to_end(cache_key)
                            while len(self._cache) > config.YTDL_CACHE_MAX_SIZE:
                                if hasattr(self._cache, "popitem"):
                                    self._cache.popitem(last=False)
                                else:
                                    del self._cache[next(iter(self._cache))]
                    if fut is not None and not fut.done():
                        fut.set_result(result)
                    return result

                except asyncio.TimeoutError:
                    backoff = min(2 ** (attempt - 1), 8)
                    logger.warning("yt-dlp timeout attempt %d/%d for %r — backoff %ds",
                                   attempt, config.YTDL_RETRIES, query[:60], backoff)
                    last_exc = asyncio.TimeoutError()

                except Exception as exc:
                    backoff = min(2 ** (attempt - 1), 8)
                    logger.warning("yt-dlp error attempt %d/%d: %s", attempt, config.YTDL_RETRIES, exc)
                    last_exc = exc

                if attempt < config.YTDL_RETRIES:
                    await asyncio.sleep(min(2 ** (attempt - 1), 8))

            logger.error("yt-dlp failed after %d attempts for %r: %s",
                         config.YTDL_RETRIES, query[:60], last_exc)
            if fut is not None and not fut.done():
                fut.set_result(None)
            return None
        finally:
            if fut is not None and inflight.get(cache_key) is fut:
                inflight.pop(cache_key, None)

    @classmethod
    def _entry_to_track(cls, entry: dict) -> Track | None:
        title = entry.get("title")
        raw_url = entry.get("webpage_url") or entry.get("url")
        video_id = entry.get("id")
        url: Optional[str]
        if raw_url and not raw_url.startswith(("http://", "https://")):
            url = f"https://www.youtube.com/watch?v={raw_url}"
        else:
            url = raw_url or (f"https://www.youtube.com/watch?v={video_id}" if video_id else None)
        if not title or not url:
            return None
        duration = entry.get("duration") or 0
        if duration > config.MAX_TRACK_LENGTH:
            return None
        track = Track(
            title       = title,
            url         = url,
            duration    = int(duration),
            thumbnail   = entry.get("thumbnail"),
            uploader    = entry.get("uploader", "Unknown"),
            view_count  = entry.get("view_count"),
            upload_date = entry.get("upload_date"),
        )
        stream_url, http_headers = cls._extract_stream_info(entry)
        if stream_url:
            track.stream_url_cache   = stream_url
            track.stream_url_expires = time.monotonic() + config.STREAM_URL_TTL
            if http_headers:
                track.http_headers = http_headers
        return track

    @staticmethod
    def _is_webpage_url(stream: str) -> bool:
        try:
            parsed = urlparse(stream)
            netloc = parsed.netloc.lower()
            if ":" in netloc:
                netloc = netloc.split(":")[0]
            return any(
                netloc == d or netloc.endswith("." + d)
                for d in ("youtube.com", "youtu.be", "youtube-nocookie.com")
            )
        except Exception:
            return True

    @classmethod
    def _extract_stream_info(cls, entry: dict) -> tuple[str | None, dict[str, str] | None]:
        """Return (direct_stream_url, http_headers) from a yt-dlp info dict."""
        top_headers = entry.get("http_headers") if isinstance(entry.get("http_headers"), dict) else None
        formats = entry.get("formats") or []
        if formats:
            # Valid audio-bearing formats: must have an audio codec and not be a storyboard/SABR-only
            audio_formats = [
                f for f in formats
                if f.get("url")
                and f.get("acodec") not in (None, "none", "")
                and f.get("ext") != "mhtml"
                and not cls._is_webpage_url(f["url"])
            ]
            # 1. Exclude ANDROID_VR / VISIONOS signed URLs which routinely return
            # HTTP 403 Forbidden on direct FFmpeg requests from server/datacenter IPs.
            non_blocked = [
                f for f in audio_formats
                if not any(tok in f.get("url", "") for tok in _BLOCKED_FFMPEG_CLIENT_TOKENS)
            ]
            pool = non_blocked or audio_formats

            # 2. Prefer original audio over YouTube AI auto-dubbed tracks (acont=dubbed-auto)
            non_dubbed = [
                f for f in pool
                if "dubbed-auto" not in f.get("url", "").lower()
                and "dubbed" not in str(f.get("format_note") or "").lower()
            ]
            if non_dubbed:
                pool = non_dubbed

            # 3. Prefer pure audio-only streams (vcodec is none)
            audio_only = [
                f for f in pool
                if f.get("vcodec") in (None, "none")
            ]
            candidates = audio_only or pool

            def _format_score(fmt: dict) -> tuple[int, float]:
                u = fmt.get("url", "")
                proto = str(fmt.get("protocol") or "").lower()
                if "googlevideo.com" not in u:
                    client_rank = 2
                elif proto in ("m3u8", "m3u8_native") or "c=TVHTML5" in u or "c=WEB_SAFARI" in u:
                    client_rank = 2
                elif "c=IOS" in u or "c=ANDROID" in u:
                    client_rank = 0
                else:
                    client_rank = 1
                bitrate = float(fmt.get("abr") or fmt.get("tbr") or 0)
                return (client_rank, bitrate)

            if candidates:
                best = max(candidates, key=_format_score)
                stream = best.get("url")
                if stream:
                    headers = best.get("http_headers") if isinstance(best.get("http_headers"), dict) else top_headers
                    return stream, dict(headers) if headers else None

        # Fallback: use the top-level URL selected by yt-dlp
        stream = entry.get("url")
        if stream and not cls._is_webpage_url(stream):
            return stream, dict(top_headers) if top_headers else None
        return None, None

    @classmethod
    def _extract_stream_url(cls, entry: dict) -> str | None:
        stream, _ = cls._extract_stream_info(entry)
        return stream

    # ── Cache maintenance (V3 NEW) ────────────────────────────────────────────

    async def prune_cache(self) -> tuple[int, int]:
        """
        Remove expired entries from both caches.
        Called by a background task every 30 minutes.
        Returns (raw_pruned, search_pruned) counts.
        """
        now = time.monotonic()
        raw_pruned = 0
        search_pruned = 0

        async with self._cache_lock:
            expired = [k for k, (_, ts) in self._cache.items()
                       if now - ts >= config.YTDL_CACHE_TIMEOUT]
            for k in expired:
                del self._cache[k]
                raw_pruned += 1

        async with self._search_cache_lock:
            expired = [k for k, (_, ts) in self._search_cache.items()
                       if now - ts >= config.SEARCH_CACHE_TTL]
            for k in expired:
                del self._search_cache[k]
                search_pruned += 1

        if raw_pruned or search_pruned:
            logger.debug("Cache prune: %d raw, %d search entries removed.", raw_pruned, search_pruned)
        return raw_pruned, search_pruned

    # ── Public API ────────────────────────────────────────────────────────────

    def is_youtube_url(self, url: str) -> bool:
        try:
            host = (urlparse(url).hostname or "").lower().removeprefix("www.")
            return host in _YOUTUBE_DOMAINS
        except Exception:
            return False

    def is_playlist_url(self, url: str) -> bool:
        return "list=" in url and "youtube.com" in url

    async def get_track(self, url: str) -> Optional[Track]:
        url  = self._clean_url(url)
        info = await self._extract(url, opts={**_META_OPTS, "extract_flat": False})
        if not info:
            return None
        entry = (info.get("entries") or [info])[0]
        if not entry:
            return None
        track = self._entry_to_track(entry)
        if track:
            try:
                from core.media_cache import set_cached_metadata
                await set_cached_metadata(track.url, {
                    "view_count":  track.view_count,
                    "uploader":    track.uploader,
                    "duration":    track.duration,
                    "thumbnail":   track.thumbnail,
                    "upload_date": track.upload_date,
                })
            except Exception:
                pass
        return track

    async def get_stream_url(self, url: str, track: Optional[Track] = None) -> str | None:
        """
        Resolve a YouTube webpage URL to a direct CDN audio-stream URL.
        Uses pre-fetch cache on Track if available (instant, zero yt-dlp cost).
        """
        if track and track.stream_url_cache and track.stream_url_expires:
            # Use a 60-second safety buffer before the actual expiry so we never
            # hand FFmpeg a URL that's about to become invalid mid-stream.
            # YouTube CDN URLs typically last ~6h but can expire seconds early.
            if time.monotonic() < track.stream_url_expires - 60:
                logger.debug("Pre-fetch cache hit for '%s'", url[:60])
                return track.stream_url_cache
            # Nearing expiry — clear the cache and stale headers, then re-fetch
            track.stream_url_cache   = None
            track.stream_url_expires = None
            track.http_headers       = None

        url  = self._clean_url(url)
        loop = asyncio.get_running_loop()
        try:
            async with self._get_sem():
                result = await asyncio.wait_for(
                    loop.run_in_executor(None, self._run_ytdl, _STREAM_OPTS, url),
                    timeout=config.YTDL_STREAM_TIMEOUT,
                )
        except asyncio.TimeoutError:
            logger.error("get_stream_url timed out for '%s'", url[:60])
            raise
        except Exception as exc:
            logger.error("get_stream_url failed for '%s': %s", url[:60], exc)
            raise

        if not result:
            return None
        entry = (result.get("entries") or [result])[0]
        if not entry:
            return None
        stream_url, http_headers = self._extract_stream_info(entry)
        if stream_url and track:
            track.stream_url_cache = stream_url
            track.stream_url_expires = time.monotonic() + config.STREAM_URL_TTL
            if http_headers:
                track.http_headers = http_headers
        return stream_url

    async def prefetch_stream_url(self, track: Track) -> None:
        """
        Background prefetch — stores CDN URL on track.stream_url_cache.
        Silently swallows all exceptions (non-fatal).
        """
        try:
            url  = self._clean_url(track.url)
            loop = asyncio.get_running_loop()
            async with self._get_sem():
                result = await asyncio.wait_for(
                    loop.run_in_executor(None, self._run_ytdl, _STREAM_OPTS, url),
                    timeout=config.YTDL_STREAM_TIMEOUT + 5,
                )
            if not result:
                return
            entry = (result.get("entries") or [result])[0]
            if not entry:
                return
            stream_url, http_headers = self._extract_stream_info(entry)
            if stream_url:
                track.stream_url_cache   = stream_url
                track.stream_url_expires = time.monotonic() + config.STREAM_URL_TTL
                if http_headers:
                    track.http_headers = http_headers
                logger.debug("Pre-fetched stream URL for '%s'", track.title[:50])
        except Exception as exc:
            logger.debug("Pre-fetch failed for '%s': %s", track.url[:60], exc)

    async def search(
        self,
        query: str,
        max_results: int = 10,
        limit: Optional[int] = None,
    ) -> list[Track]:
        """Search YouTube and return up to max_results Track objects."""
        if limit is not None:
            max_results = limit
        if not query or not query.strip():
            return []

        cache_key = f"{query.strip()}::{max_results}"
        now = time.monotonic()

        async with self._search_cache_lock:
            entry = self._search_cache.get(cache_key)
            if entry:
                cached_tracks, ts = entry
                if now - ts < config.SEARCH_CACHE_TTL:
                    logger.debug("Search cache hit for '%s'", query)
                    cloned: list[Track] = []
                    for t_item in cached_tracks:
                        c = copy.copy(t_item)
                        c._skip_votes = set()
                        c._resume_offset = 0
                        cloned.append(c)
                    return cloned
                del self._search_cache[cache_key]

        info = await self._extract(
            f"ytsearch{max_results}:{query.strip()}",
            opts={**_META_OPTS, "extract_flat": max_results > 1},
        )
        if not info or "entries" not in info:
            return []

        tracks: list[Track] = []
        for entry_item in info["entries"]:
            if not entry_item:
                continue
            track = self._entry_to_track(entry_item)
            if track:
                tracks.append(track)

        if tracks:
            try:
                from core.media_cache import set_cached_metadata
                for t in tracks:
                    await set_cached_metadata(t.url, {
                        "view_count":  t.view_count,
                        "uploader":    t.uploader,
                        "duration":    t.duration,
                        "thumbnail":   t.thumbnail,
                        "upload_date": t.upload_date,
                    })
            except Exception:
                pass
            async with self._search_cache_lock:
                self._search_cache[cache_key] = ([copy.copy(t) for t in tracks], time.monotonic())
                if hasattr(self._search_cache, "move_to_end"):
                    self._search_cache.move_to_end(cache_key)
                while len(self._search_cache) > config.SEARCH_CACHE_MAX_SIZE:
                    if hasattr(self._search_cache, "popitem"):
                        self._search_cache.popitem(last=False)
                    else:
                        del self._search_cache[next(iter(self._search_cache))]

        return tracks

    async def get_playlist(self, url: str, max_tracks: int = 50) -> list[Track]:
        """
        Extract up to max_tracks tracks from a YouTube playlist (flat).

        Perf-1: Wrapped in _playlist_sem so that adding 100-track playlists
        from multiple guilds concurrently doesn't flood yt-dlp workers.
        """
        async with self._get_playlist_sem():
            return await self._get_playlist_inner(url, max_tracks)

    async def _get_playlist_inner(self, url: str, max_tracks: int = 50) -> list[Track]:
        """Internal playlist extraction (called under _playlist_sem)."""
        logger.info("Extracting playlist (max %d): %s", max_tracks, url)
        loop = asyncio.get_running_loop()
        try:
            result = await asyncio.wait_for(
                loop.run_in_executor(self._get_executor(), self._run_ytdl, _PLAYLIST_OPTS, url),
                timeout=30.0,
            )
        except asyncio.TimeoutError:
            logger.error("Playlist extraction timed out: %s", url)
            return []
        except Exception as exc:
            logger.error("Playlist extraction failed: %s", exc)
            return []

        if not result or "entries" not in result:
            return []

        tracks: list[Track] = []
        for entry in result.get("entries", []):
            if not entry:
                continue
            title     = entry.get("title") or entry.get("ie_key", "Unknown")
            if title in ("[Private video]", "[Deleted video]"):
                continue
            video_id  = entry.get("id", "")
            raw_url   = entry.get("url") or entry.get("webpage_url")
            video_url: Optional[str]
            if raw_url and not raw_url.startswith(("http://", "https://")):
                video_url = f"https://www.youtube.com/watch?v={raw_url}"
            else:
                video_url = raw_url or (f"https://www.youtube.com/watch?v={video_id}" if video_id else None)
            if not video_url or not title:
                continue
            duration = int(entry.get("duration") or 0)
            if duration > config.MAX_TRACK_LENGTH:
                continue
            tracks.append(Track(
                title       = title,
                url         = video_url,
                duration    = duration,
                thumbnail   = entry.get("thumbnail"),
                uploader    = entry.get("uploader") or entry.get("channel", "Unknown"),
                view_count  = entry.get("view_count"),
                upload_date = entry.get("upload_date"),
            ))
            if len(tracks) >= max_tracks:
                break

        logger.info("Extracted %d/%d tracks from playlist", len(tracks), max_tracks)
        return tracks
