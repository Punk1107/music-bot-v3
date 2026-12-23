# -*- coding: utf-8 -*-
"""
dsp/voice_ducker.py — Smart Voice Ducking & DJ Auto-Talkover Coordinator (Feature 1.2).

Tracks per-guild authorized DJ speaking state using:
  1. Non-invasive voice gateway OP 5 (SPEAKING) hook when available on VoiceClient.ws
  2. Discord `on_voice_state_update` fallback (detects DJ mic unmute/mute transitions)
  3. Manual `/dsp ducking talkover:True` toggle with optional auto-release safety timeout

Drives `PsychoacousticPCMTransformer`'s exponential attack/release envelope
(τ_a = 250 ms → 20% gain, τ_r = 1200 ms → 100% gain) with zero FFmpeg restart.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from typing import TYPE_CHECKING, Optional

import discord

if TYPE_CHECKING:
    from main import MusicBot

logger = logging.getLogger(__name__)


class VoiceDucker:
    """Per-guild coordinator for DJ Auto-Talkover & Voice Ducking (Feature 1.2)."""

    def __init__(self, bot: "MusicBot") -> None:
        self.bot = bot
        # guild_id -> set of actively speaking authorized DJ user IDs
        self._speaking_djs: dict[int, set[int]] = {}
        # guild_id -> monotonic expiry timestamp for manual talkover trigger
        self._manual_talkover_until: dict[int, float] = {}
        # (guild_id, user_id) -> monotonic generation counter to prevent out-of-order DB auth races
        self._speaking_gen: dict[tuple[int, int], int] = {}
        # (guild_id, user_id) -> (is_dj, monotonic_expires_at) 30s auth cache
        self._dj_auth_cache: dict[tuple[int, int], tuple[bool, float]] = {}
        # Track background speaking auth tasks so Python 3.12+ GC never cancels them mid-flight
        self._bg_tasks: set[asyncio.Task] = set()

    def is_speaking(self, guild_id: int) -> bool:
        """Strictly read-only check (safe to call from 20ms audio thread without cross-thread mutation)."""
        if self._manual_talkover_until.get(guild_id, 0.0) > time.monotonic():
            return True
        return bool(self._speaking_djs.get(guild_id))

    def set_manual_talkover(self, guild_id: int, active: bool, duration_seconds: float = 15.0) -> None:
        """Trigger or release manual DJ talkover ducking."""
        if active:
            self._manual_talkover_until[guild_id] = time.monotonic() + max(1.0, float(duration_seconds))
        else:
            self._manual_talkover_until.pop(guild_id, None)

    def clear_guild(self, guild_id: int) -> None:
        """Clear speaking state when bot stops or leaves a guild."""
        self._speaking_djs.pop(guild_id, None)
        self._manual_talkover_until.pop(guild_id, None)
        for key in list(self._speaking_gen.keys()):
            if key[0] == guild_id:
                self._speaking_gen[key] = self._speaking_gen.get(key, 0) + 1
        if len(self._speaking_gen) > 2048:
            for stale_k in list(self._speaking_gen.keys())[:512]:
                self._speaking_gen.pop(stale_k, None)
        for key in [k for k in self._dj_auth_cache if k[0] == guild_id]:
            self._dj_auth_cache.pop(key, None)

    async def _is_authorized_dj(self, member: discord.Member) -> bool:
        if member.bot:
            return False
        perms = getattr(member, "guild_permissions", None)
        if perms and getattr(perms, "administrator", False):
            return True
        cache_key = (member.guild.id, member.id)
        now = time.monotonic()
        cached = self._dj_auth_cache.get(cache_key)
        if cached is not None and cached[1] > now:
            return cached[0]
        try:
            cfg = await self.bot.db.get_server_config(member.guild.id)
            dj_role_id = getattr(cfg, "dj_role_id", None)
            if not dj_role_id:
                res = True
            else:
                res = any(r.id == dj_role_id for r in getattr(member, "roles", []))
        except Exception:
            res = True
        if len(self._dj_auth_cache) >= 2048:
            self._dj_auth_cache.pop(next(iter(self._dj_auth_cache)), None)
        self._dj_auth_cache[cache_key] = (res, now + 30.0)
        return res

    def set_user_speaking(self, guild_id: int, user_id: int, speaking: bool) -> None:
        """Directly update speaking bitflag for a verified DJ user."""
        bucket = self._speaking_djs.setdefault(guild_id, set())
        if speaking:
            bucket.add(user_id)
        else:
            bucket.discard(user_id)
            key = (guild_id, user_id)
            self._speaking_gen[key] = self._speaking_gen.get(key, 0) + 1

    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        """
        Monitor voice state changes in the bot's voice channel.
        Removes speaking state when a DJ mutes/leaves, and supports mic-unmute ducking
        when the guild has enabled `player.dsp.voice_ducking`.
        """
        if self.bot.user and member.id == self.bot.user.id:
            if after.channel is None or before.channel != after.channel:
                self.clear_guild(member.guild.id)
            return
        if member.bot:
            return
        guild = member.guild
        vc = guild.voice_client
        if not vc or not vc.channel:
            self.clear_guild(guild.id)
            return

        player = self.bot.get_player(guild.id)
        if not getattr(player, "dsp", None) or not player.dsp.voice_ducking:
            self._speaking_djs.pop(guild.id, None)
            return

        # Left bot's voice channel or muted -> stop ducking for this user
        vc_ch_id = getattr(vc.channel, "id", None)
        in_bot_channel = bool(after.channel and after.channel.id == vc_ch_id)
        is_muted = after.self_mute or after.mute or after.suppress
        if not in_bot_channel or is_muted:
            self.set_user_speaking(guild.id, member.id, False)
            return

        # Hook voice gateway speaking packets if supported
        self.attach_voice_client_hook(guild.id, vc)

        # If DJ just unmuted from muted state, engage bounded talkover pulse
        # so silence after unmute can never leave music permanently ducked.
        was_muted = before.self_mute or before.mute or before.suppress
        if was_muted and not is_muted:
            if await self._is_authorized_dj(member):
                self.set_manual_talkover(guild.id, True, duration_seconds=6.0)

    def attach_voice_client_hook(self, guild_id: int, vc: Optional[discord.VoiceProtocol]) -> None:
        """
        Attach a non-invasive listener to `vc.ws.received_message` to observe
        Discord Voice Gateway OP 5 (SPEAKING) bitflags in real time.
        Safe no-op if the underlying discord.py voice client doesn't expose `ws`.
        """
        ws = getattr(vc, "ws", None)
        if ws is None or getattr(ws, "_voice_ducker_hooked", False):
            return
        orig_received = getattr(ws, "received_message", None)
        if not callable(orig_received):
            return

        ducker = self

        async def _wrapped_received(msg: dict) -> None:
            try:
                # Discord Voice Gateway Opcode 5 = SPEAKING {user_id, ssrc, speaking: bitflag}
                if isinstance(msg, dict) and msg.get("op") == 5:
                    data = msg.get("d") or {}
                    raw_uid = data.get("user_id")
                    speaking_flag = bool(data.get("speaking", 0))
                    if raw_uid is not None:
                        uid = int(raw_uid)
                        guild = ducker.bot.get_guild(guild_id)
                        player = ducker.bot.get_player(guild_id)
                        if guild and getattr(player, "dsp", None) and player.dsp.voice_ducking:
                            member = guild.get_member(uid)
                            if member and not member.bot:
                                key = (guild_id, uid)
                                gen = ducker._speaking_gen.get(key, 0) + 1
                                ducker._speaking_gen[key] = gen
                                if not speaking_flag:
                                    ducker.set_user_speaking(guild_id, uid, False)
                                else:
                                    t = asyncio.create_task(
                                        ducker._handle_speaking_packet(guild_id, member, True, gen)
                                    )
                                    ducker._bg_tasks.add(t)
                                    t.add_done_callback(ducker._bg_tasks.discard)
            except Exception:
                pass
            res = orig_received(msg)
            if inspect.isawaitable(res):
                await res

        try:
            ws.received_message = _wrapped_received  # type: ignore[method-assign]
            setattr(ws, "_voice_ducker_hooked", True)
        except Exception:
            pass

    async def _handle_speaking_packet(
        self,
        guild_id: int,
        member: discord.Member,
        speaking: bool,
        expected_gen: Optional[int] = None,
    ) -> None:
        is_dj = await self._is_authorized_dj(member) if speaking else False
        # Abort if a newer speaking=0 packet arrived while awaiting DB auth
        if expected_gen is not None and self._speaking_gen.get((guild_id, member.id)) != expected_gen:
            return
        if speaking and is_dj:
            self.set_user_speaking(guild_id, member.id, True)
        else:
            self.set_user_speaking(guild_id, member.id, False)


__all__ = ["VoiceDucker"]
