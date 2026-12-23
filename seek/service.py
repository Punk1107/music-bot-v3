# -*- coding: utf-8 -*-
"""
seek/service.py — Seek & Seamless Hot-Reload Service for Music Bot V3.

Provides atomic seek, fast-forward, rewind, replay, and hot-reload capabilities
without triggering stale after_play() callbacks or skipping tracks in queue.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import inspect
import logging
import time
from typing import TYPE_CHECKING, Any, Optional, Tuple

import discord

if TYPE_CHECKING:
    from main import MusicBot

logger = logging.getLogger(__name__)


class SeekService:
    """Service handling audio seeking and hot-reloading for guild voice clients."""

    def __init__(self, bot: "MusicBot") -> None:
        self.bot = bot
        self._hot_reload_locks: dict[int, asyncio.Lock] = {}
        self._hot_reload_pending: dict[int, Optional[int]] = {}

    def remove_guild(self, guild_id: int) -> None:
        """Drop per-guild hot-reload lock state when leaving a server."""
        self._hot_reload_locks.pop(guild_id, None)
        self._hot_reload_pending.pop(guild_id, None)

    async def seek_to(self, guild_id: int, target_seconds: int) -> bool:
        """
        Seamlessly seek the current audio playback to target_seconds.

        Returns True if seek succeeded, False otherwise.
        """
        guild = self.bot.get_guild(guild_id)
        if not guild:
            logger.warning("seek_to: guild %d not found", guild_id)
            return False

        vc: Any = guild.voice_client
        if not vc or not vc.is_connected():
            logger.warning("seek_to: no connected voice client for guild %d", guild_id)
            return False

        player = self.bot.get_player(guild_id)
        lock = getattr(player, "_playing_lock", None)
        lock_ctx = lock if isinstance(lock, asyncio.Lock) else contextlib.nullcontext()
        async with lock_ctx:
            return await self._seek_to_locked(guild_id, vc, player, target_seconds)

    async def _seek_to_locked(
        self,
        guild_id: int,
        vc: discord.VoiceClient,
        player,
        target_seconds: int,
    ) -> bool:
        track = player.now_playing
        if not track:
            logger.warning("seek_to: no active track playing for guild %d", guild_id)
            return False

        # Clamp target seconds
        dur = track.duration
        if dur > 0:
            target_sec = max(0, min(int(target_seconds), dur - 1))
        else:
            target_sec = max(0, int(target_seconds))

        # ── Resolve stream URL ────────────────────────────────────────────────
        stream_url: Optional[str] = None
        if track.stream_url_cache and (
            track.stream_url_expires is None
            or time.monotonic() < track.stream_url_expires - 60
        ):
            stream_url = track.stream_url_cache

        if not stream_url:
            try:
                from sources.router import classify, SourceKind
                sources = getattr(self.bot, "sources_router", None)
                if sources and classify(track.url) != SourceKind.UNKNOWN:
                    stream_url = await asyncio.wait_for(
                        sources.get_stream_url(track),
                        timeout=15.0,
                    )
                else:
                    yt_breaker = getattr(self.bot, "yt_breaker", None)
                    if yt_breaker is not None and inspect.iscoroutinefunction(getattr(yt_breaker, "call", None)):
                        stream_url = await asyncio.wait_for(
                            yt_breaker.call(self.bot.youtube.get_stream_url, track.url, track),
                            timeout=15.0,
                        )
                    else:
                        stream_url = await asyncio.wait_for(
                            self.bot.youtube.get_stream_url(track.url, track),
                            timeout=15.0,
                        )
            except Exception as exc:
                logger.error("seek_to: failed to resolve stream URL for guild %d: %s", guild_id, exc)
                return False

        if not stream_url:
            logger.error("seek_to: empty stream URL for guild %d", guild_id)
            return False

        # ── Build FFmpeg options with seek offset (Gen 5.0 + Gen 6.0 DSP) ────
        from core.audio import build_player_ffmpeg_options
        cfg_server = await self.bot.db.get_server_config(guild_id)
        ffmpeg_opts = build_player_ffmpeg_options(
            self.bot.audio_processor,
            player,
            cfg_server.audio_quality,
            track,
            seek_seconds=target_sec,
            crossfade_secs=0,  # No crossfade on seek/hot-reload
        )

        before_opts = ffmpeg_opts.get("before_options", "")
        after_opts = ffmpeg_opts.get("options", "")

        # ── Atomic sequence invalidation ──────────────────────────────────────
        old_seq = player._play_seq
        player._play_seq += 1
        captured_seq = player._play_seq

        def after_seek(error: Optional[Exception]) -> None:
            if error:
                logger.error("guild %d seek playback error: %s", guild_id, error)
            current_player = self.bot.get_player(guild_id)
            if current_player._play_seq != captured_seq:
                logger.debug(
                    "guild %d: after_seek stale (seq %d != %d), ignoring.",
                    guild_id, captured_seq, current_player._play_seq,
                )
                return

            music_cog: Any = self.bot.cogs.get("Music")
            if music_cog:
                asyncio.run_coroutine_threadsafe(
                    music_cog._play_next(guild_id), self.bot.loop
                )

        # Stop existing audio playback silently
        was_paused = bool(vc.is_paused() or getattr(player, "is_paused", False))
        stopped_existing = False
        if vc.is_playing() or vc.is_paused():
            vc.stop()
            stopped_existing = True
            for _ in range(15):
                if not (vc.is_playing() or vc.is_paused()):
                    break
                await asyncio.sleep(0.02)

        # Start new source with seek offset
        try:
            from core.audio import wrap_realtime_audio_source
            raw_source: discord.AudioSource = discord.FFmpegPCMAudio(
                stream_url,
                before_options=before_opts,
                options=after_opts,
            )
            source = wrap_realtime_audio_source(self.bot, guild_id, vc, player, raw_source)
            vc.play(source, after=after_seek)
            if was_paused:
                vc.pause()
                player.pause()
        except Exception as exc:
            logger.error("guild %d: FFmpeg start failed on seek: %s", guild_id, exc)
            if not stopped_existing:
                player._play_seq = old_seq
            return False

        # Update player elapsed timing
        now = datetime.datetime.now(datetime.timezone.utc)
        player.total_paused_duration = 0.0
        raw_speed = getattr(player, "playback_speed", 1.0)
        speed = float(raw_speed) if isinstance(raw_speed, (int, float)) else 1.0
        wall_offset = target_sec / speed if abs(speed - 1.0) > 0.001 and speed > 0.001 else float(target_sec)
        player.play_start_time = now - datetime.timedelta(seconds=wall_offset)
        if was_paused:
            player.paused_at = now
        else:
            player.paused_at = None
        player._np_last_bar_step = -1

        logger.info(
            "guild %d: successfully seeked to %ds on track '%s'",
            guild_id, target_sec, track.title[:50],
        )
        return True

    async def forward(self, guild_id: int, seconds: int = 15) -> Tuple[bool, int]:
        """
        Fast-forward current track by specified seconds.
        Returns (success: bool, new_target_seconds: int).
        """
        player = self.bot.get_player(guild_id)
        if not player.now_playing:
            return False, 0

        dur = player.now_playing.duration
        max_target = max(0, dur - 1) if dur > 0 else player.elapsed_seconds + seconds
        target = min(max_target, player.elapsed_seconds + seconds)
        ok = await self.seek_to(guild_id, target)
        return ok, target

    async def rewind(self, guild_id: int, seconds: int = 15) -> Tuple[bool, int]:
        """
        Rewind current track by specified seconds.
        Returns (success: bool, new_target_seconds: int).
        """
        player = self.bot.get_player(guild_id)
        if not player.now_playing:
            return False, 0

        target = max(0, player.elapsed_seconds - seconds)
        ok = await self.seek_to(guild_id, target)
        return ok, target

    async def replay(self, guild_id: int) -> bool:
        """Replay current track from 0:00."""
        return await self.seek_to(guild_id, 0)

    async def hot_reload(self, guild_id: int, position: Optional[int] = None) -> bool:
        """
        Hot-reload current audio stream at current elapsed position
        to apply new volume, effects, speed, pitch, etc. without advancing the queue.
        Coalesces rapid bursts of DSP/EQ/volume changes per guild into a single FFmpeg restart.
        """
        lock = self._hot_reload_locks.setdefault(guild_id, asyncio.Lock())
        if lock.locked():
            self._hot_reload_pending[guild_id] = position
            return True

        async with lock:
            ok = await self._do_hot_reload(guild_id, position)
            while guild_id in self._hot_reload_pending:
                next_pos = self._hot_reload_pending.pop(guild_id)
                ok = await self._do_hot_reload(guild_id, next_pos)
            return ok

    async def _do_hot_reload(self, guild_id: int, position: Optional[int] = None) -> bool:
        player = self.bot.get_player(guild_id)
        if not player.now_playing:
            return False

        guild = self.bot.get_guild(guild_id)
        vc: Any = guild.voice_client if guild else None
        if not vc or not (vc.is_playing() or vc.is_paused()):
            return False

        target_pos = player.elapsed_seconds if position is None else max(0, int(position))
        return await self.seek_to(guild_id, target_pos)
