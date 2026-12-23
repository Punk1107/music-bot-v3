# -*- coding: utf-8 -*-
"""
governance/policies.py — Curfews (4.2), Aho-Corasick Blacklist (4.6), Metered Quotas (4.7),
WDRR Fair Airtime Policing (4.9), and Emergency Panic Killswitch (4.10).

Zero third-party dependencies — pure Python stdlib.
"""

from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional, Sequence


# ── 4.2 Time-Based Channel Curfews & Quiet Hours ──────────────────────────────

@dataclass
class CurfewPolicy:
    """Overnight-safe Quiet Hours policy (e.g. 23:00–07:00 UTC)."""

    enabled: bool = False
    start_hour: int = 23
    end_hour: int = 7
    max_volume: float = 0.35          # 35% cap during Quiet Hours
    restrict_heavy_dsp: bool = True   # Disallow bassboost/party effects during curfew

    def is_active_at(self, dt: Optional[datetime] = None) -> bool:
        if not self.enabled:
            return False
        now = dt or datetime.now(timezone.utc)
        h = now.hour
        if self.start_hour <= self.end_hour:
            return self.start_hour <= h < self.end_hour
        # Overnight wrap (e.g. 23:00 -> 07:00)
        return h >= self.start_hour or h < self.end_hour

    def clamp_volume(self, requested_vol: float, dt: Optional[datetime] = None) -> float:
        if self.is_active_at(dt):
            return min(float(requested_vol), self.max_volume)
        return float(requested_vol)


# ── 4.6 Banned Song & Artist Aho-Corasick / Regex Blacklist ───────────────────

class _ACNode:
    __slots__ = ("children", "fail", "outputs")

    def __init__(self) -> None:
        self.children: dict[str, "_ACNode"] = {}
        self.fail: Optional["_ACNode"] = None
        self.outputs: list[str] = []


class AhoCorasickBlacklist:
    """
    Linear-time O(n) pre-download pattern rejection via compiled Aho-Corasick automaton
    (with optional compiled regex patterns for advanced rules).
    """

    def __init__(self) -> None:
        self._literals: list[str] = []
        self._regexes: list[tuple[str, re.Pattern[str]]] = []
        self._root: _ACNode = _ACNode()
        self._dirty: bool = False

    def add_pattern(self, pattern: str, *, is_regex: bool = False) -> bool:
        cleaned = (pattern or "").strip()
        if not cleaned:
            return False
        if is_regex:
            # ReDoS guard: reject overly long patterns or nested quantifiers like (a+)+
            if len(cleaned) > 200 or re.search(r"\([^)]*[+*?][^)]*\)[+*?{]", cleaned):
                return False
            try:
                comp = re.compile(cleaned, re.IGNORECASE)
            except re.error:
                return False
            if not any(raw == cleaned for raw, _ in self._regexes):
                self._regexes.append((cleaned, comp))
            return True
        low = cleaned.lower()
        if low not in self._literals:
            self._literals.append(low)
            self._dirty = True
        return True

    def remove_pattern(self, pattern: str) -> bool:
        low = (pattern or "").strip().lower()
        removed = False
        if low in self._literals:
            self._literals.remove(low)
            self._dirty = True
            removed = True
        before = len(self._regexes)
        self._regexes = [(r, c) for r, c in self._regexes if r.lower() != low]
        if len(self._regexes) < before:
            removed = True
        return removed

    def list_patterns(self) -> list[str]:
        return list(self._literals) + [f"re:{r}" for r, _ in self._regexes]

    def _compile(self) -> None:
        root = _ACNode()
        for pat in self._literals:
            node = root
            for ch in pat:
                if ch not in node.children:
                    node.children[ch] = _ACNode()
                node = node.children[ch]
            node.outputs.append(pat)

        # BFS failure link construction
        q: deque[_ACNode] = deque()
        for child in root.children.values():
            child.fail = root
            q.append(child)
        while q:
            cur = q.popleft()
            for ch, nxt in cur.children.items():
                f = cur.fail
                while f is not None and ch not in f.children:
                    f = f.fail
                nxt.fail = f.children[ch] if (f is not None and ch in f.children) else root
                if nxt.fail and nxt.fail.outputs:
                    nxt.outputs.extend(nxt.fail.outputs)
                q.append(nxt)
        self._root = root
        self._dirty = False

    def match(self, text: str) -> Optional[str]:
        """Scan `text` in linear O(n) time. Returns first matched banned pattern or None."""
        if not text:
            return None
        if self._dirty:
            self._compile()

        low = text.lower()
        if self._literals:
            node = self._root
            for ch in low:
                while node is not self._root and ch not in node.children:
                    node = node.fail or self._root
                if ch in node.children:
                    node = node.children[ch]
                if node.outputs:
                    return node.outputs[0]

        capped_text = text[:4096]
        for raw, comp in self._regexes:
            if comp.search(capped_text):
                return f"re:{raw}"
        return None


# ── 4.7 Metered Network Data Quotas & Automatic Bitrate Throttling ────────────

@dataclass
class NetworkDataQuota:
    """Monthly egress byte accounting triggering Opus bitrate reduction at ≥ 85% quota."""

    monthly_limit_bytes: int = 0          # 0 = unlimited
    used_bytes: int = 0
    month_key: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m"))
    throttle_ratio: float = 0.85
    _last_roll_check: float = field(default=0.0, repr=False)

    def _roll_month_if_needed(self) -> None:
        now_m = time.monotonic()
        if (now_m - self._last_roll_check) < 60.0 and self._last_roll_check > 0.0:
            return
        self._last_roll_check = now_m
        cur = datetime.now(timezone.utc).strftime("%Y-%m")
        if cur != self.month_key:
            self.month_key = cur
            self.used_bytes = 0

    def record_egress(self, num_bytes: int) -> None:
        self._roll_month_if_needed()
        self.used_bytes += max(0, int(num_bytes))

    @property
    def usage_fraction(self) -> float:
        self._roll_month_if_needed()
        if self.monthly_limit_bytes <= 0:
            return 0.0
        return self.used_bytes / float(self.monthly_limit_bytes)

    def recommended_opus_kbps(self, base_kbps: int = 96) -> int:
        """Throttle Opus bitrate smoothly when monthly egress hits ≥ 85% of quota."""
        if self.monthly_limit_bytes <= 0:
            return base_kbps
        frac = self.usage_fraction
        if frac >= 1.0:
            return min(base_kbps, 32)
        if frac >= self.throttle_ratio:
            return min(base_kbps, 48)
        return base_kbps


# ── 4.9 Weighted Deficit Round-Robin (WDRR) Fair Airtime Policing ─────────────

class WDRRScheduler:
    """
    Weighted Deficit Round-Robin (WDRR) fair airtime scheduler:
      - Assigns each listener an airtime quantum Q_u (default 240s per round).
      - Tracks deficit D_u <- D_u + Q_u.
      - Playable(u, track) <=> duration(track) <= D_u.
    Prevents 20-minute tracks from hogging airtime over 3-minute songs.
    """

    def __init__(self, default_quantum_sec: float = 240.0) -> None:
        self.default_quantum_sec = max(30.0, float(default_quantum_sec))
        self._deficits: dict[int, float] = defaultdict(float)
        self._weights: dict[int, float] = defaultdict(lambda: 1.0)
        self._last_user_id: Optional[int] = None

    def set_weight(self, user_id: int, weight: float) -> None:
        self._weights[int(user_id)] = max(0.25, min(4.0, float(weight)))

    def select_next_index(self, queue: Sequence[Any]) -> Optional[int]:
        """
        Select the index of the next playable track in `queue` using WDRR airtime policing.
        Deducts track duration from the winning user's deficit D_u.
        """
        if not queue:
            return None

        # Group indices by user in queue order
        user_order: list[int] = []
        user_tracks: dict[int, list[int]] = defaultdict(list)
        for idx, tr in enumerate(queue):
            uid = int(getattr(tr, "requested_by_id", None) or 0)
            if uid not in user_tracks:
                user_order.append(uid)
            user_tracks[uid].append(idx)

        # Rotate user_order so the user who played last goes to the back
        if self._last_user_id in user_order and len(user_order) > 1:
            pos = user_order.index(self._last_user_id)
            user_order = user_order[pos + 1 :] + user_order[: pos + 1]

        # Run WDRR rounds: credit every active user once per round to avoid mid-round bias
        for _round in range(25):
            for uid in user_order:
                self._deficits[uid] += self.default_quantum_sec * self._weights[uid]
            for uid in user_order:
                head_idx = user_tracks[uid][0]
                dur = float(getattr(queue[head_idx], "duration", 0) or 180.0)
                if dur <= self._deficits[uid]:
                    self._deficits[uid] -= dur
                    self._last_user_id = uid
                    if len(self._deficits) > 1024:
                        for stale_u in list(self._deficits.keys())[:256]:
                            if stale_u not in user_tracks:
                                self._deficits.pop(stale_u, None)
                    return head_idx

        # Safety fallback for ultra-long (>100 min) tracks — deduct duration & cap inflated deficits
        chosen_uid = user_order[0]
        head_idx = user_tracks[chosen_uid][0]
        dur = float(getattr(queue[head_idx], "duration", 0) or 180.0)
        cap = self.default_quantum_sec * 4.0
        for uid in user_order:
            if uid == chosen_uid:
                self._deficits[uid] = max(0.0, min(cap, self._deficits[uid] - dur))
            else:
                self._deficits[uid] = min(cap, self._deficits[uid])
        self._last_user_id = chosen_uid
        return head_idx

    def reset(self) -> None:
        self._deficits.clear()
        self._last_user_id = None


# ── 4.10 Emergency Panic Killswitch & Safe-Mode Recovery ──────────────────────

@dataclass
class PanicSnapshot:
    backup_id: str
    created_at: float
    actor_id: int
    reason: str
    now_playing: Optional[Any] = None
    queue: list[Any] = field(default_factory=list)


class PanicManager:
    """Instant < 50 ms killswitch saving `panic_backup_<ts>` for one-click restoration."""

    def __init__(self) -> None:
        self.safe_mode: bool = False
        self.last_snapshot: Optional[PanicSnapshot] = None

    def trigger(self, player: Any, actor_id: int, reason: str = "Emergency panic") -> PanicSnapshot:
        ts = int(time.time())
        snap = PanicSnapshot(
            backup_id=f"panic_backup_{ts}",
            created_at=time.monotonic(),
            actor_id=int(actor_id),
            reason=reason,
            now_playing=getattr(player, "now_playing", None),
            queue=list(getattr(player, "queue", [])),
        )
        self.last_snapshot = snap
        self.safe_mode = True
        player.panic_frozen = True
        return snap

    def restore(self, player: Any) -> Optional[PanicSnapshot]:
        self.safe_mode = False
        player.panic_frozen = False
        snap = self.last_snapshot
        if snap is None:
            return None
        restored = ([snap.now_playing] if snap.now_playing else []) + list(snap.queue)
        if restored:
            player._queue.clear()
            player._queue.extend(restored)
            player._queue_dirty = True
        self.last_snapshot = None
        return snap


__all__ = [
    "AhoCorasickBlacklist",
    "CurfewPolicy",
    "NetworkDataQuota",
    "PanicManager",
    "PanicSnapshot",
    "WDRRScheduler",
]
