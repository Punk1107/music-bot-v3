# -*- coding: utf-8 -*-
"""
intelligence/spectral.py — Local Spectral & Audio Signal Processing Engine (Gen 6.0 Domain 2).

Pure Python stdlib + `dsp.math_ops.fft_radix2` + local FFmpeg PCM decoding.
Zero cloud APIs, zero external pip packages.

Covers:
  - 2.1 Local Perceptual Audio Fingerprinting (32-bit constellation hashes + Jaccard)
  - 2.2 Acoustic Mood & Energy Matrix Clustering (3D [μ_SC, μ_ZCR, σ_RMS] + Mahalanobis)
  - 2.4 Harmonic Camelot Key Detection (12-bin Chroma + Krumhansl-Schmuckler + Camelot distance)
  - 2.5 Real-Time Local Chord Detection (500ms Chromagram + Viterbi HMM)
  - 2.6 Dynamic Range (DR) Crest-Factor Score (top 20% 3-second blocks, DR1–DR14+)
  - 2.7 Automated Structure Segmentation (Cosine Self-Similarity + Foote Checkerboard Kernel)
  - 2.12 Spectral Flux & Adaptive Onset Detection (Jump to Drop + sub-20ms Loop A-B snapping)
"""

from __future__ import annotations

import array
import asyncio
import functools
import logging
import math
import statistics
import subprocess
from dataclasses import dataclass, field
from typing import Optional, Sequence

from dsp.math_ops import fft_radix2

try:
    import numpy as _np  # type: ignore[import-not-found]
except ImportError:
    _np = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# ── PCM Helpers ───────────────────────────────────────────────────────────────

def pcm_bytes_to_floats(pcm_s16_mono: bytes) -> list[float]:
    """Convert 16-bit signed little-endian mono PCM bytes to normalized floats in [-1.0, 1.0]."""
    usable = (len(pcm_s16_mono) // 2) * 2
    if usable < 2:
        return []
    arr = array.array("h")
    arr.frombytes(pcm_s16_mono[:usable])
    inv = 1.0 / 32768.0
    return [s * inv for s in arr]


def _hann_window(n: int) -> list[float]:
    if n <= 1:
        return [1.0] * n
    return [0.5 * (1.0 - math.cos(2.0 * math.pi * i / (n - 1))) for i in range(n)]


def _frame_magnitude_spectra(
    samples: Sequence[float],
    frame_size: int = 256,
    hop_size: int = 128,
) -> list[list[float]]:
    """Compute magnitude spectra |X[k]| (bins 0..frame_size//2) for overlapping Hann frames."""
    n = len(samples)
    if n < frame_size:
        return []
    win = _hann_window(frame_size)
    half = frame_size // 2
    spectra: list[list[float]] = []
    for start in range(0, n - frame_size + 1, hop_size):
        frame = [samples[start + i] * win[i] for i in range(frame_size)]
        spec = fft_radix2(frame)
        spectra.append([math.hypot(spec[k].real, spec[k].imag) for k in range(half + 1)])
    return spectra


# ── 2.1 Local Perceptual Audio Fingerprinting & Deduplication ─────────────────

def extract_constellation_fingerprint(
    pcm_mono_s16: bytes,
    sample_rate: int = 8000,
    max_seconds: float = 20.0,
) -> set[int]:
    """
    Extract 2D spectrogram constellation peaks (f1, f2, Δt) from the first `max_seconds`
    of decoded mono PCM into 32-bit combinatorial hashes:
        h = (f1 << 20) | (f2 << 10) | (Δt & 0x3FF)
    """
    samples = pcm_bytes_to_floats(pcm_mono_s16)
    if not samples:
        return set()
    max_samples = int(sample_rate * max_seconds)
    samples = samples[:max_samples]

    frame_size = 256
    hop_size = 128
    spectra = _frame_magnitude_spectra(samples, frame_size=frame_size, hop_size=hop_size)
    if len(spectra) < 4:
        return set()

    # Logarithmic frequency bands over bins 1..128 (0..4 kHz at 8 kHz SR)
    bands = ((2, 8), (8, 18), (18, 36), (36, 72), (72, 128))
    peaks: list[tuple[int, int]] = []  # (frame_idx, bin_idx)

    for t_idx, mag in enumerate(spectra):
        band_peaks: list[tuple[float, int]] = []
        for lo, hi in bands:
            hi_c = min(hi, len(mag))
            if lo >= hi_c:
                continue
            best_bin = lo
            best_val = mag[lo]
            for b in range(lo + 1, hi_c):
                if mag[b] > best_val:
                    best_val = mag[b]
                    best_bin = b
            if best_val > 1e-4:
                band_peaks.append((best_val, best_bin))
        if not band_peaks:
            continue
        mean_pk = sum(v for v, _ in band_peaks) / len(band_peaks)
        for val, b in band_peaks:
            if val >= mean_pk * 0.85:
                peaks.append((t_idx, b))

    # Combinatorial hashing of anchor peak (t1, f1) with target peaks (t2, f2)
    hashes: set[int] = set()
    n_peaks = len(peaks)
    fan_out = 5
    for i in range(n_peaks):
        t1, f1 = peaks[i]
        paired = 0
        for j in range(i + 1, n_peaks):
            t2, f2 = peaks[j]
            dt = t2 - t1
            if dt <= 0:
                continue
            if dt > 40:
                break
            h = ((f1 & 0x3FF) << 20) | ((f2 & 0x3FF) << 10) | (dt & 0x3FF)
            hashes.add(h)
            paired += 1
            if paired >= fan_out:
                break
    return hashes


def fingerprint_jaccard(fp_a: set[int], fp_b: set[int]) -> float:
    """Compute Jaccard similarity J(A, B) = |A ∩ B| / |A ∪ B|."""
    if not fp_a or not fp_b:
        return 0.0
    inter = len(fp_a & fp_b)
    union = len(fp_a | fp_b)
    return inter / union if union > 0 else 0.0


def is_audio_fingerprint_duplicate(fp_a: set[int], fp_b: set[int], threshold: float = 0.35) -> bool:
    """Return True if perceptual audio fingerprint Jaccard similarity >= 0.35."""
    return fingerprint_jaccard(fp_a, fp_b) >= threshold


# ── 2.2 Acoustic Mood & Energy Matrix Clustering (Mahalanobis Distance) ───────

# Calibrated 3D centroids μ_c = [μ_SC (Hz), μ_ZCR, σ_RMS] and diagonal inverse variances Σ_c⁻¹
# for 8 kHz mono audio frames.
MOOD_CENTROIDS: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "chill":       ((900.0,  0.045, 0.035), (1.0 / (450.0 ** 2), 1.0 / (0.030 ** 2), 1.0 / (0.030 ** 2))),
    "focus":       ((1350.0, 0.075, 0.060), (1.0 / (500.0 ** 2), 1.0 / (0.035 ** 2), 1.0 / (0.035 ** 2))),
    "party":       ((1950.0, 0.130, 0.115), (1.0 / (550.0 ** 2), 1.0 / (0.045 ** 2), 1.0 / (0.045 ** 2))),
    "high_energy": ((2650.0, 0.200, 0.175), (1.0 / (650.0 ** 2), 1.0 / (0.060 ** 2), 1.0 / (0.060 ** 2))),
}


def compute_acoustic_vector(
    pcm_mono_s16: bytes,
    sample_rate: int = 8000,
) -> tuple[float, float, float]:
    """
    Compute 3D acoustic vector v = [μ_SC, μ_ZCR, σ_RMS]:
      - SC  = Σ f_k |X[k]| / Σ |X[k]|
      - ZCR = (1 / (2(N-1))) · Σ |sgn(x[n]) - sgn(x[n-1])|
      - RMS = √((1/N) Σ x[n]²), with σ_RMS capturing dynamic energy intensity
    """
    samples = pcm_bytes_to_floats(pcm_mono_s16)
    if len(samples) < 256:
        return (1200.0, 0.08, 0.05)

    frame_size = 256
    hop_size = 256
    win = _hann_window(frame_size)
    half = frame_size // 2
    bin_hz = sample_rate / float(frame_size)

    sc_vals: list[float] = []
    zcr_vals: list[float] = []
    rms_vals: list[float] = []

    for start in range(0, len(samples) - frame_size + 1, hop_size):
        chunk = samples[start : start + frame_size]
        # RMS
        rms = math.sqrt(sum(x * x for x in chunk) / frame_size)
        rms_vals.append(rms)

        # ZCR = (1 / (2(N-1))) * Σ |sgn(x[n]) - sgn(x[n-1])|
        zc = 0
        prev_s = 1 if chunk[0] >= 0.0 else -1
        for x in chunk[1:]:
            cur_s = 1 if x >= 0.0 else -1
            if cur_s != prev_s:
                zc += 1
                prev_s = cur_s
        zcr_vals.append(zc / float(frame_size - 1))

        # Spectral Centroid
        spec = fft_radix2([chunk[i] * win[i] for i in range(frame_size)])
        num = 0.0
        den = 0.0
        for k in range(1, half + 1):
            m = math.hypot(spec[k].real, spec[k].imag)
            num += (k * bin_hz) * m
            den += m
        if den > 1e-9:
            sc_vals.append(num / den)

    mu_sc = sum(sc_vals) / len(sc_vals) if sc_vals else 1200.0
    mu_zcr = sum(zcr_vals) / len(zcr_vals) if zcr_vals else 0.08
    # Combine RMS spread & mean so sustained loud tracks and punchy tracks both reflect energy
    if len(rms_vals) >= 2:
        mean_rms = sum(rms_vals) / len(rms_vals)
        std_rms = math.sqrt(sum((r - mean_rms) ** 2 for r in rms_vals) / len(rms_vals))
        energy_metric = 0.6 * mean_rms + 0.4 * std_rms
    else:
        energy_metric = rms_vals[0] if rms_vals else 0.05

    return (round(mu_sc, 2), round(mu_zcr, 4), round(energy_metric, 4))


def mahalanobis_distance(
    v: Sequence[float],
    mu: Sequence[float],
    inv_cov_diag: Sequence[float],
) -> float:
    """Mahalanobis distance D_M(v, μ_c) = √((v - μ_c)ᵀ Σ_c⁻¹ (v - μ_c))."""
    acc = 0.0
    for x, m, inv_var in zip(v, mu, inv_cov_diag):
        d = x - m
        acc += d * d * inv_var
    return math.sqrt(max(0.0, acc))


def classify_mood(acoustic_vec: tuple[float, float, float]) -> tuple[str, dict[str, float]]:
    """
    Assign a track to one of {chill, focus, party, high_energy} via minimum Mahalanobis distance.
    Returns (best_mood, {mood: distance}).
    """
    dists: dict[str, float] = {}
    for mood, (mu, inv_diag) in MOOD_CENTROIDS.items():
        dists[mood] = round(mahalanobis_distance(acoustic_vec, mu, inv_diag), 4)
    best = min(dists, key=lambda m: dists[m])
    return best, dists


# ── 2.4 Harmonic Camelot Key Detection (Krumhansl-Schmuckler) ─────────────────

_PITCH_NAMES: tuple[str, ...] = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")

# Krumhansl-Schmuckler key-finding profiles (C major & C minor)
_KS_MAJOR: tuple[float, ...] = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
_KS_MINOR: tuple[float, ...] = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)

# Pitch class (0=C .. 11=B) + mode ('major' / 'minor') -> Camelot (number 1..12, letter 'B'/'A')
_CAMELOT_MAJOR: dict[int, tuple[int, str]] = {
    0: (8, "B"),   # C major
    1: (3, "B"),   # Db / C# major
    2: (10, "B"),  # D major
    3: (5, "B"),   # Eb major
    4: (12, "B"),  # E major
    5: (7, "B"),   # F major
    6: (2, "B"),   # F# / Gb major
    7: (9, "B"),   # G major
    8: (4, "B"),   # Ab major
    9: (11, "B"),  # A major
    10: (6, "B"),  # Bb major
    11: (1, "B"),  # B major
}

_CAMELOT_MINOR: dict[int, tuple[int, str]] = {
    0: (5, "A"),   # C minor
    1: (12, "A"),  # C# minor
    2: (7, "A"),   # D minor
    3: (2, "A"),   # Eb minor
    4: (9, "A"),   # E minor
    5: (4, "A"),   # F minor
    6: (11, "A"),  # F# minor
    7: (6, "A"),   # G minor
    8: (1, "A"),   # Ab / G# minor
    9: (8, "A"),   # A minor
    10: (3, "A"),  # Bb minor
    11: (10, "A"), # B minor
}


@functools.lru_cache(maxsize=16)
def _chroma_bin_lut(n_bins: int, sample_rate: float, fft_size: int) -> tuple[tuple[int, int], ...]:
    """Cached (bin_idx, pitch_class) lookup table eliminating per-frame math.log2 calls."""
    bin_hz = sample_rate / float(fft_size)
    lut: list[tuple[int, int]] = []
    for k in range(1, n_bins):
        freq = k * bin_hz
        if 65.0 <= freq <= 2200.0:
            midi = 69.0 + 12.0 * math.log2(freq / 440.0)
            lut.append((k, int(round(midi)) % 12))
    return tuple(lut)


def compute_chroma_frame(
    mag_spectrum: Sequence[float],
    sample_rate: float = 8000.0,
    fft_size: int = 1024,
) -> list[float]:
    """Project FFT magnitude bins onto a 12-bin Pitch Class Profile c ∈ R^12."""
    chroma = [0.0] * 12
    for k, pc in _chroma_bin_lut(len(mag_spectrum), sample_rate, fft_size):
        mag = mag_spectrum[k]
        if mag > 1e-9:
            chroma[pc] += mag * mag
    norm = math.sqrt(sum(v * v for v in chroma))
    if norm > 1e-12:
        chroma = [v / norm for v in chroma]
    return chroma


def _pearson_corr(x: Sequence[float], y: Sequence[float]) -> float:
    n = len(x)
    if n == 0 or len(y) != n:
        return 0.0
    mx = sum(x) / n
    my = sum(y) / n
    num = 0.0
    dx2 = 0.0
    dy2 = 0.0
    for a, b in zip(x, y):
        da = a - mx
        db = b - my
        num += da * db
        dx2 += da * da
        dy2 += db * db
    den = math.sqrt(dx2 * dy2)
    return num / den if den > 1e-12 else 0.0


def detect_camelot_key(
    pcm_mono_s16: bytes,
    sample_rate: int = 8000,
) -> tuple[str, str, float]:
    """
    Detect musical key & Camelot Wheel code via 12-bin Pitch Class Profile
    correlated with Krumhansl-Schmuckler templates.

    Returns (camelot_code, key_name, confidence) e.g. ("8B", "C Major", 0.91).
    """
    samples = pcm_bytes_to_floats(pcm_mono_s16)
    if len(samples) < 1024:
        return ("8A", "A Minor", 0.0)

    fft_size = 1024
    hop_size = 1024
    spectra = _frame_magnitude_spectra(samples, frame_size=fft_size, hop_size=hop_size)
    if not spectra:
        return ("8A", "A Minor", 0.0)

    agg_chroma = [0.0] * 12
    for mag in spectra:
        c = compute_chroma_frame(mag, sample_rate=sample_rate, fft_size=fft_size)
        for i in range(12):
            agg_chroma[i] += c[i]

    best_r = -2.0
    best_cam = "8B"
    best_name = "C Major"
    for root in range(12):
        # Rotate template so index 0 aligns with `root`
        maj_tpl = [_KS_MAJOR[(i - root) % 12] for i in range(12)]
        r_maj = _pearson_corr(agg_chroma, maj_tpl)
        if r_maj > best_r:
            best_r = r_maj
            num, let = _CAMELOT_MAJOR[root]
            best_cam = f"{num}{let}"
            best_name = f"{_PITCH_NAMES[root]} Major"

        min_tpl = [_KS_MINOR[(i - root) % 12] for i in range(12)]
        r_min = _pearson_corr(agg_chroma, min_tpl)
        if r_min > best_r:
            best_r = r_min
            num, let = _CAMELOT_MINOR[root]
            best_cam = f"{num}{let}"
            best_name = f"{_PITCH_NAMES[root]} Minor"

    return (best_cam, best_name, round(max(0.0, best_r), 3))


def parse_camelot(code: str) -> Optional[tuple[int, str]]:
    """Parse a Camelot string like '8A' or '12B' into (number, mode_letter)."""
    if not code:
        return None
    s = code.strip().upper()
    if len(s) < 2 or s[-1] not in ("A", "B"):
        return None
    try:
        num = int(s[:-1])
        if 1 <= num <= 12:
            return (num, s[-1])
    except ValueError:
        return None
    return None


def camelot_distance(cam1: Optional[str], cam2: Optional[str]) -> int:
    """
    Camelot Wheel harmonic distance:
        d_Cam((n1, m1), (n2, m2)) = min(|n1 - n2|, 12 - |n1 - n2|) + I[m1 != m2]
    """
    p1 = parse_camelot(cam1 or "")
    p2 = parse_camelot(cam2 or "")
    if not p1 or not p2:
        return 3  # neutral penalty when unknown
    n1, m1 = p1
    n2, m2 = p2
    diff = abs(n1 - n2)
    ring_dist = min(diff, 12 - diff)
    return ring_dist + (1 if m1 != m2 else 0)


# ── 2.5 Real-Time Local Chord Detection (Viterbi HMM) ─────────────────────────

def _build_chord_templates() -> tuple[list[str], list[list[float]]]:
    """Build 48 chord templates (12 roots × {maj, min, 7, maj7, m7} -> 60 chords)."""
    labels: list[str] = []
    templates: list[list[float]] = []
    qualities = (
        ("",     (0, 4, 7)),          # Major triad
        ("m",    (0, 3, 7)),          # Minor triad
        ("7",    (0, 4, 7, 10)),      # Dominant 7th
        ("maj7", (0, 4, 7, 11)),      # Major 7th
        ("m7",   (0, 3, 7, 10)),      # Minor 7th
    )
    for root in range(12):
        for suffix, intervals in qualities:
            vec = [0.0] * 12
            for iv in intervals:
                vec[(root + iv) % 12] = 1.0
            norm = math.sqrt(sum(v * v for v in vec))
            templates.append([v / norm for v in vec])
            labels.append(f"{_PITCH_NAMES[root]}{suffix}")
    return labels, templates


_CHORD_LABELS, _CHORD_TEMPLATES = _build_chord_templates()


@dataclass(frozen=True)
class ChordSegment:
    start_sec: float
    end_sec: float
    chord: str


def detect_chords_viterbi(
    pcm_mono_s16: bytes,
    sample_rate: int = 8000,
    frame_sec: float = 0.5,
) -> list[ChordSegment]:
    """
    Sliding 500ms chromagram frames decoded by a log-space Viterbi Hidden Markov Model:
        q̂_{1:T} = argmax_{q_{1:T}} Π P(c_t | q_t) · P(q_t | q_{t-1})
    """
    samples = pcm_bytes_to_floats(pcm_mono_s16)
    hop_samples = max(1024, int(round(sample_rate * frame_sec)))
    if len(samples) < 1024:
        return []

    fft_size = 1024
    win = _hann_window(fft_size)
    half = fft_size // 2

    # Build 500ms chromagram frames
    chromas: list[list[float]] = []
    for start in range(0, len(samples) - fft_size + 1, hop_samples):
        # Average up to 2 sub-windows inside the 500ms block for stable chroma
        c_acc = [0.0] * 12
        sub_offsets = [start]
        if start + hop_samples - fft_size > start:
            sub_offsets.append(start + (hop_samples - fft_size) // 2)
        for off in sub_offsets:
            spec = fft_radix2([samples[off + i] * win[i] for i in range(fft_size)])
            mag = [math.hypot(spec[k].real, spec[k].imag) for k in range(half + 1)]
            cf = compute_chroma_frame(mag, sample_rate=sample_rate, fft_size=fft_size)
            for idx in range(12):
                c_acc[idx] += cf[idx]
        norm = math.sqrt(sum(v * v for v in c_acc))
        if norm > 1e-12:
            c_acc = [v / norm for v in c_acc]
        chromas.append(c_acc)

    n_frames = len(chromas)
    n_states = len(_CHORD_LABELS)
    if n_frames == 0:
        return []

    # Log-space Viterbi decoding
    log_self = math.log(0.75)
    log_switch = math.log(0.25 / max(1, n_states - 1))
    emission_scale = 6.0  # sharpness of cosine emission likelihood

    def _emit_log(c_vec: list[float], state_idx: int) -> float:
        tpl = _CHORD_TEMPLATES[state_idx]
        cos_sim = sum(a * b for a, b in zip(c_vec, tpl))
        return emission_scale * cos_sim

    dp_prev = [_emit_log(chromas[0], s) for s in range(n_states)]
    backptr: list[list[int]] = []

    for t_idx in range(1, n_frames):
        # Global best previous state for fast O(N_states) Viterbi step!
        best_global_s = max(range(n_states), key=lambda s: dp_prev[s])
        best_global_val = dp_prev[best_global_s]

        dp_cur = [0.0] * n_states
        bp_cur = [0] * n_states
        c_vec = chromas[t_idx]
        for s in range(n_states):
            stay_score = dp_prev[s] + log_self
            switch_score = best_global_val + log_switch
            if stay_score >= switch_score:
                dp_cur[s] = stay_score + _emit_log(c_vec, s)
                bp_cur[s] = s
            else:
                dp_cur[s] = switch_score + _emit_log(c_vec, s)
                bp_cur[s] = best_global_s
        dp_prev = dp_cur
        backptr.append(bp_cur)

    # Backtrack optimal state path
    path = [0] * n_frames
    path[-1] = max(range(n_states), key=lambda s: dp_prev[s])
    for t_idx in range(n_frames - 2, -1, -1):
        path[t_idx] = backptr[t_idx][path[t_idx + 1]]

    # Collapse consecutive identical chords into clean ChordSegments
    segments: list[ChordSegment] = []
    cur_chord = _CHORD_LABELS[path[0]]
    cur_start = 0.0
    for i in range(1, n_frames):
        lbl = _CHORD_LABELS[path[i]]
        if lbl != cur_chord:
            segments.append(ChordSegment(round(cur_start, 2), round(i * frame_sec, 2), cur_chord))
            cur_chord = lbl
            cur_start = i * frame_sec
    segments.append(ChordSegment(round(cur_start, 2), round(n_frames * frame_sec, 2), cur_chord))
    return segments


def format_chord_progression(segments: Sequence[ChordSegment], max_chords: int = 8) -> str:
    """Format decoded chord timeline cleanly: 'Am7 ➔ Dm ➔ G7 ➔ Cmaj7'."""
    if not segments:
        return "—"
    return " ➔ ".join(seg.chord for seg in segments[:max_chords])


# ── 2.6 Dynamic Range (DR) Crest-Factor Score ─────────────────────────────────

def compute_dr_score(
    pcm_mono_s16: bytes,
    sample_rate: int = 8000,
    block_sec: float = 3.0,
) -> tuple[int, str, float]:
    """
    Evaluate Dynamic Range (DR) Crest-Factor across the top 20% loudest 3-second blocks:
        DR = 20 · log10(x_{peak,2} / x_{RMS,20%})

    Returns (dr_grade_int, grade_label, exact_dr_db).
    """
    samples = pcm_bytes_to_floats(pcm_mono_s16)
    if len(samples) < 256:
        return (0, "Insufficient Audio", 0.0)

    block_samples = int(sample_rate * block_sec)
    if len(samples) < block_samples:
        block_samples = max(256, len(samples) // 3)

    block_rms: list[float] = []
    block_peaks: list[float] = []
    if _np is not None:
        arr = _np.asarray(samples, dtype=_np.float32)
        n_blocks = len(arr) // block_samples
        if n_blocks > 0:
            blocks = arr[: n_blocks * block_samples].reshape(n_blocks, block_samples)
            rms_arr = _np.sqrt(_np.mean(blocks * blocks, axis=1))
            pk_arr = _np.max(_np.abs(blocks), axis=1)
            mask = rms_arr > 1e-7
            block_rms = rms_arr[mask].tolist()
            block_peaks = pk_arr[mask].tolist()
    else:
        for start in range(0, len(samples) - block_samples + 1, block_samples):
            blk = samples[start : start + block_samples]
            rms = math.sqrt(sum(x * x for x in blk) / len(blk))
            pk = max(abs(x) for x in blk)
            if rms > 1e-7:
                block_rms.append(rms)
                block_peaks.append(pk)

    if not block_rms:
        return (0, "Silence", 0.0)

    # Top 20% loudest blocks by RMS
    block_rms.sort(reverse=True)
    top_n = max(1, int(math.ceil(len(block_rms) * 0.20)))
    top_rms = block_rms[:top_n]
    rms_20 = math.sqrt(sum(r * r for r in top_rms) / len(top_rms))

    # Second-highest peak across blocks (or overall peak if only 1 block)
    block_peaks.sort(reverse=True)
    peak_2 = block_peaks[1] if len(block_peaks) >= 2 else block_peaks[0]

    if rms_20 <= 1e-9 or peak_2 <= 1e-9:
        return (0, "Silence", 0.0)

    dr_db = max(0.0, 20.0 * math.log10(peak_2 / rms_20))
    dr_int = max(1, min(20, int(round(dr_db))))

    if dr_int <= 5:
        label = "Brickwalled / Heavily Compressed"
    elif dr_int <= 8:
        label = "Modern Loud Master"
    elif dr_int <= 11:
        label = "Balanced Dynamic Master"
    elif dr_int <= 13:
        label = "High Dynamic Range"
    else:
        label = "Audiophile Master (DR14+)"
    return (dr_int, label, round(dr_db, 2))


# ── 2.7 Automated Structure Segmentation (Foote Checkerboard Novelty) ─────────

@dataclass(frozen=True)
class TrackSegment:
    start_sec: float
    end_sec: float
    label: str
    energy: float


def _foote_checkerboard_kernel(half_width: int) -> list[list[float]]:
    """Gaussian-tapered Foote Checkerboard Novelty Kernel K_L of size (2L+1)×(2L+1)."""
    size = 2 * half_width + 1
    sigma = max(1.0, half_width / 2.0)
    kernel = [[0.0] * size for _ in range(size)]
    for p in range(-half_width, half_width + 1):
        for q in range(-half_width, half_width + 1):
            if p == 0 or q == 0:
                continue
            sign = 1.0 if (p * q > 0) else -1.0
            gauss = math.exp(-(p * p + q * q) / (2.0 * sigma * sigma))
            kernel[p + half_width][q + half_width] = sign * gauss
    return kernel


def segment_track_structure(
    pcm_mono_s16: bytes,
    sample_rate: int = 8000,
    frame_sec: float = 1.0,
    kernel_half_width: int = 3,
) -> list[TrackSegment]:
    """
    Compute Cosine Self-Similarity Matrix S_{ij} convolved with Foote Checkerboard
    Novelty Kernel K_L to detect Intro, Verse, Build-up, Drop/Chorus, and Outro boundaries.
    """
    samples = pcm_bytes_to_floats(pcm_mono_s16)
    hop = max(512, int(round(sample_rate * frame_sec)))
    if len(samples) < hop * 4:
        return []

    fft_size = 512
    win = _hann_window(fft_size)
    half = fft_size // 2

    features: list[list[float]] = []
    energies: list[float] = []
    for start in range(0, len(samples) - fft_size + 1, hop):
        blk = samples[start : start + min(hop, len(samples) - start)]
        rms = math.sqrt(sum(x * x for x in blk) / len(blk))
        energies.append(rms)

        spec = fft_radix2([samples[start + i] * win[i] for i in range(fft_size)])
        mag = [math.hypot(spec[k].real, spec[k].imag) for k in range(half + 1)]
        chroma = compute_chroma_frame(mag, sample_rate=sample_rate, fft_size=fft_size)
        # Append scaled RMS & spectral brightness for stronger structural contrast
        vec = chroma + [rms * 3.0]
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 1e-12:
            vec = [v / norm for v in vec]
        features.append(vec)

    n = len(features)
    if n < 2 * kernel_half_width + 2:
        total = round(n * frame_sec, 1)
        return [TrackSegment(0.0, total, "Main Section", round(sum(energies) / max(1, len(energies)), 4))]

    # Cosine Self-Similarity Matrix S_{ij}
    ssm = [[0.0] * n for _ in range(n)]
    for i in range(n):
        fi = features[i]
        ssm[i][i] = 1.0
        for j in range(i + 1, n):
            dot = sum(a * b for a, b in zip(fi, features[j]))
            ssm[i][j] = dot
            ssm[j][i] = dot

    # Convolve along main diagonal with Foote Checkerboard Novelty Kernel K_L
    L = kernel_half_width
    kernel = _foote_checkerboard_kernel(L)
    novelty = [0.0] * n
    for t_idx in range(L, n - L):
        acc = 0.0
        for p in range(-L, L + 1):
            row_s = ssm[t_idx + p]
            row_k = kernel[p + L]
            for q in range(-L, L + 1):
                acc += row_k[q + L] * row_s[t_idx + q]
        novelty[t_idx] = max(0.0, acc)

    # Adaptive peak picking with minimum segment spacing
    nonzero = [v for v in novelty if v > 0.0]
    thr = (sum(nonzero) / len(nonzero) + 0.5 * (statistics.pstdev(nonzero) if len(nonzero) > 1 else 0.0)) if nonzero else 0.0
    min_gap = max(3, L)
    boundaries = [0]
    for i in range(L, n - L):
        if novelty[i] >= thr and novelty[i] > novelty[i - 1] and novelty[i] >= novelty[i + 1]:
            if i - boundaries[-1] >= min_gap:
                boundaries.append(i)
    if n - boundaries[-1] >= 2:
        boundaries.append(n)
    else:
        boundaries[-1] = n

    # Label segments musically based on position and relative energy
    mean_e = sum(energies) / max(1, len(energies))
    max_e = max(energies) if energies else 1.0
    segments: list[TrackSegment] = []
    n_segs = len(boundaries) - 1
    for idx in range(n_segs):
        s_i = boundaries[idx]
        e_i = boundaries[idx + 1]
        seg_e = sum(energies[s_i:e_i]) / max(1, e_i - s_i)
        if idx == 0 and n_segs > 1 and seg_e < mean_e * 0.95:
            lbl = "Intro"
        elif idx == n_segs - 1 and n_segs > 2 and seg_e < mean_e * 0.95:
            lbl = "Outro"
        elif seg_e >= max_e * 0.80 or seg_e >= mean_e * 1.18:
            lbl = "Drop / Chorus"
        elif idx > 0 and idx < n_segs - 1 and energies[min(e_i - 1, n - 1)] > energies[s_i] * 1.25:
            lbl = "Build-up"
        else:
            lbl = "Verse"
        segments.append(TrackSegment(round(s_i * frame_sec, 1), round(e_i * frame_sec, 1), lbl, round(seg_e, 4)))
    return segments


# ── 2.12 Spectral Flux & Adaptive Onset Detection ─────────────────────────────

def detect_spectral_flux_onsets(
    pcm_mono_s16: bytes,
    sample_rate: int = 8000,
    frame_size: int = 256,
    hop_size: int = 128,
    median_window: int = 7,
    threshold_scale: float = 1.45,
) -> list[float]:
    """
    Half-wave rectified Spectral Flux onset detector with adaptive median peak threshold:
        SF(m) = Σ_k H(|X(m, k)| - |X(m-1, k)|)
    At 8 kHz with hop=128, time resolution is 16 ms (< 20 ms precision for Loop A-B snapping).
    """
    samples = pcm_bytes_to_floats(pcm_mono_s16)
    spectra = _frame_magnitude_spectra(samples, frame_size=frame_size, hop_size=hop_size)
    if len(spectra) < 3:
        return []

    flux = [0.0] * len(spectra)
    for m in range(1, len(spectra)):
        prev_mag = spectra[m - 1]
        cur_mag = spectra[m]
        acc = 0.0
        for a, b in zip(prev_mag, cur_mag):
            d = b - a
            if d > 0.0:
                acc += d
        flux[m] = acc

    half_w = max(1, median_window // 2)
    global_mean = sum(flux) / len(flux)
    hop_sec = hop_size / float(sample_rate)
    onsets: list[float] = []
    min_spacing = 0.08  # 80ms minimum inter-onset spacing

    for m in range(1, len(flux) - 1):
        lo = max(0, m - half_w)
        hi = min(len(flux), m + half_w + 1)
        local_med = statistics.median(flux[lo:hi])
        delta_m = local_med * threshold_scale + global_mean * 0.25
        if flux[m] > delta_m and flux[m] >= flux[m - 1] and flux[m] > flux[m + 1]:
            t_sec = round(m * hop_sec, 3)
            if not onsets or (t_sec - onsets[-1]) >= min_spacing:
                onsets.append(t_sec)
    return onsets


def snap_to_nearest_onset(
    target_sec: float,
    onsets: Sequence[float],
    max_window_sec: float = 0.35,
) -> float:
    """Snap a Loop A-B timestamp onto the nearest beat onset within ±max_window_sec."""
    if not onsets:
        return target_sec
    best_t = min(onsets, key=lambda o: abs(o - target_sec))
    if abs(best_t - target_sec) <= max_window_sec:
        return best_t
    return target_sec


def find_drop_timestamp(
    segments: Sequence[TrackSegment],
    onsets: Sequence[float],
) -> Optional[float]:
    """Locate the highest-energy Drop / Chorus boundary snapped to its exact onset hit."""
    if not segments:
        return onsets[0] if onsets else None
    drops = [s for s in segments if "Drop" in s.label or "Chorus" in s.label]
    target_seg = max(drops, key=lambda s: s.energy) if drops else max(segments, key=lambda s: s.energy)
    return snap_to_nearest_onset(target_seg.start_sec, onsets, max_window_sec=1.0)


# ── Local FFmpeg PCM Decoder Helper ───────────────────────────────────────────

def decode_pcm_mono_sync(
    stream_url: str,
    *,
    duration_sec: int = 30,
    sample_rate: int = 8000,
    start_offset: int = 0,
    timeout: float = 8.0,
    http_headers: Optional[dict] = None,
) -> bytes:
    """Decode up to `duration_sec` of 8 kHz mono s16le PCM locally via FFmpeg."""
    from core.audio import build_ffmpeg_header_args
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-reconnect", "1",
        "-reconnect_streamed", "1",
        "-reconnect_on_http_error", "4xx,5xx",
        *build_ffmpeg_header_args(http_headers, quote=False),
        "-ss", str(max(0, int(start_offset))),
        "-t", str(max(4, int(duration_sec))),
        "-i", stream_url,
        "-vn", "-ac", "1", "-ar", str(int(sample_rate)), "-f", "s16le", "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    except Exception as exc:
        logger.debug("intelligence.spectral: ffmpeg decode failed: %s", exc)
    return b""


async def decode_pcm_mono_async(
    stream_url: str,
    *,
    duration_sec: int = 30,
    sample_rate: int = 8000,
    start_offset: int = 0,
    timeout: float = 8.0,
    http_headers: Optional[dict] = None,
) -> bytes:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        lambda: decode_pcm_mono_sync(
            stream_url,
            duration_sec=duration_sec,
            sample_rate=sample_rate,
            start_offset=start_offset,
            timeout=timeout,
            http_headers=http_headers,
        ),
    )


__all__ = [
    "ChordSegment",
    "MOOD_CENTROIDS",
    "TrackSegment",
    "camelot_distance",
    "classify_mood",
    "compute_acoustic_vector",
    "compute_chroma_frame",
    "compute_dr_score",
    "decode_pcm_mono_async",
    "decode_pcm_mono_sync",
    "detect_camelot_key",
    "detect_chords_viterbi",
    "detect_spectral_flux_onsets",
    "extract_constellation_fingerprint",
    "find_drop_timestamp",
    "fingerprint_jaccard",
    "format_chord_progression",
    "is_audio_fingerprint_duplicate",
    "mahalanobis_distance",
    "parse_camelot",
    "pcm_bytes_to_floats",
    "segment_track_structure",
    "snap_to_nearest_onset",
]
