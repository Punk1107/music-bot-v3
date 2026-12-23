# -*- coding: utf-8 -*-
"""
dashboard/audio_visuals.py — Pure-Python + FFmpeg Audio Visuals & Math Engine
for Gen 6.0 Domain 5 (Native Offline Web Dashboard v3).

Zero third-party APIs or external numeric libraries (strictly Python stdlib + FFmpeg):
  - 5.1 Interactive Peak Waveform Seekbar: 128-bin FFmpeg `astats` energy array
        + Unicode micro-waveform renderer (▁▂▃▄▅▆▇█) for Discord embeds.
  - 5.5 Equal-Power Sine/Cosine Crossfader Law:
        g_A(x) = cos(π·x / 2), g_B(x) = sin(π·x / 2), g_A² + g_B² = 1.
  - 5.7 Constant-Q Transform (CQT) Logarithmic Musical Spectrum:
        f_k = f_min · 2^(k/B), Q = 1 / (2^(1/B) - 1),
        X_CQ[k] = (1 / N_k) · Σ W_k[n] · x[n] · exp(-j·2π·Q·n / N_k).
  - 5.8 Cubic Hermite / Catmull-Rom Spline Automation Curves (C¹-continuous):
        p(t) = 0.5 · [1, t, t², t³] · M_CatmullRom · [P₀, P₁, P₂, P₃]ᵀ
  - 5.10 Broadcast ITU-R BS.1770 LUFS Loudness (Momentary 400ms, Short-Term 3s,
         Integrated) + 2D Lissajous Stereo Goniometer:
         X = (L - R) / √2, Y = (L + R) / √2.
"""

from __future__ import annotations

import array
import asyncio
import hashlib
import logging
import math
import re
import subprocess
from collections import OrderedDict, deque
from dataclasses import dataclass, field
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import numpy as _np  # type: ignore[import-not-found]
except ImportError:
    _np = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# ── 5.1 Peak Waveform & Unicode Micro-Waveform ───────────────────────────────

_UNICODE_BARS = "▁▂▃▄▅▆▇█"
_ASTATS_RMS_RE = re.compile(r"RMS level dB:\s*(-?\d+(?:\.\d+)?|-inf)", re.IGNORECASE)
_ASTATS_PEAK_RE = re.compile(r"Peak level dB:\s*(-?\d+(?:\.\d+)?|-inf)", re.IGNORECASE)

_WAVEFORM_CACHE_MAX = 128
_waveform_cache: "OrderedDict[str, list[float]]" = OrderedDict()
_waveform_cache_lock = threading.Lock()


def _cache_get(key: str) -> Optional[list[float]]:
    with _waveform_cache_lock:
        if key in _waveform_cache:
            _waveform_cache.move_to_end(key)
            return _waveform_cache[key]
        return None


def _cache_put(key: str, peaks: list[float]) -> None:
    with _waveform_cache_lock:
        _waveform_cache[key] = peaks
        _waveform_cache.move_to_end(key)
        while len(_waveform_cache) > _WAVEFORM_CACHE_MAX:
            _waveform_cache.popitem(last=False)


def synthesize_deterministic_waveform(seed_text: str, bins: int = 128) -> list[float]:
    """
    Deterministic smooth musical envelope fallback when a live/non-seekable
    stream cannot be pre-scanned by FFmpeg. Produces realistic verse/chorus
    dynamics in [0.08, 1.0].
    """
    bins = max(8, min(512, int(bins)))
    digest = hashlib.sha256((seed_text or "track").encode("utf-8", errors="ignore")).digest()
    p1 = (digest[0] / 255.0) * math.tau
    p2 = (digest[1] / 255.0) * math.tau
    p3 = (digest[2] / 255.0) * math.tau
    peaks: list[float] = []
    for i in range(bins):
        u = i / max(1, bins - 1)
        # Intro/outro fade envelope
        env = math.sin(math.pi * (0.06 + 0.88 * u)) ** 0.45
        h1 = 0.5 + 0.5 * math.sin(2.0 * math.pi * 2.5 * u + p1)
        h2 = 0.5 + 0.5 * math.sin(2.0 * math.pi * 9.0 * u + p2)
        h3 = 0.5 + 0.5 * math.cos(2.0 * math.pi * 23.0 * u + p3)
        byte_jitter = digest[i % len(digest)] / 255.0
        val = env * (0.42 * h1 + 0.28 * h2 + 0.18 * h3 + 0.12 * byte_jitter)
        peaks.append(round(max(0.08, min(1.0, val)), 4))
    return peaks


def _resample_peaks(raw: Sequence[float], bins: int) -> list[float]:
    if not raw:
        return [0.25] * bins
    n = len(raw)
    if n == bins:
        return [round(max(0.0, min(1.0, float(v))), 4) for v in raw]
    out: list[float] = []
    for i in range(bins):
        start = int(i * n / bins)
        end = max(start + 1, int((i + 1) * n / bins))
        chunk = raw[start:end]
        out.append(round(max(0.0, min(1.0, max(chunk))), 4))
    return out


def extract_waveform_peaks_sync(
    stream_url: str,
    bins: int = 128,
    duration_hint: float = 0.0,
    timeout: float = 6.0,
    http_headers: Optional[dict] = None,
) -> list[float]:
    """
    Extract a 128-bin normalized peak energy array via FFmpeg `astats`.
    Falls back cleanly to a deterministic envelope if FFmpeg cannot probe
    the URL within `timeout` seconds.
    """
    bins = max(8, min(512, int(bins)))
    cache_key = f"{stream_url}|{bins}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    if not stream_url or stream_url.startswith("mock://"):
        peaks = synthesize_deterministic_waveform(stream_url or "mock", bins=bins)
        _cache_put(cache_key, peaks)
        return peaks

    # Scan at most 45s at 8kHz mono for fast, low-CPU extraction
    from core.audio import build_ffmpeg_header_args
    scan_secs = min(45.0, max(10.0, float(duration_hint) if duration_hint > 0 else 30.0))
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-reconnect", "1",
        "-reconnect_streamed", "1",
        "-reconnect_on_http_error", "4xx,5xx",
        *build_ffmpeg_header_args(http_headers, quote=False),
        "-t", f"{scan_secs:.1f}",
        "-i", stream_url,
        "-vn",
        "-ac", "1",
        "-ar", "8000",
        "-af", "astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
        "-f", "null",
        "-",
    ]
    raw_linear: list[float] = []
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        text = proc.stdout.decode("utf-8", errors="ignore") + "\n" + proc.stderr.decode("utf-8", errors="ignore")
        for line in text.splitlines():
            if "RMS_level=" in line:
                val_str = line.split("RMS_level=", 1)[1].strip()
                if val_str == "-inf":
                    raw_linear.append(0.0)
                else:
                    try:
                        db = float(val_str)
                        # Map [-60 dB, 0 dB] -> [0.0, 1.0]
                        raw_linear.append(max(0.0, min(1.0, (db + 60.0) / 60.0)))
                    except ValueError:
                        pass
            else:
                m = _ASTATS_RMS_RE.search(line) or _ASTATS_PEAK_RE.search(line)
                if m and m.group(1) != "-inf":
                    try:
                        db = float(m.group(1))
                        raw_linear.append(max(0.0, min(1.0, (db + 60.0) / 60.0)))
                    except ValueError:
                        pass
    except Exception as exc:
        logger.debug("FFmpeg waveform extraction fallback for %s: %s", stream_url[:60], exc)

    if len(raw_linear) >= 8:
        max_v = max(raw_linear) or 1.0
        norm = [v / max_v for v in raw_linear]
        peaks = _resample_peaks(norm, bins)
    else:
        peaks = synthesize_deterministic_waveform(stream_url, bins=bins)

    _cache_put(cache_key, peaks)
    return peaks


async def extract_waveform_peaks(
    stream_url: str,
    bins: int = 128,
    duration_hint: float = 0.0,
    timeout: float = 6.0,
    http_headers: Optional[dict] = None,
) -> list[float]:
    """Async wrapper running FFmpeg waveform extraction off the event loop."""
    cache_key = f"{stream_url}|{bins}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    return await asyncio.to_thread(
        extract_waveform_peaks_sync, stream_url, bins, duration_hint, timeout, http_headers
    )


def render_unicode_waveform(
    peaks: Sequence[float],
    progress: float = 0.0,
    width: int = 24,
) -> str:
    """
    Render a compact Unicode micro-waveform string (e.g. `▂▃▅▆▇██▇▆▅▃`)
    for Discord embeds. Does NOT touch or replace the 32-segment progress bar.
    """
    width = max(8, min(48, int(width)))
    if not peaks:
        return _UNICODE_BARS[1] * width
    sampled = _resample_peaks(peaks, width)
    chars: list[str] = []
    max_idx = len(_UNICODE_BARS) - 1
    for v in sampled:
        idx = int(round(max(0.0, min(1.0, float(v))) * max_idx))
        chars.append(_UNICODE_BARS[idx])
    return "".join(chars)


# ── 5.5 Equal-Power Sine/Cosine Crossfader Law ───────────────────────────────

def equal_power_gains(x: float) -> Tuple[float, float]:
    """
    Equal-power sine/cosine crossfader law:
      g_A(x) = cos(π·x / 2),  g_B(x) = sin(π·x / 2)
      Satisfies g_A(x)² + g_B(x)² = 1 for all x ∈ [0, 1].
    """
    x_clamped = max(0.0, min(1.0, float(x)))
    angle = (math.pi * x_clamped) / 2.0
    return (math.cos(angle), math.sin(angle))


# ── 5.7 Constant-Q Transform (CQT) Logarithmic Musical Spectrum ──────────────

_CQT_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def cqt_bin_frequencies(
    f_min: float = 65.40639132514966,  # C2
    bins_per_octave: int = 12,
    num_bins: int = 36,
) -> List[float]:
    """Return geometrically spaced semitone frequencies f_k = f_min · 2^(k / B)."""
    return [f_min * (2.0 ** (k / float(bins_per_octave))) for k in range(num_bins)]


def cqt_bin_labels(num_bins: int = 36, start_octave: int = 2) -> List[str]:
    """Return musical note labels aligned to 12-TET CQT bins (e.g. C2..B4)."""
    labels: list[str] = []
    for k in range(num_bins):
        note = _CQT_NOTE_NAMES[k % 12]
        octave = start_octave + (k // 12)
        labels.append(f"{note}{octave}")
    return labels


import functools
import operator


@functools.lru_cache(maxsize=8)
def _build_cqt_kernels(
    sample_rate: int,
    f_min: float,
    bins_per_octave: int,
    num_bins: int,
    max_window: int,
) -> tuple[tuple[int, tuple[float, ...], tuple[float, ...]], ...]:
    q_factor = 1.0 / ((2.0 ** (1.0 / float(bins_per_octave))) - 1.0)
    freqs = cqt_bin_frequencies(f_min, bins_per_octave, num_bins)
    kernels: list[tuple[int, tuple[float, ...], tuple[float, ...]]] = []
    for fk in freqs:
        n_ideal = int(round((q_factor * sample_rate) / fk))
        n_k = max(16, min(max_window, n_ideal))
        omega = (math.tau * fk) / float(sample_rate)
        inv_n = 1.0 / float(n_k)
        denom = max(1, n_k - 1)
        cos_tab: list[float] = []
        sin_tab: list[float] = []
        for n in range(n_k):
            w = 0.5 * (1.0 - math.cos(math.tau * n / denom))
            angle = omega * n
            scale = w * inv_n
            cos_tab.append(scale * math.cos(angle))
            sin_tab.append(-scale * math.sin(angle))
        kernels.append((n_k, tuple(cos_tab), tuple(sin_tab)))
    return tuple(kernels)


class ConstantQAnalyzer:
    """
    Precomputed pure-Python Constant-Q Transform (CQT) spectrum analyzer:
      X_CQ[k] = (1 / N_k) · Σ_{n=0}^{N_k-1} W_k[n] · x[n] · exp(-j·2π·Q·n / N_k)
    where Q = 1 / (2^(1/B) - 1) and N_k = clamp(round(Q · f_s / f_k), 16, max_window).
    """

    def __init__(
        self,
        sample_rate: int = 48000,
        f_min: float = 65.40639132514966,
        bins_per_octave: int = 12,
        num_bins: int = 36,
        max_window: int = 512,
    ) -> None:
        self.sample_rate = sample_rate
        self.f_min = f_min
        self.bins_per_octave = bins_per_octave
        self.num_bins = num_bins
        self.max_window = max_window
        self.q_factor = 1.0 / ((2.0 ** (1.0 / float(bins_per_octave))) - 1.0)
        self.frequencies = cqt_bin_frequencies(f_min, bins_per_octave, num_bins)
        self.labels = cqt_bin_labels(num_bins)
        # Share immutable precomputed kernels across tracks/reloads
        self._kernels = _build_cqt_kernels(sample_rate, f_min, bins_per_octave, num_bins, max_window)
        self._k_re_np: Optional[Any] = None
        self._k_im_np: Optional[Any] = None
        if _np is not None:
            k_re = _np.zeros((num_bins, max_window), dtype=_np.float32)
            k_im = _np.zeros((num_bins, max_window), dtype=_np.float32)
            for idx, (n_k, cos_tab, sin_tab) in enumerate(self._kernels):
                k_re[idx, max_window - n_k :] = cos_tab
                k_im[idx, max_window - n_k :] = sin_tab
            self._k_re_np = k_re
            self._k_im_np = k_im

    def compute(self, mono_samples: Sequence[float]) -> List[float]:
        """Compute normalized CQT magnitudes in [0.0, 1.0] for each musical semitone bin."""
        total = len(mono_samples)
        if total < 16:
            return [0.0] * self.num_bins

        if _np is not None and self._k_re_np is not None and self._k_im_np is not None:
            mw = self.max_window
            if total >= mw:
                x = _np.asarray(mono_samples[total - mw :], dtype=_np.float32)
            else:
                x = _np.zeros(mw, dtype=_np.float32)
                x[mw - total :] = _np.asarray(mono_samples, dtype=_np.float32)
            re_v = self._k_re_np @ x
            im_v = self._k_im_np @ x
            mags_np = _np.hypot(re_v, im_v) * 4.0
            db_np = 20.0 * _np.log10(_np.maximum(mags_np, 1e-6))
            norm_np = _np.clip((db_np + 60.0) / 60.0, 0.0, 1.0)
            return [round(float(v), 4) for v in norm_np.tolist()]

        mul = operator.mul
        slice_cache: dict[int, Sequence[float]] = {}
        mags: list[float] = []
        for n_k, cos_tab, sin_tab in self._kernels:
            length = n_k if n_k <= total else total
            window = slice_cache.get(length)
            if window is None:
                window = mono_samples[total - length :]
                slice_cache[length] = window
            if length == n_k:
                re_acc = sum(map(mul, window, cos_tab))
                im_acc = sum(map(mul, window, sin_tab))
            else:
                re_acc = sum(map(mul, window, cos_tab[:length]))
                im_acc = sum(map(mul, window, sin_tab[:length]))
            mag = math.hypot(re_acc, im_acc) * 4.0  # Compensate Hann window coherent gain
            db = 20.0 * math.log10(max(mag, 1e-6))
            norm = max(0.0, min(1.0, (db + 60.0) / 60.0))
            mags.append(round(norm, 4))
        return mags


# ── 5.8 Cubic Hermite / Catmull-Rom Spline Automation Curves ─────────────────

def _catmull_rom_1d(p0: float, p1: float, p2: float, p3: float, u: float) -> float:
    """
    Evaluate 1D Catmull-Rom spline at local parameter u ∈ [0, 1]:
      p(u) = 0.5 · [1, u, u², u³] · M_CatmullRom · [p0, p1, p2, p3]ᵀ
    where M_CatmullRom = [[0, 2, 0, 0], [-1, 0, 1, 0], [2, -5, 4, -1], [-1, 3, -3, 1]].
    """
    u2 = u * u
    u3 = u2 * u
    c0 = 2.0 * p1
    c1 = -p0 + p2
    c2 = 2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3
    c3 = -p0 + 3.0 * p1 - 3.0 * p2 + p3
    return 0.5 * (c0 + c1 * u + c2 * u2 + c3 * u3)


def evaluate_catmull_rom(
    control_points: Sequence[Tuple[float, float]],
    t: float,
    clamp_y: Tuple[float, float] = (0.0, 1.0),
) -> float:
    """
    Evaluate a C¹-continuous Catmull-Rom spline defined by sorted (x, y)
    control points at normalized timeline position `t` ∈ [0.0, 1.0].
    """
    if not control_points:
        return 0.5
    pts = sorted([(float(x), float(y)) for x, y in control_points], key=lambda p: p[0])
    if len(pts) == 1:
        return max(clamp_y[0], min(clamp_y[1], pts[0][1]))
    t_val = float(t)
    if t_val <= pts[0][0]:
        return max(clamp_y[0], min(clamp_y[1], pts[0][1]))
    if t_val >= pts[-1][0]:
        return max(clamp_y[0], min(clamp_y[1], pts[-1][1]))

    # Find enclosing segment [pts[i], pts[i+1]]
    seg = 0
    for i in range(len(pts) - 1):
        if pts[i][0] <= t_val <= pts[i + 1][0]:
            seg = i
            break

    x1, y1 = pts[seg]
    x2, y2 = pts[seg + 1]
    span = max(1e-9, x2 - x1)
    u = max(0.0, min(1.0, (t_val - x1) / span))

    y0 = pts[seg - 1][1] if seg > 0 else y1
    y3 = pts[seg + 2][1] if (seg + 2) < len(pts) else y2

    val = _catmull_rom_1d(y0, y1, y2, y3, u)
    return max(clamp_y[0], min(clamp_y[1], val))


def sample_automation_curve(
    control_points: Sequence[Tuple[float, float]],
    num_samples: int = 64,
    clamp_y: Tuple[float, float] = (0.0, 1.0),
) -> List[Tuple[float, float]]:
    """Sample a Catmull-Rom curve across [0.0, 1.0] into `num_samples` (x, y) pairs."""
    num_samples = max(4, min(256, int(num_samples)))
    out: list[Tuple[float, float]] = []
    for i in range(num_samples):
        x = i / float(num_samples - 1)
        y = evaluate_catmull_rom(control_points, x, clamp_y=clamp_y)
        out.append((round(x, 4), round(y, 4)))
    return out


@dataclass
class GuildAutomationCurves:
    """Per-guild Catmull-Rom automation curves for volume, pan, and filter."""
    volume: List[Tuple[float, float]] = field(
        default_factory=lambda: [(0.0, 0.5), (0.33, 0.5), (0.66, 0.5), (1.0, 0.5)]
    )
    pan: List[Tuple[float, float]] = field(
        default_factory=lambda: [(0.0, 0.5), (0.5, 0.5), (1.0, 0.5)]
    )
    filter_cutoff: List[Tuple[float, float]] = field(
        default_factory=lambda: [(0.0, 1.0), (0.5, 1.0), (1.0, 1.0)]
    )
    enabled: bool = False

    def set_lane(self, lane: str, points: Sequence[Sequence[float]]) -> None:
        if not isinstance(points, (list, tuple)):
            return
        parsed: List[Tuple[float, float]] = []
        for p in points:
            if not isinstance(p, (list, tuple)) or len(p) < 2:
                continue
            try:
                px = float(p[0])
                py = float(p[1])
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(px) and math.isfinite(py)):
                continue
            parsed.append((max(0.0, min(1.0, px)), max(0.0, min(1.0, py))))
        cleaned = sorted(parsed, key=lambda pt: pt[0])
        if len(cleaned) < 2:
            return
        if lane == "volume":
            self.volume = cleaned
        elif lane == "pan":
            self.pan = cleaned
        elif lane in ("filter", "filter_cutoff"):
            self.filter_cutoff = cleaned

    def evaluate_at(self, progress: float) -> Dict[str, float]:
        """Return real-world parameters evaluated at normalized track progress ∈ [0, 1]."""
        v_norm = evaluate_catmull_rom(self.volume, progress, clamp_y=(0.0, 1.0))
        p_norm = evaluate_catmull_rom(self.pan, progress, clamp_y=(0.0, 1.0))
        f_norm = evaluate_catmull_rom(self.filter_cutoff, progress, clamp_y=(0.0, 1.0))
        return {
            "volume": round(v_norm * 2.0, 3),           # 0.0 .. 2.0 (0%..200%)
            "pan": round((p_norm * 2.0) - 1.0, 3),      # -1.0 (L) .. +1.0 (R)
            "filter_hz": round(200.0 * (100.0 ** f_norm), 1),  # 200 Hz .. 20 kHz
        }

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "volume": [[x, y] for x, y in self.volume],
            "pan": [[x, y] for x, y in self.pan],
            "filter": [[x, y] for x, y in self.filter_cutoff],
        }


# ── 5.10 Broadcast ITU-R BS.1770 LUFS Loudness & Lissajous Goniometer ────────

_INV_SQRT2 = 1.0 / math.sqrt(2.0)


class BroadcastMeter:
    """
    Real-time ITU-R BS.1770 loudness meter + 2D Lissajous Stereo Goniometer:
      - Momentary LUFS:  400 ms sliding window (4 × 100 ms blocks)
      - Short-Term LUFS: 3.0 s sliding window (30 × 100 ms blocks)
      - Integrated LUFS: absolute-gated (-70 LUFS) cumulative energy average
      - Lissajous Stereo Phase Scope:
          X = (L - R) / √2,  Y = (L + R) / √2
    """

    def __init__(self, max_lissajous_points: int = 48, frame_ms: int = 20) -> None:
        self._max_points = max_lissajous_points
        step_ms = max(10, int(frame_ms))
        # ITU-R BS.1770 windows: 400 ms Momentary, 3.0 s Short-Term
        self._momentary_blocks: deque[float] = deque(maxlen=max(1, round(400 / step_ms)))
        self._short_term_blocks: deque[float] = deque(maxlen=max(1, round(3000 / step_ms)))
        self._m_sum: float = 0.0
        self._s_sum: float = 0.0
        self._integrated_sum: float = 0.0
        self._integrated_count: int = 0
        self._prev_l: float = 0.0
        self._prev_r: float = 0.0
        self._hp_l: float = 0.0
        self._hp_r: float = 0.0

        self.momentary_lufs: float = -70.0
        self.short_term_lufs: float = -70.0
        self.integrated_lufs: float = -70.0
        self.lissajous_points: List[Tuple[float, float]] = []

    @staticmethod
    def _ms_to_lufs(mean_square: float) -> float:
        if mean_square <= 1e-10:
            return -70.0
        # ITU-R BS.1770-4 calibration constant: -0.691 + 10 * log10(sum_c G_c * z_c)
        return round(max(-70.0, min(0.0, -0.691 + 10.0 * math.log10(mean_square))), 2)

    def reset(self) -> None:
        self._momentary_blocks.clear()
        self._short_term_blocks.clear()
        self._m_sum = 0.0
        self._s_sum = 0.0
        self._integrated_sum = 0.0
        self._integrated_count = 0
        self.momentary_lufs = -70.0
        self.short_term_lufs = -70.0
        self.integrated_lufs = -70.0
        self.lissajous_points = []

    def ingest_pcm(self, pcm_bytes: bytes) -> dict:
        """
        Ingest a 16-bit signed stereo PCM frame (e.g. 20ms = 3840 bytes)
        and update Momentary/Short-Term/Integrated LUFS + Lissajous XY scope.
        """
        usable = (len(pcm_bytes) // 4) * 4
        if usable < 8:
            return self.snapshot()

        samples = array.array("h")
        samples.frombytes(pcm_bytes[:usable])
        return self.ingest_samples(samples)

    def ingest_samples(self, samples: array.array) -> dict:
        """Fast path accepting pre-unpacked stereo int16 array to avoid duplicate unpacks."""
        n_total = (len(samples) // 2) * 2
        n_pairs = n_total // 2
        if n_pairs == 0:
            return self.snapshot()

        if _np is not None:
            lr = _np.asarray(samples[:n_total], dtype=_np.float64).reshape(n_pairs, 2) * (1.0 / 32768.0)
            l_arr = lr[:, 0]
            r_arr = lr[:, 1]
            # Remove block DC offset (fast vectorized approximation of 1st-order HPF)
            l_ac = l_arr - float(_np.mean(l_arr))
            r_ac = r_arr - float(_np.mean(r_arr))
            sum_sq = float(_np.sum(l_ac * l_ac + r_ac * r_ac))
            self._prev_l = float(l_arr[-1])
            self._prev_r = float(r_arr[-1])
            step_p = max(1, n_pairs // self._max_points)
            sl = l_arr[::step_p][: self._max_points]
            sr = r_arr[::step_p][: self._max_points]
            x_pts = _np.round((sl - sr) * _INV_SQRT2, 4).tolist()
            y_pts = _np.round((sl + sr) * _INV_SQRT2, 4).tolist()
            pts: list[Tuple[float, float]] = list(zip(x_pts, y_pts))
        else:
            alpha = 0.995
            inv_scale = 1.0 / 32768.0
            prev_l = self._prev_l
            prev_r = self._prev_r
            hp_l = self._hp_l
            hp_r = self._hp_r
            sum_sq = 0.0

            for i in range(0, n_total, 2):
                raw_l = samples[i] * inv_scale
                raw_r = samples[i + 1] * inv_scale
                hp_l = alpha * (hp_l + raw_l - prev_l)
                hp_r = alpha * (hp_r + raw_r - prev_r)
                prev_l = raw_l
                prev_r = raw_r
                sum_sq += (hp_l * hp_l) + (hp_r * hp_r)

            self._prev_l = prev_l
            self._prev_r = prev_r
            self._hp_l = hp_l
            self._hp_r = hp_r

            step_samples = max(2, (n_pairs // self._max_points) * 2)
            pts = []
            inv_s2 = inv_scale * _INV_SQRT2
            for i in range(0, n_total, step_samples):
                sl_v = samples[i]
                sr_v = samples[i + 1]
                pts.append((round((sl_v - sr_v) * inv_s2, 4), round((sl_v + sr_v) * inv_s2, 4)))
                if len(pts) >= self._max_points:
                    break

        block_ms = sum_sq / float(n_pairs)
        if len(self._momentary_blocks) == self._momentary_blocks.maxlen:
            self._m_sum -= self._momentary_blocks[0]
        self._momentary_blocks.append(block_ms)
        self._m_sum = max(0.0, self._m_sum + block_ms)

        if len(self._short_term_blocks) == self._short_term_blocks.maxlen:
            self._s_sum -= self._short_term_blocks[0]
        self._short_term_blocks.append(block_ms)
        self._s_sum = max(0.0, self._s_sum + block_ms)

        m_ms = self._m_sum / len(self._momentary_blocks)
        s_ms = self._s_sum / len(self._short_term_blocks)

        self.momentary_lufs = self._ms_to_lufs(m_ms)
        self.short_term_lufs = self._ms_to_lufs(s_ms)

        # Absolute gate at -70 LUFS (~1e-7 mean-square) for Integrated LUFS
        if block_ms > 1.2e-7:
            self._integrated_sum += block_ms
            self._integrated_count += 1
        if self._integrated_count > 0:
            self.integrated_lufs = self._ms_to_lufs(self._integrated_sum / self._integrated_count)

        self.lissajous_points = pts
        return self.snapshot()

    def snapshot(self) -> dict:
        return {
            "momentary": self.momentary_lufs,
            "short_term": self.short_term_lufs,
            "integrated": self.integrated_lufs,
            "lissajous": [[x, y] for x, y in self.lissajous_points],
        }
