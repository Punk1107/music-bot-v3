# -*- coding: utf-8 -*-
"""
localflow/triggers.py — Event Bus (8.4), Telemetry Triggers (8.5), Cron & NOAA
Solar Trigger (8.6), HMAC-SHA256 Webhook Verifier (8.7), Token Bucket (8.11),
CEP Time-Window Aggregator (8.31), Idempotency Guard (8.35), and Signal Bus (8.39).

100% Pure Python stdlib — zero third-party brokers or libraries.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import math
import time
from collections import defaultdict, deque
from datetime import date, datetime, timezone
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ── 8.4 & 8.5 Trigger Catalog ────────────────────────────────────────────────

DISCORD_EVENT_TRIGGERS = frozenset({
    "OnTrackStart", "OnTrackEnd", "OnTrackSkipped", "OnQueueEmpty",
    "OnQueueThreshold", "OnUserJoinVoice", "OnUserLeaveVoice",
    "OnChannelEmpty", "OnVoiceSpeakingBurst", "OnChatKeyword",
    "OnNLUIntent", "OnVotePassed", "OnQuizFinished", "OnRadioStall",
})

TELEMETRY_EVENT_TRIGGERS = frozenset({
    "OnBPMRange", "OnMoodChange", "OnSilenceDetected", "OnLoudnessPeak",
    "OnHypeThreshold", "OnGatewayLatencySpike", "OnTasteDriftKL",
})


class LocalEventBus:
    """Features 8.4 & 8.5: Zero-polling internal event bus hooked to MusicBot lifecycle & telemetry."""

    def __init__(self) -> None:
        self._subscribers: Dict[str, List[Callable[[int, dict], Awaitable[Any]]]] = defaultdict(list)

    def subscribe(self, event_name: str, callback: Callable[[int, dict], Awaitable[Any]]) -> None:
        self._subscribers[event_name].append(callback)

    def unsubscribe(self, event_name: str, callback: Callable[[int, dict], Awaitable[Any]]) -> None:
        lst = self._subscribers.get(event_name)
        if lst and callback in lst:
            lst.remove(callback)

    async def emit(self, event_name: str, guild_id: int, payload: dict) -> int:
        """Broadcast event to all subscribed workflow triggers concurrently."""
        cbs = list(self._subscribers.get(event_name, ()))
        if not cbs:
            return 0
        await asyncio.gather(*(cb(guild_id, dict(payload)) for cb in cbs), return_exceptions=True)
        return len(cbs)


# ── 8.6 Pure-Python 5-Field Cron Evaluator & NOAA Solar Hour-Angle Equation ──

def _match_cron_field(field_expr: str, value: int, min_v: int, max_v: int, *, is_dow: bool = False) -> bool:
    for part in field_expr.split(","):
        part = part.strip()
        if part == "*":
            return True
        has_step = "/" in part
        step = 1
        if has_step:
            base, step_str = part.split("/", 1)
            step = max(1, int(step_str))
            part = base
        if part == "*":
            if (value - min_v) % step == 0:
                return True
        elif "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            if is_dow and hi == 7:
                if (value == 0 and (7 - lo) % step == 0) or (lo <= value <= 6 and (value - lo) % step == 0):
                    return True
            elif lo <= value <= hi and (value - lo) % step == 0:
                return True
        else:
            start_v = int(part)
            if is_dow and start_v == 7:
                start_v = 0
            if has_step:
                if value >= start_v and (value - start_v) % step == 0:
                    return True
            elif start_v == value:
                return True
    return False


class CronEvaluator:
    """Feature 8.6: Pure-Python 5-field cron matcher (`min hour dom month dow`)."""

    @staticmethod
    def matches(expr: str, dt: Optional[datetime] = None) -> bool:
        parts = expr.strip().split()
        if len(parts) != 5:
            raise ValueError(f"Cron expression must have 5 fields, got {len(parts)}")
        t = dt or datetime.now(timezone.utc)
        # Cron dow: 0=Sunday..6=Saturday (Python weekday(): Mon=0..Sun=6 -> (wd+1)%7)
        cron_dow = (t.weekday() + 1) % 7
        return (
            _match_cron_field(parts[0], t.minute, 0, 59)
            and _match_cron_field(parts[1], t.hour, 0, 23)
            and _match_cron_field(parts[2], t.day, 1, 31)
            and _match_cron_field(parts[3], t.month, 1, 12)
            and _match_cron_field(parts[4], cron_dow, 0, 6, is_dow=True)
        )


def compute_noaa_solar_times(
    latitude_deg: float,
    longitude_deg: float,
    target_date: Optional[date] = None,
) -> Dict[str, float]:
    """
    Feature 8.6: NOAA Solar Hour-Angle Equation for exact sunrise/sunset UTC hours:
      cos(ω₀) = -tan(φ) · tan(δ)
    Returns {"sunrise_utc_hour", "sunset_utc_hour", "daylight_hours", "declination_deg"}.
    """
    d = target_date or datetime.now(timezone.utc).date()
    n = d.timetuple().tm_yday
    # Solar declination δ (radians)
    decl_rad = math.radians(23.44) * math.sin(math.tau * (284 + n) / 365.0)
    lat_rad = math.radians(max(-89.9, min(89.9, float(latitude_deg))))

    cos_w0 = -math.tan(lat_rad) * math.tan(decl_rad)
    cos_w0_clamped = max(-1.0, min(1.0, cos_w0))
    w0_deg = math.degrees(math.acos(cos_w0_clamped))

    solar_noon_utc = 12.0 - (float(longitude_deg) / 15.0)
    half_day_hours = w0_deg / 15.0
    sunrise = (solar_noon_utc - half_day_hours) % 24.0
    sunset = (solar_noon_utc + half_day_hours) % 24.0
    return {
        "sunrise_utc_hour": round(sunrise, 4),
        "sunset_utc_hour": round(sunset, 4),
        "daylight_hours": round(2.0 * half_day_hours, 4),
        "declination_deg": round(math.degrees(decl_rad), 4),
    }


# ── 8.7 Local Incoming HMAC-SHA256 Signed Webhook Verifier ───────────────────

def sign_hmac_webhook(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify_hmac_webhook(secret: str, body: bytes, signature_header: str) -> bool:
    """Constant-time HMAC-SHA256 webhook signature verification."""
    if not secret or not signature_header:
        return False
    expected = sign_hmac_webhook(secret, body)
    provided = signature_header.strip()
    if not provided.startswith("sha256="):
        provided = "sha256=" + provided
    return hmac.compare_digest(expected, provided)


# ── 8.11 Continuous Token-Bucket Rate-Limiter, Debounce & Throttle ───────────

class TokenBucketLimiter:
    """
    Feature 8.11: Continuous Token Bucket math with bounded LRU memory:
      T(t) = min(C, T(t₀) + r · (t - t₀))
    """

    def __init__(self, capacity: float = 5.0, refill_rate: float = 1.0, max_buckets: int = 2048) -> None:
        from collections import OrderedDict
        self.capacity = max(1.0, float(capacity))
        self.refill_rate = max(0.01, float(refill_rate))
        self._max_buckets = max(64, int(max_buckets))
        self._buckets: OrderedDict[str, Tuple[float, float]] = OrderedDict()

    def allow(self, key: str, cost: float = 1.0, now: Optional[float] = None) -> bool:
        t = now if now is not None else time.monotonic()
        entry = self._buckets.get(key)
        if entry is None:
            while len(self._buckets) >= self._max_buckets:
                self._buckets.popitem(last=False)
            tokens, last_t = self.capacity, t
        else:
            tokens, last_t = entry
            self._buckets.move_to_end(key)
        tokens = min(self.capacity, tokens + self.refill_rate * max(0.0, t - last_t))
        if tokens >= cost:
            self._buckets[key] = (tokens - cost, t)
            return True
        self._buckets[key] = (tokens, t)
        return False


# ── 8.31 Complex Event Processing (CEP) Time-Window Aggregator ───────────────

class CEPWindowAggregator:
    """
    Feature 8.31: Supports Tumbling, Sliding, and Session time windows over
    live event streams with bounded LRU stream count & per-stream deque cap.
    """

    def __init__(self, max_streams: int = 1024, max_events_per_stream: int = 512) -> None:
        from collections import OrderedDict
        self._max_streams = max(32, int(max_streams))
        self._max_events = max(16, int(max_events_per_stream))
        self._streams: OrderedDict[str, Deque[Tuple[float, Any]]] = OrderedDict()

    def push_and_evaluate(
        self,
        stream_key: str,
        value: Any = 1,
        *,
        window_mode: str = "sliding",
        window_seconds: float = 120.0,
        session_gap_seconds: float = 30.0,
        threshold_count: int = 3,
        now: Optional[float] = None,
    ) -> dict:
        t = now if now is not None else time.monotonic()
        dq = self._streams.get(stream_key)
        if dq is None:
            while len(self._streams) >= self._max_streams:
                self._streams.popitem(last=False)
            dq = deque(maxlen=self._max_events)
            self._streams[stream_key] = dq
        else:
            self._streams.move_to_end(stream_key)

        if window_mode == "session":
            if dq and (t - dq[-1][0]) > session_gap_seconds:
                dq.clear()
            dq.append((t, value))
        elif window_mode == "tumbling":
            bucket_now = int(t // max(1.0, window_seconds))
            while dq and int(dq[0][0] // max(1.0, window_seconds)) != bucket_now:
                dq.popleft()
            dq.append((t, value))
        else:  # sliding
            cutoff = t - window_seconds
            while dq and dq[0][0] < cutoff:
                dq.popleft()
            dq.append((t, value))

        count = len(dq)
        return {
            "stream_key": stream_key,
            "mode": window_mode,
            "count": count,
            "triggered": count >= threshold_count,
            "values": [v for _, v in dq],
        }


# ── 8.35 Idempotency Key & Duplicate-Execution Guard ─────────────────────────

class IdempotencyGuard:
    """
    Feature 8.35: Deterministic O(1) TTL deduplication guard with bounded LRU memory:
      key = SHA256(flow_id || event_key || time_bucket)
    """

    def __init__(self, default_ttl: float = 300.0, max_entries: int = 4096) -> None:
        from collections import OrderedDict
        self.default_ttl = float(default_ttl)
        self._max_entries = max(64, int(max_entries))
        self._seen: OrderedDict[str, float] = OrderedDict()

    def check_and_mark(
        self,
        flow_id: str,
        event_key: str,
        bucket: str = "default",
        ttl: Optional[float] = None,
        now: Optional[float] = None,
    ) -> bool:
        """Return True if this is a NEW execution (allowed); False if duplicate."""
        t = now if now is not None else time.monotonic()
        digest = hashlib.sha256(f"{flow_id}|{event_key}|{bucket}".encode("utf-8")).hexdigest()
        exp = self._seen.get(digest)
        if exp is not None:
            if exp > t:
                self._seen.move_to_end(digest)
                return False
            self._seen.pop(digest, None)
        while len(self._seen) >= self._max_entries:
            self._seen.popitem(last=False)
        self._seen[digest] = t + (ttl if ttl is not None else self.default_ttl)
        return True


# ── 8.39 Decoupled Inter-Workflow Pub/Sub Signal Bus ─────────────────────────

class SignalBus:
    """Feature 8.39: Typed internal Pub/Sub topic bus (`EmitSignal` / `OnSignal`)."""

    def __init__(self) -> None:
        self._topics: Dict[str, List[Callable[[int, str, dict], Awaitable[Any]]]] = defaultdict(list)
        self.recent_signals: Deque[dict] = deque(maxlen=100)

    def subscribe(self, topic: str, handler: Callable[[int, str, dict], Awaitable[Any]]) -> None:
        self._topics[topic].append(handler)

    async def emit_signal(self, guild_id: int, topic: str, payload: dict) -> int:
        self.recent_signals.append({"guild_id": guild_id, "topic": topic, "payload": dict(payload), "ts": time.time()})
        handlers = list(self._topics.get(topic, ())) + list(self._topics.get("*", ()))
        if handlers:
            await asyncio.gather(*(h(guild_id, topic, dict(payload)) for h in handlers), return_exceptions=True)
        return len(handlers)
