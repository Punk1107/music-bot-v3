# -*- coding: utf-8 -*-
"""
governance/__init__.py — Gen 6.0 Domain 4 GovernanceHub Coordinator.

Manages per-guild Multi-Zone Audio (4.1), Curfews (4.2), 64-bit RBAC (4.3),
Merkle Security Audit Log (4.4 + 4.8), Smart Follow-Me (4.5), Aho-Corasick
Blacklist (4.6), Metered Quotas (4.7), WDRR Fair Airtime (4.9), Panic Killswitch (4.10),
and Stage Channel Manager (4.11).
"""

from __future__ import annotations

from typing import Any, Optional

from governance.policies import (
    AhoCorasickBlacklist,
    CurfewPolicy,
    NetworkDataQuota,
    PanicManager,
    WDRRScheduler,
)
from governance.rbac_audit import Capability, MerkleAuditLog, RBACMatrix
from governance.voice_ops import (
    MultiZoneFanoutHub,
    SmartFollowMeTracker,
    StageChannelManager,
)


class GuildGovernanceState:
    """Consolidated per-guild governance, RBAC, audit, and policy state."""

    def __init__(self, guild_id: int) -> None:
        self.guild_id = guild_id
        self.rbac = RBACMatrix()
        self.audit = MerkleAuditLog()
        self.curfew = CurfewPolicy()
        self.blacklist = AhoCorasickBlacklist()
        self.quota = NetworkDataQuota()
        self.wdrr = WDRRScheduler()
        self.panic = PanicManager()
        self.multizone = MultiZoneFanoutHub()
        self.follow_me = SmartFollowMeTracker()
        self.stage = StageChannelManager()


class GovernanceHub:
    """Bot-wide manager for Domain 4 Server Governance & RBAC."""

    def __init__(self, bot: Optional[Any] = None) -> None:
        self.bot = bot
        self._guilds: dict[int, GuildGovernanceState] = {}

    def get_guild(self, guild_id: int) -> GuildGovernanceState:
        if guild_id not in self._guilds:
            self._guilds[guild_id] = GuildGovernanceState(guild_id)
        return self._guilds[guild_id]

    def remove_guild(self, guild_id: int) -> None:
        """Drop per-guild governance, RBAC, and audit memory when leaving a server."""
        self._guilds.pop(guild_id, None)

    async def record_audit(
        self,
        guild_id: int,
        actor_id: int,
        action: str,
        entity: str,
        diff: Optional[dict[str, Any]] = None,
    ):
        st = self.get_guild(guild_id)
        rec = st.audit.append(actor_id, action, entity, diff)
        db = getattr(self.bot, "db", None)
        if db is not None and hasattr(db, "append_audit_log"):
            try:
                await db.append_audit_log(guild_id, rec)
            except Exception:
                pass
        return rec


__all__ = [
    "Capability",
    "GovernanceHub",
    "GuildGovernanceState",
]
