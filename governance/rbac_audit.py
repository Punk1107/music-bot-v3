# -*- coding: utf-8 -*-
"""
governance/rbac_audit.py — Granular 64-Bit Bitwise RBAC Matrix (4.3) &
Immutable Cryptographic Merkle Hash-Chained Audit Log (4.4, 4.8).

Zero third-party dependencies — pure Python `enum.IntFlag` + `hashlib.sha256`.
"""

from __future__ import annotations

import hashlib
import json
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import IntFlag
from typing import Any, Optional, Sequence


# ── 4.3 Granular 64-Bit Bitwise RBAC Matrix ───────────────────────────────────

class Capability(IntFlag):
    """64-bit capability bitmask flags for granular per-role music permissions."""

    NONE             = 0
    PLAY             = 1 << 0
    SKIP             = 1 << 1
    VOLUME           = 1 << 2
    DSP              = 1 << 3
    QUEUE_MANAGE     = 1 << 4
    PLAYLIST_MANAGE  = 1 << 5
    QUIZ_HOST        = 1 << 6
    RADIO_BROADCAST  = 1 << 7
    BLACKLIST_BYPASS = 1 << 8
    CURFEW_BYPASS    = 1 << 9
    PANIC            = 1 << 10
    AUDIT_VIEW       = 1 << 11
    RBAC_ADMIN       = 1 << 12
    MULTIZONE        = 1 << 13
    STAGE_MANAGE     = 1 << 14

    ALL_STANDARD = PLAY | SKIP | VOLUME | DSP | QUEUE_MANAGE | PLAYLIST_MANAGE | QUIZ_HOST
    ALL_ADMIN    = (1 << 15) - 1


CAPABILITY_NAMES: dict[str, Capability] = {
    c.name.lower(): c for c in Capability if c.name and c != Capability.NONE
}


class RBACMatrix:
    """
    Per-guild 64-bit bitwise RBAC matrix resolved in O(R) time:
        M_effective(u) = (⋁_{r ∈ Roles(u)} A_r) ∧ ¬(⋁_{r ∈ Roles(u)} D_r)
    Explicit deny bits always override allow bits across overlapping roles.
    """

    def __init__(self) -> None:
        # role_id -> (allow_mask_64, deny_mask_64)
        self._roles: dict[int, tuple[int, int]] = {}

    def set_role_masks(self, role_id: int, allow_mask: int, deny_mask: int = 0) -> None:
        self._roles[int(role_id)] = (int(allow_mask) & ((1 << 64) - 1), int(deny_mask) & ((1 << 64) - 1))

    def grant(self, role_id: int, cap: Capability) -> tuple[int, int]:
        a, d = self._roles.get(int(role_id), (0, 0))
        a |= int(cap)
        d &= ~int(cap)
        self._roles[int(role_id)] = (a, d)
        return (a, d)

    def deny(self, role_id: int, cap: Capability) -> tuple[int, int]:
        a, d = self._roles.get(int(role_id), (0, 0))
        d |= int(cap)
        a &= ~int(cap)
        self._roles[int(role_id)] = (a, d)
        return (a, d)

    def clear_role(self, role_id: int) -> None:
        self._roles.pop(int(role_id), None)

    def effective_mask(self, role_ids: Sequence[int]) -> int:
        """Compute M_effective(u) = (OR A_r) & ~(OR D_r) in O(R) bitwise operations."""
        allow_or = 0
        deny_or = 0
        for rid in role_ids:
            pair = self._roles.get(int(rid))
            if pair:
                allow_or |= pair[0]
                deny_or |= pair[1]
        return allow_or & (~deny_or)

    def has_capability(self, role_ids: Sequence[int], cap: Capability, *, is_admin: bool = False) -> bool:
        if is_admin:
            return True
        if not self._roles:
            return True  # Default open when guild has not configured custom RBAC
        mask = self.effective_mask(role_ids)
        req = int(cap)
        return (mask & req) == req

    def dump(self) -> dict[int, tuple[int, int]]:
        return dict(self._roles)


# ── 4.4 & 4.8 Immutable Security Audit Log with SHA-256 Merkle Hash Chain ────

GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    timestamp: str
    actor_id: int
    action: str
    entity: str
    payload_json: str
    prev_hash: str
    record_hash: str


def compute_merkle_hash(prev_hash: str, timestamp: str, actor_id: int, payload_json: str) -> str:
    """
    Cryptographic SHA-256 Merkle chain link:
        H_n = SHA256(H_{n-1} || timestamp_n || actor_n || payload_n)
    """
    raw = f"{prev_hash}|{timestamp}|{actor_id}|{payload_json}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class MerkleAuditLog:
    """Append-only in-memory + DB-backed tamper-evident security audit log."""

    def __init__(self, max_memory: int = 500) -> None:
        self.max_memory = max(1, int(max_memory))
        self._records: deque[AuditRecord] = deque(maxlen=self.max_memory)
        self._next_seq: int = 1

    @property
    def tip_hash(self) -> str:
        return self._records[-1].record_hash if self._records else GENESIS_HASH

    @property
    def count(self) -> int:
        return len(self._records)

    def append(
        self,
        actor_id: int,
        action: str,
        entity: str,
        diff: Optional[dict[str, Any]] = None,
        *,
        timestamp: Optional[str] = None,
    ) -> AuditRecord:
        ts = timestamp or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        payload_obj = {"action": action, "entity": entity, "diff": diff or {}}
        payload_json = json.dumps(payload_obj, sort_keys=True, ensure_ascii=False)
        prev = self.tip_hash
        rec_hash = compute_merkle_hash(prev, ts, int(actor_id), payload_json)
        rec = AuditRecord(
            seq=self._next_seq,
            timestamp=ts,
            actor_id=int(actor_id),
            action=action,
            entity=entity,
            payload_json=payload_json,
            prev_hash=prev,
            record_hash=rec_hash,
        )
        self._next_seq += 1
        self._records.append(rec)
        return rec

    def recent(self, limit: int = 10) -> list[AuditRecord]:
        if limit <= 0:
            return []
        recs = list(self._records)
        return list(reversed(recs[-limit:]))

    @staticmethod
    def verify_records(records: Sequence[AuditRecord]) -> tuple[bool, Optional[int]]:
        """
        Verify cryptographic integrity across an ordered sequence of AuditRecords.
        Returns (is_valid, first_tampered_seq_or_None).
        """
        if not records:
            return True, None
        if records[0].seq == 1 and records[0].prev_hash != GENESIS_HASH:
            return False, records[0].seq
        expected_prev = records[0].prev_hash
        for rec in records:
            if rec.prev_hash != expected_prev:
                return False, rec.seq
            recomputed = compute_merkle_hash(rec.prev_hash, rec.timestamp, rec.actor_id, rec.payload_json)
            if recomputed != rec.record_hash:
                return False, rec.seq
            expected_prev = rec.record_hash
        return True, None

    def verify_chain(self) -> tuple[bool, Optional[int]]:
        return self.verify_records(tuple(self._records))


__all__ = [
    "AuditRecord",
    "CAPABILITY_NAMES",
    "Capability",
    "GENESIS_HASH",
    "MerkleAuditLog",
    "RBACMatrix",
    "compute_merkle_hash",
]
