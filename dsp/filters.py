# -*- coding: utf-8 -*-
"""
dsp/filters.py — FFmpeg linear (-af) and multi-branch (-filter_complex) builders
for Gen 6.0 Domain 1 Psychoacoustics & Advanced Local DSP (Features 1.1 – 1.19).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional

from dsp import DSPState, ISO_10BAND_LABELS
from dsp.math_ops import (
    BINAURAL_BANDS,
    CROSSFEED_PROFILES,
    ROOM_ENVIRONMENTS,
    TRUE_PEAK_CEILING_LINEAR,
    fletcher_munson_compensation,
    fold_bpm_ratio,
    narrowband_notch_biquad,
    rbj_peaking_eq,
    smoothstep_tempo_ratio,
)

# ── 1.3 Night Mode Presets ────────────────────────────────────────────────────

NIGHTMODE_PRESETS: dict[str, str] = {
    "soft":     "compand=attacks=0.06:decays=0.45:points=-70/-70|-45/-36|-20/-14|0/-4:gain=2",
    "standard": "compand=attacks=0.05:decays=0.5:points=-70/-70|-45/-30|-20/-10|0/-3:gain=3",
    "heavy":    "compand=attacks=0.03:decays=0.6:points=-70/-70|-50/-28|-24/-10|0/-2:gain=4",
}


def build_nightmode_filter(mode: Optional[str]) -> Optional[str]:
    if not mode or mode.lower() in ("off", "none", "disable"):
        return None
    return NIGHTMODE_PRESETS.get(mode.lower().strip())


# ── 1.4 True 7.1 Surround Sound HRIR Virtualizer ──────────────────────────────

def _find_local_sofa_file() -> Optional[str]:
    candidates = [
        os.getenv("DSP_SOFA_PATH", "").strip(),
        "data/hrir/default.sofa",
        "data/hrir/mit_kemar.sofa",
    ]
    for raw in candidates:
        if not raw:
            continue
        p = Path(raw)
        if p.is_file() and p.stat().st_size > 0:
            return p.as_posix()
    return None


SURROUND_71_PRESETS: dict[str, str] = {
    "hrir71": (
        "surround=chl_out=7.1,"
        "pan=stereo"
        "|FL=0.65*FL+0.25*FR+0.50*FC+0.35*LFE+0.55*SL+0.20*SR+0.45*BL+0.18*BR"
        "|FR=0.25*FL+0.65*FR+0.50*FC+0.35*LFE+0.20*SL+0.55*SR+0.18*BL+0.45*BR,"
        "earwax"
    ),
    "wide71": (
        "surround=chl_out=7.1,"
        "pan=stereo"
        "|FL=0.68*FL+0.20*FR+0.48*FC+0.35*LFE+0.60*SL+0.16*SR+0.50*BL+0.15*BR"
        "|FR=0.20*FL+0.68*FR+0.48*FC+0.35*LFE+0.16*SL+0.60*SR+0.15*BL+0.50*BR,"
        "aecho=0.8:0.85:18|31:0.22|0.14,earwax"
    ),
    "cinema71": (
        "surround=chl_out=7.1,"
        "pan=stereo"
        "|FL=0.65*FL+0.24*FR+0.55*FC+0.42*LFE+0.55*SL+0.20*SR+0.48*BL+0.18*BR"
        "|FR=0.24*FL+0.65*FR+0.55*FC+0.42*LFE+0.20*SL+0.55*SR+0.18*BL+0.48*BR,"
        "bass=g=2.5:f=65,aecho=0.8:0.86:24|45:0.25|0.16,earwax"
    ),
}


def build_surround_71_filter(mode: Optional[str]) -> Optional[str]:
    """
    Build 7.1 Surround Sound HRIR Virtualizer.
    Uses native FFmpeg `sofalizer` if a local SOFA HRIR file is bundled in `data/hrir/`,
    otherwise compiles a zero-asset pure-math 8-channel HRIR downmix + `earwax`.
    """
    if not mode or mode.lower() in ("off", "none", "disable"):
        return None
    norm = mode.lower().strip()
    if norm == "surround71":
        norm = "hrir71"
    if norm not in SURROUND_71_PRESETS:
        return None
    sofa_path = _find_local_sofa_file()
    if sofa_path and norm == "hrir71":
        escaped = (
            sofa_path.replace("\\", "\\\\")
            .replace(":", "\\:")
            .replace("'", "\\'")
            .replace(",", "\\,")
            .replace(";", "\\;")
            .replace("[", "\\[")
            .replace("]", "\\]")
        )
        return f"surround=chl_out=7.1,sofalizer=sofa={escaped}:type=freq:radius=1"
    return SURROUND_71_PRESETS[norm]


# ── 1.5 Parametric 10-Band Graphic Studio Equalizer (RBJ Biquads) ────────────

EQ10_PRESETS: dict[str, dict[str, float]] = {
    "studio_flat":    {k: 0.0 for k in ISO_10BAND_LABELS},
    "audiophile_v":   {"31": 3.5, "62": 2.5, "125": 1.0, "250": -0.5, "500": -1.5, "1k": -1.0, "2k": 1.0, "4k": 2.5, "8k": 3.5, "16k": 3.0},
    "vocal_presence": {"31": -2.0, "62": -1.5, "125": -1.0, "250": 0.0, "500": 1.5, "1k": 3.0, "2k": 4.0, "4k": 3.5, "8k": 1.5, "16k": 1.0},
    "sub_theater":    {"31": 6.0, "62": 4.5, "125": 2.0, "250": 0.0, "500": -0.5, "1k": 0.0, "2k": 1.0, "4k": 1.5, "8k": 2.0, "16k": 1.5},
    "acoustic_warm":  {"31": 1.5, "62": 2.5, "125": 3.0, "250": 2.0, "500": 0.5, "1k": 0.0, "2k": -0.5, "4k": 1.0, "8k": 2.0, "16k": 1.5},
}


def build_eq10_filter(
    bands: Optional[dict[str, float]],
    q_map: Optional[dict[str, float]] = None,
    sample_rate: float = 48000.0,
) -> Optional[str]:
    """
    Cascade RBJ second-order IIR peaking biquads for all active ISO 10-band frequencies.
    Gain is clamped to [-12.0, +12.0] dB; bandwidth Q defaults to 1.41 (1-octave).
    """
    if not bands:
        return None
    q_lookup = q_map or {}
    stages: list[str] = []
    for key, freq in ISO_10BAND_LABELS.items():
        gain = float(bands.get(key, 0.0))
        if abs(gain) <= 0.05:
            continue
        q = float(q_lookup.get(key, 1.41))
        coeffs = rbj_peaking_eq(freq, gain, q=q, sample_rate=sample_rate)
        stages.append(coeffs.to_ffmpeg_biquad())
    return ",".join(stages) if stages else None


# ── 1.9 Intelligent Vocal De-Esser & Sibilance Tamer ──────────────────────────

DEESSER_PRESETS: dict[str, str] = {
    "gentle":    "deesser=i=0.25:m=0.35:f=0.5:s=o",
    "balanced":  "deesser=i=0.45:m=0.50:f=0.5:s=o",
    "broadcast": "deesser=i=0.65:m=0.65:f=0.45:s=o",
}


def build_deesser_filter(mode: Optional[str]) -> Optional[str]:
    if not mode or mode.lower() in ("off", "none", "disable"):
        return None
    return DEESSER_PRESETS.get(mode.lower().strip())


# ── 1.10 Stereo Crossfeed (Bauer bs2b) ────────────────────────────────────────

def build_crossfeed_filter(mode: Optional[str]) -> Optional[str]:
    if not mode or mode.lower() in ("off", "none", "disable"):
        return None
    prof = CROSSFEED_PROFILES.get(mode.lower().strip())
    if not prof:
        return None
    return (
        f"crossfeed=strength={prof.strength:.2f}:range={prof.range_val:.2f}"
        f":slope={prof.slope:.2f}:level_in=0.9:level_out=1.0"
    )


# ── 1.11 Multi-Band True-Peak Anti-Intersample Limiter ────────────────────────

def build_true_peak_filter(enabled: bool) -> Optional[str]:
    """
    4× oversampled sinc-interpolated true-peak limiter enforcing ITU-R BS.1770 ≤ −1.0 dBTP.
    Uses built-in swr sinc resampler (192 kHz -> alimiter -> 48 kHz) for universal portability.
    """
    if not enabled:
        return None
    return (
        f"aresample=192000,"
        f"alimiter=level_in=1:level_out=1:limit={TRUE_PEAK_CEILING_LINEAR:.5f}:attack=1.5:release=50:asc=1,"
        f"aresample=48000"
    )


# ── 1.12 Environmental Reverb & Acoustic Room Re-Targeting (Sabine RT60) ──────

def build_environment_filter(preset: Optional[str]) -> Optional[str]:
    """Build Sabine-formula Schroeder/FDN reflection matrix via FFmpeg aecho + damping."""
    if not preset or preset.lower() in ("off", "none", "disable"):
        return None
    room = ROOM_ENVIRONMENTS.get(preset.lower().strip())
    if not room:
        return None
    delays_str = "|".join(str(d) for d in room.delays_ms)
    gains_str = "|".join(f"{g:.3f}" for g in room.reflection_gains)
    return f"aecho=0.80:0.88:{delays_str}:{gains_str},lowpass=f={room.damping_hz}"


# ── 1.13 Vocal Formant Shifter (Pitch-Locked Resonant Formant Bank) ───────────

FORMANT_PRESETS: dict[str, tuple[tuple[float, float, float], ...]] = {
    # Each tuple: (center_freq_hz, gain_db, Q) modeling F1/F2/F3 vocal tract envelope shift
    "deep":     ((320.0, +4.5, 1.4), (950.0, +1.5, 1.5), (1850.0, -3.0, 1.6), (3200.0, -3.5, 1.8)),
    "bright":   ((300.0, -2.5, 1.4), (1400.0, +1.5, 1.5), (2400.0, +4.0, 1.6), (4400.0, +4.5, 1.8)),
    "ethereal": ((280.0, -2.0, 1.3), (1600.0, +2.5, 1.6), (3600.0, +4.0, 1.8), (8500.0, +3.0, 1.2)),
    "warm":     ((420.0, +3.5, 1.3), (1150.0, +1.5, 1.4), (4500.0, -2.0, 1.6)),
}


def build_formant_filter(preset: Optional[str], sample_rate: float = 48000.0) -> Optional[str]:
    """Shift vocal tract formant resonances (F1–F3) via RBJ biquads without altering pitch F0."""
    if not preset or preset.lower() in ("off", "none", "disable"):
        return None
    spec = FORMANT_PRESETS.get(preset.lower().strip())
    if not spec:
        return None
    return ",".join(
        rbj_peaking_eq(freq, gain, q=q, sample_rate=sample_rate).to_ffmpeg_biquad()
        for freq, gain, q in spec
    )


# ── 1.14 Mains Electrical Hum Notch Filter (50/60 Hz × 1..4, Q=35) ────────────

def build_dehum_filter(mains_hz: Optional[int], q: float = 35.0, sample_rate: float = 48000.0) -> Optional[str]:
    """Cascade 4 narrowband high-Q IIR notch biquads at f_k = k · f_mains (k=1,2,3,4)."""
    if mains_hz not in (50, 60):
        return None
    stages = [
        narrowband_notch_biquad(k * float(mains_hz), q=q, sample_rate=sample_rate).to_ffmpeg_biquad()
        for k in (1, 2, 3, 4)
    ]
    return ",".join(stages)


# ── 1.16 ISO 226 Fletcher-Munson Equal-Loudness Volume Compensation ───────────

def build_loudness_contour_filter(enabled: bool, volume: float, sample_rate: float = 48000.0) -> Optional[str]:
    """Apply inverse ISO 226 equal-loudness curve whenever playback volume drops below 60%."""
    if not enabled:
        return None
    gains = fletcher_munson_compensation(volume)
    if not gains:
        return None
    return ",".join(
        rbj_peaking_eq(freq, gain, q=1.0, sample_rate=sample_rate).to_ffmpeg_biquad()
        for freq, gain in gains.items()
    )


# ── 1.17 Phase-Coherent Mono Guard (Static Width Clamp) ───────────────────────

def clamp_stereo_width_for_phase_guard(
    stereo_width: float,
    *,
    phase_guard: bool,
    vocal_mode: Optional[str] = None,
) -> float:
    """Clamp extreme stereo widening when Phase Guard is active to prevent mono cancellation."""
    if not phase_guard:
        return stereo_width
    max_safe = 1.45 if vocal_mode == "remove" else 1.85
    return min(stereo_width, max_safe)


# ── 1.18 Linkwitz-Riley 4th-Order Subsonic Rumble Filter (24 dB/oct) ──────────

def build_rumble_filter(enabled: bool, cutoff_hz: float = 25.0) -> Optional[str]:
    """Cascade two 2nd-order Butterworth HPFs at f_c to form a 24 dB/oct Linkwitz-Riley 4th-order HPF."""
    if not enabled:
        return None
    fc = max(15.0, min(40.0, float(cutoff_hz)))
    return f"highpass=f={fc:.1f}:poles=2,highpass=f={fc:.1f}:poles=2"


# ── Multi-Branch (-filter_complex) Stage Builders ─────────────────────────────

# Each complex stage builder has signature: (in_pad: str, out_pad: str) -> str

def build_beatmatch_complex_stage(
    bpm_a: Optional[float],
    bpm_b: Optional[float],
    window_t: float = 5.0,
    track_duration: Optional[int] = None,
) -> Optional[Callable[[str, str], str]]:
    """
    1.1 Dynamic Track-to-Track Beatmatching & Smoothstep Tempo Blending.
    Ramps incoming track from outgoing BPM_A to native BPM_B over T ∈ [4, 6]s
    using 4 cubic smoothstep segments stitched cleanly via concat.
    """
    if not bpm_a or not bpm_b:
        return None
    if track_duration is not None and track_duration > 0 and track_duration <= window_t + 3:
        return None
    ratio = fold_bpm_ratio(bpm_a, bpm_b)
    if abs(ratio - 1.0) < 0.015:
        return None

    win = max(4.0, min(6.0, float(window_t)))
    # Incoming track starts matched to bpm_a (ratio_start = 1/ratio) and smoothly reaches 1.0 (bpm_b)
    n_segs = 4
    seg_dur = win / n_segs
    seg_ratios: list[float] = []
    for k in range(n_segs):
        t_mid = (k + 0.5) * seg_dur
        # Smoothstep from 1/ratio -> 1.0
        alpha = smoothstep_tempo_ratio(t_mid, win, bpm_b, bpm_a, fold_octave=True)
        # Invert direction: at t=0 alpha=1/ratio (matches A), at t=T alpha=1.0 (native B)
        u = t_mid / win
        s = 3.0 * u * u - 2.0 * u * u * u
        start_tempo = 1.0 / ratio
        step_tempo = max(0.5, min(2.0, start_tempo + (1.0 - start_tempo) * s))
        seg_ratios.append(step_tempo)

    def _stage(in_pad: str, out_pad: str) -> str:
        split_pads = "".join(f"[bm_in{i}]" for i in range(n_segs + 1))
        parts = [f"[{in_pad}]asplit={n_segs + 1}{split_pads}"]
        concat_inputs: list[str] = []
        for i, r_val in enumerate(seg_ratios):
            t0 = i * seg_dur
            t1 = (i + 1) * seg_dur
            parts.append(
                f"[bm_in{i}]atrim=start={t0:.3f}:end={t1:.3f},asetpts=PTS-STARTPTS,"
                f"atempo={r_val:.4f}[bm_s{i}]"
            )
            concat_inputs.append(f"[bm_s{i}]")
        parts.append(
            f"[bm_in{n_segs}]atrim=start={win:.3f},asetpts=PTS-STARTPTS[bm_rest]"
        )
        concat_inputs.append("[bm_rest]")
        parts.append(
            f"{''.join(concat_inputs)}concat=n={n_segs + 1}:v=0:a=1[{out_pad}]"
        )
        return ";".join(parts)

    return _stage


def build_bass_exciter_complex_stage(mode: Optional[str]) -> Optional[Callable[[str, str], str]]:
    """
    1.7 Harmonic Bass Exciter & Sub-Harmonic Generator (Chebyshev T2/T3 waveshaper).
    Uses DC-shifted T2 (2x²) and T3 (4x³ - 3x) on <90Hz sub-bass + 60–240Hz bandpass.
    """
    if not mode or mode.lower() in ("off", "none", "disable"):
        return None
    coeffs = {
        "subtle": (0.18, 0.08),
        "punch":  (0.30, 0.14),
        "deep":   (0.42, 0.20),
    }.get(mode.lower().strip())
    if not coeffs:
        return None
    c2, c3 = coeffs

    def _stage(in_pad: str, out_pad: str) -> str:
        expr_l = f"{c2:.2f}*2*val(0)*val(0)+{c3:.2f}*(4*val(0)*val(0)*val(0)-3*val(0))"
        expr_r = f"{c2:.2f}*2*val(1)*val(1)+{c3:.2f}*(4*val(1)*val(1)*val(1)-3*val(1))"
        return (
            f"[{in_pad}]asplit=2[exc_dry][exc_sub];"
            f"[exc_sub]lowpass=f=90:poles=2,"
            f"aeval='{expr_l}|{expr_r}':c=stereo,"
            f"highpass=f=60:poles=2,lowpass=f=240:poles=2[exc_harm];"
            f"[exc_dry][exc_harm]amix=inputs=2:duration=first:normalize=0[{out_pad}]"
        )

    return _stage


def build_lofi_complex_stage(mode: Optional[str]) -> Optional[Callable[[str, str], str]]:
    """
    1.6 Physical Modeling Lo-Fi Tape & Vinyl Simulator.
    Zero audio assets: Wow/Flutter (vibrato) + Hysteresis Saturation (asoftclip)
    + Bandpass + Synthesized Pink/Vinyl Crackle (anoisesrc + amix).
    """
    if not mode or mode.lower() in ("off", "none", "disable"):
        return None
    specs = {
        "tape":     ("vibrato=f=4.0:d=0.30,asoftclip=type=tanh,highpass=f=250,lowpass=f=6500", "pink",  0.008, "lowpass=f=4500"),
        "vinyl":    ("vibrato=f=3.5:d=0.22,asoftclip=type=sin,highpass=f=250,lowpass=f=6500",  "pink",  0.014, "highpass=f=1800,lowpass=f=7000"),
        "cassette": ("vibrato=f=5.0:d=0.35,asoftclip=type=tanh,highpass=f=300,lowpass=f=5200", "white", 0.006, "bandpass=f=4000:width_type=h:width=3000"),
    }.get(mode.lower().strip())
    if not specs:
        return None
    chain, noise_color, amp, noise_fx = specs

    def _stage(in_pad: str, out_pad: str) -> str:
        return (
            f"[{in_pad}]{chain}[lofi_sig];"
            f"anoisesrc=color={noise_color}:amplitude={amp:.4f}:r=48000,aformat=channel_layouts=stereo,{noise_fx}[lofi_n];"
            f"[lofi_sig][lofi_n]amix=inputs=2:duration=first:normalize=0[{out_pad}]"
        )

    return _stage


def build_binaural_complex_stage(
    state: Optional[str],
    level: float = 0.06,
) -> Optional[Callable[[str, str], str]]:
    """
    1.8 Binaural Beats & Brainwave Entrainment Generator.
    Synthesizes pure dual-channel sine waves s_L(t)=A·sin(2π·200·t), s_R(t)=A·sin(2π·(200+Δf)·t).
    """
    if not state or state.lower() in ("off", "none", "disable"):
        return None
    band = BINAURAL_BANDS.get(state.lower().strip())
    if not band:
        return None
    fc = float(band["carrier"])
    df = float(band["beat"])
    amp = max(0.01, min(0.20, float(level)))

    def _stage(in_pad: str, out_pad: str) -> str:
        return (
            f"aevalsrc={amp:.4f}*sin(2*PI*{fc:.1f}*t)|{amp:.4f}*sin(2*PI*{fc + df:.1f}*t):s=48000:c=stereo[bin_tone];"
            f"[{in_pad}][bin_tone]amix=inputs=2:duration=first:normalize=0[{out_pad}]"
        )

    return _stage


def build_sidechain_complex_stage(
    mode: Optional[str],
    bpm: float = 128.0,
) -> Optional[Callable[[str, str], str]]:
    """
    1.15 Dynamic Sidechain Pumper driven by an internal beat-synchronized analytic pulse key.
    """
    if not mode or mode.lower() in ("off", "none", "disable"):
        return None
    specs = {
        "subtle": (0.12, 3.0, 140.0, 1.05),
        "edm":    (0.06, 6.0, 180.0, 1.12),
        "heavy":  (0.03, 10.0, 220.0, 1.20),
    }.get(mode.lower().strip())
    if not specs:
        return None
    thr, ratio, rel_ms, makeup = specs
    bpm_clamped = max(60.0, min(200.0, float(bpm)))
    f_beat = bpm_clamped / 60.0

    def _stage(in_pad: str, out_pad: str) -> str:
        # Quarter-note rhythmic trigger pulse: sin(PI * f_beat * t)^16 peaks once every beat.
        # Escape comma inside pow() so FFmpeg filtergraph parser does not split filters.
        pulse = f"pow(sin(PI*{f_beat:.4f}*t)\\,16)"
        return (
            f"aevalsrc={pulse}|{pulse}:s=48000:c=stereo[sc_key];"
            f"[{in_pad}][sc_key]sidechaincompress=threshold={thr:.3f}:ratio={ratio:.1f}"
            f":attack=5:release={rel_ms:.1f}:makeup={makeup:.2f}[{out_pad}]"
        )

    return _stage


# ── 1.19 Loudness-Matched A/B Compare Gain Estimation ─────────────────────────

def estimate_dsp_gain_delta_db(dsp: Optional[DSPState], *, remaster: bool = False) -> float:
    """
    Analytic fallback estimate of ΔG_RMS = 20·log10(RMS_dry / RMS_wet) when live
    PCM RMS telemetry hasn't captured both wet & dry states yet.
    """
    if not dsp:
        return 0.0
    wet_boost = 0.0
    if dsp.nightmode == "soft":
        wet_boost += 2.0
    elif dsp.nightmode == "standard":
        wet_boost += 3.0
    elif dsp.nightmode == "heavy":
        wet_boost += 4.0
    if dsp.eq10_bands:
        avg_eq = sum(dsp.eq10_bands.values()) / max(1, len(dsp.eq10_bands))
        wet_boost += avg_eq * 0.5
    if dsp.bass_exciter:
        wet_boost += 1.2
    if remaster:
        wet_boost += 2.0
    # Positive wet_boost means wet is louder than dry, so dry needs +wet_boost dB to match wet
    return max(-12.0, min(12.0, round(wet_boost, 2)))


__all__ = [
    "DEESSER_PRESETS",
    "EQ10_PRESETS",
    "FORMANT_PRESETS",
    "NIGHTMODE_PRESETS",
    "SURROUND_71_PRESETS",
    "build_bass_exciter_complex_stage",
    "build_beatmatch_complex_stage",
    "build_binaural_complex_stage",
    "build_crossfeed_filter",
    "build_deesser_filter",
    "build_dehum_filter",
    "build_environment_filter",
    "build_eq10_filter",
    "build_formant_filter",
    "build_lofi_complex_stage",
    "build_loudness_contour_filter",
    "build_nightmode_filter",
    "build_rumble_filter",
    "build_sidechain_complex_stage",
    "build_surround_71_filter",
    "build_true_peak_filter",
    "clamp_stereo_width_for_phase_guard",
    "estimate_dsp_gain_delta_db",
]
