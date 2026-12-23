# -*- coding: utf-8 -*-
"""
governance/voice_ops.py — Multi-Zone Audio Mirroring (4.1), Smart Follow-Me Migration (4.5),
and Discord Stage Channel Auto-Speaker & Dynamic Topic Manager (4.11).
"""

from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

import discord

logger = logging.getLogger(__name__)


# ── 4.1 Multi-Zone Audio Mirroring (Shared 20ms Monotonic Clock Anchor) ───────

class MultiZoneFanoutHub:
    """
    Single-decode multi-fanout PCM replication across K guild voice zones
    synchronized to a shared 20 ms monotonic clock anchor: t_n = t_0 + 0.020 * n.
    """

    def __init__(self, max_zones: int = 16) -> None:
        self.max_zones: int = max(1, int(max_zones))
        self.active: bool = False
        self.clock_t0: float = 0.0
        self.frame_index: int = 0
        self._last_frame_mono: float = 0.0
        # zone_channel_id -> bounded deque of (frame_index, timestamp_t_n, pcm_bytes)
        self._zones: dict[int, deque[tuple[int, float, bytes]]] = {}

    def add_zone(self, channel_id: int) -> None:
        cid = int(channel_id)
        if cid not in self._zones:
            if len(self._zones) >= self.max_zones:
                return
            self._zones[cid] = deque(maxlen=50)
        if not self.active:
            self.active = True
            self.clock_t0 = time.monotonic()
            self.frame_index = 0
            self._last_frame_mono = self.clock_t0

    def remove_zone(self, channel_id: int) -> None:
        self._zones.pop(int(channel_id), None)
        if not self._zones:
            self.active = False

    def clear(self) -> None:
        self._zones.clear()
        self.active = False
        self.frame_index = 0

    @property
    def zone_ids(self) -> list[int]:
        return list(self._zones.keys())

    def replicate_frame(self, pcm_bytes: bytes) -> tuple[int, float]:
        """Replicate a single decoded 20ms PCM frame to all K zones with shared clock t_n."""
        if not self.active or not self._zones:
            return self.frame_index, 0.0
        now_m = time.monotonic()
        # Resync clock anchor if playback paused or stalled > 200ms
        if self._last_frame_mono > 0.0 and (now_m - self._last_frame_mono) > 0.200:
            self.clock_t0 = now_m
            self.frame_index = 0
        self._last_frame_mono = now_m
        n = self.frame_index
        t_n = self.clock_t0 + 0.020 * n
        self.frame_index += 1
        for q in self._zones.values():
            q.append((n, t_n, pcm_bytes))
        return n, t_n

    def pop_zone_frame(self, channel_id: int) -> Optional[tuple[int, float, bytes]]:
        q = self._zones.get(int(channel_id))
        if q:
            return q.popleft()
        return None


# ── 4.5 Auto-Dynamic Voice Channel Migration (Smart Follow-Me Hysteresis) ────

class SmartFollowMeTracker:
    """
    Hysteresis-guarded voice migration engine:
        r_mig = |V_dest ∩ V_prev| / |V_prev| ≥ 0.60 sustained for 5.0 seconds.
    """

    def __init__(self, ratio_threshold: float = 0.60, sustain_seconds: float = 5.0) -> None:
        self.enabled: bool = False
        self.ratio_threshold = float(ratio_threshold)
        self.sustain_seconds = float(sustain_seconds)
        self._prev_listeners: set[int] = set()
        self._candidate_channel_id: Optional[int] = None
        self._candidate_since: float = 0.0

    def snapshot_current_listeners(self, listener_ids: Sequence[int]) -> None:
        self._prev_listeners = {int(uid) for uid in listener_ids if uid}

    def evaluate_migration(
        self,
        current_channel_id: int,
        channel_members_map: Mapping[int, Sequence[int]],
        *,
        now: Optional[float] = None,
    ) -> Optional[int]:
        """
        Evaluate whether >= 60% of previous listeners have migrated to another channel
        and remained there for >= 5.0s. Returns destination channel_id or None.
        """
        if not self.enabled or not self._prev_listeners:
            return None
        t_now = time.monotonic() if now is None else now
        n_prev = len(self._prev_listeners)

        best_dest: Optional[int] = None
        best_ratio: float = 0.0
        for cid, members in channel_members_map.items():
            if int(cid) == int(current_channel_id):
                continue
            m_set = {int(u) for u in members if u}
            overlap = len(m_set & self._prev_listeners)
            ratio = overlap / float(n_prev)
            if ratio >= self.ratio_threshold and ratio > best_ratio:
                best_ratio = ratio
                best_dest = int(cid)

        if best_dest is None:
            self._candidate_channel_id = None
            self._candidate_since = 0.0
            return None

        if self._candidate_channel_id != best_dest:
            self._candidate_channel_id = best_dest
            self._candidate_since = t_now
            return None

        if (t_now - self._candidate_since) >= self.sustain_seconds:
            self._candidate_channel_id = None
            self._candidate_since = 0.0
            self._prev_listeners = {int(u) for u in channel_members_map.get(best_dest, []) if u}
            return best_dest
        return None


# ── 4.11 Discord Stage Channel Auto-Speaker & Dynamic Topic Manager ──────────

class StageChannelManager:
    """
    Detects discord.StageChannel connections, auto-unsuppresses the bot to speak,
    updates the Stage Instance topic cleanly (rate-limit throttled), and cleans up on leave.
    """

    def __init__(self, topic_cooldown_sec: float = 15.0) -> None:
        self.enabled: bool = True
        self.topic_cooldown_sec = float(topic_cooldown_sec)
        self._last_topic_update: float = float("-inf")
        self._last_topic: str = ""

    async def ensure_speaker_and_topic(
        self,
        guild: Optional[discord.Guild],
        channel: Optional[Any],
        track_title: Optional[str] = None,
        *,
        now: Optional[float] = None,
    ) -> dict[str, bool]:
        """Auto-unsuppress in StageChannel and update topic if cooldown elapsed."""
        result = {"unsuppressed": False, "topic_updated": False}
        if not self.enabled or guild is None or channel is None:
            return result
        if not isinstance(channel, discord.StageChannel):
            return result

        # 1. Auto-unsuppress bot to become speaker (only when suppressed)
        me = getattr(guild, "me", None)
        me_voice = getattr(me, "voice", None) if me is not None else None
        if me is not None and hasattr(me, "edit") and getattr(me_voice, "suppress", True):
            try:
                await me.edit(suppress=False)
                result["unsuppressed"] = True
            except Exception as exc:
                logger.debug("StageChannel auto-unsuppress skipped: %s", exc)

        # 2. Rate-limit throttled dynamic Stage topic update
        if track_title:
            t_now = time.monotonic() if now is None else now
            topic = f"🎵 {track_title[:110]}"
            if topic != self._last_topic and (t_now - self._last_topic_update) >= self.topic_cooldown_sec:
                try:
                    instance = getattr(channel, "instance", None)
                    if instance is not None and hasattr(instance, "edit"):
                        await instance.edit(topic=topic)
                        result["topic_updated"] = True
                    elif hasattr(channel, "create_instance"):
                        await channel.create_instance(topic=topic)
                        result["topic_updated"] = True
                    if result["topic_updated"]:
                        self._last_topic = topic
                        self._last_topic_update = t_now
                except Exception as exc:
                    logger.debug("StageChannel topic update skipped: %s", exc)
        return result


__all__ = [
    "MultiZoneFanoutHub",
    "SmartFollowMeTracker",
    "StageChannelManager",
]
