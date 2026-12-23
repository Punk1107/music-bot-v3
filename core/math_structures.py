# -*- coding: utf-8 -*-
"""
core/math_structures.py — Probabilistic Data Structures, Hashing, Streaming
Statistics & Compression for Gen 6.0 Domain 9 (Pure Python stdlib).

Implements 15 Features:
  - 9.3  W-TinyLFU Cache Admission Policy with 4-Bit Count-Min Sketch
  - 9.4  Probabilistic Bloom Filter & Deletion-Capable Cuckoo Filter
  - 9.5  HyperLogLog (HLL) Unique Cardinality Estimator (m = 2^11 registers)
  - 9.6  Welford's Online Numerically Stable Streaming Mean & Variance
  - 9.7  CUSUM & Modified MAD Z-Score Change-Point Detector
  - 9.10 Consistent Hashing Ring with Virtual Nodes (V = 150)
  - 9.17 Entropy Coding & Delta-Varint (LEB128 + JSON patch + zlib) Compression
  - 9.19 Kahan Compensated Summation Clock
  - 9.21 Vitter's Algorithm L Reservoir Sampling
  - 9.22 Vose's Alias Method (O(1) Weighted Discrete Sampling)
  - 9.24 Burkhard-Keller (BK-Tree) Metric Space Search Index
  - 9.25 Fenwick Tree (Binary Indexed Tree) for O(log N) Cumulative Queue ETA
  - 9.32 P² Constant-Space Streaming Quantile Estimator
  - 9.36 Fast Non-Cryptographic xxHash64 / CRC32C & Kirsch-Mitzenmacher Double Hashing
  - 9.37 Aho-Corasick Multi-Pattern Automaton Engine (O(n + z))
"""

from __future__ import annotations

import bisect
import json
import math
import random
import zlib
from collections import deque
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# ── 9.36 Fast Non-Cryptographic xxHash64, CRC32C & Kirsch-Mitzenmacher ───────

_MASK64 = (1 << 64) - 1
_XXH_P1 = 11400714785074694791
_XXH_P2 = 14029467366897019727
_XXH_P3 = 1609587929392839161
_XXH_P4 = 9650029242287828579
_XXH_P5 = 2870177450012600261


def _rotl64(x: int, r: int) -> int:
    return ((x << r) & _MASK64) | (x >> (64 - r))


try:
    import xxhash as _xxhash  # type: ignore[import-not-found]
except ImportError:
    _xxhash = None  # type: ignore[assignment]


def xxhash64(data: bytes | str, seed: int = 0) -> int:
    """Feature 9.36: 64-bit xxHash64 (C-accelerated via `xxhash` with pure-Python fallback)."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    if _xxhash is not None:
        return int(_xxhash.xxh64_intdigest(data, seed=seed & _MASK64))
    n = len(data)
    h = (seed + _XXH_P5 + n) & _MASK64
    idx = 0
    while idx + 8 <= n:
        k1 = int.from_bytes(data[idx : idx + 8], "little")
        k1 = (k1 * _XXH_P2) & _MASK64
        k1 = _rotl64(k1, 31)
        k1 = (k1 * _XXH_P1) & _MASK64
        h ^= k1
        h = (_rotl64(h, 27) * _XXH_P1 + _XXH_P4) & _MASK64
        idx += 8
    while idx < n:
        h ^= (data[idx] * _XXH_P5) & _MASK64
        h = (_rotl64(h, 11) * _XXH_P1) & _MASK64
        idx += 1
    h ^= h >> 33
    h = (h * _XXH_P2) & _MASK64
    h ^= h >> 29
    h = (h * _XXH_P3) & _MASK64
    h ^= h >> 32
    return h


# Precomputed Castagnoli CRC32C table (polynomial 0x82F63B78)
_CRC32C_TABLE: List[int] = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = (_c >> 1) ^ 0x82F63B78 if (_c & 1) else (_c >> 1)
    _CRC32C_TABLE.append(_c)


def crc32c(data: bytes | str) -> int:
    """Feature 9.36: Castagnoli CRC32C checksum for shared-memory IPC & .mbotpkg frames."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    crc = 0xFFFFFFFF
    for b in data:
        crc = _CRC32C_TABLE[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


def double_hash(key: bytes | str, i: int, mod: int) -> int:
    """Kirsch-Mitzenmacher double hashing: h_i(x) = (h1(x) + i * h2(x)) mod m."""
    h1 = xxhash64(key, seed=0x9E3779B185EBCA87)
    h2 = xxhash64(key, seed=0xC2B2AE3D27D4EB4F) | 1
    return (h1 + i * h2) % mod


# ── 9.3 W-TinyLFU Cache Admission Policy with 4-Bit Count-Min Sketch ─────────

class CountMinSketch4Bit:
    """
    Feature 9.3: Sub-kilobyte 4-bit Count-Min Sketch (saturating counters 0..15)
    with periodic halving (recency aging) for W-TinyLFU cache admission:
      f_hat(x) = min_{1 <= j <= d} CMS[j, h_j(x)]
    """

    def __init__(self, width: int = 256, depth: int = 4, reset_threshold: int = 2048) -> None:
        self.width = max(16, int(width))
        self.depth = max(2, int(depth))
        self.reset_threshold = max(64, int(reset_threshold))
        self._table: List[bytearray] = [bytearray(self.width) for _ in range(self.depth)]
        self._additions = 0

    def increment(self, key: str) -> int:
        self._additions += 1
        if self._additions >= self.reset_threshold:
            self.halve_all()
        h1 = xxhash64(key, seed=0x9E3779B185EBCA87)
        h2 = xxhash64(key, seed=0xC2B2AE3D27D4EB4F) | 1
        est = 15
        w = self.width
        for j in range(self.depth):
            col = (h1 + j * h2) % w
            val = self._table[j][col]
            if val < 15:
                val += 1
                self._table[j][col] = val
            if val < est:
                est = val
        return est

    def estimate(self, key: str) -> int:
        h1 = xxhash64(key, seed=0x9E3779B185EBCA87)
        h2 = xxhash64(key, seed=0xC2B2AE3D27D4EB4F) | 1
        w = self.width
        return min(self._table[j][(h1 + j * h2) % w] for j in range(self.depth))

    def halve_all(self) -> None:
        for row in self._table:
            for idx in range(self.width):
                row[idx] >>= 1
        self._additions = 0

    def should_admit(self, candidate_key: str, victim_key: str) -> bool:
        """W-TinyLFU admission rule: admit candidate iff f_hat(candidate) >= f_hat(victim)."""
        return self.estimate(candidate_key) >= self.estimate(victim_key)


# ── 9.4 Probabilistic Bloom Filter & Deletion-Capable Cuckoo Filter ──────────

class BloomFilter:
    """
    Feature 9.4: Optimal bit-array Bloom Filter:
      m = -(n * ln p) / (ln 2)^2,  k = (m / n) * ln 2
    """

    def __init__(self, expected_items: int = 10_000, fp_rate: float = 0.01) -> None:
        n = max(10, int(expected_items))
        p = max(1e-6, min(0.5, float(fp_rate)))
        self.m = max(64, int(math.ceil(-(n * math.log(p)) / (math.log(2.0) ** 2))))
        self.k = max(1, int(round((self.m / float(n)) * math.log(2.0))))
        self._bits = bytearray((self.m + 7) // 8)
        self.count = 0

    def add(self, item: str) -> None:
        for i in range(self.k):
            pos = double_hash(item, i, self.m)
            self._bits[pos >> 3] |= (1 << (pos & 7))
        self.count += 1

    def __contains__(self, item: str) -> bool:
        for i in range(self.k):
            pos = double_hash(item, i, self.m)
            if not (self._bits[pos >> 3] & (1 << (pos & 7))):
                return False
        return True

    def theoretical_fp_rate(self) -> float:
        return (1.0 - math.exp(-self.k * self.count / float(self.m))) ** self.k


class CuckooFilter:
    """Feature 9.4: Deletion-capable Cuckoo Filter with 16-bit fingerprints & 4 slots/bucket."""

    def __init__(self, num_buckets: int = 1024, bucket_size: int = 4, max_kicks: int = 128) -> None:
        cap = 1
        while cap < max(8, int(num_buckets)):
            cap <<= 1
        self.num_buckets = cap
        self.mask = cap - 1
        self.bucket_size = bucket_size
        self.max_kicks = max_kicks
        self._buckets: List[List[int]] = [[] for _ in range(self.num_buckets)]
        self.count = 0

    def _fp_and_i1(self, item: str) -> Tuple[int, int]:
        h = xxhash64(item, seed=0x12345678)
        fp = (h & 0xFFFF) or 1
        i1 = (h >> 16) & self.mask
        return fp, i1

    def _alt_index(self, idx: int, fp: int) -> int:
        return (idx ^ xxhash64(str(fp), seed=0xABCDEF)) & self.mask

    def add(self, item: str) -> bool:
        fp, i1 = self._fp_and_i1(item)
        i2 = self._alt_index(i1, fp)
        for idx in (i1, i2):
            if len(self._buckets[idx]) < self.bucket_size:
                self._buckets[idx].append(fp)
                self.count += 1
                return True
        idx = i1
        for _ in range(self.max_kicks):
            slot = idx % self.bucket_size
            self._buckets[idx][slot], fp = fp, self._buckets[idx][slot]
            idx = self._alt_index(idx, fp)
            if len(self._buckets[idx]) < self.bucket_size:
                self._buckets[idx].append(fp)
                self.count += 1
                return True
        return False

    def __contains__(self, item: str) -> bool:
        fp, i1 = self._fp_and_i1(item)
        i2 = self._alt_index(i1, fp)
        return (fp in self._buckets[i1]) or (fp in self._buckets[i2])

    def delete(self, item: str) -> bool:
        fp, i1 = self._fp_and_i1(item)
        i2 = self._alt_index(i1, fp)
        for idx in (i1, i2):
            if fp in self._buckets[idx]:
                self._buckets[idx].remove(fp)
                self.count = max(0, self.count - 1)
                return True
        return False


# ── 9.5 HyperLogLog (HLL) Unique Cardinality Estimator ───────────────────────

class HyperLogLog:
    """
    Feature 9.5: HyperLogLog cardinality estimator (p=11 -> m=2048 registers, ~2 KB RAM):
      E_hat = alpha_m * m^2 * (sum_{j=1}^m 2^(-M[j]))^(-1)
    """

    def __init__(self, precision_p: int = 11) -> None:
        self.p = max(4, min(14, int(precision_p)))
        self.m = 1 << self.p
        self._registers = bytearray(self.m)
        self._alpha = 0.7213 / (1.0 + 1.079 / float(self.m))

    def add(self, item: str) -> None:
        h = xxhash64(item, seed=0x517CC1B727220A95)
        idx = h >> (64 - self.p)
        rem = (h << self.p) & _MASK64
        # Count leading zeros in remaining (64 - p) bits + 1
        if rem == 0:
            rho = (64 - self.p) + 1
        else:
            rho = (64 - rem.bit_length()) + 1
        if rho > self._registers[idx]:
            self._registers[idx] = min(255, rho)

    def estimate(self) -> float:
        inv_sum = sum(2.0 ** (-r) for r in self._registers)
        raw = self._alpha * (self.m ** 2) / inv_sum
        # Small-range linear counting correction
        if raw <= 2.5 * self.m:
            zeros = self._registers.count(0)
            if zeros > 0:
                return round(self.m * math.log(self.m / float(zeros)), 2)
        return round(raw, 2)


# ── 9.6 Welford's Online Numerically Stable Streaming Mean & Variance ────────

class WelfordOnlineStats:
    """
    Feature 9.6: Single-pass O(1)-time, O(1)-space numerically stable mean & variance:
      delta_n = x_n - mu_{n-1},  mu_n = mu_{n-1} + delta_n / n
      M2_n = M2_{n-1} + delta_n * (x_n - mu_n),  sigma^2 = M2_n / (n - 1)
    """

    def __init__(self) -> None:
        self.n: int = 0
        self.mean: float = 0.0
        self._m2: float = 0.0

    def update(self, x: float) -> None:
        x = float(x)
        self.n += 1
        delta = x - self.mean
        self.mean += delta / float(self.n)
        delta2 = x - self.mean
        self._m2 += delta * delta2

    @property
    def variance(self) -> float:
        return (self._m2 / float(self.n - 1)) if self.n > 1 else 0.0

    @property
    def stddev(self) -> float:
        return math.sqrt(max(0.0, self.variance))


# ── 9.7 CUSUM & Modified MAD Z-Score Change-Point Detector ───────────────────

class CUSUMDetector:
    """
    Feature 9.7: Page's sequential upward drift detector:
      S_t+ = max(0, S_{t-1}+ + (x_t - mu_0 - k))
    """

    def __init__(self, target_mean: float, slack_k: float, threshold_h: float) -> None:
        self.mu0 = float(target_mean)
        self.k = float(slack_k)
        self.h = float(threshold_h)
        self.s_pos: float = 0.0
        self.s_neg: float = 0.0

    def update(self, x: float) -> bool:
        x = float(x)
        self.s_pos = max(0.0, self.s_pos + (x - self.mu0 - self.k))
        self.s_neg = max(0.0, self.s_neg + (self.mu0 - x - self.k))
        return (self.s_pos > self.h) or (self.s_neg > self.h)


def mad_modified_zscore(series: Sequence[float]) -> List[float]:
    """
    Feature 9.7: Modified MAD Z-score:
      M_i = 0.6745 * (x_i - median) / MAD
    """
    if not series:
        return []
    s = sorted(float(x) for x in series)
    n = len(s)
    med = s[n // 2] if (n % 2 == 1) else 0.5 * (s[n // 2 - 1] + s[n // 2])
    abs_devs = sorted(abs(x - med) for x in series)
    mad = abs_devs[n // 2] if (n % 2 == 1) else 0.5 * (abs_devs[n // 2 - 1] + abs_devs[n // 2])
    if mad < 1e-12:
        return [0.0] * n
    return [round(0.6745 * (float(x) - med) / mad, 4) for x in series]


# ── 9.10 Consistent Hashing Ring with Virtual Nodes (V = 150) ────────────────

class ConsistentHashRing:
    """Feature 9.10: Consistent hashing ring on [0, 2^32 - 1] with V=150 virtual nodes."""

    def __init__(self, nodes: Sequence[str] = (), vnodes: int = 150) -> None:
        self.vnodes = max(1, int(vnodes))
        self._ring_keys: List[int] = []
        self._ring_map: Dict[int, str] = {}
        for node in nodes:
            self.add_node(node)

    def add_node(self, node: str) -> None:
        for v in range(self.vnodes):
            h = xxhash64(f"{node}#vn{v}") & 0xFFFFFFFF
            if h not in self._ring_map:
                self._ring_map[h] = node
                bisect.insort(self._ring_keys, h)

    def remove_node(self, node: str) -> None:
        self._ring_map = {h: n for h, n in self._ring_map.items() if n != node}
        self._ring_keys = sorted(self._ring_map.keys())

    def get_node(self, key: str) -> Optional[str]:
        if not self._ring_keys:
            return None
        h = xxhash64(key) & 0xFFFFFFFF
        idx = bisect.bisect_right(self._ring_keys, h) % len(self._ring_keys)
        return self._ring_map[self._ring_keys[idx]]


# ── 9.17 Pure-Local Entropy Coding & Delta-Varint State Compression ──────────

def encode_varint(n: int) -> bytes:
    """Encode non-negative integer as unsigned LEB128 varint."""
    n = max(0, int(n))
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def decode_varint(data: bytes, offset: int = 0) -> Tuple[int, int]:
    """Decode unsigned LEB128 varint; return `(value, next_offset)`."""
    val = 0
    shift = 0
    pos = offset
    while pos < len(data):
        b = data[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    return val, pos


def delta_compress_state(prev_state: dict, next_state: dict) -> bytes:
    """Feature 9.17: JSON delta patch + LEB128 length header + zlib DEFLATE."""
    patch: Dict[str, Any] = {}
    removed: List[str] = []
    for k, v in next_state.items():
        if k not in prev_state or prev_state[k] != v:
            patch[k] = v
    for k in prev_state:
        if k not in next_state:
            removed.append(k)
    raw = json.dumps({"set": patch, "del": removed}, separators=(",", ":"), default=str).encode("utf-8")
    compressed = zlib.compress(raw, level=6)
    return encode_varint(len(raw)) + compressed


def delta_decompress_state(prev_state: dict, blob: bytes) -> dict:
    """Apply a delta-varint compressed state patch onto `prev_state`."""
    _orig_len, pos = decode_varint(blob, 0)
    patch = json.loads(zlib.decompress(blob[pos:]).decode("utf-8"))
    out = dict(prev_state)
    for k in patch.get("del", []):
        out.pop(k, None)
    out.update(patch.get("set", {}))
    return out


# ── 9.19 Kahan Compensated Summation for Zero-Drift Long-Form Clocks ─────────

class KahanClock:
    """
    Feature 9.19: Drift-free Kahan compensated accumulator:
      y = x_i - c,  t = s + y,  c = (t - s) - y,  s = t
    """

    def __init__(self, initial: float = 0.0) -> None:
        self._sum: float = float(initial)
        self._comp: float = 0.0

    def add(self, delta: float) -> float:
        y = float(delta) - self._comp
        t = self._sum + y
        self._comp = (t - self._sum) - y
        self._sum = t
        return self._sum

    @property
    def total(self) -> float:
        return self._sum

    def reset(self, value: float = 0.0) -> None:
        self._sum = float(value)
        self._comp = 0.0


# ── 9.21 Vitter's Algorithm L Reservoir Sampling ─────────────────────────────

def reservoir_sample_algorithm_l(
    stream: Iterable[Any],
    k: int,
    rng: Optional[random.Random] = None,
) -> List[Any]:
    """
    Feature 9.21: Vitter's Algorithm L O(k(1 + log(N/k))) single-pass uniform
    reservoir sampling using geometric skip jumps W = exp(ln(Uniform) / k).
    """
    if k <= 0:
        return []
    r = rng or random
    it = iter(stream)
    reservoir: List[Any] = []
    for _ in range(k):
        try:
            reservoir.append(next(it))
        except StopIteration:
            return reservoir

    w = math.exp(math.log(max(1e-12, r.random())) / float(k))
    while True:
        skip = int(math.floor(math.log(max(1e-12, r.random())) / math.log(max(1e-12, 1.0 - w))))
        for _ in range(skip):
            try:
                next(it)
            except StopIteration:
                return reservoir
        try:
            item = next(it)
        except StopIteration:
            return reservoir
        reservoir[r.randrange(k)] = item
        w *= math.exp(math.log(max(1e-12, r.random())) / float(k))


# ── 9.22 Vose's Alias Method (O(1) Constant-Time Weighted Sampling) ──────────

class VoseAliasSampler:
    """Feature 9.22: O(N) build, strict O(1) constant-time weighted discrete sampling."""

    def __init__(self, weights: Sequence[float]) -> None:
        self.n = len(weights)
        self.prob = [0.0] * self.n
        self.alias = [0] * self.n
        if self.n == 0:
            return
        total = float(sum(max(0.0, w) for w in weights))
        if total <= 0:
            self.prob = [1.0] * self.n
            return
        scaled = [(max(0.0, w) * self.n) / total for w in weights]
        small = [i for i, v in enumerate(scaled) if v < 1.0]
        large = [i for i, v in enumerate(scaled) if v >= 1.0]
        while small and large:
            s = small.pop()
            l = large.pop()
            self.prob[s] = scaled[s]
            self.alias[s] = l
            scaled[l] = (scaled[l] + scaled[s]) - 1.0
            (small if scaled[l] < 1.0 else large).append(l)
        for rem in large + small:
            self.prob[rem] = 1.0

    def sample(self, rng: Optional[random.Random] = None) -> int:
        if self.n == 0:
            return -1
        r = rng or random
        i = r.randrange(self.n)
        return i if r.random() < self.prob[i] else self.alias[i]


# ── 9.24 Burkhard-Keller (BK-Tree) Metric Space Search Index ─────────────────

def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + (0 if ca == cb else 1)))
        prev = curr
    return prev[-1]


class BKTree:
    """Feature 9.24: BK-Tree exploiting edit-distance triangle inequality for fast fuzzy lookup."""

    def __init__(self) -> None:
        self._root: Optional[Tuple[str, Dict[int, Any]]] = None

    def add(self, word: str) -> None:
        w = word.lower().strip()
        if not w:
            return
        if self._root is None:
            self._root = (w, {})
            return
        node = self._root
        while True:
            d = _levenshtein(w, node[0])
            if d == 0:
                return
            if d in node[1]:
                node = node[1][d]
            else:
                node[1][d] = (w, {})
                return

    def search(self, query: str, max_dist: int = 2) -> List[Tuple[str, int]]:
        if self._root is None:
            return []
        q = query.lower().strip()
        out: List[Tuple[str, int]] = []
        stack = [self._root]
        while stack:
            word, children = stack.pop()
            d = _levenshtein(q, word)
            if d <= max_dist:
                out.append((word, d))
            lo, hi = d - max_dist, d + max_dist
            for edge_d, child in children.items():
                if lo <= edge_d <= hi:
                    stack.append(child)
        out.sort(key=lambda x: (x[1], x[0]))
        return out


# ── 9.25 Fenwick Tree (Binary Indexed Tree) for O(log N) Queue ETA ───────────

class FenwickTree:
    """
    Feature 9.25: 1-indexed Binary Indexed Tree supporting O(log N) point updates
    and O(log N) prefix duration sums for instant cumulative queue ETAs.
    """

    def __init__(self, values: Sequence[float] = ()) -> None:
        self.n = len(values)
        self._bit = [0.0] * (self.n + 1)
        self._vals = [0.0] * self.n
        for i, v in enumerate(values):
            self.set(i, float(v))

    def add(self, index_0: int, delta: float) -> None:
        if index_0 < 0 or index_0 >= self.n:
            return
        self._vals[index_0] += delta
        i = index_0 + 1
        while i <= self.n:
            self._bit[i] += delta
            i += i & -i

    def set(self, index_0: int, new_value: float) -> None:
        if index_0 < 0 or index_0 >= self.n:
            return
        self.add(index_0, float(new_value) - self._vals[index_0])

    def prefix_sum(self, count: int) -> float:
        """Sum of first `count` elements (indices 0..count-1) in O(log N)."""
        i = max(0, min(self.n, int(count)))
        total = 0.0
        while i > 0:
            total += self._bit[i]
            i -= i & -i
        return total


# ── 9.32 P² Streaming Quantile (Unified Export) ──────────────────────────────

from localflow.engine import P2Quantile as P2StreamingQuantile


# ── 9.37 Aho-Corasick Multi-Pattern Automaton Engine (O(n + z)) ──────────────

class AhoCorasickEngine:
    """Feature 9.37: Linear-time O(n + z) multi-pattern failure-link automaton."""

    def __init__(self, patterns: Sequence[str] = ()) -> None:
        self._goto: List[Dict[str, int]] = [{}]
        self._fail: List[int] = [0]
        self._direct_out: List[List[str]] = [[]]
        self._out: List[List[str]] = [[]]
        self._built = False
        for p in patterns:
            self.add_pattern(p)
        if patterns:
            self.build()

    def add_pattern(self, pattern: str) -> None:
        p = (pattern or "").lower().strip()
        if not p:
            return
        state = 0
        for ch in p:
            nxt = self._goto[state].get(ch)
            if nxt is None:
                nxt = len(self._goto)
                self._goto[state][ch] = nxt
                self._goto.append({})
                self._fail.append(0)
                self._direct_out.append([])
                self._out.append([])
            state = nxt
        if p not in self._direct_out[state]:
            self._direct_out[state].append(p)
        self._built = False

    def build(self) -> None:
        self._out = [list(d) for d in self._direct_out]
        q: deque[int] = deque()
        for ch, nxt in self._goto[0].items():
            self._fail[nxt] = 0
            q.append(nxt)
        while q:
            r = q.popleft()
            for ch, u in self._goto[r].items():
                q.append(u)
                f = self._fail[r]
                while f > 0 and ch not in self._goto[f]:
                    f = self._fail[f]
                self._fail[u] = self._goto[f].get(ch, 0)
                self._out[u].extend(self._out[self._fail[u]])
        self._built = True

    def scan(self, text: str) -> List[Tuple[int, str]]:
        """Scan `text` in O(n + z) and return list of `(end_index, matched_pattern)`."""
        if not self._built:
            self.build()
        state = 0
        matches: List[Tuple[int, str]] = []
        for idx, ch in enumerate((text or "").lower()):
            while state > 0 and ch not in self._goto[state]:
                state = self._fail[state]
            state = self._goto[state].get(ch, 0)
            for pat in self._out[state]:
                matches.append((idx, pat))
        return matches
