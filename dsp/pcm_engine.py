# -*- coding: utf-8 -*-
"""
dsp/pcm_engine.py — Zero-latency local PCM transformer & background BPM chunk analyzer.

Handles real-time 20ms Discord audio frames (48 kHz, 16-bit signed stereo = 3840 bytes)
with ZERO external libraries (strictly Python stdlib `array` + `math`):
  - Feature 1.1: Background 10-second PCM chunk decoding & autocorrelation BPM detection
  - Feature 1.2: Smart Voice Ducking exponential attack/release gain envelope (τ_a=250ms, τ_r=1200ms)
  - Feature 1.15: Periodic Hilbert analytic instantaneous envelope RMS telemetry
  - Feature 1.17: Rolling Pearson stereo phase correlation guard (clamps side energy if ρ_LR < -0.25)
  - Feature 1.19: Live wet/dry RMS telemetry for loudness-matched A/B compare
"""

from __future__ import annotations

import array
import asyncio
import logging
import math
import subprocess
from typing import Any, Callable, Optional

import discord

try:
    import numpy as _np  # type: ignore[import-not-found]
except ImportError:
    _np = None  # type: ignore[assignment]

from dsp import DSPState
from dsp.math_ops import (
    estimate_bpm_autocorr,
    extract_onset_envelope,
    hilbert_analytic_envelope,
    pcm_rms_linear,
    rms_gain_delta_db,
    step_ducking_envelope,
    stereo_phase_correlation_pcm,
)

logger = logging.getLogger(__name__)

# Discord Opus PCM frame constants: 48 kHz, 20 ms, stereo, 16-bit signed LE
PCM_FRAME_BYTES = 3840
PCM_FRAME_DT = 0.020


class PsychoacousticPCMTransformer(discord.AudioSource):
    """
    Wraps a `discord.AudioSource` (e.g. `PCMVolumeTransformer`) to execute
    real-time psychoacoustic PCM processing at 20ms frame cadence without
    restarting FFmpeg.

    Fast-path design: when no live PCM features require sample mutation and
    telemetry throttling is idle, returns raw bytes directly with ~0 CPU overhead.
    """

    def __init__(
        self,
        original: discord.AudioSource,
        dsp_state: DSPState,
        is_dj_speaking: Optional[Callable[[], bool]] = None,
        soundboard: Optional[Any] = None,
        broadcaster: Optional[Any] = None,
        on_pcm_frame: Optional[Callable[[bytes], None]] = None,
        has_telemetry_viewers: Optional[Callable[[], bool]] = None,
    ) -> None:
        if not isinstance(original, discord.AudioSource):
            raise TypeError(f"expected AudioSource not {original.__class__.__name__}")
        if original.is_opus():
            raise discord.ClientException("PsychoacousticPCMTransformer requires PCM AudioSource")

        self.original = original
        self.dsp = dsp_state
        self._is_dj_speaking = is_dj_speaking or (lambda: False)
        self._soundboard = soundboard
        self._broadcaster = broadcaster
        self._on_pcm_frame = on_pcm_frame
        self._has_telemetry_viewers = has_telemetry_viewers

        # Live voice ducking gain (1.2)
        self._duck_gain: float = 1.0
        # Smoothed rolling phase correlation ρ_LR (1.17)
        self._rolling_rho: float = 1.0
        # Live RMS smoothing (1.19)
        self._rolling_rms: float = 0.0
        self._frame_counter: int = 0
        # Snapshot fixed DRY makeup gain applied when FFmpeg was spawned (prevents closed-loop runaway)
        self._applied_dry_makeup_db: float = (
            float(dsp_state.compare_makeup_db)
            if (dsp_state.compare_dry_mode and abs(float(dsp_state.compare_makeup_db)) >= 0.1)
            else 0.0
        )
        # Gen 6.0 Domain 5: Live Broadcast LUFS / Lissajous (5.10) & CQT (5.7)
        # BroadcastMeter is fed every 5 frames (100ms cadence) -> frame_ms=100 for exact 400ms/3.0s windows
        from dashboard.audio_visuals import BroadcastMeter, ConstantQAnalyzer
        self._broadcast_meter = BroadcastMeter(max_lissajous_points=48, frame_ms=100)
        self._cqt_analyzer = ConstantQAnalyzer(sample_rate=48000, num_bins=36, max_window=256)

    @property
    def volume(self) -> float:
        """Proxy `.volume` cleanly to underlying PCMVolumeTransformer for /volume compatibility."""
        return float(getattr(self.original, "volume", 1.0))

    @volume.setter
    def volume(self, value: float) -> None:
        if hasattr(self.original, "volume"):
            setattr(self.original, "volume", value)

    @property
    def current_duck_gain(self) -> float:
        return self._duck_gain

    def is_opus(self) -> bool:
        return False

    def cleanup(self) -> None:
        self.original.cleanup()

    def read(self) -> bytes:
        ret = self.original.read()
        if not ret:
            return ret

        self._frame_counter += 1
        dsp = self.dsp

        # ── 1.2 Smart Voice Ducking (exponential attack/release envelope) ────
        speaking = dsp.voice_ducking and self._is_dj_speaking()
        if dsp.voice_ducking or self._duck_gain < 0.995:
            self._duck_gain = step_ducking_envelope(
                self._duck_gain,
                speaking=speaking,
                duck_level=dsp.duck_level,
                attack_ms=dsp.duck_attack_ms,
                release_ms=dsp.duck_release_ms,
                dt_seconds=PCM_FRAME_DT,
            )
        else:
            self._duck_gain = 1.0

        fc = self._frame_counter
        samples: Optional[array.array] = None
        usable = (len(ret) // 4) * 4

        def _get_samples() -> Optional[array.array]:
            nonlocal samples
            if samples is None and usable >= 4:
                arr = array.array("h")
                arr.frombytes(ret[:usable])
                samples = arr
            return samples

        # ── Telemetry & Phase Correlation check (fixed 100 ms cadence = every 5 frames) ────
        # Keeping EMA & LUFS on a fixed 100 ms tick prevents 5x window collapse during phase clamping.
        if fc % 5 == 0:
            rho = stereo_phase_correlation_pcm(ret)
            self._rolling_rho = 0.7 * self._rolling_rho + 0.3 * rho
            dsp.last_phase_corr = round(self._rolling_rho, 3)

            if dsp.phase_guard and self._rolling_rho < -0.25:
                dsp.phase_clamp_active = True
            else:
                dsp.phase_clamp_active = False

            # Gen 6.0 Feature 5.10: ITU-R BS.1770 LUFS + Lissajous Goniometer (100ms cadence)
            arr_s = _get_samples()
            if arr_s is not None:
                dsp.last_lufs = self._broadcast_meter.ingest_samples(arr_s)
            else:
                dsp.last_lufs = self._broadcast_meter.ingest_pcm(ret)

        need_phase_clamp = bool(dsp.phase_guard and dsp.phase_clamp_active)

        # ── Live RMS metering (1.19) staggered to fc % 10 == 2 (200ms cadence) ──
        if fc % 10 == 2:
            rms = pcm_rms_linear(ret)
            raw_vol = float(getattr(self.original, "volume", 1.0))
            if raw_vol > 1e-3 and rms > 1e-6:
                norm_rms = rms / raw_vol
                self._rolling_rms = (0.75 * self._rolling_rms + 0.25 * norm_rms) if self._rolling_rms > 0 else norm_rms
                rms_db = round(20.0 * math.log10(max(1e-6, self._rolling_rms)), 2)
                if dsp.compare_dry_mode:
                    # Subtract the fixed makeup gain FFmpeg was started with in DRY mode
                    dsp.last_dry_rms_db = round(rms_db - self._applied_dry_makeup_db, 2)
                else:
                    dsp.last_wet_rms_db = rms_db
                if dsp.last_dry_rms_db is not None and dsp.last_wet_rms_db is not None:
                    dry_lin = 10.0 ** (dsp.last_dry_rms_db / 20.0)
                    wet_lin = 10.0 ** (dsp.last_wet_rms_db / 20.0)
                    dsp.compare_makeup_db = rms_gain_delta_db(wet_lin, dry_lin)

        # ── Gen 6.0 Feature 5.7: CQT spectrum staggered to fc % 10 == 4 (200ms cadence) ──
        if fc % 10 == 4 and (self._has_telemetry_viewers is None or self._has_telemetry_viewers()):
            if usable >= 512:
                arr_cqt = _get_samples()
                if arr_cqt is not None:
                    n_pairs = len(arr_cqt) // 2
                    take = min(256, n_pairs)
                    inv_scale = 0.5 / 32768.0
                    mono_cqt = [
                        (arr_cqt[i * 2] + arr_cqt[i * 2 + 1]) * inv_scale
                        for i in range(n_pairs - take, n_pairs)
                    ]
                    dsp.last_cqt = self._cqt_analyzer.compute(mono_cqt)

        # ── Periodic 64-sample Hilbert analytic envelope (1.15) staggered to fc % 50 == 7 ──
        if (dsp.sidechain and fc % 10 == 7) or fc % 50 == 7:
            if usable >= 256:
                arr = _get_samples()
                if arr is not None:
                    step = max(2, (len(arr) // 2) // 64 * 2)
                    inv_scale = 0.5 / 32768.0
                    mono_slice = [
                        (arr[i] + arr[i + 1]) * inv_scale
                        for i in range(0, min(len(arr), step * 64), step)
                    ]
                    if mono_slice:
                        _, env = hilbert_analytic_envelope(mono_slice)
                        dsp.last_analytic_rms = round(
                            math.sqrt(sum(v * v for v in env) / len(env)), 4
                        )

        # ── Fast-path bypass when no sample mutation is needed ───────────────
        apply_duck = self._duck_gain < 0.995
        if apply_duck or need_phase_clamp:
            if _np is not None and usable >= 4:
                g = self._duck_gain if apply_duck else 1.0
                if need_phase_clamp:
                    lr = _np.frombuffer(ret[:usable], dtype="<i2").reshape(-1, 2).astype(_np.float32)
                    mid = 0.5 * (lr[:, 0] + lr[:, 1])
                    side = 0.5 * (lr[:, 0] - lr[:, 1]) * 0.35
                    out = _np.empty_like(lr)
                    out[:, 0] = (mid + side) * g
                    out[:, 1] = (mid - side) * g
                    mut_bytes = _np.clip(_np.rint(out), -32768, 32767).astype("<i2").tobytes()
                else:
                    s_np = _np.frombuffer(ret[:usable], dtype="<i2").astype(_np.float32) * g
                    mut_bytes = _np.clip(_np.rint(s_np), -32768, 32767).astype("<i2").tobytes()
                ret = mut_bytes + (ret[usable:] if usable < len(ret) else b"")
            else:
                mut_samples = _get_samples()
                if mut_samples is not None:
                    g = self._duck_gain if apply_duck else 1.0
                    # If phase guard triggered (ρ_LR < -0.25), attenuate side channel S=(L-R)/2 to 35%
                    side_scale = 0.35 if need_phase_clamp else 1.0

                    if need_phase_clamp:
                        for i in range(0, len(mut_samples), 2):
                            l_in = mut_samples[i]
                            r_in = mut_samples[i + 1]
                            mid = 0.5 * (l_in + r_in)
                            side = 0.5 * (l_in - r_in) * side_scale
                            l_out = int((mid + side) * g)
                            r_out = int((mid - side) * g)
                            mut_samples[i] = 32767 if l_out > 32767 else (-32768 if l_out < -32768 else l_out)
                            mut_samples[i + 1] = 32767 if r_out > 32767 else (-32768 if r_out < -32768 else r_out)
                    else:
                        for i, sample in enumerate(mut_samples):
                            v = int(sample * g)
                            mut_samples[i] = 32767 if v > 32767 else (-32768 if v < -32768 else v)

                    ret = mut_samples.tobytes() + (ret[usable:] if usable < len(ret) else b"")

        # ── Gen 6.0 Feature 3.3: Live Crowd Soundboard additive PCM overlay ──
        if self._soundboard is not None and getattr(self._soundboard, "pending_frames", 0) > 0:
            ret = self._soundboard.mix_into_frame(ret)

        # ── Gen 6.0 Feature 3.5: Live Radio DJ HTTP Broadcast PCM tap ────────
        if self._broadcaster is not None and getattr(self._broadcaster, "active", False):
            self._broadcaster.push_pcm(ret)

        # ── Gen 6.0 Features 4.1 & 4.7: Multi-Zone fanout & Egress metering ──
        if self._on_pcm_frame is not None:
            try:
                self._on_pcm_frame(ret)
            except Exception:
                pass

        return ret


# ── 1.1 Background Local FFmpeg 10-Second PCM Chunk BPM Analyzer ──────────────

class PCMChunkAnalyzer:
    """
    Decodes a short 10-second 8 kHz mono PCM chunk locally via FFmpeg subprocess
    during background prefetch and estimates BPM via normalized onset autocorrelation.
    """

    @staticmethod
    def _decode_chunk_sync(
        stream_url: str,
        *,
        duration_sec: int = 10,
        sample_rate: int = 8000,
        start_offset: int = 15,
        timeout: float = 5.0,
        http_headers: Optional[dict] = None,
    ) -> bytes:
        from core.audio import build_ffmpeg_header_args
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "error",
            "-nostdin",
            *build_ffmpeg_header_args(http_headers, quote=False),
            "-ss", str(max(0, start_offset)),
            "-t", str(max(4, duration_sec)),
            "-i", stream_url,
            "-vn",
            "-ac", "1",
            "-ar", str(sample_rate),
            "-f", "s16le",
            "pipe:1",
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                return proc.stdout
        except Exception as exc:
            logger.debug("PCMChunkAnalyzer: decode failed: %s", exc)
        return b""

    @classmethod
    async def detect_bpm(
        cls,
        stream_url: str,
        *,
        duration_sec: int = 10,
        track_duration: int = 0,
        timeout: float = 5.0,
        http_headers: Optional[dict] = None,
    ) -> Optional[float]:
        """Async non-blocking BPM detection on a 10-second PCM slice."""
        if not stream_url:
            return None
        # Skip intro silence on normal tracks; start at 0s for short tracks
        start_offset = 15 if (track_duration <= 0 or track_duration > 35) else 0
        loop = asyncio.get_running_loop()

        def _decode_and_estimate() -> Optional[float]:
            pcm = cls._decode_chunk_sync(
                stream_url,
                duration_sec=duration_sec,
                sample_rate=8000,
                start_offset=start_offset,
                timeout=timeout,
                http_headers=http_headers,
            )
            if not pcm:
                return None
            envelope, env_fs = extract_onset_envelope(pcm, sample_rate=8000, hop_ms=10.0)
            return estimate_bpm_autocorr(envelope, env_fs=env_fs)

        return await loop.run_in_executor(None, _decode_and_estimate)


__all__ = [
    "PCM_FRAME_BYTES",
    "PCM_FRAME_DT",
    "PCMChunkAnalyzer",
    "PsychoacousticPCMTransformer",
]
