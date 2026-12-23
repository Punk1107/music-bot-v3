# -*- coding: utf-8 -*-
"""
party/modes.py — Party Turn Rotation, Crowd Hype Meter & Anonymous Mystery DJ
(Gen 6.0 Domain 3: Features 3.1, 3.11, 3.12).
"""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence


# ── 3.1 "Pass the Aux" Party Turn Rotation (Circular Priority FSM) ────────────

class PassTheAuxFSM:
    """
    Circular priority Finite-State Machine (FSM) over active voice listeners.
    States: 'IDLE' -> 'ACTIVE_TURN' -> 'HANDOFF' -> 'ACTIVE_TURN'.
    Hands off the Aux Token upon track end, manual pass, or idle timeout.
    """

    def __init__(self, turn_timeout_sec: float = 180.0) -> None:
        self.state: str = "IDLE"
        self.turn_timeout_sec: float = max(15.0, float(turn_timeout_sec))
        self._ring: deque[int] = deque()
        self._turn_started_at: float = 0.0

    @property
    def is_active(self) -> bool:
        return self.state != "IDLE" and len(self._ring) > 0

    def start(self, listener_ids: Sequence[int], turn_timeout_sec: Optional[float] = None) -> Optional[int]:
        """Initialize circular turn ring with active VC listeners and grant Aux Token."""
        unique = list(dict.fromkeys(int(uid) for uid in listener_ids if uid))
        if not unique:
            self.stop()
            return None
        if turn_timeout_sec is not None:
            self.turn_timeout_sec = max(15.0, float(turn_timeout_sec))
        self._ring = deque(unique)
        self.state = "ACTIVE_TURN"
        self._turn_started_at = time.monotonic()
        return self._ring[0]

    def stop(self) -> None:
        self._ring.clear()
        self.state = "IDLE"
        self._turn_started_at = 0.0

    def current_holder(self) -> Optional[int]:
        if not self.is_active:
            return None
        return self._ring[0]

    def can_queue(self, user_id: int) -> bool:
        """Return True if Aux Mode is off OR `user_id` currently holds the Aux Token."""
        if not self.is_active:
            return True
        self.check_timeout()
        return self._ring[0] == int(user_id)

    def advance_turn(self) -> Optional[int]:
        """Rotate Aux Token to next listener in circular priority order."""
        if not self.is_active:
            return None
        self.state = "HANDOFF"
        self._ring.rotate(-1)
        self.state = "ACTIVE_TURN"
        self._turn_started_at = time.monotonic()
        return self._ring[0]

    def sync_listeners(self, active_listener_ids: Sequence[int]) -> Optional[int]:
        """Keep circular ring synced with VC members (remove leavers, append newcomers)."""
        if not self.is_active:
            return None
        active_set = {int(uid) for uid in active_listener_ids if uid}
        if not active_set:
            self.stop()
            return None
        old_holder = self._ring[0]
        filtered = [uid for uid in self._ring if uid in active_set]
        for uid in active_listener_ids:
            uid_int = int(uid)
            if uid_int and uid_int not in filtered:
                filtered.append(uid_int)
        self._ring = deque(filtered)
        if self._ring[0] != old_holder:
            self._turn_started_at = time.monotonic()
        return self._ring[0]

    def check_timeout(self, now: Optional[float] = None) -> bool:
        """Auto-advance turn if current Aux holder exceeded idle timeout. Returns True if rotated."""
        if not self.is_active or len(self._ring) <= 1:
            return False
        t_now = time.monotonic() if now is None else now
        if t_now - self._turn_started_at >= self.turn_timeout_sec:
            self.advance_turn()
            return True
        return False

    def order(self) -> list[int]:
        return list(self._ring)


# ── 3.11 Live Crowd Hype Meter & Reaction-Velocity Vibe Tracker ───────────────

EVENT_HYPE_WEIGHTS: dict[str, float] = {
    "reaction":           6.5,
    "chat_burst":         3.5,
    "zero_skip_complete": 12.0,
    "soundboard":         4.0,
    "skip":              -10.0,
}


class CrowdHypeMeter:
    """
    Continuous exponentially decaying crowd energy tracker:
        H(t) = H(t0) · exp(-λ(t - t0)) + Σ_i w_i · I[event_i]
    """

    def __init__(self, decay_lambda: float = 0.012, peak_threshold: float = 85.0) -> None:
        self.decay_lambda = max(1e-4, float(decay_lambda))
        self.peak_threshold = float(peak_threshold)
        self._score: float = 0.0
        self._last_ts: float = time.monotonic()
        self.zero_skip_streak: int = 0
        self.certified_bangers: list[str] = []  # Track titles/URLs tagged at peak hype
        self._peak_callbacks: list[Callable[[float, Optional[str]], None]] = []

    def register_peak_callback(self, cb: Callable[[float, Optional[str]], None]) -> None:
        if cb not in self._peak_callbacks and len(self._peak_callbacks) < 32:
            self._peak_callbacks.append(cb)

    def unregister_peak_callback(self, cb: Callable[[float, Optional[str]], None]) -> None:
        try:
            self._peak_callbacks.remove(cb)
        except ValueError:
            pass

    def current_score(self, now: Optional[float] = None) -> float:
        """Evaluate H(t) with continuous exponential decay."""
        t_now = time.monotonic() if now is None else now
        dt = max(0.0, t_now - self._last_ts)
        decayed = self._score * math.exp(-self.decay_lambda * dt)
        return round(max(0.0, min(100.0, decayed)), 2)

    def record_event(
        self,
        event_kind: str,
        *,
        weight: Optional[float] = None,
        track_title: Optional[str] = None,
        now: Optional[float] = None,
    ) -> float:
        """Apply exponential decay + impulse weight and check for peak hype (H(t) > 85)."""
        t_now = time.monotonic() if now is None else now
        base = self.current_score(now=t_now)
        w = EVENT_HYPE_WEIGHTS.get(event_kind, 2.0) if weight is None else float(weight)

        if event_kind == "zero_skip_complete":
            self.zero_skip_streak += 1
            # Bonus momentum for sustained zero-skip streaks
            w += min(10.0, self.zero_skip_streak * 2.0)
        elif event_kind == "skip":
            self.zero_skip_streak = 0

        new_score = max(0.0, min(100.0, base + w))
        self._score = new_score
        self._last_ts = t_now

        if new_score > self.peak_threshold:
            if track_title and track_title not in self.certified_bangers:
                self.certified_bangers.append(track_title)
                if len(self.certified_bangers) > 50:
                    self.certified_bangers = self.certified_bangers[-50:]
            for cb in list(self._peak_callbacks):
                try:
                    cb(new_score, track_title)
                except Exception:
                    pass
        return round(new_score, 2)

    def embed_glow_color(self, now: Optional[float] = None) -> int:
        """Return dynamic Discord embed accent color matching current crowd hype tier."""
        h = self.current_score(now=now)
        if h >= self.peak_threshold:
            return 0xFF2E63  # Peak Hype Crimson Glow
        if h >= 60.0:
            return 0xFF9F1C  # High Energy Amber Glow
        if h >= 30.0:
            return 0x9B5DE5  # Vibing Purple
        return 0x5865F2      # Chill Standard Blurple

    def tier_label(self, now: Optional[float] = None) -> str:
        h = self.current_score(now=now)
        if h >= self.peak_threshold:
            return "🔥 PEAK HYPE — Certified Server Banger!"
        if h >= 60.0:
            return "⚡ High Energy Crowd"
        if h >= 30.0:
            return "🎵 Vibing"
        return "🌙 Chill"


# ── 3.12 Anonymous "Mystery DJ" Blind Queue Mode ──────────────────────────────

MYSTERY_MASK_LABEL = "🎭 Mystery DJ"


@dataclass
class MysteryDJState:
    """Masks track.requested_by across embeds, queue, and dashboard until reveal/track end."""

    enabled: bool = False
    revealed_urls: set[str] = field(default_factory=set)

    def display_requester(self, track_url: Optional[str], real_name: Optional[str]) -> str:
        if self.enabled and track_url not in self.revealed_urls:
            return MYSTERY_MASK_LABEL
        return f"@{real_name}" if real_name else "—"

    def reveal_track(self, track_url: Optional[str]) -> None:
        if track_url:
            if len(self.revealed_urls) >= 500:
                self.revealed_urls.pop()
            self.revealed_urls.add(track_url)

    def reset(self) -> None:
        self.enabled = False
        self.revealed_urls.clear()


__all__ = [
    "CrowdHypeMeter",
    "EVENT_HYPE_WEIGHTS",
    "MYSTERY_MASK_LABEL",
    "MysteryDJState",
    "PassTheAuxFSM",
]
