# -*- coding: utf-8 -*-
"""
dsp/__init__.py — Gen 6.0 Domain 1: Next-Generation Psychoacoustics & Local FFmpeg DSP.

Zero third-party APIs, zero external pip packages. Pure Python stdlib math + native FFmpeg.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

ISO_10BAND_FREQS: tuple[float, ...] = (
    31.25, 62.5, 125.0, 250.0, 500.0,
    1000.0, 2000.0, 4000.0, 8000.0, 16000.0,
)

ISO_10BAND_LABELS: dict[str, float] = {
    "31":   31.25,
    "62":   62.5,
    "125":  125.0,
    "250":  250.0,
    "500":  500.0,
    "1k":   1000.0,
    "2k":   2000.0,
    "4k":   4000.0,
    "8k":   8000.0,
    "16k":  16000.0,
}


@dataclass
class DSPState:
    """
    Consolidated per-guild Gen 6.0 Domain 1 Psychoacoustics & DSP state.

    Lives on GuildPlayer as `player.dsp` so GuildPlayer stays clean and
    presets / reset / telemetry can serialize or clear all 19 features atomically.
    """

    # 1.1 Dynamic Track-to-Track Beatmatching & Tempo Blending
    beatmatch: bool = False
    beatmatch_window: float = 5.0           # crossfade blend window T in seconds (4–6s)
    last_track_bpm: Optional[float] = None  # BPM of outgoing track A

    # 1.2 Smart Voice Ducking & DJ Auto-Talkover
    voice_ducking: bool = False
    duck_level: float = 0.20                # 20% target gain when DJ speaks
    duck_attack_ms: float = 250.0           # τ_a = 250 ms
    duck_release_ms: float = 1200.0         # τ_r = 1200 ms

    # 1.3 Night Mode Dynamic Range Compander
    nightmode: Optional[str] = None         # 'soft' | 'standard' | 'heavy' | None

    # 1.4 True 7.1 Surround Sound HRIR Convolution Virtualizer
    surround_71: Optional[str] = None       # 'hrir71' | 'wide71' | 'cinema71' | None

    # 1.5 Parametric 10-Band Graphic Studio Equalizer
    eq10_bands: dict[str, float] = field(default_factory=dict)  # band_key -> gain (-12..+12 dB)
    eq10_q: dict[str, float] = field(default_factory=dict)      # band_key -> Q (0.3..10.0)
    eq10_preset: Optional[str] = None

    # 1.6 Physical Modeling Lo-Fi Tape & Vinyl Simulator
    lofi: Optional[str] = None              # 'tape' | 'vinyl' | 'cassette' | None

    # 1.7 Harmonic Bass Exciter & Sub-Harmonic Generator
    bass_exciter: Optional[str] = None      # 'subtle' | 'punch' | 'deep' | None

    # 1.8 Binaural Beats & Brainwave Entrainment Generator
    binaural_state: Optional[str] = None    # 'delta' | 'theta' | 'alpha' | 'beta' | 'gamma' | None
    binaural_level: float = 0.06            # subtle carrier amplitude (0.01..0.20)

    # 1.9 Intelligent Vocal De-Esser & Sibilance Tamer
    deesser: Optional[str] = None           # 'gentle' | 'balanced' | 'broadcast' | None

    # 1.10 Stereo Crossfeed for Headphone Fatigue Reduction
    crossfeed: Optional[str] = None         # 'default' | 'cmoy' | 'meier' | 'jan' | None

    # 1.11 Multi-Band True-Peak Anti-Intersample Limiter
    true_peak_limiter: bool = False

    # 1.12 Environmental Reverb & Acoustic Room Re-Targeting
    environment: Optional[str] = None       # 'car' | 'studio' | 'cathedral' | 'stadium' | None

    # 1.13 Vocal Formant Shifter
    formant: Optional[str] = None           # 'deep' | 'bright' | 'ethereal' | 'warm' | None

    # 1.14 Mains Electrical Hum Notch Filter
    dehum: Optional[int] = None             # 50 | 60 | None (Hz)

    # 1.15 Hilbert-Transform Analytic Envelope Follower & Dynamic Sidechain Pumper
    sidechain: Optional[str] = None         # 'subtle' | 'edm' | 'heavy' | None
    sidechain_bpm: float = 128.0            # Beat rate (uses track detected_bpm if available)

    # 1.16 ISO 226 Fletcher-Munson Equal-Loudness Volume Compensation
    loudness_contour: bool = False

    # 1.17 Phase-Coherent Mono Compatibility & Stereo Phase Correlation Guard
    phase_guard: bool = True                # Auto-protects mono/mobile playback when ρ_LR < -0.25
    last_phase_corr: float = 1.0            # Live telemetry ρ_LR ∈ [-1, +1]
    phase_clamp_active: bool = False        # True when guard actively clamped side channel

    # 1.18 Linkwitz-Riley 4th-Order Subsonic Rumble Filter & Opus Clarity Maximizer
    rumble_filter: bool = False
    rumble_cutoff_hz: float = 25.0          # 20 | 25 | 30 Hz

    # Gen 6.0 Feature 9.30: Minimum-MSE Wiener Spectral Subtraction Denoiser
    denoise: Optional[str] = None           # 'light' | 'medium' | 'strong' | None

    # 1.19 Loudness-Matched Instant A/B DSP Compare Toggle
    compare_dry_mode: bool = False          # True = auditioning DRY with loudness makeup
    last_wet_rms_db: Optional[float] = None
    last_dry_rms_db: Optional[float] = None
    compare_makeup_db: float = 0.0          # Exact ΔG_RMS = 20*log10(RMS_dry / RMS_wet)

    # Live telemetry (1.15 Hilbert analytic amplitude)
    last_analytic_rms: float = 0.0

    # Gen 6.0 Domain 5 Live Broadcast Telemetry (5.7 CQT + 5.10 LUFS & Lissajous)
    last_lufs: dict[str, Any] = field(
        default_factory=lambda: {
            "momentary": -70.0,
            "short_term": -70.0,
            "integrated": -70.0,
            "lissajous": [],
        }
    )
    last_cqt: list[float] = field(default_factory=list)

    def reset(self) -> None:
        """Reset all Domain 1 DSP settings & telemetry to clean defaults."""
        self.beatmatch = False
        self.beatmatch_window = 5.0
        self.last_track_bpm = None
        self.voice_ducking = False
        self.duck_level = 0.20
        self.duck_attack_ms = 250.0
        self.duck_release_ms = 1200.0
        self.nightmode = None
        self.surround_71 = None
        self.eq10_bands = {}
        self.eq10_q = {}
        self.eq10_preset = None
        self.lofi = None
        self.bass_exciter = None
        self.binaural_state = None
        self.binaural_level = 0.06
        self.deesser = None
        self.crossfeed = None
        self.true_peak_limiter = False
        self.environment = None
        self.formant = None
        self.dehum = None
        self.sidechain = None
        self.sidechain_bpm = 128.0
        self.loudness_contour = False
        self.phase_guard = True
        self.last_phase_corr = 1.0
        self.phase_clamp_active = False
        self.rumble_filter = False
        self.rumble_cutoff_hz = 25.0
        self.denoise = None
        self.compare_dry_mode = False
        self.last_wet_rms_db = None
        self.last_dry_rms_db = None
        self.compare_makeup_db = 0.0
        self.last_analytic_rms = 0.0

    def has_active_ffmpeg_dsp(self) -> bool:
        """Return True if any FFmpeg-level Domain 1 DSP module is active."""
        return any([
            bool(self.nightmode),
            bool(self.surround_71),
            any(abs(v) > 0.05 for v in self.eq10_bands.values()),
            bool(self.lofi),
            bool(self.bass_exciter),
            bool(self.binaural_state),
            bool(self.deesser),
            bool(self.crossfeed),
            self.true_peak_limiter,
            bool(self.environment),
            bool(self.formant),
            bool(self.dehum),
            bool(self.sidechain),
            self.loudness_contour,
            self.rumble_filter,
            bool(self.denoise),
        ])

    def needs_realtime_pcm(self) -> bool:
        """Return True when PsychoacousticPCMTransformer must actively process PCM frames."""
        return bool(
            self.voice_ducking
            or self.phase_guard
            or self.compare_dry_mode
            or self.has_active_ffmpeg_dsp()
        )

    def active_labels(self) -> list[str]:
        """Human-readable summary of all currently active Domain 1 DSP modules."""
        labels: list[str] = []
        if self.beatmatch:
            labels.append(f"Beatmatch ({self.beatmatch_window:.0f}s)")
        if self.voice_ducking:
            labels.append(f"Voice Ducking ({int(self.duck_level * 100)}%)")
        if self.nightmode:
            labels.append(f"Night Mode ({self.nightmode})")
        if self.surround_71:
            labels.append(f"7.1 HRIR ({self.surround_71})")
        if any(abs(v) > 0.05 for v in self.eq10_bands.values()):
            labels.append(f"10-Band EQ ({self.eq10_preset or 'custom'})")
        if self.lofi:
            labels.append(f"Lo-Fi ({self.lofi})")
        if self.bass_exciter:
            labels.append(f"Bass Exciter ({self.bass_exciter})")
        if self.binaural_state:
            labels.append(f"Binaural ({self.binaural_state})")
        if self.deesser:
            labels.append(f"De-Esser ({self.deesser})")
        if self.crossfeed:
            labels.append(f"Crossfeed ({self.crossfeed})")
        if self.true_peak_limiter:
            labels.append("True-Peak (-1.0 dBTP)")
        if self.environment:
            labels.append(f"Environment ({self.environment})")
        if self.formant:
            labels.append(f"Formant ({self.formant})")
        if self.dehum:
            labels.append(f"De-Hum ({self.dehum}Hz)")
        if self.sidechain:
            labels.append(f"Sidechain ({self.sidechain} @ {self.sidechain_bpm:.0f} BPM)")
        if self.loudness_contour:
            labels.append("ISO 226 Contour")
        if self.phase_guard:
            labels.append(f"Phase Guard (ρ={self.last_phase_corr:+.2f})")
        if self.rumble_filter:
            labels.append(f"LR4 Rumble ({self.rumble_cutoff_hz:.0f}Hz)")
        if self.denoise:
            labels.append(f"Wiener Denoise ({self.denoise})")
        if self.compare_dry_mode:
            labels.append(f"A/B Compare: DRY ({self.compare_makeup_db:+.1f} dB)")
        return labels

    def to_dict(self) -> dict[str, Any]:
        """Serialize persistent DSP configuration for guild presets."""
        return {
            "beatmatch": self.beatmatch,
            "beatmatch_window": self.beatmatch_window,
            "voice_ducking": self.voice_ducking,
            "duck_level": self.duck_level,
            "nightmode": self.nightmode,
            "surround_71": self.surround_71,
            "eq10_bands": dict(self.eq10_bands),
            "eq10_q": dict(self.eq10_q),
            "eq10_preset": self.eq10_preset,
            "lofi": self.lofi,
            "bass_exciter": self.bass_exciter,
            "binaural_state": self.binaural_state,
            "binaural_level": self.binaural_level,
            "deesser": self.deesser,
            "crossfeed": self.crossfeed,
            "true_peak_limiter": self.true_peak_limiter,
            "environment": self.environment,
            "formant": self.formant,
            "dehum": self.dehum,
            "sidechain": self.sidechain,
            "sidechain_bpm": self.sidechain_bpm,
            "loudness_contour": self.loudness_contour,
            "phase_guard": self.phase_guard,
            "rumble_filter": self.rumble_filter,
            "rumble_cutoff_hz": self.rumble_cutoff_hz,
            "denoise": self.denoise,
        }

    @classmethod
    def from_dict(cls, data: Optional[dict[str, Any]]) -> "DSPState":
        """Restore DSPState cleanly from a saved preset dictionary."""
        state = cls()
        if not isinstance(data, dict):
            return state
        state.beatmatch = bool(data.get("beatmatch", False))
        state.beatmatch_window = float(data.get("beatmatch_window", 5.0))
        state.voice_ducking = bool(data.get("voice_ducking", False))
        state.duck_level = max(0.05, min(0.8, float(data.get("duck_level", 0.20))))
        state.nightmode = data.get("nightmode") or None
        state.surround_71 = data.get("surround_71") or None
        raw_eq = data.get("eq10_bands")
        state.eq10_bands = {str(k): float(v) for k, v in raw_eq.items()} if isinstance(raw_eq, dict) else {}
        raw_q = data.get("eq10_q")
        state.eq10_q = {str(k): float(v) for k, v in raw_q.items()} if isinstance(raw_q, dict) else {}
        state.eq10_preset = data.get("eq10_preset") or None
        state.lofi = data.get("lofi") or None
        state.bass_exciter = data.get("bass_exciter") or None
        state.binaural_state = data.get("binaural_state") or None
        state.binaural_level = max(0.01, min(0.25, float(data.get("binaural_level", 0.06))))
        state.deesser = data.get("deesser") or None
        state.crossfeed = data.get("crossfeed") or None
        state.true_peak_limiter = bool(data.get("true_peak_limiter", False))
        state.environment = data.get("environment") or None
        state.formant = data.get("formant") or None
        raw_dehum = data.get("dehum")
        state.dehum = int(raw_dehum) if raw_dehum in (50, 60, "50", "60") else None
        state.sidechain = data.get("sidechain") or None
        state.sidechain_bpm = max(60.0, min(200.0, float(data.get("sidechain_bpm", 128.0))))
        state.loudness_contour = bool(data.get("loudness_contour", False))
        state.phase_guard = bool(data.get("phase_guard", True))
        state.rumble_filter = bool(data.get("rumble_filter", False))
        state.rumble_cutoff_hz = max(15.0, min(40.0, float(data.get("rumble_cutoff_hz", 25.0))))
        raw_denoise = data.get("denoise")
        state.denoise = raw_denoise if raw_denoise in ("light", "medium", "strong") else None
        return state


__all__ = [
    "DSPState",
    "ISO_10BAND_FREQS",
    "ISO_10BAND_LABELS",
]
