# -*- coding: utf-8 -*-
"""
cogs/music.py — Core music playback commands for Music Bot V3.

Commands: /join /leave /play /search /pause /resume /skip /stop /nowplaying

V3 Changes:
  - DJ permission check via _check_dj()
  - Auto-playlist trigger when queue empties
  - Progress bar in /nowplaying (live update every 30s via background task)
  - Request channel support: play triggered from on_message (handled in main.py)
  - Circuit breaker on YouTube + Spotify calls
  - Predictive prefetch scheduled ~15s before track end
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

import config
from core.circuit_breaker import CircuitBreakerOpen
from core.validator import validate_url, validate_search_query
from core.i18n import get_locale, get_locale_sync, t
from utils.formatters import format_duration
from models.track import Track
from models.enums import QueuePermission, DuplicateMode
from core.media_cache import (          # Tier-S+ F14 F15
    prewarm_queue_thumbnails, bg_refresh_metadata,
)
from utils.embeds import (
    error_embed, success_embed, info_embed, warning_embed,
    now_playing_embed, track_added_embed, playlist_added_embed,
    search_results_embed, auto_playlist_embed, vote_skip_embed,
    smart_autoplay_embed,
)
from utils.views import MusicControlView, SearchSelectView, VoteSkipView
from utils.rate_limiter import RateLimiter
from utils.error_handler import (
    notify_playback_error, voice_connection_error_embed, dj_required_embed
)
from utils.color_thief import get_dominant_color

if TYPE_CHECKING:
    from main import MusicBot

logger = logging.getLogger(__name__)

# ── DJ-only commands (need DJ role or admin) ──────────────────────────────────
_DJ_COMMANDS = {"stop", "skip", "shuffle", "clear", "remove", "move", "volume", "effects"}


class MusicCog(commands.Cog, name="Music"):
    """Core music playback commands."""

    def __init__(self, bot: "MusicBot") -> None:
        self.bot          = bot
        self.rate_limiter = RateLimiter(max_calls=5, window=10.0)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild_id:
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "❌ This command can only be used in a server.", ephemeral=True
                )
            else:
                await interaction.followup.send(
                    "❌ This command can only be used in a server.", ephemeral=True
                )
            return False
        return True

    # ── Permission helpers ────────────────────────────────────────────────────

    async def _check_dj(self, interaction: discord.Interaction, command_name: str = "") -> bool:
        """
        Return True if the user has DJ permission.
        DJ permission = has DJ role OR is admin OR no DJ role configured.
        """
        if command_name and command_name not in _DJ_COMMANDS:
            return True

        cfg = await self.bot.db.get_server_config(interaction.guild_id)
        if not cfg.dj_role_id:
            return True  # No DJ role set — anyone can use

        member = interaction.user
        if member.guild_permissions.administrator:
            return True

        if any(r.id == cfg.dj_role_id for r in member.roles):
            return True

        await interaction.followup.send(embed=dj_required_embed(interaction), ephemeral=True)
        return False

    def _is_dj_or_admin(self, interaction: discord.Interaction, cfg) -> bool:
        """Quick synchronous check: True if user is admin or has DJ role."""
        member = interaction.user
        if member.guild_permissions.administrator:
            return True
        if cfg.dj_role_id and any(r.id == cfg.dj_role_id for r in member.roles):
            return True
        return False

    async def _check_queue_permission(
        self, interaction: discord.Interaction
    ) -> bool:
        """
        Feature 3: Check whether the user is allowed to add tracks.
        Returns True if allowed, sends an ephemeral error and returns False otherwise.
        """
        cfg  = await self.bot.db.get_server_config(interaction.guild_id)
        perm = cfg.queue_add_permission
        member = interaction.user

        # Admins always bypass
        if member.guild_permissions.administrator:
            return True

        if perm == QueuePermission.ADMIN:
            await interaction.followup.send(
                embed=error_embed(
                    "Permission Denied",
                    "Only **Admins** can add tracks to the queue.",
                ),
                ephemeral=True,
            )
            return False

        # DJ check
        if perm in (QueuePermission.DJ,):
            if cfg.dj_role_id and any(r.id == cfg.dj_role_id for r in member.roles):
                return True
            await interaction.followup.send(
                embed=error_embed(
                    "Permission Denied",
                    "Only **DJ** role members can add tracks to the queue.",
                ),
                ephemeral=True,
            )
            return False

        # Verified: at least one non-@everyone role
        if perm == QueuePermission.VERIFIED:
            has_role = any(r.id != interaction.guild.id for r in member.roles)
            if not has_role:
                await interaction.followup.send(
                    embed=error_embed(
                        "Permission Denied",
                        "You need at least one server role to add tracks.",
                    ),
                    ephemeral=True,
                )
                return False

        return True  # EVERYONE or verified passed

    async def _check_queue_lock(
        self, interaction: discord.Interaction
    ) -> bool:
        """
        Feature 2: Check whether queue is locked.
        DJ/Admin bypass the lock. Returns True if allowed to add.
        """
        cfg = await self.bot.db.get_server_config(interaction.guild_id)
        if not cfg.queue_locked:
            return True
        if self._is_dj_or_admin(interaction, cfg):
            return True
        await interaction.followup.send(
            embed=error_embed(
                "🔒 Queue Locked",
                "The queue is locked. Only **DJ** and **Admin** can add tracks.",
            ),
            ephemeral=True,
        )
        return False

    async def _handle_duplicate(
        self,
        interaction: discord.Interaction,
        track:       Track,
    ) -> str:
        """
        Feature 6: Handle duplicate URL detection.
        Returns action taken: 'ok', 'blocked', 'warned', 'moved_front'.
        """
        cfg    = await self.bot.db.get_server_config(interaction.guild_id)
        mode   = cfg.duplicate_mode
        player = self.bot.get_player(interaction.guild_id)

        if mode == DuplicateMode.ALLOW:
            return "ok"

        # Check for existing URL, perceptual fingerprint (2.1), or cross-version duplicate (2.13)
        from intelligence.queue_ai import is_cross_version_duplicate
        queue = player.queue
        dup_index = next(
            (i for i, t in enumerate(queue) if is_cross_version_duplicate(track, t)),
            None,
        )

        if dup_index is None:
            return "ok"  # Not a duplicate

        locale = get_locale_sync(interaction.guild_id)
        if mode == DuplicateMode.BLOCK:
            await interaction.followup.send(
                embed=error_embed(
                    t("title.duplicate_rejected", locale),
                    t("queue.duplicate_blocked", locale, title=track.short_title, pos=dup_index + 1),
                ),
                ephemeral=True,
            )
            return "blocked"

        if mode == DuplicateMode.WARN:
            await interaction.followup.send(
                embed=warning_embed(
                    t("title.duplicate_warned", locale),
                    t("queue.duplicate_warned", locale, title=track.short_title, pos=dup_index + 1),
                ),
                ephemeral=True,
            )
            return "warned"

        if mode == DuplicateMode.FRONT:
            # Move existing duplicate to front
            async with player.queue_lock:
                lst = list(player._queue)
                if 0 <= dup_index < len(lst):
                    dup = lst.pop(dup_index)
                    lst.insert(0, dup)
                    from collections import deque
                    player._queue = deque(lst)
                    player._queue_dirty = True
            player.cancel_prefetch()
            await interaction.followup.send(
                embed=info_embed(
                    t("title.moved_front", locale),
                    t("queue.duplicate_moved_front", locale, title=track.short_title),
                ),
                ephemeral=True,
            )
            return "moved_front"

        return "ok"

    async def _ensure_voice(self, interaction: discord.Interaction) -> Optional[discord.VoiceClient]:
        """
        Join or return existing voice client.

        Bug E fix: if the bot is already connected but the user is in a
        *different* channel (e.g. they moved rooms between songs), we silently
        move the bot to follow them instead of returning the stale connection
        in the wrong channel.
        """
        guild = interaction.guild
        vc    = guild.voice_client

        if not interaction.user.voice:
            await interaction.followup.send(
                embed=error_embed("Not in a Voice Channel", "Join a voice channel first."),
                ephemeral=True,
            )
            return None

        user_channel = interaction.user.voice.channel

        if vc and vc.is_connected():
            # Bot is connected — check if it's in the user's channel
            if vc.channel.id != user_channel.id:
                # Move to where the user is
                try:
                    await vc.move_to(user_channel)
                    player = self.bot.get_player(interaction.guild_id)
                    player.last_channel_id = user_channel.id
                    logger.debug(
                        "guild %d: moved VC %s → %s (user switched channels)",
                        guild.id, vc.channel.name, user_channel.name,
                    )
                except Exception as exc:
                    logger.warning("guild %d: failed to move VC: %s", guild.id, exc)
            # Fix A: clear intentional_disconnect whenever the user explicitly
            # triggers a join (via /play, /join, etc.) so that a subsequent
            # voice drop doesn't block _try_reconnect.
            player = self.bot.get_player(interaction.guild_id)
            player.intentional_disconnect = False
            return vc

        # Not connected — join the user's channel
        try:
            if vc:
                try:
                    await vc.disconnect(force=True)
                except Exception:
                    pass
            vc = await user_channel.connect(timeout=10.0, reconnect=True)
            player = self.bot.get_player(interaction.guild_id)
            player.last_channel_id        = user_channel.id
            player.text_channel           = interaction.channel
            player.intentional_disconnect = False  # new connection — re-enable auto-reconnect
            return vc
        except asyncio.TimeoutError:
            await interaction.followup.send(
                embed=error_embed("Connection Timeout", "Could not connect to your voice channel."),
                ephemeral=True,
            )
            return None
        except discord.ClientException as exc:
            await interaction.followup.send(
                embed=error_embed("Connection Error", str(exc)), ephemeral=True
            )
            return None


    async def _try_reconnect(self, guild_id: int) -> Optional[discord.VoiceClient]:
        """Self-healing voice reconnect with exponential backoff."""
        player = self.bot.get_player(guild_id)

        # Don't reconnect if the disconnect was intentional (/stop, /leave).
        # Fix C: however, if a track is actively playing (or was just playing)
        # when the VC dropped, the disconnect was NOT intentional from the user's
        # perspective even if the flag was set — honour the reconnect so audio
        # resumes rather than going silent.
        # Fix (permanent): also honour reconnect when now_playing is None but
        # the queue still has tracks (e.g. bot kicked during URL resolution).
        has_active_session = player.now_playing is not None or len(player) > 0
        if player.intentional_disconnect and not has_active_session:
            logger.debug("guild %d: skipping reconnect — intentional disconnect.", guild_id)
            return None

        guild  = self.bot.get_guild(guild_id)
        if not guild or not player.last_channel_id:
            return None

        channel = guild.get_channel(player.last_channel_id)
        if not channel or not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            return None

        for attempt in range(1, config.RECONNECT_ATTEMPTS + 1):
            delay = config.RECONNECT_BASE_DELAY * (2 ** (attempt - 1))
            logger.info("Voice reconnect attempt %d/%d for guild %d in %.0fs…",
                        attempt, config.RECONNECT_ATTEMPTS, guild_id, delay)
            await asyncio.sleep(delay)
            if player.intentional_disconnect:
                logger.debug("Reconnect aborted for guild %d: intentional_disconnect set during backoff.", guild_id)
                return None
            try:
                old_vc = guild.voice_client
                if old_vc:
                    try:
                        await old_vc.disconnect(force=True)
                    except Exception:
                        pass
                vc = await channel.connect(timeout=10.0, reconnect=True)
                # Bug 2: update last_channel_id so future reconnects use correct channel
                player.last_channel_id = channel.id
                # Fix D: clear intentional_disconnect so future VC drops are
                # treated as unexpected and trigger another reconnect attempt.
                player.intentional_disconnect = False
                logger.info("✅ Voice reconnected for guild %d on attempt %d", guild_id, attempt)
                return vc
            except Exception as exc:
                logger.warning("Reconnect attempt %d failed for guild %d: %s", attempt, guild_id, exc)
        logger.error("Voice reconnect failed for guild %d after %d attempts.", guild_id, config.RECONNECT_ATTEMPTS)
        if player.text_channel:
            try:
                await player.text_channel.send(
                    embed=voice_connection_error_embed(channel.name, config.RECONNECT_ATTEMPTS)
                )
            except Exception:
                pass
        return None

    # ── Playback core ─────────────────────────────────────────────────────────

    async def _play_next(self, guild_id: int, *, skip_depth: int = 0) -> None:
        """
        Pop the next track from the player queue and start playback.
        Handles: auto-skip broken tracks, circuit breaker, prefetch,
                 auto-playlist when queue empties.

        Bug 1: Protected by _playing_lock so concurrent calls (e.g. skip +
        remove at the same time, or voice reconnect + after_play callback)
        serialise safely. Only one coroutine can be inside this function per
        guild at a time.

        Bug C fix: instead of silently dropping a call when the lock is held
        (which caused permanent silence when yt-dlp was slow), we now set
        _pending_play = True so the current holder re-triggers _play_next
        after releasing the lock.

        Bug recursive-lock fix: error-recovery skips used to call _play_next
        recursively from *inside* the lock (which is not re-entrant), causing
        the inner call to be silently dropped.  We now signal the retry via a
        return value from _play_next_locked() and perform the recursive call
        *after* the lock is released.
        """
        player = self.bot.get_player(guild_id)

        # If another _play_next is already running, mark that a follow-up call
        # is needed. The current holder will see this flag after releasing the
        # lock and schedule another round — nothing is dropped.
        if player._playing_lock.locked():
            player._pending_play = True
            logger.debug(
                "guild %d: _play_next already running — marked pending.", guild_id
            )
            return

        _retry_skip_depth: Optional[int] = None
        _np_payload: Optional[tuple] = None

        async with player._playing_lock:
            player._pending_play = False  # consume the pending flag
            _retry_skip_depth, _np_payload = await self._play_next_locked(guild_id, skip_depth=skip_depth)

        # ── Post-lock: send Now-Playing embed without holding _playing_lock ──
        if _np_payload is not None:
            _np_track, _old_np_msg, _np_seq = _np_payload
            if player._play_seq == _np_seq and player.text_channel:
                if _old_np_msg and hasattr(_old_np_msg, "edit"):
                    try:
                        await _old_np_msg.edit(view=None)
                    except Exception:
                        pass
                old_view = getattr(player, "_np_view", None)
                if old_view is not None and hasattr(old_view, "stop"):
                    try:
                        old_view.stop()
                    except Exception:
                        pass
                    player._np_view = None
                try:
                    color = await get_dominant_color(_np_track.thumbnail, self.bot.http_session)
                    if player._play_seq == _np_seq:
                        player._cached_base_color = color
                        locale = await get_locale(guild_id, self.bot.db)
                        embed = now_playing_embed(player, color, self.bot.user, theme=player.embed_theme, locale=locale)
                        view = MusicControlView(self.bot, guild_id)
                        msg = await player.text_channel.send(embed=embed, view=view)
                        if player._play_seq == _np_seq:
                            player._np_view = view
                            player.now_playing_msg = msg
                            player.now_playing_msg_id = msg.id
                        else:
                            view.stop()
                except Exception as exc:
                    logger.warning("Could not send now-playing embed: %s", exc)

        # ── Post-lock: handle error-retry or a pending follow-up ─────────────
        if _retry_skip_depth is not None:
            # A stream-URL failure signalled a retry; lock is now free.
            await self._play_next(guild_id, skip_depth=_retry_skip_depth)
        elif player._pending_play:
            # after_play fired while we held the lock — honour it now.
            player._pending_play = False
            self.bot.track_task(self._play_next(guild_id))

    async def _play_next_locked(self, guild_id: int, *, skip_depth: int = 0) -> tuple[Optional[int], Optional[tuple]]:
        """
        Inner playback logic — MUST be called while _playing_lock is held.

        Returns:
          None  — playback started successfully (or terminal state reached).
          int   — retry skip_depth; caller must call _play_next again with
                  this value *after* releasing the lock.
        """
        player = self.bot.get_player(guild_id)

        guild  = self.bot.get_guild(guild_id)
        if not guild:
            return None, None

        vc: Optional[discord.VoiceClient] = guild.voice_client
        if not vc or not vc.is_connected():
            vc = await self._try_reconnect(guild_id)
            if not vc:
                player.reset()
                return None, None
            # Fix B: give discord.py a moment to fully settle the new voice
            # connection before we check is_playing() — without this, a fresh
            # VC may briefly report is_playing()=True from stale internal state,
            # causing _play_next to silently return without starting audio.
            await asyncio.sleep(0.5)

        if vc.is_playing() or vc.is_paused():
            logger.debug("guild %d: _play_next while already playing/paused — ignoring.", guild_id)
            return None, None

        old_np_msg = getattr(player, "now_playing_msg", None)
        if player.now_playing:
            old_track = player.now_playing
            duration = player.elapsed_seconds if player.play_start_time else 0
            is_completed = bool(old_track.duration > 0 and duration >= int(old_track.duration * 0.8))
            is_skipped = getattr(player, "_was_skipped", False)
            if hasattr(self.bot, "db") and hasattr(self.bot.db, "record_track_played"):
                self.bot.track_task(
                    self.bot.db.record_track_played(
                        guild_id,
                        old_track.requested_by_id or 0,
                        old_track,
                        duration_played=duration,
                        skipped=is_skipped,
                        completed=is_completed,
                    )
                )
            # Gen 6.0 Domain 2: Feed play/skip outcome to local ML models (2.3, 2.9, 2.10, 2.11, 2.14)
            intel = getattr(self.bot, "intelligence", None)
            if intel is not None:
                try:
                    intel.record_track_outcome(
                        guild_id,
                        old_track,
                        user_id=old_track.requested_by_id,
                        completed=is_completed,
                        skipped=is_skipped,
                    )
                except Exception as intel_exc:
                    logger.debug("Intelligence outcome record skipped: %s", intel_exc)
            # Gen 6.0 Domain 3: Aux turn handoff (3.1), Hype Meter (3.11), Mystery DJ reveal (3.12)
            party_hub = getattr(self.bot, "party", None)
            if party_hub is not None:
                try:
                    pst = party_hub.get_guild(guild_id)
                    if pst.aux.is_active:
                        pst.aux.advance_turn()
                    pst.hype.record_event(
                        "skip" if is_skipped else "zero_skip_complete",
                        track_title=old_track.title,
                    )
                    if getattr(player, "mystery_dj", False):
                        pst.mystery.reveal_track(old_track.url)
                except Exception as party_exc:
                    logger.debug("Party track-end hook skipped: %s", party_exc)
            player._was_skipped = False

        await player.finish_track()

        next_track = await player.dequeue()

        if not next_track:
            # ── Auto-playlist: fill from history when queue empty ──────────────
            cfg = await self.bot.db.get_server_config(guild_id)
            if cfg.auto_playlist or player.auto_playlist_mode:
                recent = await self.bot.db.get_recent_tracks_for_autoplaylist(
                    guild_id, limit=cfg.auto_playlist_size * 3
                )
                seeds = recent[:cfg.auto_playlist_size]
                if seeds:
                    await player.extend(seeds)
                    if player.text_channel:
                        try:
                            loc = await get_locale(guild_id, self.bot.db)
                            await player.text_channel.send(
                                embed=auto_playlist_embed(len(seeds), locale=loc), delete_after=30
                            )
                        except Exception:
                            pass
                    next_track = await player.dequeue()

        if not next_track:
            # ── Feature 1.4: Smart Autoplay from YouTube Related Videos ────────
            if player.smart_autoplay:
                seed = player._history_track or player.now_playing
                smart_track = await self.bot.autoplay.get_next_track(guild_id, seed)
                if smart_track:
                    smart_track.requested_by_name = "Smart Autoplay"
                    await player.enqueue(smart_track)
                    if player.text_channel and seed:
                        try:
                            locale = await get_locale(guild_id, self.bot.db)
                            await player.text_channel.send(
                                embed=smart_autoplay_embed(smart_track, seed, locale=locale),
                                delete_after=45,
                            )
                        except Exception:
                            pass
                    next_track = await player.dequeue()

        if not next_track:
            if old_np_msg and hasattr(old_np_msg, "edit"):
                try:
                    await old_np_msg.edit(view=None)
                except Exception:
                    pass
            player.idle_since = discord.utils.utcnow()
            if hasattr(self.bot, "db") and hasattr(self.bot.db, "clear_session_state"):
                await self.bot.db.clear_session_state(guild_id)
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(guild_id))
            return None, None

        # ── Resolve stream URL (circuit breaker guarded) ──────────────────────
        import time as _time
        try:
            cache_valid = bool(
                next_track.stream_url_cache
                and (
                    next_track.stream_url_expires is None
                    or _time.monotonic() < next_track.stream_url_expires - 60
                )
            )
            if not cache_valid and next_track.stream_url_cache:
                next_track.stream_url_cache = None
                next_track.stream_url_expires = None

            if cache_valid:
                stream_url = next_track.stream_url_cache
            else:
                router = getattr(self.bot, "sources_router", None)
                if router and router.is_supported(next_track.url):
                    stream_url = await router.get_stream_url(next_track)
                else:
                    stream_url = await self.bot.yt_breaker.call(
                        self.bot.youtube.get_stream_url,
                        next_track.url,
                        next_track,
                    )
        except CircuitBreakerOpen:
            if player.text_channel:
                try:
                    loc = await get_locale(guild_id, self.bot.db)
                    await player.text_channel.send(
                        embed=error_embed(t("title.service_busy", loc), t("error.circuit_open", loc)),
                        delete_after=30,
                    )
                except Exception:
                    pass
            player.reset()
            if hasattr(self.bot, "db") and hasattr(self.bot.db, "clear_session_state"):
                await self.bot.db.clear_session_state(guild_id)
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(guild_id))
            return None, None
        except Exception as exc:
            logger.warning("Stream URL resolve failed for '%s': %s", next_track.title[:50], exc)
            if skip_depth < config.SKIP_ERROR_LIMIT:
                await notify_playback_error(self.bot, guild_id, next_track.title, exc)
                # Signal retry — caller will call _play_next after lock release
                return skip_depth + 1, None
            player.reset()
            if hasattr(self.bot, "db") and hasattr(self.bot.db, "clear_session_state"):
                await self.bot.db.clear_session_state(guild_id)
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(guild_id))
            return None, None

        if not stream_url:
            logger.warning("No stream URL for '%s'", next_track.title[:50])
            if skip_depth < config.SKIP_ERROR_LIMIT:
                return skip_depth + 1, None  # signal retry
            player.reset()
            if hasattr(self.bot, "db") and hasattr(self.bot.db, "clear_session_state"):
                await self.bot.db.clear_session_state(guild_id)
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(guild_id))
            return None, None

        # ── Build FFmpeg options (Gen 5.0 + Gen 6.0 Domain 1 DSP) ──────────────
        from core.audio import build_player_ffmpeg_options
        cfg_server = await self.bot.db.get_server_config(guild_id)

        # Feature 11: Resume offset — if track has a stored position, seek to it
        resume_offset = getattr(next_track, "_resume_offset", 0) or 0
        if resume_offset:
            next_track._resume_offset = 0  # clear after use

        ffmpeg_opts = build_player_ffmpeg_options(
            self.bot.audio_processor,
            player,
            cfg_server.audio_quality,
            next_track,
            seek_seconds=resume_offset,
            crossfade_secs=player.crossfade_seconds,
        )

        # ── Start playback ────────────────────────────────────────────────────
        # Bug 3: capture play_seq before creating the after_play closure.
        # If the seq changes (skip/stop/reset happened) by the time the
        # callback fires, the callback is stale and must not trigger _play_next.
        captured_seq = player._play_seq

        def after_play(error: Optional[Exception]) -> None:
            if error:
                logger.error("Playback error in guild %d: %s", guild_id, error)
            # Bug 3: reject stale callbacks
            current_player = self.bot.get_player(guild_id)
            if current_player._play_seq != captured_seq:
                logger.debug(
                    "guild %d: after_play is stale (seq %d != %d) — ignoring.",
                    guild_id, captured_seq, current_player._play_seq,
                )
                return
            asyncio.run_coroutine_threadsafe(
                self._play_next(guild_id), self.bot.loop
            )

        try:
            # Gen 5.0: Play synthetic fileless chime if enabled
            if getattr(player, "chimes_enabled", False):
                try:
                    from core.audio import build_chime_lavfi_source, build_chime_ffmpeg_options
                    chime_opts = build_chime_ffmpeg_options()
                    chime_src = discord.FFmpegPCMAudio(build_chime_lavfi_source(), **chime_opts)
                    if vc and vc.is_connected() and not (vc.is_playing() or vc.is_paused()):
                        vc.play(chime_src)
                        await asyncio.sleep(0.38)
                except Exception as chime_exc:
                    logger.debug("Synthetic chime skipped: %s", chime_exc)

            # Ensure any lingering chime or prior playback is cleanly stopped before starting track source
            if vc and vc.is_connected() and (vc.is_playing() or vc.is_paused()):
                try:
                    vc.stop()
                    await asyncio.sleep(0.05)
                except Exception:
                    pass

            # Feature 13: acquire pre-warmed source from pool
            raw_source = self.bot.ffmpeg_pool.acquire(stream_url, ffmpeg_opts)
            # Wrap with PCMVolumeTransformer, unconditional Curfew cap, and PsychoacousticPCMTransformer
            from core.audio import wrap_realtime_audio_source
            source = wrap_realtime_audio_source(self.bot, guild_id, vc, player, raw_source)
            vc.play(source, after=after_play)
            # Gen 6.0 Feature 4.11: Discord Stage Channel Auto-Speaker & Dynamic Topic
            from governance import GovernanceHub as _GovHub
            gov_hub = getattr(self.bot, "governance", None)
            if isinstance(gov_hub, _GovHub) and vc and vc.channel and isinstance(vc.channel, discord.StageChannel):
                self.bot.track_task(
                    gov_hub.get_guild(guild_id).stage.ensure_speaker_and_topic(
                        vc.guild, vc.channel, next_track.title
                    )
                )
            # Remember outgoing BPM for Feature 1.1 beatmatching on next track
            if getattr(player, "dsp", None) is not None and getattr(next_track, "detected_bpm", None):
                player.dsp.last_track_bpm = next_track.detected_bpm
            # Replenish the pool in the background
            self.bot.track_task(self.bot.ffmpeg_pool.replenish())
            logger.debug("FFmpegWarmPool: playing %s…", stream_url[:80])
        except Exception as exc:
            logger.error("FFmpeg start failed: %s", exc)
            if skip_depth < config.SKIP_ERROR_LIMIT:
                return skip_depth + 1, None  # signal retry
            return None, None

        # ── Update player state ───────────────────────────────────────────────
        import datetime
        player.now_playing     = next_track
        base_time = datetime.datetime.now(datetime.timezone.utc)
        if resume_offset:
            raw_speed = getattr(player, "playback_speed", 1.0)
            speed = float(raw_speed) if isinstance(raw_speed, (int, float)) else 1.0
            wall_offset = resume_offset / speed if abs(speed - 1.0) > 0.001 and speed > 0.001 else float(resume_offset)
            base_time -= datetime.timedelta(seconds=wall_offset)
        player.play_start_time = base_time
        player.idle_since      = None
        player.paused_at       = None
        player.total_paused_duration = 0.0

        # ── Record analytics ───────────────────────────────────────────────────
        self.bot.track_task(
            self.bot.db.log_event(guild_id, "track_play", {"title": next_track.title, "url": next_track.url})
        )

        # ── Feature 15: Background metadata refresh ───────────────────────────
        self.bot.track_task(
            bg_refresh_metadata(next_track, self.bot.youtube)
        )

        # ── Feature 14: Predictive thumbnail pre-warm for next N tracks ────────
        self.bot.track_task(
            prewarm_queue_thumbnails(player.queue, self.bot.http_session, limit=player.adaptive_prefetch_limit())
        )

        # ── Send now-playing embed / Clean Board update ───────────────────────
        np_payload: Optional[tuple] = None
        if cfg_server.clean_mode and cfg_server.board_message_id and hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(guild_id))
        elif player.text_channel:
            np_payload = (next_track, old_np_msg, player._play_seq)

        # ── Schedule predictive prefetch for next track ───────────────────────
        self._schedule_prefetch(guild_id, next_track)

        return None, np_payload



    def _schedule_prefetch(self, guild_id: int, current_track: Track) -> None:
        """
        Schedule background stream-URL prefetch for the next track.

        Perf-1: Adaptive delay based on current track duration so we neither
        prefetch too early (wasting the TTL on a long track) nor too late
        (causing a gap on a very short track):

          duration < 2 min  →  prefetch 8 s before end
          2 min – 30 min    →  prefetch 15 s before end  (original behaviour)
          > 30 min          →  prefetch 25 s before end
        """
        player = self.bot.get_player(guild_id)
        player.cancel_prefetch()

        queue = player.queue
        if not queue:
            return

        next_track = queue[0]
        import time as _time
        if next_track.stream_url_cache and (
            next_track.stream_url_expires is None
            or _time.monotonic() < next_track.stream_url_expires - 60
        ):
            return
        dur = current_track.duration or 60

        if dur < 120:          # < 2 minutes
            ahead = 8
        elif dur > 1800:       # > 30 minutes
            ahead = 25
        else:
            ahead = 15

        delay = max(0, dur - ahead)

        async def _prefetch_after_delay():
            try:
                await asyncio.sleep(delay)
                from sources.router import classify, SourceKind
                sources = getattr(self.bot, "sources_router", None)
                if sources and classify(next_track.url) != SourceKind.UNKNOWN:
                    await sources.get_stream_url(next_track)
                else:
                    await self.bot.youtube.prefetch_stream_url(next_track)
                # Gen 6.0 Feature 1.1: Background 10s PCM chunk BPM analysis during prefetch
                p_now = self.bot.get_player(guild_id)
                if getattr(p_now, "dsp", None) and p_now.dsp.beatmatch:
                    from dsp.pcm_engine import PCMChunkAnalyzer
                    if current_track.stream_url_cache and not current_track.detected_bpm:
                        bpm_curr = await PCMChunkAnalyzer.detect_bpm(
                            current_track.stream_url_cache,
                            track_duration=current_track.duration,
                            http_headers=getattr(current_track, "http_headers", None),
                        )
                        if bpm_curr:
                            current_track.detected_bpm = bpm_curr
                            p_now.dsp.last_track_bpm = bpm_curr
                    if next_track.stream_url_cache and not next_track.detected_bpm:
                        bpm_next = await PCMChunkAnalyzer.detect_bpm(
                            next_track.stream_url_cache,
                            track_duration=next_track.duration,
                            http_headers=getattr(next_track, "http_headers", None),
                        )
                        if bpm_next:
                            next_track.detected_bpm = bpm_next
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("guild %d: background prefetch failed: %s", guild_id, exc)

        player._prefetch_task = self.bot.track_task(_prefetch_after_delay())

    # ── Public helper: play_track ──────────────────────────────────────────────

    async def check_enqueue_guards(
        self,
        interaction: discord.Interaction,
        tracks: list[Track],
        locale: Optional[str] = None,
    ) -> bool:
        """Unified enqueue guard: queue-lock, queue-perm, drain, panic, blacklist, aux, per-user limit."""
        if not await self._check_queue_lock(interaction):
            return False
        if not await self._check_queue_permission(interaction):
            return False

        from core.cluster import HARuntimeHub
        ha_hub = getattr(self.bot, "ha", None)
        if isinstance(ha_hub, HARuntimeHub) and ha_hub.drain.is_draining:
            await interaction.followup.send(
                embed=error_embed(
                    "🛠️ Maintenance Drain Active",
                    "The bot is draining for a zero-interruption rolling upgrade. Currently playing tracks will finish naturally, but new queue requests are temporarily paused.",
                ),
                ephemeral=True,
            )
            return False

        player_guard = self.bot.get_player(interaction.guild_id)
        if getattr(player_guard, "panic_frozen", False) is True:
            await interaction.followup.send(
                embed=error_embed(
                    "🚨 Safe-Mode Active",
                    "Playback & queue mutations are frozen due to an active `/djset panic` incident. An Admin must run `/djset panic action:restore`.",
                ),
                ephemeral=True,
            )
            return False

        from governance import GovernanceHub
        gov_hub = getattr(self.bot, "governance", None)
        if isinstance(gov_hub, GovernanceHub):
            bl = gov_hub.get_guild(interaction.guild_id).blacklist
            for tr in tracks:
                hit = bl.match(f"{tr.title} {tr.uploader} {tr.url}")
                if hit:
                    await interaction.followup.send(
                        embed=error_embed(
                            "🚫 Track Blacklisted",
                            f"Blocked by server blacklist rule `{hit}`.",
                        ),
                        ephemeral=True,
                    )
                    return False

        from party import PartyHub
        party_hub = getattr(self.bot, "party", None)
        if isinstance(party_hub, PartyHub):
            pst = party_hub.get_guild(interaction.guild_id)
            if pst.aux.is_active and not pst.aux.can_queue(interaction.user.id):
                holder = pst.aux.current_holder()
                await interaction.followup.send(
                    embed=error_embed(
                        "🎧 Pass the Aux Active",
                        f"It's currently <@{holder}>'s turn to queue! Wait for the Aux Token handoff or use `/quiz aux pass`.",
                    ),
                    ephemeral=True,
                )
                return False

        if player_guard.per_user_limit > 0 and tracks:
            if player_guard.user_track_count(interaction.user.id) >= player_guard.per_user_limit:
                loc = locale or await get_locale(interaction.guild_id, self.bot.db)
                await interaction.followup.send(
                    embed=error_embed(
                        "Queue Limit Reached",
                        t("queue.user_limit_exceeded", loc, limit=player_guard.per_user_limit),
                    ),
                    ephemeral=True,
                )
                return False

        # Normal track enqueue supersedes 24/7 web radio watchdog
        if getattr(player_guard, "is_radio_mode", False):
            player_guard.is_radio_mode = False
            rw = getattr(self.bot, "radio_watchdog", None)
            if rw:
                rw.unregister(interaction.guild_id)

        return True

    async def play_track(
        self,
        interaction: discord.Interaction,
        track:       Track,
        *,
        play_next:   bool = False,
    ) -> None:
        """
        Enqueue a single track and start playback if not already playing.
        Includes: queue lock check (F2), permission check (F3), duplicate detection (F6), ETA (F9), playnext (F3.1).
        """
        if not await self.check_enqueue_guards(interaction, [track]):
            return

        vc = await self._ensure_voice(interaction)
        if not vc:
            return

        # Feature 6: Duplicate detection
        dup_result = await self._handle_duplicate(interaction, track)
        if dup_result == "blocked":
            return
        if dup_result == "moved_front":
            # Already moved, persist reordered queue & trigger playback if not playing
            player = self.bot.get_player(interaction.guild_id)
            if vc and vc.channel and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
                self.bot.track_task(self.bot.db.save_queue(interaction.guild_id, vc.channel.id, player.queue))
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
            if not vc.is_playing() and not vc.is_paused():
                await self._play_next(interaction.guild_id)
            return

        player = self.bot.get_player(interaction.guild_id)

        # Check per_user_limit
        if player.per_user_limit > 0 and player.user_track_count(interaction.user.id) >= player.per_user_limit:
            locale = await get_locale(interaction.guild_id, self.bot.db)
            await interaction.followup.send(
                embed=error_embed("Queue Limit Reached", t("queue.user_limit_exceeded", locale, limit=player.per_user_limit)),
                ephemeral=True,
            )
            return

        track.requested_by_id   = interaction.user.id
        track.requested_by_name = interaction.user.display_name

        if play_next:
            await player.enqueue_next(track)
            pos = 1
        else:
            pos = await player.enqueue(track)

        if player.queue_mode == "fair":
            await player.reorder_fair_share()

        # Feature 9: ETA
        was_playing = vc.is_playing() or vc.is_paused()
        if play_next:
            eta = player.remaining_seconds if was_playing else 0
        else:
            eta = player.eta_seconds(pos) if pos > 1 else 0

        # Save queue to DB immediately (write-ahead)
        self.bot.track_task(
            self.bot.db.save_queue(
                interaction.guild_id,
                vc.channel.id,
                player.queue,
            )
        )
        self.bot.track_task(
            self.bot.db.add_search_history(interaction.guild_id, interaction.user.id, track.title)
        )

        color = await get_dominant_color(track.thumbnail, self.bot.http_session)
        locale = await get_locale(interaction.guild_id, self.bot.db)
        if was_playing:
            await interaction.followup.send(
                embed=track_added_embed(track, pos, color, interaction.user, eta_secs=eta, locale=locale, is_next=play_next)
            )
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
        else:
            play_task = self.bot.track_task(self._play_next(interaction.guild_id))
            await interaction.followup.send(
                embed=track_added_embed(track, pos, color, interaction.user, eta_secs=0, locale=locale, is_next=play_next)
            )
            await play_task

    # ── Slash Commands ────────────────────────────────────────────────────────

    @app_commands.command(name="join", description="Join your voice channel")
    async def join(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        vc = await self._ensure_voice(interaction)
        if vc:
            await interaction.followup.send(
                embed=success_embed("Joined", f"Connected to **{vc.channel.name}**"), ephemeral=True
            )

    @app_commands.command(name="leave", description="Disconnect and clear queue")
    async def leave(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        if not await self._check_dj(interaction, "stop"):
            return
        locale = await get_locale(interaction.guild_id, self.bot.db)
        player = self.bot.get_player(interaction.guild_id)
        if hasattr(self.bot, "radio_watchdog") and self.bot.radio_watchdog:
            self.bot.radio_watchdog.unregister(interaction.guild_id)
        player.reset()
        player.intentional_disconnect = True  # must come AFTER reset() so it sticks
        await self.bot.db.clear_queue(interaction.guild_id)
        if hasattr(self.bot.db, "clear_session_state"):
            await self.bot.db.clear_session_state(interaction.guild_id)
        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
        vc = interaction.guild.voice_client
        if vc:
            await vc.disconnect(force=True)
        await interaction.followup.send(embed=success_embed(t("btn.stop", locale), t("leave.manual", locale)))

    @app_commands.command(name="play", description="Play a YouTube URL, Spotify URL, or search query")
    @app_commands.describe(
        query="YouTube URL, Spotify URL, playlist, or search terms",
        shuffle="Shuffle playlist before adding to queue (default: False)",
    )
    async def play(self, interaction: discord.Interaction, query: str, shuffle: bool = False) -> None:
        await interaction.response.defer()

        if self.rate_limiter.is_rate_limited(interaction.guild_id, interaction.user.id):
            from utils.error_handler import rate_limited_embed
            await interaction.followup.send(embed=rate_limited_embed(
                self.rate_limiter.remaining(interaction.guild_id, interaction.user.id)
            ), ephemeral=True)
            return

        query = query.strip()
        locale = await get_locale(interaction.guild_id, self.bot.db)

        # Gen 6.0 Feature 2.9: Sub-ms local offline typo autocorrection for text queries
        intel = getattr(self.bot, "intelligence", None)
        if intel is not None and query and not query.startswith(("http://", "https://")):
            match = intel.autocorrect_query(interaction.guild_id, query)
            if match and match[2] >= 0.78 and match[1].lower() != query.lower():
                logger.debug("Fuzzy autocorrect [guild %d]: %r -> %r (%.2f)", interaction.guild_id, query, match[1], match[2])
                query = match[1]

        # ── Spotify URL ──────────────────────────────────────────────────────
        if self.bot.spotify.is_spotify_url(query):
            try:
                tracks = await self.bot.sp_breaker.call(
                    self.bot.spotify.resolve,
                    query,
                    self.bot.http_session,
                    self.bot.youtube,
                    config.MAX_PLAYLIST_TRACKS,
                )
            except CircuitBreakerOpen:
                await interaction.followup.send(
                    embed=error_embed("Service Busy", t("error.circuit_open", locale)), ephemeral=True
                )
                return
            if not tracks:
                await interaction.followup.send(
                    embed=error_embed("Spotify Error", t("error.no_results", locale, query=query)), ephemeral=True
                )
                return
            if not await self.check_enqueue_guards(interaction, tracks, locale=locale):
                return
            vc = await self._ensure_voice(interaction)
            if not vc:
                return
            player = self.bot.get_player(interaction.guild_id)
            if player.per_user_limit > 0:
                rem = max(0, player.per_user_limit - player.user_track_count(interaction.user.id))
                tracks = tracks[:rem]
            for t_item in tracks:
                t_item.requested_by_id   = interaction.user.id
                t_item.requested_by_name = interaction.user.display_name
            if shuffle and len(tracks) > 1:
                random.shuffle(tracks)
            await player.extend(tracks)
            if player.queue_mode == "fair":
                await player.reorder_fair_share()
            self.bot.track_task(self.bot.db.save_queue(interaction.guild_id, vc.channel.id, player.queue))
            await interaction.followup.send(embed=playlist_added_embed(len(tracks), shuffled=shuffle, locale=locale))
            if not vc.is_playing() and not vc.is_paused():
                await self._play_next(interaction.guild_id)
            elif hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
            return

        # ── YouTube playlist ──────────────────────────────────────────────────
        if self.bot.youtube.is_playlist_url(query):
            cfg = await self.bot.db.get_server_config(interaction.guild_id)
            tracks = await self.bot.youtube.get_playlist(query, cfg.max_playlist_tracks)
            if not tracks:
                await interaction.followup.send(
                    embed=error_embed("Playlist Error", t("error.no_results", locale, query=query)), ephemeral=True
                )
                return
            if not await self.check_enqueue_guards(interaction, tracks, locale=locale):
                return
            vc = await self._ensure_voice(interaction)
            if not vc:
                return
            player = self.bot.get_player(interaction.guild_id)
            if player.per_user_limit > 0:
                rem = max(0, player.per_user_limit - player.user_track_count(interaction.user.id))
                tracks = tracks[:rem]
            for t_item in tracks:
                t_item.requested_by_id   = interaction.user.id
                t_item.requested_by_name = interaction.user.display_name
            if shuffle and len(tracks) > 1:
                random.shuffle(tracks)
            await player.extend(tracks)
            if player.queue_mode == "fair":
                await player.reorder_fair_share()
            self.bot.track_task(self.bot.db.save_queue(interaction.guild_id, vc.channel.id, player.queue))
            await interaction.followup.send(embed=playlist_added_embed(len(tracks), shuffled=shuffle, locale=locale))
            if not vc.is_playing() and not vc.is_paused():
                await self._play_next(interaction.guild_id)
            elif hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
            return

        # ── YouTube URL ───────────────────────────────────────────────────────
        if self.bot.youtube.is_youtube_url(query):
            is_safe, reason = await validate_url(query, self.bot.http_session)
            if not is_safe:
                await interaction.followup.send(
                    embed=error_embed("Blocked", reason), ephemeral=True
                )
                return
            try:
                track = await self.bot.yt_breaker.call(self.bot.youtube.get_track, query)
            except CircuitBreakerOpen:
                await interaction.followup.send(
                    embed=error_embed("Service Busy", t("error.circuit_open", locale)), ephemeral=True
                )
                return
            if not track:
                await interaction.followup.send(
                    embed=error_embed("Not Found", t("error.no_results", locale, query=query)), ephemeral=True
                )
                return
            await self.play_track(interaction, track)
            return

        # ── Feature 1.3: SoundCloud & Bandcamp ───────────────────────────────────
        sources_cog = self.bot.cogs.get("Sources")
        if sources_cog and sources_cog.router.is_supported(query):
            await sources_cog.handle_play(interaction, query, shuffle=shuffle)
            return

        # ── Search query ──────────────────────────────────────────────────────
        is_safe, reason = validate_search_query(query)
        if not is_safe:
            await interaction.followup.send(embed=error_embed("Blocked", reason), ephemeral=True)
            return


        try:
            tracks = await self.bot.yt_breaker.call(self.bot.youtube.search, query, 1)
        except CircuitBreakerOpen:
            await interaction.followup.send(
                embed=error_embed("Service Busy", t("error.circuit_open", locale)), ephemeral=True
            )
            return

        if not tracks:
            await interaction.followup.send(
                embed=error_embed("No Results", t("error.no_results", locale, query=query)), ephemeral=True
            )
            return
        await self.play_track(interaction, tracks[0])

    @app_commands.command(name="playfile", description="Play an uploaded audio file directly from Discord CDN")
    @app_commands.describe(file="Direct audio file attachment (.mp3, .flac, .wav, .ogg, .m4a, .aac)")
    async def playfile(self, interaction: discord.Interaction, file: discord.Attachment) -> None:
        await interaction.response.defer()
        locale = await get_locale(interaction.guild_id, self.bot.db)

        filename = file.filename.lower()
        valid_exts = (".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac", ".opus", ".webm")
        is_audio_mime = file.content_type and file.content_type.startswith("audio/")

        if not filename.endswith(valid_exts) and not is_audio_mime:
            await interaction.followup.send(
                embed=error_embed("Invalid Format", t("playfile.invalid_format", locale)),
                ephemeral=True,
            )
            return

        from pathlib import Path
        clean_title = Path(file.filename).stem or file.filename
        track = Track(
            title=clean_title,
            url=file.url,
            duration=getattr(file, "duration_seconds", 0) or 0,
            uploader=interaction.user.display_name,
            requested_by_id=interaction.user.id,
            requested_by_name=interaction.user.display_name,
            stream_url_cache=file.url,  # Direct Discord CDN stream bypass
        )

        await self.play_track(interaction, track)

    @play.autocomplete("query")
    async def play_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice]:
        if interaction.guild_id is None:
            return []
        suggestions = await self.bot.db.get_fast_autocomplete(
            interaction.guild_id, interaction.user.id, prefix=current, limit=25
        )
        return [app_commands.Choice(name=s["name"][:100], value=s["value"][:100]) for s in suggestions]

    @app_commands.command(name="playnext", description="Insert a track to play next immediately after the current song")
    @app_commands.describe(query="YouTube URL, Spotify URL, playlist, or search terms")
    async def playnext(self, interaction: discord.Interaction, query: str) -> None:
        await interaction.response.defer()

        if self.rate_limiter.is_rate_limited(interaction.guild_id, interaction.user.id):
            from utils.error_handler import rate_limited_embed
            await interaction.followup.send(embed=rate_limited_embed(
                self.rate_limiter.remaining(interaction.guild_id, interaction.user.id)
            ), ephemeral=True)
            return

        query = query.strip()
        locale = await get_locale(interaction.guild_id, self.bot.db)

        # Gen 6.0 Feature 2.9: Sub-ms local offline typo autocorrection for text queries
        intel = getattr(self.bot, "intelligence", None)
        if intel is not None and query and not query.startswith(("http://", "https://")):
            match = intel.autocorrect_query(interaction.guild_id, query)
            if match and match[2] >= 0.78 and match[1].lower() != query.lower():
                logger.debug("Fuzzy autocorrect [guild %d]: %r -> %r (%.2f)", interaction.guild_id, query, match[1], match[2])
                query = match[1]

        # ── Spotify URL ──────────────────────────────────────────────────────
        if self.bot.spotify.is_spotify_url(query):
            try:
                tracks = await self.bot.sp_breaker.call(
                    self.bot.spotify.resolve,
                    query,
                    self.bot.http_session,
                    self.bot.youtube,
                    config.MAX_PLAYLIST_TRACKS,
                )
            except CircuitBreakerOpen:
                await interaction.followup.send(
                    embed=error_embed("Service Busy", t("error.circuit_open", locale)), ephemeral=True
                )
                return
            if not tracks:
                await interaction.followup.send(
                    embed=error_embed("Spotify Error", "Could not resolve Spotify URL."), ephemeral=True
                )
                return
            if not await self.check_enqueue_guards(interaction, tracks, locale=locale):
                return
            vc = await self._ensure_voice(interaction)
            if not vc:
                return
            player = self.bot.get_player(interaction.guild_id)
            if player.per_user_limit > 0:
                rem = max(0, player.per_user_limit - player.user_track_count(interaction.user.id))
                tracks = tracks[:rem]
            for t_item in tracks:
                t_item.requested_by_id   = interaction.user.id
                t_item.requested_by_name = interaction.user.display_name
            await player.extend_next(tracks)
            if player.queue_mode == "fair":
                await player.reorder_fair_share()
            self.bot.track_task(self.bot.db.save_queue(interaction.guild_id, vc.channel.id, player.queue))
            await interaction.followup.send(embed=playlist_added_embed(len(tracks), locale=locale))
            if not vc.is_playing() and not vc.is_paused():
                await self._play_next(interaction.guild_id)
            elif hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
            return

        # ── YouTube playlist ──────────────────────────────────────────────────
        if self.bot.youtube.is_playlist_url(query):
            cfg = await self.bot.db.get_server_config(interaction.guild_id)
            tracks = await self.bot.youtube.get_playlist(query, cfg.max_playlist_tracks)
            if not tracks:
                await interaction.followup.send(
                    embed=error_embed("Playlist Error", "Could not extract playlist."), ephemeral=True
                )
                return
            if not await self.check_enqueue_guards(interaction, tracks, locale=locale):
                return
            vc = await self._ensure_voice(interaction)
            if not vc:
                return
            player = self.bot.get_player(interaction.guild_id)
            if player.per_user_limit > 0:
                rem = max(0, player.per_user_limit - player.user_track_count(interaction.user.id))
                tracks = tracks[:rem]
            for t_item in tracks:
                t_item.requested_by_id   = interaction.user.id
                t_item.requested_by_name = interaction.user.display_name
            await player.extend_next(tracks)
            if player.queue_mode == "fair":
                await player.reorder_fair_share()
            self.bot.track_task(self.bot.db.save_queue(interaction.guild_id, vc.channel.id, player.queue))
            await interaction.followup.send(embed=playlist_added_embed(len(tracks), locale=locale))
            if not vc.is_playing() and not vc.is_paused():
                await self._play_next(interaction.guild_id)
            elif hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
            return

        # ── YouTube URL ───────────────────────────────────────────────────────
        if self.bot.youtube.is_youtube_url(query):
            is_safe, reason = await validate_url(query, self.bot.http_session)
            if not is_safe:
                await interaction.followup.send(
                    embed=error_embed("Blocked", reason), ephemeral=True
                )
                return
            try:
                track = await self.bot.yt_breaker.call(self.bot.youtube.get_track, query)
            except CircuitBreakerOpen:
                await interaction.followup.send(
                    embed=error_embed("Service Busy", t("error.circuit_open", locale)), ephemeral=True
                )
                return
            if not track:
                await interaction.followup.send(
                    embed=error_embed("Not Found", t("error.no_results", locale, query=query)), ephemeral=True
                )
                return
            await self.play_track(interaction, track, play_next=True)
            return

        # ── Feature 1.3: SoundCloud & Bandcamp ───────────────────────────────────
        sources_cog = self.bot.cogs.get("Sources")
        if sources_cog and sources_cog.router.is_supported(query):
            resolved = await sources_cog.router.resolve(query, max_tracks=50)
            if resolved:
                for t_item in resolved:
                    t_item.requested_by_id = interaction.user.id
                    t_item.requested_by_name = interaction.user.display_name
                if len(resolved) == 1:
                    await self.play_track(interaction, resolved[0], play_next=True)
                else:
                    if not await self.check_enqueue_guards(interaction, resolved, locale=locale):
                        return
                    vc = await self._ensure_voice(interaction)
                    if not vc:
                        return
                    player = self.bot.get_player(interaction.guild_id)
                    if player.per_user_limit > 0:
                        rem = max(0, player.per_user_limit - player.user_track_count(interaction.user.id))
                        resolved = resolved[:rem]
                    await player.extend_next(resolved)
                    if player.queue_mode == "fair":
                        await player.reorder_fair_share()
                    self.bot.track_task(self.bot.db.save_queue(interaction.guild_id, vc.channel.id, player.queue))
                    await interaction.followup.send(embed=playlist_added_embed(len(resolved), locale=locale))
                    if not vc.is_playing() and not vc.is_paused():
                        await self._play_next(interaction.guild_id)
                    elif hasattr(self.bot, "update_clean_board"):
                        self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
                return
            else:
                await interaction.followup.send(
                    embed=error_embed("Not Found", t("error.no_results", locale, query=query)), ephemeral=True
                )
                return

        # ── Search query ──────────────────────────────────────────────────────
        is_safe, reason = validate_search_query(query)
        if not is_safe:
            await interaction.followup.send(embed=error_embed("Blocked", reason), ephemeral=True)
            return

        try:
            tracks = await self.bot.yt_breaker.call(self.bot.youtube.search, query, 1)
        except CircuitBreakerOpen:
            await interaction.followup.send(
                embed=error_embed("Service Busy", t("error.circuit_open", locale)), ephemeral=True
            )
            return

        if not tracks:
            await interaction.followup.send(
                embed=error_embed("No Results", t("error.no_results", locale, query=query)), ephemeral=True
            )
            return
        await self.play_track(interaction, tracks[0], play_next=True)

    @playnext.autocomplete("query")
    async def playnext_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice]:
        if interaction.guild_id is None:
            return []
        suggestions = await self.bot.db.get_fast_autocomplete(
            interaction.guild_id, interaction.user.id, prefix=current, limit=25
        )
        return [app_commands.Choice(name=s["name"][:100], value=s["value"][:100]) for s in suggestions]

    @app_commands.command(name="search", description="Search YouTube and choose from results")
    @app_commands.describe(query="Search terms")
    async def search(self, interaction: discord.Interaction, query: str) -> None:
        await interaction.response.defer()
        locale = await get_locale(interaction.guild_id, self.bot.db)

        is_safe, reason = validate_search_query(query)
        if not is_safe:
            await interaction.followup.send(embed=error_embed("Blocked", reason), ephemeral=True)
            return

        try:
            tracks = await self.bot.yt_breaker.call(self.bot.youtube.search, query, 10)
        except CircuitBreakerOpen:
            await interaction.followup.send(
                embed=error_embed("Service Busy", t("error.circuit_open", locale)), ephemeral=True
            )
            return

        if not tracks:
            await interaction.followup.send(
                embed=error_embed("No Results", t("error.no_results", locale, query=query)), ephemeral=True
            )
            return

        embed = search_results_embed(query, tracks)

        async def on_select(inter: discord.Interaction, track: Track) -> None:
            if not inter.response.is_done():
                await inter.response.defer()
            await self.play_track(inter, track)

        view = SearchSelectView(self.bot, interaction.guild_id, tracks, on_select)
        await interaction.followup.send(embed=embed, view=view)

    @search.autocomplete("query")
    async def search_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice]:
        if interaction.guild_id is None:
            return []
        suggestions = await self.bot.db.get_fast_autocomplete(
            interaction.guild_id, interaction.user.id, prefix=current, limit=25
        )
        return [app_commands.Choice(name=s["name"][:100], value=s["value"][:100]) for s in suggestions]

    @app_commands.command(name="pause", description="Pause playback")
    async def pause(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        locale = await get_locale(interaction.guild_id, self.bot.db)
        player = self.bot.get_player(interaction.guild_id)
        vc = interaction.guild.voice_client
        if isinstance(interaction.user, discord.Member) and not interaction.user.guild_permissions.administrator:
            user_voice = getattr(interaction.user, "voice", None)
            if not user_voice or not user_voice.channel:
                await interaction.followup.send(
                    embed=error_embed(t("title.not_in_voice", locale), t("error.not_in_voice", locale)), ephemeral=True
                )
                return
            if vc and vc.channel and user_voice.channel != vc.channel:
                await interaction.followup.send(
                    embed=error_embed(t("title.wrong_channel", locale), t("error.wrong_channel", locale, channel=getattr(vc.channel, "name", "voice"))), ephemeral=True
                )
                return
            cfg = await self.bot.db.get_server_config(interaction.guild_id)
            if cfg.dj_role_id and not self._is_dj_or_admin(interaction, cfg):
                await interaction.followup.send(
                    embed=error_embed("DJ Required", t("error.dj_required", locale)), ephemeral=True
                )
                return
        if vc and vc.is_playing():
            vc.pause()
            player.pause()
            await interaction.followup.send(embed=success_embed("Paused", t("now_playing.paused", locale)), ephemeral=True)
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
            if player.now_playing_msg:
                try:
                    color = getattr(player, "_cached_base_color", None) or 0x5865F2
                    embed = now_playing_embed(
                        player, color, self.bot.user,
                        paused=True,
                        theme=getattr(player, "embed_theme", "classic"),
                        locale=locale,
                    )
                    from utils.views import MusicControlView
                    old_v = getattr(player, "_np_view", None)
                    if old_v is not None and hasattr(old_v, "stop"):
                        try:
                            old_v.stop()
                        except Exception:
                            pass
                    view = MusicControlView(self.bot, interaction.guild_id)
                    player._np_view = view
                    await player.now_playing_msg.edit(embed=embed, view=view)
                except Exception:
                    pass
        else:
            await interaction.followup.send(embed=error_embed("Not Playing", t("error.not_playing", locale)), ephemeral=True)

    @app_commands.command(name="resume", description="Resume paused playback")
    async def resume(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        locale = await get_locale(interaction.guild_id, self.bot.db)
        player = self.bot.get_player(interaction.guild_id)
        vc = interaction.guild.voice_client
        if isinstance(interaction.user, discord.Member) and not interaction.user.guild_permissions.administrator:
            user_voice = getattr(interaction.user, "voice", None)
            if not user_voice or not user_voice.channel:
                await interaction.followup.send(
                    embed=error_embed(t("title.not_in_voice", locale), t("error.not_in_voice", locale)), ephemeral=True
                )
                return
            if vc and vc.channel and user_voice.channel != vc.channel:
                await interaction.followup.send(
                    embed=error_embed(t("title.wrong_channel", locale), t("error.wrong_channel", locale, channel=getattr(vc.channel, "name", "voice"))), ephemeral=True
                )
                return
            cfg = await self.bot.db.get_server_config(interaction.guild_id)
            if cfg.dj_role_id and not self._is_dj_or_admin(interaction, cfg):
                await interaction.followup.send(
                    embed=error_embed("DJ Required", t("error.dj_required", locale)), ephemeral=True
                )
                return
        if vc and vc.is_paused():
            vc.resume()
            player.resume()
            await interaction.followup.send(embed=success_embed("Resumed", t("now_playing.playing", locale)), ephemeral=True)
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
            if player.now_playing_msg:
                try:
                    color = getattr(player, "_cached_base_color", None) or 0x5865F2
                    embed = now_playing_embed(
                        player, color, self.bot.user,
                        paused=False,
                        theme=getattr(player, "embed_theme", "classic"),
                        locale=locale,
                    )
                    from utils.views import MusicControlView
                    old_v = getattr(player, "_np_view", None)
                    if old_v is not None and hasattr(old_v, "stop"):
                        try:
                            old_v.stop()
                        except Exception:
                            pass
                    view = MusicControlView(self.bot, interaction.guild_id)
                    player._np_view = view
                    await player.now_playing_msg.edit(embed=embed, view=view)
                except Exception:
                    pass
        else:
            await interaction.followup.send(embed=error_embed("Not Paused", t("error.not_playing", locale)), ephemeral=True)

    @app_commands.command(name="skip", description="Vote to skip the current track (DJ/Admin skips instantly)")
    async def skip(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        player = self.bot.get_player(interaction.guild_id)
        vc     = interaction.guild.voice_client
        locale = await get_locale(interaction.guild_id, self.bot.db)

        if not player.now_playing or not (vc and (vc.is_playing() or vc.is_paused())):
            await interaction.followup.send(embed=error_embed("Nothing to Skip", t("error.not_playing", locale)), ephemeral=True)
            return

        cfg    = await self.bot.db.get_server_config(interaction.guild_id)
        member = interaction.user

        # DJ / Admin / Queue Owner → instant skip
        is_dj    = self._is_dj_or_admin(interaction, cfg)
        is_admin = bool(getattr(getattr(member, "guild_permissions", None), "administrator", False))
        if not is_admin and isinstance(member, discord.Member):
            user_voice = getattr(member, "voice", None)
            if not user_voice or not user_voice.channel:
                await interaction.followup.send(
                    embed=error_embed(t("title.not_in_voice", locale), t("error.not_in_voice", locale)),
                    ephemeral=True,
                )
                return
            if vc.channel and user_voice.channel != vc.channel:
                await interaction.followup.send(
                    embed=error_embed(t("title.wrong_channel", locale), t("error.wrong_channel", locale, channel=getattr(vc.channel, "name", "voice"))),
                    ephemeral=True,
                )
                return
        is_owner = (
            player.now_playing
            and player.now_playing.requested_by_id == member.id
        )

        if is_dj or is_owner:
            # Bug 1: cancel prefetch before stopping so no stale FFmpeg task races
            player.cancel_prefetch()
            if getattr(player, "is_radio_mode", False) and len(player) == 0:
                player.is_radio_mode = False
                rw = getattr(self.bot, "radio_watchdog", None)
                if rw:
                    rw.unregister(interaction.guild_id)
            player._was_skipped = True
            player._bypass_track_loop_once = True
            vc.stop()
            label = "DJ Skip ⏭" if is_dj else "Skipped (Your Track) ⏭"
            await interaction.followup.send(
                embed=success_embed(label, f"{t('skip.done', locale)} **{player.now_playing.short_title if player.now_playing else ''}**."),
                ephemeral=True,
            )
            return

        # Vote skip flow
        voice_members = [
            m for m in (vc.channel.members if vc else [])
            if not m.bot
        ]
        threshold = player.skip_vote_threshold(len(voice_members))

        # Check if already voted
        if member.id in player.skip_votes:
            await interaction.followup.send(
                embed=error_embed(
                    "Already Voted",
                    f"{t('vote.already_voted', locale)} `{len(player.skip_votes)}/{threshold}`",
                ),
                ephemeral=True,
            )
            return

        player.skip_votes.add(member.id)

        # Already enough? Skip immediately
        if len(player.skip_votes) >= threshold:
            player.cancel_prefetch()
            player.skip_votes.clear()
            if getattr(player, "is_radio_mode", False) and len(player) == 0:
                player.is_radio_mode = False
                rw = getattr(self.bot, "radio_watchdog", None)
                if rw:
                    rw.unregister(interaction.guild_id)
            player._was_skipped = True
            player._bypass_track_loop_once = True
            vc.stop()
            await interaction.followup.send(
                embed=success_embed(
                    "Skipped! ⏭",
                    t("vote.threshold_reached", locale, threshold=threshold),
                )
            )
            return

        # Not enough yet — show vote panel
        voter_names = []
        guild = self.bot.get_guild(interaction.guild_id)
        for uid in player.skip_votes:
            m = guild.get_member(uid) if guild else None
            voter_names.append(m.display_name if m else f"User#{uid}")

        view  = VoteSkipView(
            bot         = self.bot,
            guild_id    = interaction.guild_id,
            threshold   = threshold,
            track_title = player.now_playing.title if player.now_playing else "",
            locale      = locale,
        )
        embed = vote_skip_embed(
            track_title = player.now_playing.title if player.now_playing else "",
            votes       = player.skip_votes,
            threshold   = threshold,
            voters      = voter_names,
            locale      = locale,
        )
        msg = await interaction.followup.send(embed=embed, view=view, wait=True)
        view.set_message(msg)

    @app_commands.command(name="stop", description="Stop playback and clear the queue (bot stays in channel)")
    async def stop(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        if not await self._check_dj(interaction, "stop"):
            return
        locale = await get_locale(interaction.guild_id, self.bot.db)
        player = self.bot.get_player(interaction.guild_id)
        vc = interaction.guild.voice_client
        player.cancel_prefetch()
        if getattr(player, "is_radio_mode", False):
            player.is_radio_mode = False
            rw = getattr(self.bot, "radio_watchdog", None)
            if rw:
                rw.unregister(interaction.guild_id)
        player.reset()
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()
        await self.bot.db.clear_queue(interaction.guild_id)
        if hasattr(self.bot.db, "clear_session_state"):
            await self.bot.db.clear_session_state(interaction.guild_id)
        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
        await interaction.followup.send(embed=success_embed(t("btn.stop", locale), t("leave.manual", locale)))

    @app_commands.command(name="nowplaying", description="Show the current track with progress bar")
    async def nowplaying(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        locale = await get_locale(interaction.guild_id, self.bot.db)
        player = self.bot.get_player(interaction.guild_id)
        if not player.now_playing:
            await interaction.followup.send(embed=info_embed(t("error.not_playing", locale), t("queue.empty", locale)))
            return
        color = getattr(player, "_cached_base_color", None)
        if not color:
            color = await get_dominant_color(player.now_playing.thumbnail, self.bot.http_session)
            player._cached_base_color = color
        vc = interaction.guild.voice_client if interaction.guild else None
        embed = now_playing_embed(
            player,
            color,
            self.bot.user,
            paused=bool(vc and vc.is_paused()),
            theme=getattr(player, "embed_theme", "classic"),
            locale=locale,
        )
        view  = MusicControlView(self.bot, interaction.guild_id)
        await interaction.followup.send(embed=embed, view=view)


    @app_commands.command(name="grab", description="Send current playing track details and links directly to your DMs")
    async def grab(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if not guild_id:
            return

        player = self.bot.get_player(guild_id)
        locale = await get_locale(guild_id, self.bot.db)

        if not player.now_playing:
            await interaction.followup.send(
                embed=error_embed(t("title.nothing_playing", locale), t("error.not_playing", locale)),
                ephemeral=True,
            )
            return

        track = player.now_playing
        dm_embed = discord.Embed(
            title=f"🎵 {track.title[:250]}",
            url=track.url,
            color=0x1DB954,
        )
        if track.thumbnail:
            dm_embed.set_image(url=track.thumbnail)

        guild_name = interaction.guild.name if interaction.guild else "Discord Server"
        artist = getattr(track, "uploader", None) or getattr(track, "author", None) or "Unknown"
        dm_embed.description = (
            f"**Author / Artist:** `{artist}`\n"
            f"**Duration:** `{format_duration(track.duration)}`\n"
            f"**Caught From:** `{guild_name}`\n\n"
            f"🔗 [Listen on Web / YouTube]({track.url})"
        )
        dm_embed.set_footer(text="Song Catcher • Music Bot Gen 5.0")

        try:
            await interaction.user.send(embed=dm_embed)
            await interaction.followup.send(
                t("grab.success", locale, title=track.title),
                ephemeral=True,
            )
        except discord.Forbidden:
            await interaction.followup.send(
                t("grab.dm_closed", locale),
                ephemeral=True,
            )


async def setup(bot: "MusicBot") -> None:
    await bot.add_cog(MusicCog(bot))
