# -*- coding: utf-8 -*-
"""
core/ha_runtime.py — High-Availability, Zero-GC & Network Control Primitives
for Gen 6.0 Domain 7 (Zero Third-Party Dependencies).

Features:
  - 7.1 Zero-Copy Shared Memory IPC Audio Cache (`multiprocessing.shared_memory`)
  - 7.2 Adaptive Voice Bitrate Steering (AIMD Congestion Law)
  - 7.5 Pre-Allocated Zero-GC Ring Buffers (power-of-2 bitmasking)
  - 7.7 UDP Voice Jitter Buffer Auto-Tuning (RFC 3550)
  - 7.11 Double-Buffered Predictive FFmpeg Handover (sub-10ms atomic pointer swap)
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import time
from dataclasses import dataclass
from multiprocessing import shared_memory
from typing import Dict, Optional, Tuple

import discord

logger = logging.getLogger(__name__)

PCM_FRAME_BYTES = 3840  # 48 kHz, 20 ms, 16-bit stereo


# ── 7.1 Zero-Copy Shared Memory IPC Audio Cache (mmap) ───────────────────────

class SharedMemoryAudioCache:
    """
    Feature 7.1: Stores decoded PCM / demuxed audio frames in OS shared memory
    (`multiprocessing.shared_memory.SharedMemory`), enabling zero-copy `memoryview`
    reads across K guilds playing identical hot tracks or 24/7 radio streams,
    cutting decode CPU & RAM by 1 - 1/K.
    """

    def __init__(self, max_entries: int = 16, max_bytes_per_entry: int = 2 * 1024 * 1024) -> None:
        self.max_entries = max(1, int(max_entries))
        self.max_bytes_per_entry = max(PCM_FRAME_BYTES, int(max_bytes_per_entry))
        # key -> (SharedMemory, valid_byte_len, last_access_ts)
        self._entries: Dict[str, Tuple[shared_memory.SharedMemory, int, float]] = {}

    @staticmethod
    def _shm_name(key: str) -> str:
        digest = hashlib.sha256(key.encode("utf-8", errors="ignore")).hexdigest()[:16]
        return f"mb3_{digest}"

    def put(self, key: str, pcm_bytes: bytes) -> bool:
        """Write PCM/demuxed bytes into a shared-memory block (zero-copy readable)."""
        if not pcm_bytes:
            return False
        data = pcm_bytes[: self.max_bytes_per_entry]
        size = len(data)

        if key in self._entries:
            self.evict(key)

        while len(self._entries) >= self.max_entries:
            oldest_key = min(self._entries.items(), key=lambda kv: kv[1][2])[0]
            self.evict(oldest_key)

        name = self._shm_name(key)
        try:
            shm = shared_memory.SharedMemory(name=name, create=True, size=size)
        except FileExistsError:
            # Clean up stale OS segment with same name
            try:
                old = shared_memory.SharedMemory(name=name)
                old.close()
                old.unlink()
            except Exception:
                pass
            shm = shared_memory.SharedMemory(create=True, size=size)

        if shm.buf is None:
            try:
                shm.close()
                shm.unlink()
            except Exception:
                pass
            return False
        shm.buf[:size] = data
        self._entries[key] = (shm, size, time.monotonic())
        return True

    def get_view(self, key: str) -> Optional[memoryview]:
        """Return a zero-copy memoryview slice into the shared-memory audio buffer."""
        entry = self._entries.get(key)
        if entry is None:
            return None
        shm, size, _ = entry
        if shm.buf is None:
            return None
        self._entries[key] = (shm, size, time.monotonic())
        return shm.buf[:size]

    def evict(self, key: str) -> None:
        entry = self._entries.pop(key, None)
        if entry is not None:
            shm, _, _ = entry
            try:
                shm.close()
            except Exception:
                pass
            try:
                shm.unlink()
            except Exception:
                pass

    def close(self) -> None:
        for k in list(self._entries.keys()):
            self.evict(k)


# ── 7.2 Adaptive Voice Bitrate Steering (AIMD Congestion Law) ────────────────

class AIMDBitrateController:
    """
    Feature 7.2: Additive Increase / Multiplicative Decrease (AIMD) Opus bitrate
    controller polled every 5s:
      - If L_t > 0.05 or J_t > 150 ms:  B_{t+1} = max(B_min, 0.75 * B_t)
      - If L_t < 0.01 and J_t < 40 ms:  B_{t+1} = min(B_max, B_t + 8)
      - Otherwise: hold steady.
    """

    def __init__(self, b_min: int = 32, b_max: int = 128, initial: int = 96) -> None:
        self.b_min = int(b_min)
        self.b_max = int(b_max)
        self.bitrate_kbps: float = float(max(b_min, min(b_max, initial)))

    def step(self, packet_loss: float, jitter_ms: float) -> int:
        """Advance AIMD controller by one 5-second interval and return target kbps."""
        if packet_loss > 0.05 or jitter_ms > 150.0:
            self.bitrate_kbps = max(float(self.b_min), 0.75 * self.bitrate_kbps)
        elif packet_loss < 0.01 and jitter_ms < 40.0:
            self.bitrate_kbps = min(float(self.b_max), self.bitrate_kbps + 8.0)
        return int(round(self.bitrate_kbps))


# ── 7.5 Pre-Allocated Zero-GC Ring Buffers ───────────────────────────────────

class ZeroGCRingBuffer:
    """
    Feature 7.5: Fixed-capacity power-of-2 circular `bytearray` + `memoryview` pool
    indexed via bitmasking `idx = (idx + 1) & (N - 1)`.
    Eliminates per-frame object allocations on the hot 20ms PCM path (< 0.5 ms GC).
    """

    def __init__(self, capacity_frames: int = 128, frame_bytes: int = PCM_FRAME_BYTES) -> None:
        # Round capacity up to nearest power of 2
        cap = 1
        while cap < max(2, int(capacity_frames)):
            cap <<= 1
        self.capacity = cap
        self.mask = cap - 1
        self.frame_bytes = int(frame_bytes)
        self._buf = bytearray(self.capacity * self.frame_bytes)
        self._view = memoryview(self._buf)
        self._read_idx = 0
        self._write_idx = 0
        self._count = 0

    def __len__(self) -> int:
        return self._count

    def push(self, frame: bytes | memoryview) -> bool:
        """Write one PCM frame into the pre-allocated ring slot without heap growth."""
        if self._count >= self.capacity:
            return False
        offset = self._write_idx * self.frame_bytes
        n = min(len(frame), self.frame_bytes)
        self._view[offset : offset + n] = frame[:n]
        if n < self.frame_bytes:
            self._view[offset + n : offset + self.frame_bytes] = b"\x00" * (self.frame_bytes - n)
        self._write_idx = (self._write_idx + 1) & self.mask
        self._count += 1
        return True

    def pop_view(self) -> Optional[memoryview]:
        """Return a zero-copy memoryview of the next PCM frame and advance read pointer."""
        if self._count <= 0:
            return None
        offset = self._read_idx * self.frame_bytes
        mv = self._view[offset : offset + self.frame_bytes]
        self._read_idx = (self._read_idx + 1) & self.mask
        self._count -= 1
        return mv

    def pop_bytes(self) -> bytes:
        mv = self.pop_view()
        return bytes(mv) if mv is not None else b""

    def clear(self) -> None:
        self._read_idx = 0
        self._write_idx = 0
        self._count = 0


# ── 7.7 UDP Voice Jitter Buffer Auto-Tuning (RFC 3550) ───────────────────────

class RFC3550JitterTracker:
    """
    Feature 7.7: RFC 3550 exponential interarrival jitter estimator:
      J_i = J_{i-1} + (|D(i-1, i)| - J_{i-1}) / 16
      B_jitter = ceil(mu_D + 3 * J_i)
    """

    def __init__(self, expected_interval_ms: float = 20.0) -> None:
        self.expected_interval_ms = float(expected_interval_ms)
        self.jitter_ms: float = 0.0
        self._mean_dev_ms: float = 0.0
        self._count: int = 0
        self._last_arrival_ms: Optional[float] = None

    def record_arrival(self, arrival_ms: float) -> Tuple[float, int]:
        """Record packet arrival timestamp in ms; return (J_i, B_jitter_ms)."""
        if self._last_arrival_ms is None:
            self._last_arrival_ms = float(arrival_ms)
            return (0.0, int(math.ceil(self.expected_interval_ms)))

        interarrival = float(arrival_ms) - self._last_arrival_ms
        self._last_arrival_ms = float(arrival_ms)
        d = abs(interarrival - self.expected_interval_ms)

        # Exact RFC 3550 smoothing
        self.jitter_ms += (d - self.jitter_ms) / 16.0
        self._count += 1
        self._mean_dev_ms += (d - self._mean_dev_ms) / float(min(self._count, 32))

        b_jitter = int(math.ceil(self._mean_dev_ms + 3.0 * self.jitter_ms))
        return (round(self.jitter_ms, 3), max(20, b_jitter))


# ── 7.11 Double-Buffered Predictive FFmpeg Handover ──────────────────────────

class PrebufferedAudioSource(discord.AudioSource):
    """
    Feature 7.11: Serves pre-filled 2-second PCM frames from a `ZeroGCRingBuffer`
    with sub-10ms atomic swap, then seamlessly hands off to the live underlying
    `discord.AudioSource`.
    """

    def __init__(self, ring: ZeroGCRingBuffer, live_source: discord.AudioSource) -> None:
        self._ring = ring
        self._live = live_source
        self._handover_done = False

    def is_opus(self) -> bool:
        return False

    def read(self) -> bytes:
        if not self._handover_done:
            frame = self._ring.pop_bytes()
            if frame:
                return frame
            self._handover_done = True
        return self._live.read()

    def cleanup(self) -> None:
        self._ring.clear()
        if self._live:
            self._live.cleanup()


class DoubleBufferHandover:
    """
    Feature 7.11: Pre-fills up to 2.0 seconds (100 × 20ms frames) of the next
    track into a `ZeroGCRingBuffer` 8 seconds before the current track ends,
    allowing atomic pointer handover in < 10 ms.
    """

    def __init__(self, prefill_frames: int = 100) -> None:
        self.prefill_frames = int(prefill_frames)
        self._staged: Dict[int, Tuple[str, PrebufferedAudioSource, float]] = {}

    def stage_source(self, guild_id: int, track_url: str, source: discord.AudioSource) -> int:
        """Synchronously pre-fill up to `prefill_frames` into a ZeroGCRingBuffer."""
        # Clean up any previously staged FFmpeg source for this guild to prevent process leaks
        self.clear_guild(guild_id)
        t0 = time.perf_counter()
        ring = ZeroGCRingBuffer(capacity_frames=max(128, self.prefill_frames))
        filled = 0
        for _ in range(self.prefill_frames):
            frame = source.read()
            if not frame:
                break
            ring.push(frame)
            filled += 1
        wrapped = PrebufferedAudioSource(ring, source)
        self._staged[guild_id] = (track_url, wrapped, (time.perf_counter() - t0) * 1000.0)
        return filled

    async def async_stage_source(self, guild_id: int, track_url: str, source: discord.AudioSource) -> int:
        """Non-blocking async wrapper for stage_source() running pre-fill on a worker thread."""
        return await asyncio.to_thread(self.stage_source, guild_id, track_url, source)

    def pop_staged(self, guild_id: int, track_url: str) -> Optional[PrebufferedAudioSource]:
        """Atomically pop a staged pre-buffered source if it matches `track_url`."""
        entry = self._staged.get(guild_id)
        if entry is None:
            return None
        staged_url, wrapped, _ = entry
        if staged_url == track_url:
            self._staged.pop(guild_id, None)
            return wrapped
        self.clear_guild(guild_id)
        return None

    def clear_guild(self, guild_id: int) -> None:
        entry = self._staged.pop(guild_id, None)
        if entry is not None:
            entry[1].cleanup()

    def close(self) -> None:
        for gid in list(self._staged.keys()):
            self.clear_guild(gid)
