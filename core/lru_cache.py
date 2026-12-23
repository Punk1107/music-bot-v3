# -*- coding: utf-8 -*-
"""
core/lru_cache.py — Separate, properly-evicting LRU caches for Music Bot V3.

Tier Performance F31: LRU Cache
  Three independent LRU caches with their own size/TTL limits:
    - MetadataCache  (track URL → Track metadata dict)
    - ThumbnailCache (thumbnail URL → raw bytes)
    - SearchCache    (query string → list[Track])

  Each cache is:
    - OrderedDict-backed (O(1) true LRU eviction on access + insert)
    - Thread-safe via asyncio.Lock
    - TTL-expiring (stale entries evicted on access)
    - Stats-tracked (hits, misses, evictions)

Tier Performance F32: Memory Pressure Handler
  MemoryPressureManager monitors the bot's OWN PROCESS RSS (not system-wide RAM).
  Thresholds (default, overridable via config.MEMORY_PRESSURE_MB_*):
    400 MiB → prune expired entries only (light)
    600 MiB → evict 50 % of each cache (moderate)
    900 MiB → clear all caches immediately (aggressive)
  System RAM % is logged as a diagnostic field but NEVER triggers actions.
  All actions are logged and stats updated.
"""

from __future__ import annotations

import asyncio
import logging
import gc
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Generic, Optional, TypeVar

logger = logging.getLogger(__name__)

V = TypeVar("V")


# ── Base LRU Cache ─────────────────────────────────────────────────────────────

class LRUCache(Generic[V]):
    """
    Generic async-safe LRU cache backed by OrderedDict.

    - get()  : O(1), moves to MRU end, returns None if missing/expired
    - set()  : O(1), inserts at MRU end, evicts LRU tail if over capacity
    - delete(): O(1)
    - Stats  : hits, misses, evictions, sets tracked
    """

    def __init__(self, name: str, max_size: int, ttl: float, *, use_tinylfu: bool = False) -> None:
        self.name     = name
        self.max_size = max_size
        self.ttl      = ttl   # seconds; 0 = never expire
        self.use_tinylfu = bool(use_tinylfu)

        self._data: OrderedDict[str, tuple[V, float]] = OrderedDict()
        self._lock = asyncio.Lock()
        # Gen 6.0 Feature 9.3: 4-Bit Count-Min Sketch for W-TinyLFU frequency admission
        from core.math_structures import CountMinSketch4Bit
        self._sketch = CountMinSketch4Bit(width=256, depth=4, reset_threshold=max(512, max_size * 4))

        # Stats
        self.hits:      int = 0
        self.misses:    int = 0
        self.evictions: int = 0
        self.sets:      int = 0
        self.tinylfu_rejections: int = 0

    async def get(self, key: str) -> Optional[V]:
        """Return cached value or None (expired/missing). Promotes to MRU on hit."""
        async with self._lock:
            if self.use_tinylfu:
                self._sketch.increment(key)
            if key not in self._data:
                self.misses += 1
                return None

            value, ts = self._data[key]

            # TTL check
            if self.ttl > 0 and time.monotonic() - ts > self.ttl:
                del self._data[key]
                self.misses   += 1
                self.evictions += 1
                return None

            # Move to MRU end (mark recently used)
            self._data.move_to_end(key)
            self.hits += 1
            return value

    async def set(self, key: str, value: V) -> None:
        """Insert or update a key. Uses W-TinyLFU admission when enabled, else pure LRU eviction."""
        async with self._lock:
            if self.use_tinylfu:
                self._sketch.increment(key)
            if key in self._data:
                self._data.move_to_end(key)
                self._data[key] = (value, time.monotonic())
                self.sets += 1
                return

            if self.use_tinylfu and len(self._data) >= self.max_size and self._data:
                victim_key = next(iter(self._data))
                if not self._sketch.should_admit(key, victim_key):
                    self.tinylfu_rejections += 1
                    return

            self._data[key] = (value, time.monotonic())
            self.sets += 1

            # Evict LRU tail while over capacity
            while len(self._data) > self.max_size:
                self._data.popitem(last=False)   # pops LRU (first) item
                self.evictions += 1

    async def delete(self, key: str) -> bool:
        """Remove a key. Returns True if it existed."""
        async with self._lock:
            if key in self._data:
                del self._data[key]
                return True
            return False

    async def clear(self) -> int:
        """Clear all entries. Returns count removed."""
        async with self._lock:
            n = len(self._data)
            self._data.clear()
            return n

    async def prune_expired(self) -> int:
        """Remove all TTL-expired entries. Returns count removed."""
        if self.ttl <= 0:
            return 0
        async with self._lock:
            now    = time.monotonic()
            stale  = [k for k, (_, ts) in self._data.items() if now - ts > self.ttl]
            for k in stale:
                del self._data[k]
            self.evictions += len(stale)
            return len(stale)

    async def evict_fraction(self, fraction: float = 0.5) -> int:
        """Evict oldest `fraction` of entries (LRU side). Returns count removed."""
        async with self._lock:
            n_remove = max(1, int(len(self._data) * fraction))
            removed  = 0
            while removed < n_remove and self._data:
                self._data.popitem(last=False)
                removed += 1
            self.evictions += removed
            return removed

    def __len__(self) -> int:
        return len(self._data)

    def stats(self) -> dict:
        total = self.hits + self.misses
        return {
            "name":       self.name,
            "size":       len(self._data),
            "max_size":   self.max_size,
            "ttl":        self.ttl,
            "hits":       self.hits,
            "misses":     self.misses,
            "hit_rate":   round(self.hits / total, 3) if total else 0.0,
            "evictions":  self.evictions,
            "sets":       self.sets,
        }


# ── Typed cache singletons (F31) ──────────────────────────────────────────────

#: Track URL → metadata dict (30 min TTL, 512 entries)
metadata_cache: LRUCache[dict]       = LRUCache("metadata",  max_size=512, ttl=1800.0)

#: Thumbnail URL → raw bytes (1 h TTL, 256 entries)
thumbnail_cache: LRUCache[bytes]     = LRUCache("thumbnail", max_size=256, ttl=3600.0)

#: Search query → list[Track] (10 min TTL, 256 entries)
search_cache: LRUCache[list]         = LRUCache("search",    max_size=256, ttl=600.0)


def all_caches() -> list[LRUCache]:
    """Return all registered cache instances."""
    return [metadata_cache, thumbnail_cache, search_cache]


async def combined_stats() -> dict:
    """Return stats for all caches."""
    return {c.name: c.stats() for c in all_caches()}


# ── Memory Pressure Handler (F32) ──────────────────────────────────────────────
#
# DESIGN NOTE (fix/ram-problem):
#   The original implementation used psutil.virtual_memory().percent (system-wide
#   RAM) as its trigger.  This caused spurious CRITICAL alerts and useless cache
#   clears when the host machine was busy (Chrome, VS Code, Discord, etc.) even
#   though the bot process itself used only ~300 MB.
#
#   New approach: track the bot's OWN PROCESS RSS (Resident Set Size) in MiB.
#   Absolute MiB thresholds are used so the numbers are meaningful regardless of
#   how much RAM the host has.
#
#   System RAM is still collected as a DIAGNOSTIC value and logged alongside the
#   process RSS, but it NEVER triggers any cache action.
#
# Thresholds (process RSS in MiB):
_LEVEL_LIGHT_MB       = 400   # prune expired entries only
_LEVEL_MODERATE_MB    = 600   # evict 50 % of each cache
_LEVEL_AGGRESSIVE_MB  = 900   # clear all caches immediately
#
# Override via config.MEMORY_PRESSURE_MB_LIGHT / _MODERATE / _AGGRESSIVE
# if you want to tune them without touching this file.

import os as _os

_last_action_level: int = 0   # avoid log-storm on repeated ticks


def _try_import_psutil():
    try:
        import importlib
        return importlib.import_module("psutil")
    except ImportError:
        return None


def _load_thresholds() -> tuple[float, float, float]:
    """Read threshold overrides from config (if present)."""
    try:
        import config as _cfg
        light      = float(getattr(_cfg, "MEMORY_PRESSURE_MB_LIGHT",      _LEVEL_LIGHT_MB))
        moderate   = float(getattr(_cfg, "MEMORY_PRESSURE_MB_MODERATE",   _LEVEL_MODERATE_MB))
        aggressive = float(getattr(_cfg, "MEMORY_PRESSURE_MB_AGGRESSIVE", _LEVEL_AGGRESSIVE_MB))
        return light, moderate, aggressive
    except Exception:
        return float(_LEVEL_LIGHT_MB), float(_LEVEL_MODERATE_MB), float(_LEVEL_AGGRESSIVE_MB)


_CACHED_PSUTIL_PROC: Optional[Any] = None


async def check_memory_pressure() -> dict:
    """
    Check the bot's own process RSS and apply cache eviction if thresholds are exceeded.

    Returns a dict:
    {
        "level":      int,    # 0 = normal, 1 = light, 2 = moderate, 3 = aggressive
        "rss_mb":     float,  # bot process RSS in MiB  ← primary metric
        "sys_ram_pct":float,  # system-wide RAM %       ← diagnostic only
        "action":     str,
        "freed":      int,    # cache entries freed
    }

    Safe to call when psutil is not installed (returns level=0, no action).
    """
    global _last_action_level, _CACHED_PSUTIL_PROC

    psutil = _try_import_psutil()
    if psutil:
        # ── Measure bot process RSS via psutil (cached Process handle in prod) ─
        try:
            proc_cls = getattr(psutil, "Process", None)
            if isinstance(proc_cls, type):
                if _CACHED_PSUTIL_PROC is None or not isinstance(_CACHED_PSUTIL_PROC, proc_cls):
                    _CACHED_PSUTIL_PROC = proc_cls(_os.getpid())
                proc = _CACHED_PSUTIL_PROC
            else:
                proc = psutil.Process(_os.getpid())
            rss_mb = proc.memory_info().rss / (1024 * 1024)
        except Exception:
            rss_mb = 0.0

        # ── System RAM (diagnostic only — NOT used for action decisions) ─────
        try:
            sys_ram_pct = psutil.virtual_memory().percent
        except Exception:
            sys_ram_pct = 0.0
    else:
        # Pure-stdlib fallback (/proc/self/status + /proc/meminfo on Linux/Docker)
        from core.stability import read_process_memory_mb, read_system_memory_info
        rss_mb, _ = read_process_memory_mb(prefer_psutil=False)
        sys_info = read_system_memory_info(prefer_psutil=False)
        sys_ram_pct = sys_info["percent"] if sys_info else 0.0
        if rss_mb <= 0.0:
            return {
                "level": 0, "rss_mb": 0.0, "sys_ram_pct": sys_ram_pct,
                "action": "psutil_unavailable", "freed": 0,
            }

    light_mb, moderate_mb, aggressive_mb = _load_thresholds()

    result = {
        "rss_mb":      rss_mb,
        "sys_ram_pct": sys_ram_pct,
        "freed":       0,
        "action":      "none",
        "level":       0,
    }

    if rss_mb >= aggressive_mb:
        result["level"]  = 3
        result["action"] = "aggressive_clear"
        freed = 0
        for c in all_caches():
            freed += await c.clear()
        try:
            from core import media_cache
            freed += media_cache.clear_all()
        except Exception:
            pass
        result["freed"] = freed
        freed_gc = gc.collect(2)
        result["gc_freed"] = freed_gc
        logger.warning(
            "🔴 Memory pressure CRITICAL — bot RSS=%.0fMiB (threshold %.0fMiB) | "
            "system RAM=%.1f%% — cleared all caches (%d entries freed, %d gc objects collected)",
            rss_mb, aggressive_mb, sys_ram_pct, freed, freed_gc,
        )
        _last_action_level = 3

    elif rss_mb >= moderate_mb:
        result["level"]  = 2
        result["action"] = "moderate_evict_50pct"
        freed = 0
        for c in all_caches():
            freed += await c.evict_fraction(0.5)
        try:
            from core import media_cache
            tp, mp = media_cache.prune_caches()
            freed += (tp + mp)
        except Exception:
            pass
        result["freed"] = freed
        freed_gc = gc.collect(1)
        result["gc_freed"] = freed_gc
        logger.warning(
            "🟠 Memory pressure HIGH — bot RSS=%.0fMiB (threshold %.0fMiB) | "
            "system RAM=%.1f%% — evicted 50%% of each cache (%d entries freed, %d gc objects collected)",
            rss_mb, moderate_mb, sys_ram_pct, freed, freed_gc,
        )
        _last_action_level = 2

    elif rss_mb >= light_mb:
        result["level"]  = 1
        result["action"] = "light_prune_expired"
        freed = 0
        for c in all_caches():
            freed += await c.prune_expired()
        try:
            from core import media_cache
            tp, mp = media_cache.prune_caches()
            freed += (tp + mp)
        except Exception:
            pass
        result["freed"] = freed
        if freed:
            logger.info(
                "🟡 Memory pressure ELEVATED — bot RSS=%.0fMiB (threshold %.0fMiB) | "
                "system RAM=%.1f%% — pruned %d expired entries",
                rss_mb, light_mb, sys_ram_pct, freed,
            )
        _last_action_level = 1

    else:
        if _last_action_level > 0:
            logger.info(
                "🟢 Memory pressure normal — bot RSS=%.0fMiB | system RAM=%.1f%%",
                rss_mb, sys_ram_pct,
            )
        _last_action_level = 0

    return result

