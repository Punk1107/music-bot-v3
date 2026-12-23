# -*- coding: utf-8 -*-
"""
utils/color_thief.py — Async dominant-color extractor for Music Bot V3.

V3 Change: CPU-bound pixel work is now dispatched to a thread-pool executor
via loop.run_in_executor() so it never blocks the asyncio event loop.
A concurrency semaphore limits simultaneous extractions.

Pure Python — no Pillow dependency.
Supports JPEG and PNG thumbnails via HTTP.

Perf-1 changes:
  - Dedicated bounded ThreadPoolExecutor (max_workers=2) for color extraction
    so the default executor (used by yt-dlp and other heavy tasks) is not
    starved by image-decoding work.
  - Cache hit/miss/eviction counters exposed via color_cache_stats().
  - Eviction logging at DEBUG level.
"""

from __future__ import annotations

import asyncio
import colorsys
import io
import logging
import struct
import time
import zlib
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import aiohttp

import config

logger = logging.getLogger(__name__)

# ── In-memory LRU cache: url → (rgb_tuple_or_None, timestamp) ────────────────
_COLOR_CACHE: OrderedDict[str, tuple[Optional[tuple[int, int, int]], float]] = OrderedDict()
_CACHE_TTL          = 3600.0   # 1 hour
_NEGATIVE_CACHE_TTL = 300.0    # 5 min for failed thumbnails
_CACHE_MAX          = 1024
_INFLIGHT_COLORS: dict[str, asyncio.Future[Optional[tuple[int, int, int]]]] = {}

# ── Cache metrics ─────────────────────────────────────────────────────────────
_cache_hits:      int = 0
_cache_misses:    int = 0
_cache_evictions: int = 0

# ── Concurrency limit (semaphore on coroutine side) ───────────────────────────
_SEM: asyncio.Semaphore | None = None
_CACHE_LOCK: asyncio.Lock | None = None

# ── Perf-1: Dedicated bounded thread-pool for CPU-bound color extraction ──────
# max_workers=2 means at most 2 images are being decoded simultaneously.
# This keeps the default executor free for yt-dlp / ffmpeg calls.
_COLOR_EXECUTOR: ThreadPoolExecutor = ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="color_thief"
)


def _get_cache_lock() -> asyncio.Lock:
    global _CACHE_LOCK
    if _CACHE_LOCK is None:
        _CACHE_LOCK = asyncio.Lock()
    return _CACHE_LOCK


def animated_embed_color(base_color: int, elapsed_seconds: int, interval: int = 7) -> int:
    """Return a gently hue-shifted embed color for the current playback time.

    Discord only permits one color for an embed's side rail.  Deriving the
    phase from elapsed playback time makes that rail change on each progress
    refresh without keeping another mutable timer or changing the song's
    original dominant color abruptly.
    """
    phase = max(0, elapsed_seconds) // max(1, interval)
    red = (base_color >> 16) & 0xFF
    green = (base_color >> 8) & 0xFF
    blue = base_color & 0xFF
    hue, saturation, value = colorsys.rgb_to_hsv(red / 255, green / 255, blue / 255)

    # A 20-step loop: visible movement every 7s, full cycle in about 140s.
    hue = (hue + (phase % 20) / 20) % 1.0
    saturation = max(0.55, saturation)
    value = max(0.55, value)
    red, green, blue = colorsys.hsv_to_rgb(hue, saturation, value)
    return (round(red * 255) << 16) | (round(green * 255) << 8) | round(blue * 255)


def _get_sem() -> asyncio.Semaphore:
    global _SEM
    if _SEM is None:
        _SEM = asyncio.Semaphore(config.COLOR_EXTRACT_CONCURRENCY)
    return _SEM


# ── Blocking helpers (run in executor) ───────────────────────────────────────

def _sample_jpeg(data: bytes, samples: int = 400) -> tuple[int, int, int]:
    """Extract dominant color from raw JPEG bytes (simplified median cut)."""
    try:
        pos = 0
        pixels: list[tuple[int, int, int]] = []

        # Walk JPEG markers to find SOF (Start of Frame)
        while pos < len(data) - 1:
            if data[pos] != 0xFF:
                break
            marker = data[pos + 1]
            if marker in (0xD8, 0xD9, 0x01):  # SOI, EOI, TEM
                pos += 2
                continue
            if pos + 3 >= len(data):
                break
            length = struct.unpack(">H", data[pos + 2: pos + 4])[0]
            if marker in (0xC0, 0xC2):  # SOF0, SOF2
                # height=data[5:7], width=data[7:9], components=data[9]
                break
            pos += 2 + length

        # Fallback: sample raw bytes as approximate RGB triples
        step = max(1, len(data) // (samples * 3))
        for i in range(0, len(data) - 2, step * 3):
            r, g, b = data[i], data[i + 1], data[i + 2]
            if r > 20 and g > 20 and b > 20:  # skip near-black
                pixels.append((r, g, b))
            if len(pixels) >= samples:
                break

        if not pixels:
            return (88, 101, 242)  # Discord blurple fallback

        return _average_color(pixels)
    except Exception:
        return (88, 101, 242)


def _sample_png(data: bytes, samples: int = 400) -> tuple[int, int, int]:
    """Extract dominant color from raw PNG bytes."""
    try:
        # PNG header check
        if data[:8] != b'\x89PNG\r\n\x1a\n':
            return (88, 101, 242)

        pixels: list[tuple[int, int, int]] = []
        pos = 8
        while pos < len(data) - 12:
            length = struct.unpack(">I", data[pos:pos + 4])[0]
            chunk_type = data[pos + 4:pos + 8]
            chunk_data = data[pos + 8:pos + 8 + length]
            pos += 12 + length

            if chunk_type == b'IDAT':
                try:
                    raw = zlib.decompressobj().decompress(chunk_data, 512 * 1024)
                    step = max(1, len(raw) // (samples * 4))
                    for i in range(0, len(raw) - 3, step * 4):
                        r, g, b = raw[i], raw[i + 1], raw[i + 2]
                        if r > 20 and g > 20 and b > 20:
                            pixels.append((r, g, b))
                        if len(pixels) >= samples:
                            break
                    break
                except Exception:
                    pass

        return _average_color(pixels) if pixels else (88, 101, 242)
    except Exception:
        return (88, 101, 242)


def _average_color(pixels: list[tuple[int, int, int]]) -> tuple[int, int, int]:
    if not pixels:
        return (88, 101, 242)
    r = sum(p[0] for p in pixels) // len(pixels)
    g = sum(p[1] for p in pixels) // len(pixels)
    b = sum(p[2] for p in pixels) // len(pixels)
    return (r, g, b)


def _extract_dominant_color(raw_bytes: bytes, content_type: str) -> tuple[int, int, int]:
    """Synchronous (blocking) extraction — call via run_in_executor. Uses Pillow if installed."""
    try:
        from PIL import Image  # type: ignore[import-not-found]
        with Image.open(io.BytesIO(raw_bytes)) as img:
            rgb = img.convert("RGB").resize((16, 16), Image.Resampling.BILINEAR)
            rgb_bytes = rgb.tobytes()
            pixels = [
                (rgb_bytes[i], rgb_bytes[i + 1], rgb_bytes[i + 2])
                for i in range(0, len(rgb_bytes) - 2, 3)
                if rgb_bytes[i] > 20 or rgb_bytes[i + 1] > 20 or rgb_bytes[i + 2] > 20
            ]
            if pixels:
                return _average_color(pixels)
    except Exception:
        pass
    ct = content_type.lower()
    if "jpeg" in ct or "jpg" in ct:
        return _sample_jpeg(raw_bytes)
    elif "png" in ct:
        return _sample_png(raw_bytes)
    # Try JPEG heuristic for unknown types
    if raw_bytes[:2] == b'\xff\xd8':
        return _sample_jpeg(raw_bytes)
    return (88, 101, 242)


# ── Async public API ──────────────────────────────────────────────────────────

async def get_dominant_color(
    url: Optional[str],
    session: Optional[aiohttp.ClientSession] = None,
    fallback: int = 0x5865F2,  # Discord blurple
) -> int:
    """
    Return the dominant color of an image URL as a Discord-compatible integer.

    V3: CPU work dispatched to thread-pool executor via loop.run_in_executor().
    Results cached for CACHE_TTL seconds. Max CACHE_MAX entries.

    Perf-1: Uses a dedicated bounded ThreadPoolExecutor (max_workers=2) so
    color extraction never competes with yt-dlp threads on the default pool.

    Args:
        url:      Image URL (thumbnail). Returns fallback if None.
        session:  Shared aiohttp session. Creates a temporary one if None.
        fallback: Color to return on any error.
    """
    global _cache_hits, _cache_misses, _cache_evictions

    if not url:
        return fallback

    now = time.monotonic()
    cache_lock = _get_cache_lock()

    # Cache hit & in-flight coalescing
    inflight_fut: Optional[asyncio.Future[Optional[tuple[int, int, int]]]] = None
    is_owner = False
    async with cache_lock:
        if url in _COLOR_CACHE:
            color_opt, ts = _COLOR_CACHE[url]
            ttl = _CACHE_TTL if color_opt is not None else _NEGATIVE_CACHE_TTL
            if now - ts < ttl:
                _COLOR_CACHE.move_to_end(url)
                _cache_hits += 1
                if color_opt is None:
                    return fallback
                return (color_opt[0] << 16) | (color_opt[1] << 8) | color_opt[2]
            del _COLOR_CACHE[url]
            _cache_evictions += 1
            logger.debug("Color cache TTL eviction for url=%s…", url[:40])

        existing = _INFLIGHT_COLORS.get(url)
        if existing is not None and not existing.done():
            inflight_fut = existing
        else:
            _cache_misses += 1
            loop = asyncio.get_running_loop()
            inflight_fut = loop.create_future()
            _INFLIGHT_COLORS[url] = inflight_fut
            is_owner = True

    if not is_owner and inflight_fut is not None:
        try:
            shared_color = await asyncio.shield(inflight_fut)
            if shared_color is None:
                return fallback
            return (shared_color[0] << 16) | (shared_color[1] << 8) | shared_color[2]
        except Exception:
            return fallback

    resolved_color: Optional[tuple[int, int, int]] = None
    try:
        async with _get_sem():
            # Check pre-fetched media cache first to avoid redundant network download
            raw: Optional[bytes] = None
            content_type = "image/jpeg"
            try:
                from core.media_cache import _THUMB_CACHE, _THUMB_LOCK, THUMBNAIL_CACHE_TTL
                async with _THUMB_LOCK:
                    if url in _THUMB_CACHE:
                        cached_bytes, ts = _THUMB_CACHE[url]
                        if now - ts < THUMBNAIL_CACHE_TTL:
                            raw = cached_bytes
            except Exception:
                raw = None

            if raw is None:
                close_session = session is None
                if close_session:
                    session = aiohttp.ClientSession()

                try:
                    assert session is not None
                    async with session.get(
                        url,
                        timeout=aiohttp.ClientTimeout(total=8),
                        headers={"User-Agent": "MusicBotV3/1.0"},
                    ) as resp:
                        if not resp.ok:
                            resolved_color = None
                        else:
                            content_type = resp.headers.get("Content-Type", "image/jpeg")
                            raw = await resp.content.read(5 * 1024 * 1024)
                finally:
                    if close_session and session:
                        await session.close()

            if raw is not None:
                # Dispatch CPU work to dedicated bounded executor (Perf-1)
                loop = asyncio.get_running_loop()
                resolved_color = await loop.run_in_executor(
                    _COLOR_EXECUTOR, _extract_dominant_color, raw, content_type
                )

        # Store in LRU cache safely under lock (including negative cache on failure)
        async with cache_lock:
            _COLOR_CACHE[url] = (resolved_color, time.monotonic())
            _COLOR_CACHE.move_to_end(url)
            while len(_COLOR_CACHE) > _CACHE_MAX:
                _COLOR_CACHE.popitem(last=False)
                _cache_evictions += 1

        if resolved_color is None:
            return fallback
        return (resolved_color[0] << 16) | (resolved_color[1] << 8) | resolved_color[2]

    except Exception as exc:
        logger.debug("Color extraction failed for '%s': %s", url[:60] if url else "", exc)
        async with cache_lock:
            _COLOR_CACHE[url] = (None, time.monotonic())
            _COLOR_CACHE.move_to_end(url)
            while len(_COLOR_CACHE) > _CACHE_MAX:
                _COLOR_CACHE.popitem(last=False)
                _cache_evictions += 1
        return fallback
    finally:
        if inflight_fut is not None and not inflight_fut.done():
            inflight_fut.set_result(resolved_color)
        if _INFLIGHT_COLORS.get(url) is inflight_fut:
            _INFLIGHT_COLORS.pop(url, None)


def color_cache_stats() -> dict:
    """Return hit/miss/eviction metrics for the color cache."""
    total = _cache_hits + _cache_misses
    return {
        "hits":      _cache_hits,
        "misses":    _cache_misses,
        "evictions": _cache_evictions,
        "hit_rate":  round(_cache_hits / total, 3) if total else 0.0,
        "size":      len(_COLOR_CACHE),
        "max_size":  _CACHE_MAX,
    }
