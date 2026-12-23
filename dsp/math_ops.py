# -*- coding: utf-8 -*-
"""
dsp/math_ops.py — Pure-Python stdlib mathematical DSP library (Gen 6.0 Domain 1).

Implements all mathematical foundations for Features 1.1 – 1.19 with ZERO external
dependencies (strictly Python standard library: math, cmath, struct, array).
"""

from __future__ import annotations

import array
import cmath
import functools
import math
from dataclasses import dataclass
from typing import Iterable, Sequence

try:
    import numpy as _np  # type: ignore[import-not-found]
except ImportError:
    _np = None  # type: ignore[assignment]

# ── 1.1 Dynamic Beatmatching: Onset Autocorrelation BPM & Smoothstep Ramp ────

def extract_onset_envelope(
    pcm_mono_s16: bytes,
    sample_rate: int = 8000,
    hop_ms: float = 10.0,
) -> tuple[list[float], float]:
    """
    Compute positive-half-wave onset energy envelope e[n] from 16-bit signed mono PCM.

    Returns (envelope, envelope_sample_rate_hz).
    """
    if not pcm_mono_s16 or len(pcm_mono_s16) < 4:
        return [], 0.0

    hop_samples = max(1, int(round(sample_rate * (hop_ms / 1000.0))))
    usable_len = (len(pcm_mono_s16) // 2) * 2
    n_samples = usable_len // 2
    if n_samples < hop_samples * 2:
        return [], 0.0

    env_fs = sample_rate / float(hop_samples)
    if _np is not None:
        arr = _np.frombuffer(pcm_mono_s16[:usable_len], dtype="<i2").astype(_np.float32) * (1.0 / 32768.0)
        n_frames = n_samples // hop_samples
        frames = arr[: n_frames * hop_samples].reshape(n_frames, hop_samples)
        energies_np = _np.mean(frames * frames, axis=1)
        env_np = _np.zeros(n_frames, dtype=_np.float64)
        if n_frames > 1:
            env_np[1:] = _np.maximum(0.0, energies_np[1:] - energies_np[:-1])
        return env_np.tolist(), env_fs

    samples = array.array("h")
    samples.frombytes(pcm_mono_s16[:usable_len])
    energies: list[float] = []
    scale = 1.0 / 32768.0
    n_frames = len(samples) // hop_samples
    for idx in range(n_frames):
        start = idx * hop_samples
        end = start + hop_samples
        acc = 0.0
        for s in samples[start:end]:
            v = s * scale
            acc += v * v
        energies.append(acc / hop_samples)

    # First-order half-wave rectified spectral-flux-like onset envelope
    envelope: list[float] = [0.0] * len(energies)
    for i in range(1, len(energies)):
        diff = energies[i] - energies[i - 1]
        envelope[i] = diff if diff > 0.0 else 0.0

    return envelope, env_fs


def normalized_autocorrelation(signal: Sequence[float], lag: int) -> float:
    """
    Normalized autocorrelation at lag τ:
        R_ee(τ) = Σ e[n]·e[n+τ] / √(Σ e[n]² · Σ e[n+τ]²)
    """
    n = len(signal)
    if lag <= 0 or lag >= n:
        return 0.0
    limit = n - lag
    num = 0.0
    den_a = 0.0
    den_b = 0.0
    for i in range(limit):
        a = signal[i]
        b = signal[i + lag]
        num += a * b
        den_a += a * a
        den_b += b * b
    denom = math.sqrt(den_a * den_b)
    if denom <= 1e-12:
        return 0.0
    return num / denom


def estimate_bpm_autocorr(
    envelope: Sequence[float],
    env_fs: float = 100.0,
    min_bpm: float = 60.0,
    max_bpm: float = 180.0,
) -> float | None:
    """
    Estimate BPM via normalized autocorrelation over τ ∈ [τ_min, τ_max]:
        BPM = (60 · f_e) / argmax_{τ} R_ee(τ)
    """
    if not envelope or env_fs <= 0.0 or min_bpm <= 0.0 or max_bpm <= 0.0 or max_bpm < min_bpm:
        return None
    tau_min = max(1, int(math.floor((60.0 * env_fs) / max_bpm)))
    tau_max = min(len(envelope) - 2, int(math.ceil((60.0 * env_fs) / min_bpm)))
    if tau_max <= tau_min:
        return None

    best_tau = tau_min
    best_r = -1.0
    for tau in range(tau_min, tau_max + 1):
        r = normalized_autocorrelation(envelope, tau)
        if r > best_r:
            best_r = r
            best_tau = tau

    if best_r <= 0.05:
        return None

    # Parabolic interpolation around peak lag for sub-frame precision
    if tau_min < best_tau < tau_max:
        r_prev = normalized_autocorrelation(envelope, best_tau - 1)
        r_next = normalized_autocorrelation(envelope, best_tau + 1)
        denom = (r_prev - 2.0 * best_r + r_next)
        if abs(denom) > 1e-9:
            delta = 0.5 * (r_prev - r_next) / denom
            delta = max(-0.5, min(0.5, delta))
            refined_tau = best_tau + delta
        else:
            refined_tau = float(best_tau)
    else:
        refined_tau = float(best_tau)

    bpm = (60.0 * env_fs) / refined_tau
    return round(bpm, 2)


def fold_bpm_ratio(bpm_a: float, bpm_b: float, min_ratio: float = 0.85, max_ratio: float = 1.18) -> float:
    """
    Compute tempo ratio BPM_B / BPM_A with half/double-time octave folding
    and safe musical clamping so beatmatching never causes extreme pitch/tempo distortion.
    """
    if (
        not (math.isfinite(bpm_a) and math.isfinite(bpm_b))
        or bpm_a <= 0.0
        or bpm_b <= 0.0
    ):
        return 1.0
    ratio = bpm_b / bpm_a
    if not math.isfinite(ratio) or ratio <= 0.0:
        return 1.0
    while ratio > 1.5:
        ratio *= 0.5
    while ratio < 0.67:
        ratio *= 2.0
    return max(min_ratio, min(max_ratio, ratio))


def smoothstep_tempo_ratio(
    t: float,
    window_t: float,
    bpm_a: float,
    bpm_b: float,
    *,
    fold_octave: bool = False,
) -> float:
    """
    Smoothstep tempo interpolation across crossfade window t ∈ [0, T]:
        α(t) = 1 + (BPM_B / BPM_A − 1) · (3(t/T)² − 2(t/T)³)
    """
    if window_t <= 0.0 or bpm_a <= 0.0 or bpm_b <= 0.0:
        return 1.0
    u = max(0.0, min(1.0, t / window_t))
    s = 3.0 * u * u - 2.0 * u * u * u
    target_ratio = fold_bpm_ratio(bpm_a, bpm_b) if fold_octave else (bpm_b / bpm_a)
    return 1.0 + (target_ratio - 1.0) * s


# ── 1.2 Smart Voice Ducking: Exponential Attack/Release Envelope ─────────────

def envelope_coeff(tau_seconds: float, sample_rate: float) -> float:
    """Compute discrete exponential smoothing coefficient α = exp(-1 / (τ · f_s))."""
    if tau_seconds <= 0.0 or sample_rate <= 0.0:
        return 0.0
    return math.exp(-1.0 / (tau_seconds * sample_rate))


def step_ducking_envelope(
    prev_gain: float,
    speaking: bool,
    *,
    duck_level: float = 0.20,
    attack_ms: float = 250.0,
    release_ms: float = 1200.0,
    dt_seconds: float = 0.020,
) -> float:
    """
    Advance the exponential attack/release gain envelope by dt_seconds (20ms Discord frame):
        g[n] = α_a · g[n-1] + (1 - α_a) · g_duck   (if speaking)
        g[n] = α_r · g[n-1] + (1 - α_r) · 1.0      (if silent)
    """
    target = max(0.05, min(1.0, duck_level)) if speaking else 1.0
    tau = (attack_ms if speaking else release_ms) / 1000.0
    alpha = math.exp(-dt_seconds / tau) if tau > 0.0 else 0.0
    gain = alpha * prev_gain + (1.0 - alpha) * target
    return max(0.05, min(1.0, gain))


# ── 1.3 Night Mode: Soft-Knee Logarithmic Dynamic Range Compander ────────────

def soft_knee_compand_db(
    x_db: float,
    threshold_db: float = -24.0,
    ratio: float = 4.0,
    knee_width_db: float = 12.0,
) -> float:
    """
    Multi-knee logarithmic dynamic range transfer curve:
      - x_dB - T < -W/2:  y = x_dB
      - |x_dB - T| <= W/2: y = x_dB + ((1/R - 1) · (x_dB - T + W/2)²) / (2W)
      - x_dB - T > W/2:   y = T + (x_dB - T) / R
    """
    r = max(1.0, float(ratio))
    w = max(0.0, float(knee_width_db))
    delta = x_db - threshold_db
    half_w = w / 2.0

    if w <= 1e-6:
        return x_db if delta <= 0.0 else threshold_db + delta / r
    if delta < -half_w:
        return x_db
    if delta > half_w:
        return threshold_db + delta / r
    return x_db + ((1.0 / r - 1.0) * (delta + half_w) ** 2) / (2.0 * w)


# ── 1.4 True 7.1 Surround HRIR Azimuth/Elevation Geometry ────────────────────

@dataclass(frozen=True)
class VirtualSpeaker:
    name: str
    azimuth_deg: float     # 0=front, +90=right, -90=left, ±180=rear
    elevation_deg: float   # 0=ear plane, +elev=overhead
    itd_ms: float          # Woodworth Interaural Time Difference (ms)
    ild_left: float        # Left ear gain
    ild_right: float       # Right ear gain


def compute_woodworth_itd_ms(azimuth_deg: float, head_radius_m: float = 0.0875, speed_of_sound: float = 343.0) -> float:
    """Woodworth spherical-head ITD model: τ(θ) = (a / c) · (|θ| + sin|θ|) in ms."""
    theta = math.radians(max(-180.0, min(180.0, azimuth_deg)))
    abs_t = abs(theta)
    if abs_t > math.pi / 2.0:
        abs_t = math.pi - abs_t
    itd_sec = (head_radius_m / speed_of_sound) * (abs_t + math.sin(abs_t))
    return math.copysign(itd_sec * 1000.0, theta)


def build_71_speaker_layout() -> tuple[VirtualSpeaker, ...]:
    """Return mathematically modeled 7.1 ITU-R BS.2159 virtual speaker geometry."""
    specs = [
        ("FL",  -30.0,  0.0),
        ("FR",  +30.0,  0.0),
        ("FC",    0.0, +5.0),
        ("LFE",   0.0, -15.0),
        ("BL", -135.0, +10.0),
        ("BR", +135.0, +10.0),
        ("SL",  -90.0, +5.0),
        ("SR",  +90.0, +5.0),
    ]
    out: list[VirtualSpeaker] = []
    for name, az, el in specs:
        itd = compute_woodworth_itd_ms(az)
        pan_rad = math.radians(az)
        # Head-shadow ILD model (attenuates contralateral ear smoothly)
        sin_az = math.sin(pan_rad)
        left_g = round(max(0.25, min(1.0, 0.72 - 0.38 * sin_az)), 4)
        right_g = round(max(0.25, min(1.0, 0.72 + 0.38 * sin_az)), 4)
        out.append(VirtualSpeaker(name, az, el, round(itd, 4), left_g, right_g))
    return tuple(out)


# ── 1.5 Parametric 10-Band EQ & 1.14 Hum Notch: RBJ Biquad Cookbook ──────────

@dataclass(frozen=True)
class BiquadCoeffs:
    b0: float
    b1: float
    b2: float
    a0: float
    a1: float
    a2: float

    def to_ffmpeg_biquad(self) -> str:
        """Compile to FFmpeg `biquad` filter syntax with normalized a0=1."""
        inv_a0 = 1.0 / self.a0 if abs(self.a0) > 1e-12 else 1.0
        return (
            f"biquad=b0={self.b0 * inv_a0:.8f}:b1={self.b1 * inv_a0:.8f}:b2={self.b2 * inv_a0:.8f}"
            f":a0=1:a1={self.a1 * inv_a0:.8f}:a2={self.a2 * inv_a0:.8f}"
        )

    def magnitude_at(self, freq_hz: float, sample_rate: float = 48000.0) -> float:
        """Evaluate |H(e^{jω})| at a given frequency in Hz."""
        w = 2.0 * math.pi * freq_hz / sample_rate
        z1 = cmath.exp(-1j * w)
        z2 = cmath.exp(-2j * w)
        num = self.b0 + self.b1 * z1 + self.b2 * z2
        den = self.a0 + self.a1 * z1 + self.a2 * z2
        if abs(den) <= 1e-15:
            return 0.0
        return abs(num / den)


def rbj_peaking_eq(
    freq_hz: float,
    gain_db: float,
    q: float = 1.41,
    sample_rate: float = 48000.0,
) -> BiquadCoeffs:
    """
    Robert Bristow-Johnson Audio EQ Cookbook peaking EQ transfer function:
        H(z) = (b0 + b1·z⁻¹ + b2·z⁻²) / (a0 + a1·z⁻¹ + a2·z⁻²)
        A = 10^(G_dB / 40),  α = sin(ω0) / (2Q)
    """
    sample_rate = max(1000.0, float(sample_rate))
    f0 = max(10.0, min(sample_rate * 0.48, float(freq_hz)))
    q_safe = max(0.3, min(10.0, float(q)))
    g_safe = max(-12.0, min(12.0, float(gain_db)))

    a_amp = 10.0 ** (g_safe / 40.0)
    w0 = 2.0 * math.pi * f0 / sample_rate
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q_safe)

    b0 = 1.0 + alpha * a_amp
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a_amp
    a0 = 1.0 + alpha / a_amp
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha / a_amp
    return BiquadCoeffs(b0, b1, b2, a0, a1, a2)


def narrowband_notch_biquad(
    freq_hz: float,
    q: float = 35.0,
    sample_rate: float = 48000.0,
) -> BiquadCoeffs:
    """
    High-Q narrowband IIR notch filter (Feature 1.14):
        H_k(z) = (1 - 2·cos(ω_k)z⁻¹ + z⁻²) / (1 - 2r·cos(ω_k)z⁻¹ + r²·z⁻²)
        r ≈ 1 - (π · Δf / f_s),   Δf = f_k / Q
    """
    sample_rate = max(1000.0, float(sample_rate))
    f_k = max(10.0, min(sample_rate * 0.48, float(freq_hz)))
    q_safe = max(1.0, min(100.0, float(q)))
    w_k = 2.0 * math.pi * f_k / sample_rate
    delta_f = f_k / q_safe
    r = max(0.5, min(0.9999, 1.0 - (math.pi * delta_f / sample_rate)))
    cos_wk = math.cos(w_k)
    return BiquadCoeffs(
        b0=1.0,
        b1=-2.0 * cos_wk,
        b2=1.0,
        a0=1.0,
        a1=-2.0 * r * cos_wk,
        a2=r * r,
    )


# ── 1.7 Harmonic Bass Exciter: Chebyshev Polynomials ─────────────────────────

def chebyshev_t2(x: float) -> float:
    """Second-order Chebyshev polynomial T2(x) = 2x² - 1 (2nd harmonic 2f0)."""
    return 2.0 * x * x - 1.0


def chebyshev_t3(x: float) -> float:
    """Third-order Chebyshev polynomial T3(x) = 4x³ - 3x (3rd harmonic 3f0)."""
    return 4.0 * x * x * x - 3.0 * x


def chebyshev_exciter_sample(x: float, x_lp: float, c2: float = 0.25, c3: float = 0.15) -> float:
    """Missing-fundamental harmonic bass exciter: y_exc = x + c2·T2(x_LP) + c3·T3(x_LP)."""
    return x + c2 * chebyshev_t2(x_lp) + c3 * chebyshev_t3(x_lp)


# ── 1.8 Binaural Beats Frequency Bands ───────────────────────────────────────

BINAURAL_BANDS: dict[str, dict[str, float | str]] = {
    "delta": {"carrier": 200.0, "beat": 2.5,  "range": "0.5–4 Hz",  "label": "Delta (Deep Sleep / Recovery)"},
    "theta": {"carrier": 200.0, "beat": 6.0,  "range": "4–8 Hz",    "label": "Theta (Meditation / Creativity)"},
    "alpha": {"carrier": 200.0, "beat": 10.0, "range": "8–13 Hz",   "label": "Alpha (Relaxed Focus / Study)"},
    "beta":  {"carrier": 200.0, "beat": 18.0, "range": "13–30 Hz",  "label": "Beta (Active Concentration)"},
    "gamma": {"carrier": 200.0, "beat": 40.0, "range": "30–50 Hz",  "label": "Gamma (Peak Cognition)"},
}


# ── 1.10 Bauer Stereo Crossfeed Parameters ───────────────────────────────────

@dataclass(frozen=True)
class CrossfeedProfile:
    name: str
    cutoff_hz: float      # Head-shadow lowpass ω_c / (2π)
    itd_us: float         # Interaural Time Difference (≈ 260 μs)
    strength: float       # FFmpeg crossfeed strength (0.0..1.0)
    range_val: float      # FFmpeg crossfeed range (0.0..1.0)
    slope: float          # FFmpeg crossfeed slope (0.01..1.0)


CROSSFEED_PROFILES: dict[str, CrossfeedProfile] = {
    "default": CrossfeedProfile("Default Bauer (bs2b)", 700.0, 260.0, 0.25, 0.50, 0.50),
    "cmoy":    CrossfeedProfile("Chu Moy (Gentle)",     700.0, 260.0, 0.20, 0.45, 0.45),
    "meier":   CrossfeedProfile("Jan Meier (Natural)",  650.0, 275.0, 0.30, 0.55, 0.50),
    "jan":     CrossfeedProfile("Studio Reference",     750.0, 240.0, 0.35, 0.60, 0.55),
}


# ── 1.11 True-Peak Limiter Ceiling (ITU-R BS.1770) ───────────────────────────

TRUE_PEAK_CEILING_DBTP: float = -1.0
TRUE_PEAK_CEILING_LINEAR: float = 10.0 ** (TRUE_PEAK_CEILING_DBTP / 20.0)  # ≈ 0.8912509


def sinc_interpolate_4x_peak(samples: Sequence[float], half_taps: int = 4) -> float:
    """
    Estimate 4× oversampled sinc-interpolated true peak:
        x_TP(t) = Σ x[n] · sinc((t - n·T_s) / T_s)
    """
    n = len(samples)
    if n == 0:
        return 0.0
    max_abs = max(abs(x) for x in samples)
    if n < 3:
        return max_abs

    for i in range(n - 1):
        for q in (0.25, 0.5, 0.75):
            t = i + q
            acc = 0.0
            lo = max(0, i - half_taps + 1)
            hi = min(n, i + half_taps + 1)
            for k in range(lo, hi):
                d = t - k
                if abs(d) < 1e-12:
                    w = 1.0
                else:
                    pi_d = math.pi * d
                    w = math.sin(pi_d) / pi_d
                acc += samples[k] * w
            a = abs(acc)
            if a > max_abs:
                max_abs = a
    return max_abs


# ── 1.12 Sabine Acoustic Room RT60 & Schroeder/FDN Reflection Matrix ─────────

@dataclass(frozen=True)
class RoomAcoustics:
    name: str
    volume_m3: float
    surface_absorption: float   # Σ S_i · α_i  (Sabins, m²)
    delays_ms: tuple[int, ...]
    damping_hz: int

    @property
    def rt60_seconds(self) -> float:
        """Sabine's acoustic formula: RT60 = (0.161 · V) / (Σ S_i · α_i)."""
        return sabine_rt60(self.volume_m3, self.surface_absorption)

    @property
    def reflection_gains(self) -> tuple[float, ...]:
        """Reflection tap gains g_m = 10^(-3 · τ_m / RT60) clamped for FFmpeg aecho stability."""
        rt = self.rt60_seconds
        return tuple(
            round(max(0.08, min(0.75, schroeder_tap_gain(d_ms / 1000.0, rt))), 3)
            for d_ms in self.delays_ms
        )


def sabine_rt60(volume_m3: float, total_absorption_sabins: float) -> float:
    """Sabine's formula: RT60 = (0.161 · V) / (Σ S_i · α_i)."""
    if volume_m3 <= 0.0 or total_absorption_sabins <= 0.0:
        return 0.1
    return (0.161 * volume_m3) / total_absorption_sabins


def schroeder_tap_gain(delay_seconds: float, rt60_seconds: float) -> float:
    """Schroeder/FDN comb decay gain: g_m = 10^(-3 · τ_m / RT60)."""
    if rt60_seconds <= 1e-6:
        return 0.0
    return 10.0 ** (-3.0 * delay_seconds / rt60_seconds)


ROOM_ENVIRONMENTS: dict[str, RoomAcoustics] = {
    "car":       RoomAcoustics("Car Cabin",        volume_m3=3.5,     surface_absorption=2.8,    delays_ms=(11, 19, 29),       damping_hz=5500),
    "studio":    RoomAcoustics("Acoustic Studio",  volume_m3=65.0,    surface_absorption=28.0,   delays_ms=(18, 33, 52),       damping_hz=9500),
    "cathedral": RoomAcoustics("Grand Cathedral",  volume_m3=18000.0, surface_absorption=850.0,  delays_ms=(53, 107, 179, 263), damping_hz=6200),
    "stadium":   RoomAcoustics("Open Stadium",     volume_m3=65000.0, surface_absorption=4200.0, delays_ms=(67, 137, 223, 331), damping_hz=7200),
}


# ── 1.13 / 1.15 / 1.9: Pure-Python Radix-2 FFT, Hilbert Transform & Cepstrum ─

def _next_pow2(n: int) -> int:
    p = 1
    while p < n:
        p <<= 1
    return p


@functools.lru_cache(maxsize=16)
def _fft_tables(n: int) -> tuple[tuple[int, ...], tuple[tuple[int, tuple[complex, ...]], ...]]:
    """Precompute bit-reversal index map and per-stage twiddle factors for power-of-2 FFT size n."""
    bitrev = list(range(n))
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            bitrev[i], bitrev[j] = bitrev[j], bitrev[i]

    stages: list[tuple[int, tuple[complex, ...]]] = []
    length = 2
    while length <= n:
        half = length >> 1
        ang = -2.0 * math.pi / length
        twiddles = tuple(cmath.exp(1j * ang * k) for k in range(half))
        stages.append((length, twiddles))
        length <<= 1
    return tuple(bitrev), tuple(stages)


def fft_radix2(x: Sequence[complex | float]) -> list[complex]:
    """Iterative Cooley-Tukey radix-2 FFT (zero-padded to next power of 2; NumPy-accelerated if available)."""
    n_orig = len(x)
    if n_orig == 0:
        return []
    n = _next_pow2(n_orig)
    if _np is not None:
        return _np.fft.fft(_np.asarray(x, dtype=_np.complex128), n=n).tolist()
    bitrev, stages = _fft_tables(n)

    # Apply bit-reversal permutation directly during copy/zero-pad
    buf: list[complex] = [0j] * n
    for i in range(n):
        src = bitrev[i]
        if src < n_orig:
            buf[i] = complex(x[src])

    for length, twiddles in stages:
        half = length >> 1
        for i in range(0, n, length):
            for k in range(half):
                u = buf[i + k]
                v = buf[i + k + half] * twiddles[k]
                buf[i + k] = u + v
                buf[i + k + half] = u - v
    return buf


def ifft_radix2(x: Sequence[complex]) -> list[complex]:
    """Inverse radix-2 FFT via conjugate symmetry."""
    n = len(x)
    if n == 0:
        return []
    conj_in = [v.conjugate() for v in x]
    fwd = fft_radix2(conj_in)
    inv_n = 1.0 / len(fwd)
    return [v.conjugate() * inv_n for v in fwd]


def hilbert_analytic_envelope(signal: Sequence[float]) -> tuple[list[float], list[float]]:
    """
    Discrete Hilbert transform H{x[n]} and instantaneous analytic envelope (Feature 1.15):
        z[n] = x[n] + j · H{x[n]}
        A_inst[n] = √(x[n]² + H{x[n]}²)

    Returns (hilbert_imag, analytic_envelope) truncated to original signal length.
    """
    n_orig = len(signal)
    if n_orig == 0:
        return [], []
    spec = fft_radix2(signal)
    n = len(spec)
    # Frequency-domain analytic signal multiplier:
    # H[0] = 1, H[N/2] = 1, H[1..N/2-1] = 2, H[N/2+1..N-1] = 0
    h_spec: list[complex] = [0j] * n
    h_spec[0] = spec[0]
    half = n >> 1
    if half > 0:
        h_spec[half] = spec[half]
    for k in range(1, half):
        h_spec[k] = 2.0 * spec[k]

    analytic = ifft_radix2(h_spec)[:n_orig]
    imag_part = [z.imag for z in analytic]
    envelope = [math.hypot(z.real, z.imag) for z in analytic]
    return imag_part, envelope


def compute_cepstrum(signal: Sequence[float]) -> list[float]:
    """
    Real cepstrum via cepstral liftering (Feature 1.13):
        C[q] = F⁻¹{ log |F{x[n]}| }
    """
    if not signal:
        return []
    spec = fft_radix2(signal)
    log_mag = [complex(math.log(max(abs(v), 1e-12)), 0.0) for v in spec]
    ceps = ifft_radix2(log_mag)
    return [c.real for c in ceps[:len(signal)]]


def compute_sibilance_ratio(signal: Sequence[float], sample_rate: float = 48000.0) -> float:
    """
    Compute sibilance-to-broadband spectral energy ratio ρ_sib (Feature 1.9):
        ρ_sib = ∫_{4kHz}^{8kHz} |X(f)|² df / ∫_{20Hz}^{20kHz} |X(f)|² df
    """
    if not signal:
        return 0.0
    spec = fft_radix2(signal)
    n = len(spec)
    sib_energy = 0.0
    total_energy = 0.0
    for k in range(1, n // 2):
        freq = (k * sample_rate) / n
        power = spec[k].real ** 2 + spec[k].imag ** 2
        if 20.0 <= freq <= 20000.0:
            total_energy += power
            if 4000.0 <= freq <= 8000.0:
                sib_energy += power
    if total_energy <= 1e-15:
        return 0.0
    return sib_energy / total_energy


# ── 1.16 ISO 226 Fletcher-Munson Equal-Loudness Volume Compensation ──────────

# Reference perceptual differential ΔL(f) = L_40(f) - L_80(f) in dB (ISO 226:2003 anchors)
# Scaled conservatively for music playback so quiet listening stays warm without clipping.
_ISO226_DELTA_ANCHORS: tuple[tuple[float, float], ...] = (
    (60.0,    9.0),    # Deep bass warmth lift
    (120.0,   5.5),    # Mid-bass body
    (1000.0,  0.0),    # Reference 1 kHz (0 dB anchor)
    (4000.0,  2.0),    # Vocal presence
    (10000.0, 4.5),    # High-frequency sparkle/air
)


def fletcher_munson_compensation(
    volume: float,
    threshold_volume: float = 0.60,
) -> dict[float, float]:
    """
    Compute ISO 226 Fletcher-Munson equal-loudness compensation gains (dB) per anchor freq:
        G_comp(f, v) = max(0, (1 - v) · [L_40(f) - L_80(f)])   when v < 0.60
    Returns empty dict (0 dB compensation) when volume >= threshold_volume.
    """
    v = max(0.0, min(2.0, float(volume)))
    if v >= threshold_volume:
        return {}
    # Smoothly scale from 0 at threshold_volume up to full contour near 15% volume
    factor = max(0.0, min(1.0, (threshold_volume - v) / threshold_volume)) * (1.0 - v)
    gains: dict[float, float] = {}
    for freq, delta_l in _ISO226_DELTA_ANCHORS:
        g = max(0.0, min(9.0, factor * delta_l))
        if g >= 0.2:
            gains[freq] = round(g, 2)
    return gains


# ── 1.17 Stereo Phase Correlation (Pearson ρ_LR) ─────────────────────────────

def stereo_phase_correlation(left: Sequence[float], right: Sequence[float]) -> float:
    """
    Rolling Pearson stereo phase correlation ρ_LR ∈ [-1, +1]:
        ρ_LR = Σ(x_L[n] · x_R[n]) / √(Σ x_L[n]² · Σ x_R[n]²)
    """
    n = min(len(left), len(right))
    if n == 0:
        return 1.0
    dot = 0.0
    norm_l = 0.0
    norm_r = 0.0
    for i in range(n):
        l_val = left[i]
        r_val = right[i]
        dot += l_val * r_val
        norm_l += l_val * l_val
        norm_r += r_val * r_val
    denom = math.sqrt(norm_l * norm_r)
    if denom <= 1e-12:
        return 1.0  # Silence is phase-safe
    return max(-1.0, min(1.0, dot / denom))


def stereo_phase_correlation_pcm(pcm_stereo_s16: bytes) -> float:
    """Fast Pearson stereo phase correlation directly on interleaved s16le stereo bytes."""
    usable = (len(pcm_stereo_s16) // 4) * 4
    if usable < 4:
        return 1.0
    if _np is not None:
        lr = _np.frombuffer(pcm_stereo_s16[:usable], dtype="<i2").reshape(-1, 2).astype(_np.float64)
        l_ch = lr[:, 0]
        r_ch = lr[:, 1]
        norm_l = float(_np.dot(l_ch, l_ch))
        norm_r = float(_np.dot(r_ch, r_ch))
        denom = math.sqrt(norm_l * norm_r)
        if denom <= 1e-9:
            return 1.0
        return max(-1.0, min(1.0, float(_np.dot(l_ch, r_ch)) / denom))
    samples = array.array("h")
    samples.frombytes(pcm_stereo_s16[:usable])
    dot = 0.0
    norm_l = 0.0
    norm_r = 0.0
    for i in range(0, len(samples), 2):
        l_val = float(samples[i])
        r_val = float(samples[i + 1])
        dot += l_val * r_val
        norm_l += l_val * l_val
        norm_r += r_val * r_val
    denom = math.sqrt(norm_l * norm_r)
    if denom <= 1e-9:
        return 1.0
    return max(-1.0, min(1.0, dot / denom))


# ── 1.18 Linkwitz-Riley 4th-Order HPF Squared Magnitude ──────────────────────

def linkwitz_riley_4th_hpf_mag_sq(freq_hz: float, cutoff_hz: float = 25.0) -> float:
    """
    24 dB/octave Linkwitz-Riley 4th-order high-pass filter squared magnitude:
        |H(jω)|² = (ω / ω_c)⁸ / (1 + (ω / ω_c)⁴)²
    At f = f_c, |H(jω_c)|² = 0.25 (-6.02 dB).
    """
    if not (math.isfinite(freq_hz) and math.isfinite(cutoff_hz)) or freq_hz <= 0.0 or cutoff_hz <= 0.0:
        return 0.0
    inv_ratio = cutoff_hz / freq_hz
    if inv_ratio > 1e50:
        return 0.0
    inv4 = inv_ratio ** 4
    return 1.0 / ((1.0 + inv4) ** 2)


# ── 1.19 Loudness-Matched A/B Compare: Exact RMS Gain Delta ──────────────────

def pcm_rms_linear(pcm_s16: bytes) -> float:
    """Compute normalized linear RMS ∈ [0.0, 1.0] of 16-bit signed PCM bytes."""
    usable = (len(pcm_s16) // 2) * 2
    if usable < 2:
        return 0.0
    if _np is not None:
        arr = _np.frombuffer(pcm_s16[:usable], dtype="<i2").astype(_np.float64) * (1.0 / 32768.0)
        return float(math.sqrt(float(_np.mean(arr * arr))))
    samples = array.array("h")
    samples.frombytes(pcm_s16[:usable])
    if not samples:
        return 0.0
    acc = 0.0
    inv = 1.0 / 32768.0
    for s in samples:
        v = s * inv
        acc += v * v
    return math.sqrt(acc / len(samples))


def rms_gain_delta_db(rms_dry: float, rms_wet: float, clamp_db: float = 12.0) -> float:
    """
    Exact RMS gain delta for loudness-matched A/B compare:
        ΔG_RMS = 20 · log10(RMS_dry / RMS_wet)
    (Note: when auditioning DRY to match WET loudness, apply -ΔG_RMS = 20·log10(RMS_wet / RMS_dry).)
    """
    if rms_dry <= 1e-9 or rms_wet <= 1e-9:
        return 0.0
    delta = 20.0 * math.log10(rms_dry / rms_wet)
    return max(-clamp_db, min(clamp_db, round(delta, 2)))
