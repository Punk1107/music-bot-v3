# -*- coding: utf-8 -*-
"""
party/__init__.py — Gen 6.0 Domain 3 PartyHub Coordinator.

Manages per-guild Aux FSM (3.1), Soundboard PCM Overlays (3.3), Quadratic & Schulze
Voting Polls (3.4, 3.10), Live Broadcast Streams (3.5), Crowd Hype Meter (3.11),
and Mystery DJ Blind Queue Mode (3.12).
"""

from __future__ import annotations

from typing import Any, Optional

from party.audio_fx import GuildBroadcaster, SoundboardOverlayQueue
from party.modes import CrowdHypeMeter, MysteryDJState, PassTheAuxFSM
from party.voting import QuadraticVotingPoll, SchulzePoll


class GuildPartyState:
    """Consolidated per-guild party & social gamification state."""

    def __init__(self, guild_id: int) -> None:
        self.guild_id = guild_id
        self.aux = PassTheAuxFSM()
        self.soundboard = SoundboardOverlayQueue()
        self.broadcaster = GuildBroadcaster(guild_id)
        self.hype = CrowdHypeMeter()
        self.mystery = MysteryDJState()
        self.quadratic_poll: Optional[QuadraticVotingPoll] = None
        self.schulze_poll: Optional[SchulzePoll] = None


class PartyHub:
    """Bot-wide manager for Domain 3 Party Modes & Social Features."""

    def __init__(self, bot: Optional[Any] = None) -> None:
        self.bot = bot
        self._guilds: dict[int, GuildPartyState] = {}

    def get_guild(self, guild_id: int) -> GuildPartyState:
        if guild_id not in self._guilds:
            self._guilds[guild_id] = GuildPartyState(guild_id)
        return self._guilds[guild_id]

    def remove_guild(self, guild_id: int) -> None:
        """Stop active broadcaster and drop per-guild party state when leaving a server."""
        st = self._guilds.pop(guild_id, None)
        if st is not None:
            try:
                st.broadcaster.stop()
            except Exception:
                pass


__all__ = [
    "GuildPartyState",
    "PartyHub",
]
