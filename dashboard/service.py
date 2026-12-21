# -*- coding: utf-8 -*-
"""
dashboard/service.py — Core service for the Local Web Dashboard.

Handles:
  - Playback control: Pause, Resume, Skip
  - Volume control with instant PCMVolumeTransformer update
  - Seamless seeking via SeekService
  - Drag-and-drop queue reordering and track removal
  - State serialization and real-time broadcasting
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Callable, Coroutine, Optional

import discord

from models.enums import AudioEffect, LoopMode
from equalizer.presets import EQ_PRESETS, clamp_gain

if TYPE_CHECKING:
    from main import MusicBot
    from core.player import GuildPlayer

logger = logging.getLogger(__name__)


class DashboardService:
    """Service providing unified player control and state access for web dashboard."""

    def __init__(self, bot: "MusicBot") -> None:
        self.bot = bot
        self._listeners: set[Callable[[int, dict], Coroutine[Any, Any, None]]] = set()
        # Gen 6.0 Feature 5.8: Per-guild Catmull-Rom Spline Automation Curves
        from dashboard.audio_visuals import GuildAutomationCurves
        self._automation: dict[int, GuildAutomationCurves] = {}
        self._lyrics_service: Optional[Any] = None

    def remove_guild(self, guild_id: int) -> None:
        """Drop per-guild dashboard automation state when the bot leaves a server."""
        self._automation.pop(guild_id, None)

    def get_automation_store(self, guild_id: int):
        from dashboard.audio_visuals import GuildAutomationCurves
        if guild_id not in self._automation:
            if len(self._automation) >= 512 and self.bot.get_guild(guild_id) is None:
                return GuildAutomationCurves()
            self._automation[guild_id] = GuildAutomationCurves()
        return self._automation[guild_id]

    def register_listener(
        self, callback: Callable[[int, dict], Coroutine[Any, Any, None]]
    ) -> None:
        """Register a callback for guild state updates: callback(guild_id, state)."""
        self._listeners.add(callback)

    def unregister_listener(
        self, callback: Callable[[int, dict], Coroutine[Any, Any, None]]
    ) -> None:
        """Unregister a previously registered callback."""
        self._listeners.discard(callback)

    async def broadcast_state(self, guild_id: int) -> None:
        """Fetch current state and notify all registered listeners."""
        state = self.get_guild_state(guild_id)
        dead: set[Callable] = set()
        for cb in list(self._listeners):
            try:
                await cb(guild_id, state)
            except Exception as exc:
                logger.debug("Dashboard listener error: %s", exc)
                dead.add(cb)
        self._listeners -= dead

    # ── State Serialization ───────────────────────────────────────────────────

    def get_all_guilds(self) -> list[dict]:
        """Return list of all guilds the bot is currently in."""
        result = []
        players_map = getattr(self.bot, "_players", None)
        for guild in self.bot.guilds:
            player = players_map.get(guild.id) if isinstance(players_map, dict) else self.bot.get_player(guild.id)
            vc: Optional[discord.VoiceClient] = guild.voice_client
            result.append(
                {
                    "id": str(guild.id),
                    "name": guild.name,
                    "icon": str(guild.icon.url) if guild.icon else None,
                    "voice_connected": bool(vc and vc.is_connected()),
                    "voice_channel": vc.channel.name if (vc and vc.channel) else None,
                    "active": bool(player and player.now_playing),
                    "queue_size": len(player) if player else 0,
                }
            )
        return result

    def get_guild_state(self, guild_id: int) -> dict:
        """Return a complete state snapshot for a single guild."""
        guild = self.bot.get_guild(guild_id)
        players_map = getattr(self.bot, "_players", None)
        if guild is None and isinstance(players_map, dict) and guild_id not in players_map:
            return {
                "guild_id": str(guild_id),
                "guild_name": f"Guild {guild_id}",
                "voice_connected": False,
                "voice_channel": None,
                "is_playing": False,
                "is_paused": False,
                "now_playing": None,
                "queue": [],
                "queue_size": 0,
                "volume": 100,
                "loop_mode": "off",
                "effects": [],
                "equalizer_bands": {},
                "equalizer_preset": "flat",
                "error": "guild_not_found",
            }
        player = self.bot.get_player(guild_id)
        vc: Optional[discord.VoiceClient] = guild.voice_client if guild else None

        is_mystery = bool(getattr(player, "mystery_dj", False))
        now_playing_data = None
        if player.now_playing:
            t = player.now_playing
            now_playing_data = {
                "title": t.title,
                "url": t.url,
                "duration": t.duration,
                "thumbnail": t.thumbnail,
                "uploader": t.uploader,
                "requested_by": (
                    "🎭 Mystery DJ"
                    if is_mystery
                    else (t.requested_by_name or (f"User#{t.requested_by_id}" if t.requested_by_id else None))
                ),
                "elapsed": player.elapsed_seconds,
                "remaining": player.remaining_seconds,
                "progress": round(player.progress_fraction() * 100, 1),
            }

        queue_items = []
        raw_speed = getattr(player, "playback_speed", 1.0)
        speed = float(raw_speed) if isinstance(raw_speed, (int, float)) and raw_speed > 0.001 else 1.0
        use_speed = abs(speed - 1.0) > 0.001
        running_eta = int(player.remaining_seconds / speed) if use_speed else int(player.remaining_seconds)
        total_dur = player.remaining_seconds if (player.now_playing and player.now_playing.duration) else 0
        for i, track in enumerate(player.queue):
            t_dur = track.duration or 0
            queue_items.append(
                {
                    "index": i,
                    "title": track.title,
                    "url": track.url,
                    "duration": track.duration,
                    "thumbnail": track.thumbnail,
                    "uploader": track.uploader,
                    "requested_by": (
                        "🎭 Mystery DJ"
                        if is_mystery
                        else (track.requested_by_name or (f"User#{track.requested_by_id}" if track.requested_by_id else None))
                    ),
                    "eta_seconds": max(0, running_eta),
                }
            )
            running_eta += int(t_dur / speed) if use_speed else int(t_dur)
            if t_dur:
                total_dur += t_dur

        active_effects_set = {e.value for e in player.effects} if hasattr(player, "effects") else set()
        all_effects_info = []
        for ae in AudioEffect:
            all_effects_info.append(
                {
                    "id": ae.value,
                    "name": ae.display_name(),
                    "enabled": ae.value in active_effects_set,
                }
            )

        eq_bands = getattr(player, "equalizer_bands", None) or {}
        eq_preset = getattr(player, "equalizer_preset", None) or ("flat" if not eq_bands else "custom")

        presets_list = ["flat", "pop", "rock", "electronic", "vocal"]
        db = getattr(self.bot, "db", None)
        if db:
            cache = getattr(db, "_cfg_cache", None) or getattr(db, "_server_configs_cache", None)
            if cache:
                cached = cache.get(guild_id)
                if cached:
                    cfg_obj = cached[0] if isinstance(cached, tuple) else cached
                    if hasattr(cfg_obj, "guild_presets") and cfg_obj.guild_presets:
                        for k in cfg_obj.guild_presets:
                            if not str(k).startswith("__") and k not in presets_list:
                                presets_list.append(k)

        # Gen 6.0 Domain 2: Live intelligence telemetry (Camelot key, mood, DR, live chord)
        intel_data = None
        if player.now_playing:
            from intelligence import TrackAudioProfile
            prof = getattr(player.now_playing, "audio_profile", None)
            if isinstance(prof, TrackAudioProfile):
                from intelligence.spectral import format_chord_progression
                intel_data = {
                    "mood": prof.mood,
                    "camelot_key": prof.camelot_key,
                    "key_name": prof.key_name,
                    "bpm": prof.bpm or getattr(player.now_playing, "detected_bpm", None),
                    "dr_score": prof.dr_score,
                    "dr_label": prof.dr_label,
                    "current_chord": prof.chord_at(float(player.elapsed_seconds)),
                    "chord_progression": format_chord_progression(prof.chords, max_chords=8),
                }

        # Gen 6.0 Domain 3: Party telemetry (Hype Meter, Mystery DJ, Aux, Broadcast)
        from party import PartyHub
        party_hub = getattr(self.bot, "party", None)
        party_data = None
        if isinstance(party_hub, PartyHub):
            pst = party_hub.get_guild(guild_id)
            party_data = {
                "hype_score": pst.hype.current_score(),
                "hype_tier": pst.hype.tier_label(),
                "mystery_dj": is_mystery,
                "aux_holder": pst.aux.current_holder(),
                "broadcast_active": pst.broadcaster.active,
            }

        # Gen 6.0 Domain 5: Dashboard v3 live telemetry & studio state
        dsp = getattr(player, "dsp", None)
        lufs_data = (
            dict(dsp.last_lufs)
            if (dsp is not None and isinstance(getattr(dsp, "last_lufs", None), dict))
            else {"momentary": -70.0, "short_term": -70.0, "integrated": -70.0, "lissajous": []}
        )
        cqt_data = (
            list(dsp.last_cqt)
            if (dsp is not None and isinstance(getattr(dsp, "last_cqt", None), list))
            else []
        )
        wf_peaks = getattr(player.now_playing, "waveform_peaks", None) if player.now_playing else None
        custom_theme = getattr(player, "custom_embed_theme", None)
        auto_curves = self.get_automation_store(guild_id).to_dict()

        return {
            "guild_id": str(guild_id),
            "guild_name": guild.name if guild else str(guild_id),
            "voice_connected": bool(vc and vc.is_connected()),
            "voice_channel": vc.channel.name if (vc and vc.channel) else None,
            "is_playing": bool(vc and vc.is_playing()),
            "is_paused": bool(vc and vc.is_paused()),
            "now_playing": now_playing_data,
            "queue": queue_items,
            "queue_size": len(player),
            "volume": round(player.volume, 2),
            "volume_percent": int(round(player.volume * 100)),
            "loop_mode": player.loop_mode.value,
            "effects": [e.value for e in player.effects] if hasattr(player, "effects") else [],
            "all_effects": all_effects_info,
            "equalizer_bands": eq_bands,
            "equalizer_preset": eq_preset,
            "presets": presets_list,
            "total_duration": total_dur,
            "intelligence": intel_data,
            "party": party_data,
            "telemetry_v3": {
                "lufs": lufs_data,
                "cqt": cqt_data,
                "waveform_ready": isinstance(wf_peaks, list) and len(wf_peaks) > 0,
                "custom_theme": custom_theme if isinstance(custom_theme, dict) else None,
                "automation": auto_curves,
            },
        }

    # ── Playback Controls ─────────────────────────────────────────────────────

    async def pause_or_resume(
        self, guild_id: int, action: Optional[str] = None
    ) -> dict:
        """
        Toggle or explicitly set pause/resume for a guild.
        action: 'pause', 'resume', or None/'toggle'
        """
        guild = self.bot.get_guild(guild_id)
        if not guild:
            return {"success": False, "error": f"Guild {guild_id} not found"}

        vc: Optional[discord.VoiceClient] = guild.voice_client
        if not vc or not vc.is_connected():
            return {"success": False, "error": "Bot is not connected to a voice channel"}

        player = self.bot.get_player(guild_id)

        if action == "pause":
            if vc.is_playing():
                vc.pause()
            player.pause()
            paused = True
        elif action == "resume":
            if vc.is_paused():
                vc.resume()
            player.resume()
            paused = False
        else:  # toggle
            if vc.is_paused():
                vc.resume()
                player.resume()
                paused = False
            elif vc.is_playing():
                vc.pause()
                player.pause()
                paused = True
            else:
                return {"success": False, "error": "No active audio playing"}

        await self.broadcast_state(guild_id)
        return {
            "success": True,
            "paused": paused,
            "is_playing": vc.is_playing(),
            "is_paused": vc.is_paused(),
        }

    async def skip(self, guild_id: int) -> dict:
        """Skip the currently playing track."""
        guild = self.bot.get_guild(guild_id)
        if not guild:
            return {"success": False, "error": f"Guild {guild_id} not found"}

        vc: Optional[discord.VoiceClient] = guild.voice_client
        player = self.bot.get_player(guild_id)

        if not player.now_playing or not (vc and (vc.is_playing() or vc.is_paused())):
            return {"success": False, "error": "Nothing currently playing to skip"}

        skipped_title = player.now_playing.title
        player.cancel_prefetch()
        if getattr(player, "is_radio_mode", False) and len(player) == 0:
            player.is_radio_mode = False
            if getattr(self.bot, "radio_watchdog", None):
                self.bot.radio_watchdog.unregister(guild_id)
        vc.stop()

        await self.broadcast_state(guild_id)
        return {
            "success": True,
            "message": f"Skipped: {skipped_title}",
            "skipped_track": skipped_title,
        }

    async def set_volume(self, guild_id: int, volume: float) -> dict:
        """
        Adjust volume (0-200% or 0.0-2.0).
        Applies immediately to PCMVolumeTransformer if available.
        """
        import math
        try:
            volume = float(volume)
        except (TypeError, ValueError):
            return {"success": False, "error": "Invalid volume value"}
        if not math.isfinite(volume):
            return {"success": False, "error": "Volume must be a finite number"}

        player = self.bot.get_player(guild_id)

        # Allow 0-200 or 0.0-2.0
        if volume > 2.0:
            volume = volume / 100.0
        volume = max(0.0, min(2.0, volume))

        player.volume = volume

        # Live volume adjustment on active source without FFmpeg reload
        guild = self.bot.get_guild(guild_id)
        if guild and guild.voice_client and guild.voice_client.source:
            src = guild.voice_client.source
            if hasattr(src, "volume"):
                src.volume = volume

        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(guild_id))

        await self.broadcast_state(guild_id)
        return {
            "success": True,
            "volume": round(player.volume, 2),
            "volume_percent": int(round(player.volume * 100)),
        }

    async def seek(self, guild_id: int, target_seconds: int) -> dict:
        """Seek playback to target_seconds."""
        player = self.bot.get_player(guild_id)
        if not player.now_playing:
            return {"success": False, "error": "No track currently playing"}

        # Clamp target_seconds to valid range
        dur = player.now_playing.duration or 0
        if dur > 0:
            target_seconds = max(0, min(int(target_seconds), dur - 1))
        else:
            target_seconds = max(0, int(target_seconds))

        # Use SeekService if available
        seek_svc = getattr(self.bot, "seek", None)
        if not seek_svc:
            from seek.service import SeekService
            seek_svc = SeekService(self.bot)

        ok = await seek_svc.seek_to(guild_id, target_seconds)
        if ok:
            await self.broadcast_state(guild_id)
            return {"success": True, "position": target_seconds}
        return {"success": False, "error": "Seek operation failed"}

    # ── Queue Controls ────────────────────────────────────────────────────────

    async def _persist_queue(self, guild_id: int, player: GuildPlayer) -> None:
        if hasattr(self.bot, "db") and self.bot.db:
            try:
                guild = self.bot.get_guild(guild_id)
                channel_id = (guild.voice_client.channel.id if guild and guild.voice_client and guild.voice_client.channel else (player.last_channel_id or 0))
                res = self.bot.db.save_queue(guild_id, channel_id, list(player.queue))
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                logger.warning("DashboardService: save_queue error for guild %d: %s", guild_id, exc)

    async def _clear_db_queue(self, guild_id: int) -> None:
        if hasattr(self.bot, "db") and self.bot.db:
            try:
                res = self.bot.db.clear_queue(guild_id)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                logger.warning("DashboardService: clear_queue error for guild %d: %s", guild_id, exc)

    async def move_queue(
        self, guild_id: int, from_index: int, to_index: int
    ) -> dict:
        """
        Move a track in the queue from from_index to to_index (0-based).
        Used by HTML5 Drag and Drop API.
        """
        player = self.bot.get_player(guild_id)
        q_len = len(player)

        if not (0 <= from_index < q_len and 0 <= to_index < q_len):
            return {
                "success": False,
                "error": f"Index out of range (from={from_index}, to={to_index}, len={q_len})",
            }

        if from_index == to_index:
            return {"success": True, "message": "Position unchanged"}

        player.undo_push("move", extra=(from_index, to_index))
        ok = await player.move(from_index, to_index)

        if not ok:
            player.undo_pop()
            return {"success": False, "error": "Failed to reorder queue"}

        if from_index == 0 or to_index == 0:
            player.cancel_prefetch()

        await self._persist_queue(guild_id, player)
        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(guild_id))

        await self.broadcast_state(guild_id)
        return {
            "success": True,
            "from_index": from_index,
            "to_index": to_index,
            "queue_size": len(player),
        }

    async def remove_from_queue(self, guild_id: int, index: int) -> dict:
        """Remove a track from the queue at index (0-based)."""
        player = self.bot.get_player(guild_id)
        q_len = len(player)

        if not (0 <= index < q_len):
            return {"success": False, "error": f"Index {index} out of range (len={q_len})"}

        removed = await player.remove(index)
        if removed:
            if index == 0:
                player.cancel_prefetch()
            player.undo_push("remove", extra=(index, removed))
            await self._persist_queue(guild_id, player)
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(guild_id))
            await self.broadcast_state(guild_id)
            return {"success": True, "removed": removed.to_dict()}
        return {"success": False, "error": "Failed to remove track"}

    async def clear_queue(self, guild_id: int) -> dict:
        """Clear the entire queue."""
        player = self.bot.get_player(guild_id)
        if len(player) > 0:
            player.undo_push("clear")
        player.cancel_prefetch()
        count = await player.clear()
        await self._clear_db_queue(guild_id)
        if not player.now_playing and hasattr(self.bot, "db") and self.bot.db and hasattr(self.bot.db, "clear_session_state"):
            try:
                res = self.bot.db.clear_session_state(guild_id)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                logger.warning("DashboardService: clear_session_state error for guild %d: %s", guild_id, exc)
        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(guild_id))
        await self.broadcast_state(guild_id)
        return {"success": True, "cleared_count": count}

    async def shuffle_queue(self, guild_id: int) -> dict:
        """Shuffle the queue."""
        player = self.bot.get_player(guild_id)
        if len(player) < 2:
            return {"success": False, "error": "Not enough tracks to shuffle"}

        player.undo_push("shuffle")
        player.cancel_prefetch()
        await player.shuffle()
        await self._persist_queue(guild_id, player)
        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(guild_id))
        await self.broadcast_state(guild_id)
        return {"success": True, "queue_size": len(player)}

    # ── Advanced Controls (Loop, Effects, Search, Add, Lyrics) ────────────────

    async def set_loop_mode(self, guild_id: int, mode: str) -> dict:
        """Set loop mode ('off', 'track', 'queue')."""
        mode_str = str(mode).lower().strip()
        if mode_str not in ("off", "track", "queue"):
            return {"success": False, "error": f"Invalid loop mode: {mode}"}
        player = self.bot.get_player(guild_id)
        player.loop_mode = LoopMode(mode_str)
        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(guild_id))
        await self.broadcast_state(guild_id)
        return {"success": True, "loop_mode": player.loop_mode.value}

    async def toggle_effect(self, guild_id: int, effect_name: str) -> dict:
        """Toggle an audio effect on/off for the given guild."""
        from models.enums import AudioEffect
        eff_enum = None
        target = effect_name.lower().strip()
        for ae in AudioEffect:
            if ae.value.lower() == target or ae.name.lower() == target:
                eff_enum = ae
                break
        if not eff_enum:
            return {"success": False, "error": f"Unknown effect: {effect_name}"}

        player = self.bot.get_player(guild_id)
        if eff_enum in player.effects:
            player.effects.remove(eff_enum)
            enabled = False
        else:
            player.effects.append(eff_enum)
            enabled = True

        # Hot-reload audio filter if playing
        seek_svc = getattr(self.bot, "seek", None)
        if not seek_svc:
            try:
                from seek.service import SeekService
                seek_svc = SeekService(self.bot)
            except Exception:
                seek_svc = None
        if seek_svc and hasattr(seek_svc, "hot_reload"):
            asyncio.create_task(seek_svc.hot_reload(guild_id))

        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(guild_id))

        await self.broadcast_state(guild_id)
        return {
            "success": True,
            "effect": eff_enum.value,
            "enabled": enabled,
            "effects": [e.value for e in player.effects],
        }

    async def search_tracks(self, query: str, limit: int = 5) -> list[dict]:
        """Search tracks via YouTube, SoundCloud, Bandcamp, or resolve URL."""
        query = (query or "").strip()
        if not query:
            return []
        limit = max(1, min(25, int(limit)))
        try:
            router = getattr(self.bot, "sources_router", None)
            if router and hasattr(router, "is_supported") and router.is_supported(query):
                resolved = await router.resolve(query, max_tracks=limit)
                return [t.to_dict() for t in resolved[:limit]]

            yt = getattr(self.bot, "youtube", None)
            if yt:
                if yt.is_youtube_url(query):
                    track = await yt.get_track(query)
                    return [track.to_dict()] if track else []
                tracks = await yt.search(query, limit=limit)
                return [t.to_dict() for t in tracks]
        except Exception as exc:
            logger.error("Dashboard search error: %s", exc)
        return []

    async def add_to_queue(
        self,
        guild_id: int,
        query: str,
        play_next: bool = False,
        requested_by: str = "Web Dashboard",
    ) -> dict:
        """Resolve a track query or URL and add to guild queue."""
        query = query.strip()
        if not query:
            return {"success": False, "error": "Query cannot be empty"}

        guild = self.bot.get_guild(guild_id)
        if not guild:
            return {"success": False, "error": f"Guild {guild_id} not found"}

        player = self.bot.get_player(guild_id)
        yt = getattr(self.bot, "youtube", None)
        sp = getattr(self.bot, "spotify", None)
        sources = getattr(self.bot, "sources_router", None)
        tracks = []

        try:
            from sources.router import classify, SourceKind
            if sources and classify(query) != SourceKind.UNKNOWN:
                import config
                tracks = await sources.resolve(query, max_tracks=config.MAX_PLAYLIST_TRACKS)
            elif sp and sp.is_spotify_url(query):
                import config
                tracks = await sp.resolve(
                    query, self.bot.http_session, yt, config.MAX_PLAYLIST_TRACKS
                )
            elif yt and yt.is_playlist_url(query):
                import config
                tracks = await yt.get_playlist(query, config.MAX_PLAYLIST_TRACKS)
            elif yt and yt.is_youtube_url(query):
                track = await yt.get_track(query)
                if track:
                    tracks = [track]
            elif yt:
                found = await yt.search(query, limit=1)
                if found:
                    tracks = found
        except Exception as exc:
            logger.error("Dashboard enqueue error resolving query: %s", exc)
            return {"success": False, "error": f"Resolution failed: {exc}"}

        if not tracks:
            return {"success": False, "error": "No tracks found"}

        for t in tracks:
            t.requested_by_name = requested_by

        if play_next:
            player.cancel_prefetch()
            if len(tracks) == 1:
                await player.enqueue_next(tracks[0])
            else:
                await player.extend_next(tracks)
        else:
            if len(tracks) == 1:
                await player.enqueue(tracks[0])
            else:
                await player.extend(tracks)
            if player.queue_mode == "fair":
                await player.reorder_fair_share()

        # Atomic persistence of updated queue to MySQL queue table
        await self._persist_queue(guild_id, player)

        # Trigger playback if idle and voice connected
        vc = guild.voice_client
        if vc and not vc.is_playing() and not vc.is_paused():
            music_cog = self.bot.get_cog("Music")
            if music_cog and hasattr(music_cog, "_play_next"):
                asyncio.create_task(music_cog._play_next(guild_id))

        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(guild_id))

        await self.broadcast_state(guild_id)
        return {
            "success": True,
            "added_count": len(tracks),
            "tracks": [t.to_dict() for t in tracks],
            "play_next": play_next,
        }

    async def set_equalizer(
        self,
        guild_id: int,
        bands: Optional[dict[str, float]] = None,
        preset: Optional[str] = None,
    ) -> dict:
        """Set 4-band equalizer gains or apply a studio preset."""
        player = self.bot.get_player(guild_id)
        if preset:
            p_lower = preset.lower().strip()
            if p_lower in EQ_PRESETS:
                player.equalizer_bands = EQ_PRESETS[p_lower].copy()
                player.equalizer_preset = p_lower
            else:
                custom_loaded = False
                if hasattr(self.bot, "db") and self.bot.db:
                    try:
                        cfg = await self.bot.db.get_server_config(guild_id)
                        guild_presets = getattr(cfg, "guild_presets", {}) or {}
                        if p_lower in guild_presets or preset in guild_presets:
                            res = await self.load_guild_preset(guild_id, name=preset)
                            if res.get("success"):
                                custom_loaded = True
                    except Exception as exc:
                        logger.warning("Error fetching custom guild preset: %s", exc)
                if custom_loaded:
                    return {
                        "success": True,
                        "equalizer_bands": player.equalizer_bands,
                        "equalizer_preset": player.equalizer_preset,
                    }
                return {
                    "success": False,
                    "error": f"Unknown preset: {preset}. Choose from {list(EQ_PRESETS.keys())}",
                }
        elif bands is not None:
            if not isinstance(bands, dict):
                return {"success": False, "error": "Invalid 'bands' payload; expected object"}
            new_bands = {}
            for band_key in ("sub_bass", "bass", "mid", "treble"):
                if band_key in bands:
                    try:
                        new_bands[band_key] = clamp_gain(float(bands[band_key]))
                    except (TypeError, ValueError):
                        return {"success": False, "error": f"Invalid gain value for '{band_key}'"}
                else:
                    new_bands[band_key] = (
                        player.equalizer_bands.get(band_key, 0.0)
                        if player.equalizer_bands
                        else 0.0
                    )
            player.equalizer_bands = new_bands
            player.equalizer_preset = "custom"
        else:
            player.equalizer_bands = {}
            player.equalizer_preset = "flat"

        # Hot-reload audio filter
        seek_svc = getattr(self.bot, "seek", None)
        if not seek_svc:
            try:
                from seek.service import SeekService
                seek_svc = SeekService(self.bot)
            except Exception:
                seek_svc = None
        if seek_svc and hasattr(seek_svc, "hot_reload"):
            asyncio.create_task(seek_svc.hot_reload(guild_id))

        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(guild_id))

        await self.broadcast_state(guild_id)
        return {
            "success": True,
            "equalizer_bands": player.equalizer_bands,
            "equalizer_preset": player.equalizer_preset,
        }

    async def get_guild_presets(self, guild_id: int) -> dict:
        """Return all available built-in and custom guild presets."""
        from cogs.presets_cog import _BUILTIN_PRESETS
        cfg = await self.bot.db.get_server_config(guild_id)
        merged = dict(_BUILTIN_PRESETS)
        if cfg and cfg.guild_presets:
            for k, v in cfg.guild_presets.items():
                if not str(k).startswith("__"):
                    merged[k] = v
        return {"success": True, "presets": merged}

    async def save_guild_preset(
        self, guild_id: int, name: str, settings: Optional[dict] = None
    ) -> dict:
        """Save a custom preset into MySQL server_configs.guild_presets (Native JSON)."""
        from cogs.presets_cog import _BUILTIN_PRESETS, _player_to_preset
        name_clean = name.strip().lower()
        if not name_clean:
            return {"success": False, "error": "Preset name cannot be empty"}
        if name_clean.startswith("__"):
            return {"success": False, "error": "Preset name cannot start with '__'"}
        if len(name_clean) > 30:
            return {"success": False, "error": "Preset name must be <= 30 characters"}
        if name_clean in _BUILTIN_PRESETS:
            return {"success": False, "error": f"'{name_clean}' is a reserved built-in preset"}

        cfg = await self.bot.db.get_server_config(guild_id)
        if cfg is None:
            return {"success": False, "error": "Server configuration unavailable"}
        player = self.bot.get_player(guild_id)

        if settings is not None:
            if not isinstance(settings, dict):
                return {"success": False, "error": "Invalid 'settings' payload; expected object"}
            preset_data = dict(settings)
        else:
            quality_val = (
                cfg.audio_quality.value
                if hasattr(cfg.audio_quality, "value")
                else str(cfg.audio_quality)
            )
            preset_data = _player_to_preset(player, quality_val)
            preset_data["equalizer_bands"] = getattr(player, "equalizer_bands", {}).copy()
            preset_data["equalizer_preset"] = getattr(player, "equalizer_preset", "custom")

        preset_data["_label"] = name.strip()
        preset_data["_desc"] = "Custom preset saved from Web Dashboard"

        cfg.guild_presets[name_clean] = preset_data
        await self.bot.db.save_server_config(cfg)
        await self.broadcast_state(guild_id)

        return {"success": True, "name": name_clean, "preset": preset_data}

    async def load_guild_preset(self, guild_id: int, name: str) -> dict:
        """Load and apply a preset (built-in or custom) to guild player."""
        from cogs.presets_cog import _BUILTIN_PRESETS, _apply_preset
        from models.enums import AudioQuality

        name_clean = name.strip().lower()
        if name_clean.startswith("__"):
            return {"success": False, "error": f"Preset '{name_clean}' not found"}
        cfg = await self.bot.db.get_server_config(guild_id)
        all_presets = dict(_BUILTIN_PRESETS)
        if cfg and cfg.guild_presets:
            for k, v in cfg.guild_presets.items():
                if not str(k).startswith("__"):
                    all_presets[k] = v

        preset = all_presets.get(name_clean)
        if not preset:
            return {"success": False, "error": f"Preset '{name_clean}' not found"}

        player = self.bot.get_player(guild_id)
        _apply_preset(player, preset)

        guild = self.bot.get_guild(guild_id)
        if guild and guild.voice_client and guild.voice_client.source:
            src = guild.voice_client.source
            if hasattr(src, "volume"):
                src.volume = player.volume

        # Apply equalizer bands if present in preset
        if isinstance(preset.get("equalizer_bands"), dict):
            player.equalizer_bands = preset["equalizer_bands"].copy()
            player.equalizer_preset = preset.get("equalizer_preset", "custom")

        # Update server config quality if specified
        if "quality" in preset:
            try:
                cfg.audio_quality = AudioQuality(preset["quality"])
                await self.bot.db.save_server_config(cfg)
            except Exception:
                pass

        # Hot-reload audio filter
        seek_svc = getattr(self.bot, "seek", None)
        if not seek_svc:
            try:
                from seek.service import SeekService
                seek_svc = SeekService(self.bot)
            except Exception:
                seek_svc = None
        if seek_svc and hasattr(seek_svc, "hot_reload"):
            asyncio.create_task(seek_svc.hot_reload(guild_id))

        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(guild_id))

        await self.broadcast_state(guild_id)
        return {"success": True, "name": name_clean, "preset": preset}

    async def delete_guild_preset(self, guild_id: int, name: str) -> dict:
        """Delete a custom preset from MySQL server_configs.guild_presets."""
        from cogs.presets_cog import _BUILTIN_PRESETS

        name_clean = name.strip().lower()
        if name_clean.startswith("__"):
            return {"success": False, "error": "Cannot delete internal system key"}
        if name_clean in _BUILTIN_PRESETS:
            return {"success": False, "error": "Cannot delete built-in preset"}

        cfg = await self.bot.db.get_server_config(guild_id)
        if not cfg or name_clean not in cfg.guild_presets:
            return {"success": False, "error": f"Preset '{name_clean}' not found in custom presets"}

        del cfg.guild_presets[name_clean]
        await self.bot.db.save_server_config(cfg)
        await self.broadcast_state(guild_id)

        return {"success": True, "name": name_clean}

    async def get_lyrics(self, guild_id: int) -> dict:
        """Fetch synced lyrics for currently playing track."""
        player = self.bot.get_player(guild_id)
        if not player.now_playing:
            return {"success": False, "error": "No track currently playing"}

        track = player.now_playing
        if not any(d in track.url for d in ("youtube.com", "youtu.be")) and not track.url.endswith("/song"):
            return {
                "success": False,
                "error": "Lyrics are only available for YouTube tracks",
                "title": track.title,
            }
        try:
            if self._lyrics_service is None:
                from lyrics.service import LyricsService
                self._lyrics_service = LyricsService()
            result = await self._lyrics_service.get_lyrics(track.url, self.bot.http_session)
            if not result:
                return {
                    "success": False,
                    "error": "No lyrics found for this track",
                    "title": track.title,
                }
            lines, is_auto = result
            if not lines:
                return {
                    "success": False,
                    "error": "No lyrics found for this track",
                    "title": track.title,
                }
            return {
                "success": True,
                "title": track.title,
                "uploader": track.uploader,
                "is_auto": is_auto,
                "lines": [
                    {
                        "start": line.start_sec,
                        "timestamp": line.timestamp_str,
                        "text": line.text,
                    }
                    for line in lines
                ],
            }
        except Exception as exc:
            logger.error("Dashboard get_lyrics error: %s", exc)
            return {"success": False, "error": str(exc), "title": track.title}

    # ── Gen 6.0 Domain 5: Dashboard v3 (PWA, Waveform, CQT, LUFS, Theme, Spline)

    async def get_waveform(self, guild_id: int, bins: int = 128) -> dict:
        """Feature 5.1: Return 128-bin peak waveform + Unicode micro-waveform for current track."""
        from dashboard.audio_visuals import (
            extract_waveform_peaks,
            render_unicode_waveform,
            synthesize_deterministic_waveform,
        )
        player = self.bot.get_player(guild_id)
        track = player.now_playing
        if not track:
            return {
                "success": True,
                "peaks": [0.1] * bins,
                "unicode": render_unicode_waveform([0.1] * bins, width=24),
                "duration": 0,
                "progress": 0.0,
            }
        peaks = getattr(track, "waveform_peaks", None)
        if not isinstance(peaks, list) or len(peaks) != bins:
            src = track.stream_url_cache or track.url or track.title
            if src.startswith(("http://", "https://")) and track.stream_url_cache:
                peaks = await extract_waveform_peaks(
                    track.stream_url_cache,
                    bins=bins,
                    duration_hint=float(track.duration or 0),
                    http_headers=getattr(track, "http_headers", None),
                )
            else:
                peaks = synthesize_deterministic_waveform(f"{track.title}|{track.url}", bins=bins)
            track.waveform_peaks = peaks

        progress = player.progress_fraction()
        return {
            "success": True,
            "title": track.title,
            "duration": track.duration,
            "progress": round(progress, 4),
            "peaks": peaks,
            "unicode": render_unicode_waveform(peaks, progress=progress, width=24),
        }

    def get_telemetry(self, guild_id: int) -> dict:
        """Features 5.7 & 5.10: Live CQT musical spectrum + ITU-R BS.1770 LUFS + Lissajous XY."""
        from dashboard.audio_visuals import cqt_bin_labels
        players_map = getattr(self.bot, "_players", None)
        player = players_map.get(guild_id) if isinstance(players_map, dict) else self.bot.get_player(guild_id)
        dsp = getattr(player, "dsp", None) if player is not None else None
        lufs = (
            dict(dsp.last_lufs)
            if (dsp is not None and isinstance(getattr(dsp, "last_lufs", None), dict))
            else {"momentary": -70.0, "short_term": -70.0, "integrated": -70.0, "lissajous": []}
        )
        cqt = (
            list(dsp.last_cqt)
            if (dsp is not None and isinstance(getattr(dsp, "last_cqt", None), list))
            else [0.0] * 36
        )
        return {
            "success": True,
            "guild_id": str(guild_id),
            "cqt": cqt,
            "cqt_labels": cqt_bin_labels(len(cqt) or 36),
            "lufs": lufs,
            "phase_corr": float(getattr(dsp, "last_phase_corr", 1.0)) if dsp is not None else 1.0,
        }

    async def get_embed_theme(self, guild_id: int) -> dict:
        """Feature 5.6: Load custom visual embed theme from MySQL server_configs."""
        default_theme = {
            "layout": "classic",
            "accent_hex": "#7c5cbf",
            "show_waveform": True,
            "show_thumbnail": True,
            "footer_text": "Music Bot V3 · Now Playing",
        }
        try:
            cfg = await self.bot.db.get_server_config(guild_id)
            if cfg:
                raw_layout = cfg.embed_theme.value if hasattr(cfg.embed_theme, "value") else str(cfg.embed_theme or "classic")
                default_theme["layout"] = raw_layout
                stored = (cfg.guild_presets or {}).get("__embed_theme__")
                if isinstance(stored, dict):
                    default_theme.update(stored)
        except Exception as exc:
            logger.debug("get_embed_theme fallback: %s", exc)
        return {"success": True, "theme": default_theme}

    async def save_embed_theme(self, guild_id: int, theme_cfg: dict) -> dict:
        """Feature 5.6: Persist visual embed theme directly to MySQL server_configs."""
        from models.enums import EmbedTheme

        layout = str(theme_cfg.get("layout") or "classic").lower()
        if layout not in ("classic", "spotify", "minimal", "glass"):
            layout = "classic"
        accent_hex = str(theme_cfg.get("accent_hex") or "#7c5cbf").strip()
        if not (accent_hex.startswith("#") and len(accent_hex) == 7):
            accent_hex = "#7c5cbf"

        cleaned = {
            "layout": layout,
            "accent_hex": accent_hex,
            "show_waveform": bool(theme_cfg.get("show_waveform", True)),
            "show_thumbnail": bool(theme_cfg.get("show_thumbnail", True)),
            "footer_text": str(theme_cfg.get("footer_text") or "Music Bot V3 · Now Playing")[:80],
        }

        cfg = await self.bot.db.get_server_config(guild_id)
        if cfg:
            # Map extended UI layouts (e.g. 'glass') cleanly to supported EmbedTheme enum values
            try:
                cfg.embed_theme = EmbedTheme(layout)
            except ValueError:
                cfg.embed_theme = EmbedTheme.CLASSIC
            if not isinstance(cfg.guild_presets, dict):
                cfg.guild_presets = {}
            cfg.guild_presets["__embed_theme__"] = cleaned
            await self.bot.db.save_server_config(cfg)

        player = self.bot.get_player(guild_id)
        player.embed_theme = layout
        player.custom_embed_theme = cleaned
        await self.broadcast_state(guild_id)
        return {"success": True, "theme": cleaned}

    def get_automation(self, guild_id: int) -> dict:
        """Feature 5.8: Get guild Catmull-Rom spline automation curves + sampled preview."""
        from dashboard.audio_visuals import sample_automation_curve
        store = self.get_automation_store(guild_id)
        return {
            "success": True,
            "automation": store.to_dict(),
            "sampled": {
                "volume": sample_automation_curve(store.volume, num_samples=32),
                "pan": sample_automation_curve(store.pan, num_samples=32),
                "filter": sample_automation_curve(store.filter_cutoff, num_samples=32),
            },
        }

    async def save_automation(self, guild_id: int, payload: dict) -> dict:
        """Feature 5.8: Save Catmull-Rom spline curves and optionally apply at current progress."""
        store = self.get_automation_store(guild_id)
        if "enabled" in payload:
            store.enabled = bool(payload["enabled"])
        for lane in ("volume", "pan", "filter"):
            pts = payload.get(lane)
            if isinstance(pts, list) and len(pts) >= 2:
                store.set_lane(lane, pts)

        evaluated = None
        if store.enabled:
            player = self.bot.get_player(guild_id)
            evaluated = store.evaluate_at(player.progress_fraction())
            await self.set_volume(guild_id, evaluated["volume"])

        await self.broadcast_state(guild_id)
        res = self.get_automation(guild_id)
        if evaluated is not None:
            res["evaluated"] = evaluated
        return res
