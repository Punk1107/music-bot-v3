# -*- coding: utf-8 -*-
"""
core/audio.py — FFmpeg argument builder & audio-effects processor for Music Bot V3.

V3: Only FFmpeg backend. Lavalink references removed entirely.

Tier A+ additions (F21-F25):
  - Playback speed via atempo chain (F21)
  - Pitch shift via asetrate + aresample + atempo correction (F22)
  - Crossfade fade-out/fade-in via afade (F23, applied at track transition)
  - Silence trim via silenceremove (F24)
  - Replay gain / normalize via dynaudnorm (F25)
"""

from __future__ import annotations

import math
import shlex
from typing import Any, Callable, Optional, Sequence

from models.enums import AudioEffect, AudioQuality
from dsp.filters import (
    build_bass_exciter_complex_stage,
    build_beatmatch_complex_stage,
    build_binaural_complex_stage,
    build_crossfeed_filter,
    build_deesser_filter,
    build_dehum_filter,
    build_environment_filter,
    build_eq10_filter,
    build_formant_filter,
    build_lofi_complex_stage,
    build_loudness_contour_filter,
    build_nightmode_filter,
    build_rumble_filter,
    build_sidechain_complex_stage,
    build_surround_71_filter,
    build_true_peak_filter,
    estimate_dsp_gain_delta_db,
)


# -- FFmpeg effect filter strings ----------------------------------------------

_EFFECT_FILTERS: dict[AudioEffect, str] = {
    AudioEffect.BASS_BOOST:     "bass=g=15,dynaudnorm",
    AudioEffect.NIGHTCORE:      "asetrate=48000*1.25,aresample=48000,atempo=1.06",
    AudioEffect.VAPORWAVE:      "asetrate=48000*0.8,aresample=48000,atempo=1.1",
    AudioEffect.TREBLE_BOOST:   "treble=g=8",
    AudioEffect.VOCAL_BOOST:    "equalizer=f=1500:t=h:w=2200:g=5,highpass=f=220",
    AudioEffect.KARAOKE:        "pan=mono|c0=0.5*c0+-0.5*c1",
    AudioEffect.VIBRATO:        "vibrato=f=6.5:d=0.35",
    AudioEffect.TREMOLO:        "tremolo=f=8.8:d=0.6",
    AudioEffect.CHORUS:         "chorus=0.7:0.9:55:0.4:0.25:2",
    AudioEffect.REVERB:         "aecho=0.8:0.9:1000:0.3",
    AudioEffect.ECHO:           "aecho=0.8:0.88:60:0.4",
    AudioEffect.DISTORTION:     "acrusher=level_in=1:level_out=1:bits=8:mode=log:aa=1",
    AudioEffect.MONO:           "pan=mono|c0=0.5*c0+0.5*c1",
    AudioEffect.STEREO_ENHANCE: "extrastereo=m=2.5",
    AudioEffect.COMPRESSOR:     "acompressor=threshold=0.089:ratio=9:attack=200:release=1000",
    AudioEffect.LIMITER:        "alimiter=level_in=1:level_out=0.8:limit=0.8",
    AudioEffect.NOISE_GATE:     "agate=threshold=0.02:ratio=4:attack=10:release=200",
    AudioEffect.AUDIO_8D:       "apulsator=hz=0.125",
}


def _build_atempo_chain(speed: float) -> str:
    """
    Build an atempo filter chain for the given speed multiplier.

    atempo only accepts values in [0.5, 2.0] per filter instance.
    For values outside that we chain multiple atempo filters.
    Returns empty string if speed == 1.0.
    """
    if not isinstance(speed, (int, float)) or math.isnan(speed) or math.isinf(speed):
        speed = 1.0
    speed = max(0.1, min(10.0, float(speed)))
    if abs(speed - 1.0) < 0.001:
        return ""

    parts: list[str] = []
    remaining = speed

    # Decompose into [0.5, 2.0] factors
    while remaining > 2.0:
        parts.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        parts.append("atempo=0.5")
        remaining *= 2.0

    # Clamp remaining into safe range
    remaining = max(0.5, min(2.0, remaining))
    parts.append(f"atempo={remaining:.4f}")
    return ",".join(parts)


def _build_pitch_filter(semitones: int) -> str:
    """
    Shift pitch by N semitones WITHOUT changing playback speed.

    Method: change sample rate -> resample to 48000 -> compensate speed via atempo.
    ratio = 2^(semitones/12)
    """
    if semitones == 0:
        return ""
    ratio = 2 ** (semitones / 12.0)
    new_rate = int(48000 * ratio)
    # atempo correction: to keep speed constant after asetrate, multiply atempo by 1/ratio
    tempo_correction = 1.0 / ratio
    tempo_chain = _build_atempo_chain(tempo_correction)
    base = f"asetrate={new_rate},aresample=48000"
    return f"{base},{tempo_chain}" if tempo_chain else base


# -- Synthetic Audio Chimes (Gen 5.0) -------------------------------------------
SYNTHETIC_CHIME_EXPR = (
    "0.15*sin(2*PI*880*t)*exp(-4*t)+0.15*sin(2*PI*1760*t)*exp(-6*t):d=0.35:s=48000:c=stereo"
)


def build_ffmpeg_header_args(
    http_headers: Optional[dict],
    *,
    quote: bool = False,
) -> list[str]:
    """
    Build sanitized FFmpeg `-user_agent` and `-headers` CLI argument pairs from
    yt-dlp's `http_headers` dict.

    Set `quote=True` when joining into a shell-split string (discord.py
    `before_options`); leave `quote=False` when passing an argv list directly to
    `subprocess.run(...)`.
    """
    args: list[str] = []
    if not isinstance(http_headers, dict) or not http_headers:
        return args
    ua = http_headers.get("User-Agent") or http_headers.get("user-agent")
    if isinstance(ua, str) and ua.strip():
        safe_ua = ua.replace("\r", "").replace("\n", "").strip()
        args += ["-user_agent", shlex.quote(safe_ua) if quote else safe_ua]
    extra_hdrs: list[str] = []
    for k, v in http_headers.items():
        if not isinstance(k, str) or not isinstance(v, str):
            continue
        if k.lower() in ("user-agent", "accept-encoding"):
            continue
        sk = k.replace("\r", "").replace("\n", "").strip()
        sv = v.replace("\r", "").replace("\n", "").strip()
        if sk and sv:
            extra_hdrs.append(f"{sk}: {sv}")
    if extra_hdrs:
        hdr_blob = "\r\n".join(extra_hdrs) + "\r\n"
        args += ["-headers", shlex.quote(hdr_blob) if quote else hdr_blob]
    return args


def build_chime_lavfi_source() -> str:
    """Return lavfi expression for synthetic harmonic notification chime."""
    return f"aevalsrc={SYNTHETIC_CHIME_EXPR}"


def build_chime_ffmpeg_options() -> dict:
    """Return options dict for playing synthetic chime with discord.FFmpegPCMAudio."""
    return {
        "before_options": "-nostdin -f lavfi",
        "options": "-vn",
    }


class AudioEffectsProcessor:
    """Builds FFmpeg before_options / options for a given effect + quality + volume."""

    def build_ffmpeg_options(
        self,
        effects:          Sequence[AudioEffect] = (),
        volume:           float             = 1.0,
        quality:          AudioQuality      = AudioQuality.HIGH,
        seek_sec:         int               = 0,
        seek_seconds:     int               = 0,     # alias for seek_sec (Feature 11)
        speed:            float             = 1.0,   # F21 Playback Speed
        pitch_semitones:  int               = 0,     # F22 Pitch Shift
        crossfade_secs:   int               = 0,     # F23 Crossfade fade-out duration
        silence_trim:     bool              = False, # F24 Silence Trim
        replay_gain:      bool              = False, # F25 Replay Gain / Normalize
        equalizer_filter: Optional[str]     = None,  # F2.5 Frequency Equalizer
        loudnorm:         bool              = False, # F2.6 EBU R128 Loudness Normalization
        pan_filter:       Optional[str]     = None,  # F2.8 Left-Right Audio Balance
        stereo_filter:    Optional[str]     = None,  # F2.8 Stereo Enhancer / Wide Soundstage
        to_seconds:       Optional[int]     = None,  # F2.7 Loop A-B end cutoff timestamp
        track_duration:   Optional[int]     = None,  # Total track duration for crossfade
        vocal_filter:     Optional[str]     = None,  # Gen 5.0 Mid-Side Vocal Remover / Acapella
        spatial_filter:   Optional[str]     = None,  # Gen 5.0 Spatial 3D / Binaural
        remaster_filter:  Optional[str]     = None,  # Gen 5.0 Clarity & Sub-Harmonic Remaster
        loudnorm_filter:  Optional[str]     = None,  # Gen 5.0 Multi-Profile EBU R128 Loudnorm
        gapless:          bool              = False, # Gen 5.0 Gapless low-latency buffering
        http_headers:     Optional[dict]    = None,  # Matching User-Agent / HTTP headers from yt-dlp
        dsp_state:        Optional[Any]     = None,  # Gen 6.0 Domain 1 DSPState
        current_volume:   float             = 1.0,   # Live player volume (0..2) for ISO 226 contour
        prev_bpm:         Optional[float]   = None,  # Outgoing track BPM (1.1 beatmatch)
        track_bpm:        Optional[float]   = None,  # Incoming track BPM (1.1 beatmatch)
    ) -> dict:
        """
        Return a dict with keys `before_options` and `options` suitable for
        discord.py's FFmpegPCMAudio constructor.
        """
        # Merge both seek aliases
        seek_sec = seek_sec or seek_seconds

        probesize = "32768" if gapless else "65536"
        delay_max = "2" if gapless else "5"
        before_opts: list[str] = [
            "-nostdin",
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_delay_max", delay_max,
            "-reconnect_on_network_error", "1",
            "-reconnect_on_http_error", "4xx,5xx",
            "-probesize", probesize,
            "-analyzeduration", "0",
        ]
        # Forward yt-dlp's matching User-Agent & HTTP headers to FFmpeg so
        # YouTube CDN does not reject FFmpeg's default Lavf User-Agent with HTTP 403.
        before_opts += build_ffmpeg_header_args(http_headers, quote=True)
        if seek_sec > 0:
            before_opts += ["-ss", str(int(seek_sec))]

        # -- Build filter chain (linear -af or multi-branch -filter_complex) ---
        stages: list[str | Callable[[str, str], str]] = []

        def _add_linear(flt: Optional[str]) -> None:
            if flt:
                stages.append(flt)

        def _add_complex(stage_fn: Optional[Callable[[str, str], str]]) -> None:
            if stage_fn is not None:
                stages.append(stage_fn)

        compare_dry = bool(dsp_state is not None and getattr(dsp_state, "compare_dry_mode", False))

        # 1.18: Linkwitz-Riley 4th-Order Subsonic Rumble Filter (24 dB/oct) — first in chain
        if dsp_state is not None and not compare_dry:
            _add_linear(build_rumble_filter(dsp_state.rumble_filter, dsp_state.rumble_cutoff_hz))
            # 1.14: Mains Electrical Hum Notch Filter (50/60 Hz × 1..4, Q=35)
            _add_linear(build_dehum_filter(dsp_state.dehum))

        # F24: Silence trim -- strip leading/trailing silence
        if silence_trim:
            _add_linear(
                "silenceremove=start_periods=1:start_silence=0.1:start_threshold=-50dB"
                ":stop_periods=-1:stop_silence=1:stop_threshold=-50dB"
            )

        # F22: Pitch shift (before speed so both are perceivable independently)
        _add_linear(_build_pitch_filter(pitch_semitones))

        # 1.13: Vocal Formant Shifter (pitch-locked spectral envelope)
        if dsp_state is not None and not compare_dry:
            _add_linear(build_formant_filter(dsp_state.formant))

        # F21: Playback speed (atempo chain, after pitch so they compose cleanly)
        _add_linear(_build_atempo_chain(speed))

        # 1.1: Dynamic Track-to-Track Beatmatching & Smoothstep Tempo Blending
        if dsp_state is not None and not compare_dry and dsp_state.beatmatch and seek_sec == 0:
            _add_complex(
                build_beatmatch_complex_stage(
                    prev_bpm,
                    track_bpm,
                    window_t=dsp_state.beatmatch_window,
                    track_duration=track_duration,
                )
            )

        if not compare_dry:
            # Gen 5.0: Mid-Side Vocal Remover / Acapella (applied early before reverb/echo)
            _add_linear(vocal_filter)

            # F2.5: 4-Band Frequency Equalizer
            _add_linear(equalizer_filter)

            if dsp_state is not None:
                # 1.5: Parametric 10-Band Studio Equalizer (RBJ biquads)
                _add_linear(build_eq10_filter(dsp_state.eq10_bands, dsp_state.eq10_q))
                # 1.16: ISO 226 Fletcher-Munson Equal-Loudness Volume Compensation
                _add_linear(build_loudness_contour_filter(dsp_state.loudness_contour, current_volume))
                # 1.9: Intelligent Vocal De-Esser & Sibilance Tamer
                _add_linear(build_deesser_filter(dsp_state.deesser))
                # 1.7: Harmonic Bass Exciter & Sub-Harmonic Generator (Chebyshev T2/T3)
                _add_complex(build_bass_exciter_complex_stage(dsp_state.bass_exciter))
                # 1.6: Physical Modeling Lo-Fi Tape & Vinyl Simulator
                _add_complex(build_lofi_complex_stage(dsp_state.lofi))

            # Gen 5.0: Spatial 3D & Binaural Virtualizer
            _add_linear(spatial_filter)

            if dsp_state is not None:
                # 1.4: True 7.1 Surround Sound HRIR Virtualizer
                _add_linear(build_surround_71_filter(dsp_state.surround_71))
                # 1.12: Environmental Reverb & Acoustic Room Re-Targeting (Sabine RT60)
                _add_linear(build_environment_filter(dsp_state.environment))
                # 1.10: Stereo Crossfeed for Headphone Fatigue Reduction (Bauer bs2b)
                _add_linear(build_crossfeed_filter(dsp_state.crossfeed))

            # F2.8: Audio Pan (balance)
            _add_linear(pan_filter)

            # F2.8: Stereo Widening / Soundstage Enhance
            _add_linear(stereo_filter)

            # Existing audio effects
            for eff in effects:
                _add_linear(_EFFECT_FILTERS.get(eff))

            # Gen 5.0: Audio Clarity & Sub-Harmonic Remaster
            _add_linear(remaster_filter)

            if dsp_state is not None:
                # 9.30: Minimum-MSE Wiener Spectral Subtraction Denoiser (FFmpeg afftdn)
                dn = getattr(dsp_state, "denoise", None)
                if dn in ("light", "medium", "strong"):
                    nr_db = {"light": 12, "medium": 20, "strong": 30}[dn]
                    _add_linear(f"afftdn=nr={nr_db}:nf=-45:tn=1")
                # 1.3: Night Mode Dynamic Range Compander
                _add_linear(build_nightmode_filter(dsp_state.nightmode))
                # 1.15: Dynamic Sidechain Pumper (beat-synced analytic pulse)
                sc_bpm = track_bpm or dsp_state.sidechain_bpm
                _add_complex(build_sidechain_complex_stage(dsp_state.sidechain, bpm=sc_bpm))
                # 1.8: Binaural Beats & Brainwave Entrainment Generator
                _add_complex(build_binaural_complex_stage(dsp_state.binaural_state, dsp_state.binaural_level))

            # F2.6 / Gen 5.0: EBU R128 Loudnorm (Multi-profile or standard, priority over legacy dynaudnorm)
            if loudnorm_filter:
                _add_linear(loudnorm_filter)
            elif loudnorm:
                _add_linear("loudnorm=I=-16:TP=-1.5:LRA=11")
            elif replay_gain:
                # F25: Legacy Replay Gain / Normalize
                _add_linear("dynaudnorm=f=75:g=25:p=0.95")

            # 1.11: Multi-Band 4× Oversampled True-Peak Anti-Intersample Limiter (≤ −1.0 dBTP)
            if dsp_state is not None:
                _add_linear(build_true_peak_filter(dsp_state.true_peak_limiter))
        elif dsp_state is not None:
            # 1.19: Loudness-Matched Instant A/B Compare (DRY bypass + ΔG_RMS auto-makeup gain)
            if dsp_state.last_dry_rms_db is not None and dsp_state.last_wet_rms_db is not None:
                makeup_db = float(dsp_state.compare_makeup_db)
            else:
                makeup_db = estimate_dsp_gain_delta_db(dsp_state, remaster=bool(remaster_filter))
                dsp_state.compare_makeup_db = makeup_db
            if abs(makeup_db) >= 0.1:
                _add_linear(f"volume={makeup_db:+.2f}dB")

        # Volume filter (only when non-unity; unity volume is handled directly by PCMVolumeTransformer)
        if not isinstance(volume, (int, float)) or math.isnan(volume) or math.isinf(volume):
            vol_clamped = 1.0
        else:
            vol_clamped = max(0.0, min(2.0, float(volume)))
        if abs(vol_clamped - 1.0) > 0.001:
            _add_linear(f"volume={vol_clamped:.2f}")

        # F23: Crossfade fade-out -- account for -ss seek offset and playback speed scaling
        crossfade_secs = max(0, int(crossfade_secs)) if isinstance(crossfade_secs, (int, float)) and not math.isnan(crossfade_secs) and not math.isinf(crossfade_secs) else 0
        eff_speed = (
            max(0.25, min(4.0, float(speed)))
            if isinstance(speed, (int, float)) and math.isfinite(speed) and speed > 0.001
            else 1.0
        )
        eff_seek = max(0, int(seek_sec or seek_seconds or 0))
        if crossfade_secs > 0 and track_duration and track_duration > eff_seek:
            eff_rem = (track_duration - eff_seek) / eff_speed
            if eff_rem > crossfade_secs:
                fade_start = max(0, int(eff_rem - crossfade_secs))
                _add_linear(f"afade=t=out:st={fade_start}:d={crossfade_secs}")

        has_complex = any(callable(s) for s in stages)

        # Note: do NOT add -b:a here. discord.FFmpegPCMAudio appends its own
        # output pipeline (-f s16le -ar 48000 -ac 2) internally. Adding -b:a
        # conflicts with that PCM output format and causes silent playback.
        options_parts = ["-vn"]
        if stages:
            if not has_complex:
                filter_str = ",".join(s for s in stages if isinstance(s, str))
                options_parts.append(f"-af {shlex.quote(filter_str)}")
            else:
                graph = self._compile_filter_complex(stages)
                options_parts.append(f"-filter_complex {shlex.quote(graph)}")
                options_parts.append("-map [aout]")
        if to_seconds is not None and to_seconds > 0:
            options_parts.append(f"-to {int(to_seconds)}")

        return {
            "before_options": " ".join(before_opts),
            "options":        " ".join(options_parts),
        }

    @staticmethod
    def _compile_filter_complex(stages: list[str | Callable[[str, str], str]]) -> str:
        """
        Compile mixed linear filter strings and multi-branch stage callables into a
        single FFmpeg `-filter_complex` graph taking `[0:a]` and outputting `[aout]`.
        """
        grouped: list[str | Callable[[str, str], str]] = []
        lin_buf: list[str] = []
        for s in stages:
            if isinstance(s, str):
                lin_buf.append(s)
            else:
                if lin_buf:
                    grouped.append(",".join(lin_buf))
                    lin_buf = []
                grouped.append(s)
        if lin_buf:
            grouped.append(",".join(lin_buf))

        parts: list[str] = []
        cur_pad = "0:a"
        total = len(grouped)
        for idx, item in enumerate(grouped):
            out_pad = "aout" if idx == total - 1 else f"dsp_s{idx}"
            if isinstance(item, str):
                parts.append(f"[{cur_pad}]{item}[{out_pad}]")
            else:
                parts.append(item(cur_pad, out_pad))
            cur_pad = out_pad
        return ";".join(parts)

    def build_options_for_player(
        self,
        player: Any,
        quality: AudioQuality,
        track: Optional[Any] = None,
        *,
        seek_seconds: int = 0,
        crossfade_secs: int = 0,
        to_seconds: Optional[int] = None,
    ) -> dict:
        """Delegate to module-level build_player_ffmpeg_options for uniform DSP composition."""
        return build_player_ffmpeg_options(
            self,
            player,
            quality,
            track,
            seek_seconds=seek_seconds,
            crossfade_secs=crossfade_secs,
            to_seconds=to_seconds,
        )

    def build_crossfade_in_options(
        self,
        crossfade_secs: int,
        volume:         float        = 1.0,
        quality:        AudioQuality = AudioQuality.HIGH,
    ) -> dict:
        """
        Build FFmpeg options for the incoming track in a crossfade (F23).
        Adds a fade-in filter at the start of the track.
        """
        if not isinstance(volume, (int, float)) or math.isnan(volume) or math.isinf(volume):
            vol_clamped = 1.0
        else:
            vol_clamped = max(0.0, min(2.0, float(volume)))
        fade_secs = max(0, int(crossfade_secs)) if isinstance(crossfade_secs, (int, float)) and not math.isnan(crossfade_secs) and not math.isinf(crossfade_secs) else 0
        filters = [
            f"afade=t=in:st=0:d={fade_secs}",
            f"volume={vol_clamped:.2f}",
        ]
        # Note: no -b:a here for the same reason as build_ffmpeg_options.
        return {
            "before_options": "-nostdin -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -reconnect_on_network_error 1 -reconnect_on_http_error 4xx,5xx -probesize 65536 -analyzeduration 0",
            "options": f"-vn -af {','.join(filters)}",
        }


def build_player_ffmpeg_options(
    audio_processor: Any,
    player: Any,
    quality: AudioQuality,
    track: Optional[Any] = None,
    *,
    seek_seconds: int = 0,
    crossfade_secs: int = 0,
    to_seconds: Optional[int] = None,
) -> dict:
    """
    Unified helper used by both `cogs/music.py` and `seek/service.py` to build
    FFmpeg options for a `GuildPlayer` with all Gen 5.0 + Gen 6.0 Domain 1 DSP settings.
    Calls `audio_processor.build_ffmpeg_options(...)` directly so spies/mocks stay compatible.
    """
    from equalizer.presets import build_equalizer_filter
    from pan.filter import build_pan_filter, build_stereo_enhance_filter
    from vocal.filter import build_vocal_filter
    from spatial.filter import build_spatial_filter
    from remaster.filter import build_remaster_filter
    from loudnorm.filter import build_loudnorm_filter
    from dsp.filters import clamp_stereo_width_for_phase_guard

    dsp_state = getattr(player, "dsp", None)
    phase_guard = bool(getattr(dsp_state, "phase_guard", False))
    vocal_mode = getattr(player, "vocal_mode", None)
    raw_stereo_w = float(getattr(player, "stereo_width", 1.0))
    guarded_stereo_w = clamp_stereo_width_for_phase_guard(
        raw_stereo_w,
        phase_guard=phase_guard,
        vocal_mode=vocal_mode,
    )

    eq_filter = build_equalizer_filter(getattr(player, "equalizer_bands", None))
    pan_filter = build_pan_filter(getattr(player, "pan_balance", 0.0))
    stereo_filter = build_stereo_enhance_filter(guarded_stereo_w)
    vocal_filter = build_vocal_filter(vocal_mode, getattr(player, "vocal_suppression", 100))
    spatial_filter = build_spatial_filter(getattr(player, "spatial_preset", None))
    remaster_filter = build_remaster_filter(
        getattr(player, "remaster", False),
        getattr(player, "clarity_level", 2),
    )
    loudnorm_flag = getattr(player, "loudnorm", False)
    loudnorm_filter = (
        build_loudnorm_filter(profile=getattr(player, "loudnorm_profile", "broadcast"))
        if loudnorm_flag else None
    )
    gapless_flag = getattr(player, "gapless", False)

    return audio_processor.build_ffmpeg_options(
        effects          = player.effects,
        volume           = 1.0,  # Unity gain; live volume handled by PCMVolumeTransformer
        quality          = quality,
        seek_seconds     = seek_seconds,
        speed            = player.playback_speed,
        pitch_semitones  = player.pitch_semitones,
        crossfade_secs   = crossfade_secs,
        silence_trim     = player.silence_trim,
        replay_gain      = player.replay_gain,
        equalizer_filter = eq_filter,
        loudnorm         = loudnorm_flag,
        pan_filter       = pan_filter,
        stereo_filter    = stereo_filter,
        to_seconds       = to_seconds,
        track_duration   = getattr(track, "duration", None) if track else None,
        vocal_filter     = vocal_filter,
        spatial_filter   = spatial_filter,
        remaster_filter  = remaster_filter,
        loudnorm_filter  = loudnorm_filter,
        gapless          = gapless_flag,
        http_headers     = getattr(track, "http_headers", None) if track else None,
        dsp_state        = dsp_state,
        current_volume   = float(getattr(player, "volume", 1.0)),
        prev_bpm         = getattr(dsp_state, "last_track_bpm", None) if dsp_state else None,
        track_bpm        = getattr(track, "detected_bpm", None) if track else None,
    )


def wrap_realtime_audio_source(
    bot: Any,
    guild_id: int,
    vc: Any,
    player: Any,
    raw_source: Any,
) -> Any:
    """
    Wrap a raw FFmpegPCMAudio source with PCMVolumeTransformer, enforce active
    Curfew volume caps unconditionally (Feature 4.2), and attach
    PsychoacousticPCMTransformer when real-time DSP, Soundboard (3.3),
    Radio Broadcast (3.5), Multi-Zone Fanout (4.1), or Egress Quota (4.7) is active.
    """
    import discord
    from governance import GovernanceHub
    from party import PartyHub

    source: Any = discord.PCMVolumeTransformer(raw_source, volume=player.volume)

    party_hub = getattr(bot, "party", None)
    pst = party_hub.get_guild(guild_id) if isinstance(party_hub, PartyHub) else None
    gov_hub = getattr(bot, "governance", None)
    gst = gov_hub.get_guild(guild_id) if isinstance(gov_hub, GovernanceHub) else None

    # Gen 6.0 Feature 4.2: Curfew volume cap applies unconditionally
    if gst is not None and gst.curfew.is_active_at():
        capped = gst.curfew.clamp_volume(player.volume)
        if capped < player.volume:
            player.volume = capped
            if hasattr(source, "volume"):
                setattr(source, "volume", capped)

    dsp = getattr(player, "dsp", None)
    need_pcm = bool(
        (dsp is not None and dsp.needs_realtime_pcm())
        or (pst is not None and (getattr(pst.soundboard, "pending_frames", 0) > 0 or getattr(pst.broadcaster, "active", False)))
        or (gst is not None and (gst.multizone.active or gst.quota.monthly_limit_bytes > 0))
    )
    if isinstance(source, discord.AudioSource) and dsp is not None and need_pcm:
        from dsp.pcm_engine import PsychoacousticPCMTransformer
        ducker = getattr(bot, "voice_ducker", None)
        if ducker and dsp.voice_ducking:
            ducker.attach_voice_client_hook(guild_id, vc)

        def _on_pcm(frame: bytes, _gst: Any = gst) -> None:
            if _gst is None:
                return
            if _gst.quota.monthly_limit_bytes > 0:
                _gst.quota.record_egress(len(frame))
            if _gst.multizone.active:
                _gst.multizone.replicate_frame(frame)

        def _is_dj_speaking(_gid: int = guild_id, _d: Any = ducker) -> bool:
            return bool(_d.is_speaking(_gid))

        source = PsychoacousticPCMTransformer(
            source,
            dsp,
            is_dj_speaking=_is_dj_speaking if ducker else None,
            soundboard=pst.soundboard if pst else None,
            broadcaster=pst.broadcaster if pst else None,
            on_pcm_frame=_on_pcm if gst is not None else None,
        )
    return source
