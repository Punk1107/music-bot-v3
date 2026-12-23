# -*- coding: utf-8 -*-
"""
lyrics/service.py — Subtitle fetching and lyrics resolution for Music Bot V3 Feature 1.1.

Workflow:
  1. Extract subtitle/caption metadata from yt-dlp (no re-download of stream)
  2. Choose best subtitle by language priority: th → th-* → en → en-* → first available
  3. Prefer VTT; fall back to SRT; then auto_captions if no manual subtitles
  4. Download the subtitle text via aiohttp (no local file write)
  5. Parse and return list[LyricLine] via lyrics.parser
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional, TYPE_CHECKING

import aiohttp
import yt_dlp

from lyrics.parser import LyricLine, parse_vtt, parse_srt

if TYPE_CHECKING:
    from models.track import Track

logger = logging.getLogger(__name__)

# ── Language preference order ──────────────────────────────────────────────

_LANG_PRIORITY = ["th", "th-TH", "en", "en-US", "en-GB", "en-AU"]


# ── yt-dlp options for subtitle metadata only (no download) ───────────────

from core.youtube import build_ytdl_base_opts as _build_ytdl_base_opts

_SUBTITLE_OPTS: dict = {
    **_build_ytdl_base_opts(),
    "quiet":              True,
    "no_warnings":        True,
    "ignoreerrors":       True,
    "nocheckcertificate": True,
    "skip_download":      True,
    "extract_flat":       False,
    "noplaylist":         True,
    "writesubtitles":     False,   # we fetch ourselves
    "writeautomaticsub":  False,
    "subtitlesformat":    "vtt",
    "socket_timeout":     15,
}


def _pick_subtitle_url(
    subs_dict: dict,
    auto_dict: dict,
) -> tuple[Optional[str], bool]:
    """
    Choose the best subtitle URL from available manual and auto-caption dicts.

    Returns (url, is_auto_caption).
    Prefers manual subtitles; falls back to auto-captions.
    Both dicts have the structure: {lang_code: [{"url": str, "ext": str}, ...]}
    """
    def _best_url_from_lang(lang_entries: Optional[list[dict]]) -> Optional[str]:
        if not lang_entries:
            return None
        # Prefer VTT, then any ext
        for fmt in lang_entries:
            if fmt.get("ext") == "vtt":
                return fmt.get("url")
        # Fallback to first available URL
        for fmt in lang_entries:
            url = fmt.get("url")
            if url:
                return url
        return None

    subs_dict = subs_dict or {}
    auto_dict = auto_dict or {}

    # Try manual subtitles first with priority languages
    for lang in _LANG_PRIORITY:
        if lang in subs_dict:
            url = _best_url_from_lang(subs_dict[lang])
            if url:
                return url, False

    # Try any manual subtitle language
    for lang, entries in subs_dict.items():
        url = _best_url_from_lang(entries)
        if url:
            return url, False

    # Fall back to auto-captions
    for lang in _LANG_PRIORITY:
        if lang in auto_dict:
            url = _best_url_from_lang(auto_dict[lang])
            if url:
                return url, True

    for lang, entries in auto_dict.items():
        url = _best_url_from_lang(entries)
        if url:
            return url, True

    return None, False


async def _fetch_subtitle_text(url: str, session: Optional["aiohttp.ClientSession"] = None) -> Optional[str]:
    """Download the subtitle file content as a string."""
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        if session is not None:
            async with session.get(url, timeout=timeout) as resp:
                if resp.status != 200:
                    logger.warning("Subtitle fetch returned HTTP %d for %s", resp.status, url[:80])
                    return None
                import inspect as _inspect
                content = getattr(resp, "content", None)
                read_fn = getattr(content, "read", None) if content is not None else None
                if _inspect.iscoroutinefunction(read_fn):
                    raw_bytes = await read_fn(1_048_576)
                    if isinstance(raw_bytes, (bytes, bytearray)):
                        return raw_bytes.decode("utf-8", errors="replace")
                return await resp.text(encoding="utf-8", errors="replace")
        else:
            async with aiohttp.ClientSession(timeout=timeout) as tmp_session:
                async with tmp_session.get(url) as resp:
                    if resp.status != 200:
                        logger.warning("Subtitle fetch returned HTTP %d for %s", resp.status, url[:80])
                        return None
                    raw_bytes = await resp.content.read(1_048_576)
                    return raw_bytes.decode("utf-8", errors="replace")
    except Exception as exc:
        logger.warning("Subtitle download failed: %s", exc)
        return None


def _extract_subtitle_metadata(video_url: str) -> dict:
    """
    Run yt-dlp synchronously to get subtitle/caption metadata.
    Called via run_in_executor.
    """
    try:
        ydl_cls: Any = yt_dlp.YoutubeDL
        import copy
        with ydl_cls(copy.deepcopy(_SUBTITLE_OPTS)) as ydl:
            info = ydl.extract_info(video_url, download=False)
            if not info:
                return {}
            return {
                "subtitles":          info.get("subtitles") or {},
                "automatic_captions": info.get("automatic_captions") or {},
            }
    except Exception as exc:
        logger.warning("yt-dlp subtitle metadata extraction failed: %s", exc)
        return {}


class LyricsService:
    """
    Fetches and parses subtitles for a given YouTube URL.

    Usage:
        service = LyricsService()
        result  = await service.get_lyrics(track.url, http_session)
        if result:
            lines, is_auto = result
    """

    def __init__(self, cache_ttl: float = 900.0, max_cache: int = 50, negative_ttl: float = 300.0) -> None:
        from collections import OrderedDict
        self._cache: OrderedDict[str, tuple[Optional[list[LyricLine]], bool, float]] = OrderedDict()
        self._cache_ttl: float = cache_ttl
        self._negative_ttl: float = negative_ttl
        self._max_cache: int = max_cache
        self._inflight: dict[str, asyncio.Future[Optional[tuple[list[LyricLine], bool]]]] = {}

    async def get_lyrics(
        self,
        video_url: str,
        session:   "aiohttp.ClientSession",
    ) -> Optional[tuple[list[LyricLine], bool]]:
        """
        Resolve subtitles for a YouTube video URL with true LRU, negative caching,
        and in-flight request deduplication.
        """
        now = time.monotonic()
        if video_url in self._cache:
            lines, is_auto, ts = self._cache[video_url]
            ttl = self._cache_ttl if lines is not None else self._negative_ttl
            if now - ts < ttl:
                self._cache.move_to_end(video_url)
                logger.debug("Lyrics cache HIT for %s (negative=%s)", video_url[:80], lines is None)
                return (lines, is_auto) if lines is not None else None
            self._cache.pop(video_url, None)

        existing = self._inflight.get(video_url)
        if existing is not None and not existing.done():
            try:
                return await asyncio.shield(existing)
            except Exception:
                return None

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Optional[tuple[list[LyricLine], bool]]] = loop.create_future()
        self._inflight[video_url] = fut

        def _store_cache(val_lines: Optional[list[LyricLine]], auto_flag: bool) -> None:
            if len(self._cache) >= self._max_cache:
                self._cache.popitem(last=False)
            self._cache[video_url] = (val_lines, auto_flag, time.monotonic())

        try:
            # Step 1: extract subtitle metadata (blocking yt-dlp in thread)
            logger.debug("Fetching subtitle metadata for %s", video_url[:80])
            try:
                meta = await asyncio.wait_for(
                    loop.run_in_executor(None, _extract_subtitle_metadata, video_url),
                    timeout=20.0,
                )
            except (asyncio.TimeoutError, Exception) as exc:
                logger.warning("Subtitle metadata extraction timed out or failed for %s: %s", video_url[:80], exc)
                if not fut.done():
                    fut.set_result(None)
                return None

            if not meta:
                _store_cache(None, False)
                if not fut.done():
                    fut.set_result(None)
                return None

            subs_dict  = meta.get("subtitles") or {}
            auto_dict  = meta.get("automatic_captions") or {}

            if not subs_dict and not auto_dict:
                logger.info("No subtitles available for %s", video_url[:80])
                _store_cache(None, False)
                if not fut.done():
                    fut.set_result(None)
                return None

            # Step 2: pick the best subtitle URL
            sub_url, is_auto = _pick_subtitle_url(subs_dict, auto_dict)
            if not sub_url:
                _store_cache(None, False)
                if not fut.done():
                    fut.set_result(None)
                return None

            logger.debug("Downloading subtitle from %s (auto=%s)", sub_url[:80], is_auto)

            # Step 3: download subtitle file content
            raw = await _fetch_subtitle_text(sub_url, session)
            if not raw:
                if not fut.done():
                    fut.set_result(None)
                return None

            # Step 4: parse based on format (strip UTF-8 BOM before checking header)
            raw_lower = raw.lstrip("\ufeff \t\r\n").lower()
            if raw_lower.startswith("webvtt"):
                lines = parse_vtt(raw)
            else:
                lines = parse_srt(raw)

            if not lines:
                logger.info("Subtitle parsed but produced 0 lines for %s", video_url[:80])
                _store_cache(None, is_auto)
                if not fut.done():
                    fut.set_result(None)
                return None

            _store_cache(lines, is_auto)
            logger.info("Parsed %d lyric lines for %s (auto=%s)", len(lines), video_url[:80], is_auto)
            res = (lines, is_auto)
            if not fut.done():
                fut.set_result(res)
            return res
        finally:
            if self._inflight.get(video_url) is fut:
                self._inflight.pop(video_url, None)
