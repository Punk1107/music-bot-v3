# -*- coding: utf-8 -*-
"""
chapters/detector.py — Chapter detection from yt-dlp metadata for Music Bot V3 Feature 1.2.

Strategy:
  1. Primary: read `chapters` list from yt-dlp info dict
     (each entry has "title", "start_time", "end_time")
  2. Fallback: scan the video description for common "timestamp list" patterns
     e.g.  "0:00 Intro"  "01:23 Song Title"  "1:23:45 Outro"

Returns a list of Chapter dataclasses.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import re
import time
from dataclasses import dataclass
from typing import Any, Optional

import yt_dlp

import config

logger = logging.getLogger(__name__)


@dataclass
class Chapter:
    """Represents a single chapter in a video."""
    index:        int      # 1-based display index
    title:        str
    start_sec:    float
    end_sec:      float    # 0.0 if unknown
    duration_sec: float    # end_sec - start_sec  (0.0 if unknown)

    @property
    def start_str(self) -> str:
        """Format start time as MM:SS or HH:MM:SS."""
        return _format_ts(self.start_sec)

    @property
    def end_str(self) -> str:
        """Format end time as MM:SS or HH:MM:SS."""
        if self.end_sec > 0:
            return _format_ts(self.end_sec)
        return "?"

    @property
    def duration_str(self) -> str:
        if self.duration_sec > 0:
            return _format_ts(self.duration_sec)
        return "?"

    @property
    def label(self) -> str:
        """Short label for Dropdown: '[MM:SS] Title'."""
        return f"[{self.start_str}] {self.title}"[:100]


def _format_ts(total_sec: float) -> str:
    sec  = int(total_sec)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


# ── Description timestamp Regex ──────────────────────────────────────────────
# Matches lines like:
#   "0:00 Intro"
#   "01:23 - Song Name"
#   "1:23:45 Outro"
#   "(2:30) Chapter 3"
_DESC_TIMESTAMP_RE = re.compile(
    r"^\s*[\[(]?(\d{1,2}):(\d{2})(?::(\d{2}))?[\])]?\s*[-–—]?\s*(.+)$",
    re.MULTILINE,
)


def _chapters_from_metadata(info: dict, video_duration: float) -> list[Chapter]:
    """Build Chapter list from yt-dlp chapters list."""
    raw_chapters = info.get("chapters") or []
    if not raw_chapters:
        return []

    chapters: list[Chapter] = []
    for i, ch in enumerate(raw_chapters, start=1):
        start = float(ch.get("start_time") or 0)
        end   = float(ch.get("end_time")   or 0)
        title = (ch.get("title") or f"Chapter {i}").strip()
        chapters.append(Chapter(
            index        = i,
            title        = title,
            start_sec    = start,
            end_sec      = end,
            duration_sec = max(0.0, end - start),
        ))
    return chapters


def _chapters_from_description(description: str, video_duration: float) -> list[Chapter]:
    """
    Fallback: parse timestamp list from the video description.
    Returns an empty list if no recognisable timestamps are found.
    Requires at least 2 matches to avoid false positives.
    """
    matches = _DESC_TIMESTAMP_RE.findall(description or "")
    if len(matches) < 2:
        return []

    raw: list[tuple[float, str]] = []
    for h_or_m, m_or_s, s_part, title in matches:
        if s_part:
            # HH:MM:SS form
            sec = int(h_or_m) * 3600 + int(m_or_s) * 60 + int(s_part)
        else:
            # MM:SS form
            sec = int(h_or_m) * 60 + int(m_or_s)
        raw.append((float(sec), title.strip()))

    # Sort by time ascending (descriptions aren't always ordered)
    raw.sort(key=lambda x: x[0])

    chapters: list[Chapter] = []
    for i, (start, title) in enumerate(raw, start=1):
        # end_sec is the start of the next chapter (or video end)
        if i < len(raw):
            end = raw[i][0]       # raw is 0-indexed, next entry is index i
        else:
            end = video_duration if video_duration > 0 else 0.0

        chapters.append(Chapter(
            index        = i,
            title        = title,
            start_sec    = start,
            end_sec      = end,
            duration_sec = max(0.0, end - start),
        ))

    return chapters


# ── yt-dlp extraction ────────────────────────────────────────────────────────

from core.youtube import build_ytdl_base_opts as _build_ytdl_base_opts

_CHAPTER_OPTS: dict = {
    **_build_ytdl_base_opts(),
    "quiet":              True,
    "no_warnings":        True,
    "ignoreerrors":       True,
    "nocheckcertificate": True,
    "skip_download":      True,
    "extract_flat":       False,
    "noplaylist":         True,
    "socket_timeout":     15,
}


def _fetch_chapter_metadata(video_url: str) -> dict:
    """Synchronous yt-dlp call — run via run_in_executor."""
    try:
        import copy
        ydl_cls: Any = yt_dlp.YoutubeDL
        with ydl_cls(copy.deepcopy(_CHAPTER_OPTS)) as ydl:
            info = ydl.extract_info(video_url, download=False)
            if not info:
                return {}
            return {
                "chapters":    info.get("chapters") or [],
                "description": info.get("description") or "",
                "duration":    info.get("duration") or 0,
            }
    except Exception as exc:
        logger.warning("Chapter metadata extraction failed: %s", exc)
        return {}


class ChapterDetector:
    """
    Detect chapters for a YouTube video URL.

    Usage:
        detector = ChapterDetector()
        chapters = await detector.get_chapters(track.url, fallback_duration=track.duration)
    """

    def __init__(self, cache_ttl: float = 900.0, max_cache: int = 50) -> None:
        from collections import OrderedDict
        self._cache: OrderedDict[str, tuple[list[Chapter], float]] = OrderedDict()
        self._cache_ttl: float = cache_ttl
        self._max_cache: int = max_cache
        self._inflight: dict[str, asyncio.Future[list[Chapter]]] = {}

    async def get_chapters(
        self,
        video_url:         str,
        fallback_duration: float = 0.0,
    ) -> list[Chapter]:
        """
        Return the chapter list for a video, or an empty list if none are found.

        Tries yt-dlp metadata first, then description timestamp fallback.
        """
        now = time.monotonic()
        if video_url in self._cache:
            chapters, ts = self._cache[video_url]
            if now - ts < self._cache_ttl:
                self._cache.move_to_end(video_url)
                logger.debug("Chapters cache HIT for %s", video_url[:80])
                return chapters
            self._cache.pop(video_url, None)

        existing = self._inflight.get(video_url)
        if existing is not None and not existing.done():
            try:
                return await asyncio.shield(existing)
            except Exception:
                return []

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[list[Chapter]] = loop.create_future()
        self._inflight[video_url] = fut

        try:
            try:
                meta = await asyncio.wait_for(
                    loop.run_in_executor(None, _fetch_chapter_metadata, video_url),
                    timeout=20.0,
                )
            except (asyncio.TimeoutError, Exception) as exc:
                logger.warning("Chapter metadata fetch timed out or failed for %s: %s", video_url[:80], exc)
                if not fut.done():
                    fut.set_result([])
                return []

            if not meta:
                if not fut.done():
                    fut.set_result([])
                return []

            duration = float(meta.get("duration") or fallback_duration or 0)

            # 1. Try structured chapters from metadata
            chapters = _chapters_from_metadata(meta, duration)
            if chapters:
                logger.info("Found %d structured chapters for %s", len(chapters), video_url[:60])
            else:
                # 2. Fallback: scan description
                chapters = _chapters_from_description(meta.get("description", ""), duration)
                if chapters:
                    logger.info("Found %d description-parsed chapters for %s", len(chapters), video_url[:60])
                else:
                    logger.info("No chapters found for %s", video_url[:60])

            # Cache result (O(1) true LRU)
            if len(self._cache) >= self._max_cache:
                self._cache.popitem(last=False)
            self._cache[video_url] = (chapters, time.monotonic())
            if not fut.done():
                fut.set_result(chapters)
            return chapters
        finally:
            if self._inflight.get(video_url) is fut:
                self._inflight.pop(video_url, None)


# ── Gen 6.0 Feature 6.4: Automatic Silence-Based Chapter Segmentation ────────

_SILENCE_END_RE = re.compile(r"silence_end:\s*(\d+(?:\.\d+)?)", re.IGNORECASE)


def parse_silencedetect_output(
    stderr_text: str,
    total_duration: float = 0.0,
    min_chapter_gap: float = 10.0,
) -> list[Chapter]:
    """
    Parse FFmpeg `silencedetect=n=-40dB:d=1.5` output into Chapter boundaries
    for unchaptered concerts, live sets, and DJ mixes.
    """
    boundaries: list[float] = [0.0]
    for m in _SILENCE_END_RE.finditer(stderr_text or ""):
        ts = float(m.group(1))
        if ts - boundaries[-1] >= min_chapter_gap:
            boundaries.append(round(ts, 2))

    if len(boundaries) <= 1:
        return []

    chapters: list[Chapter] = []
    for idx, start in enumerate(boundaries):
        end = boundaries[idx + 1] if idx + 1 < len(boundaries) else max(start, float(total_duration or start))
        chapters.append(
            Chapter(
                index=idx + 1,
                title=f"🔇 Segment {idx + 1}",
                start_sec=start,
                end_sec=end,
                duration_sec=max(0.0, round(end - start, 2)),
            )
        )
    return chapters


async def detect_silence_chapters(
    stream_url: str,
    total_duration: float = 0.0,
    noise_db: int = -40,
    min_silence_sec: float = 1.5,
    timeout: float = 12.0,
    http_headers: Optional[dict] = None,
) -> list[Chapter]:
    """Run background FFmpeg `silencedetect=n=-40dB:d=1.5` and build Chapter list."""
    import subprocess
    from core.audio import build_ffmpeg_header_args

    def _run() -> str:
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_on_http_error", "4xx,5xx",
            *build_ffmpeg_header_args(http_headers, quote=False),
            "-i", stream_url,
            "-vn",
            "-af", f"silencedetect=n={noise_db}dB:d={min_silence_sec}",
            "-f", "null",
            "-",
        ]
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        return proc.stderr.decode("utf-8", errors="ignore")

    try:
        stderr_out = await asyncio.to_thread(_run)
        return parse_silencedetect_output(stderr_out, total_duration=total_duration)
    except Exception as exc:
        logger.debug("Silence chapter detection failed: %s", exc)
        return []
