# -*- coding: utf-8 -*-
"""
tests/test_studio_dsp.py — Unit test suite for Studio DSP & Audio Engine (Gen 5.0).

Tests:
  1. Mid-Side Vocal Remover & Acapella Isolator math & FFmpeg filter generation
  2. Spatial 3D & Binaural Virtualizer acoustic presets
  3. Audio Clarity & Sub-Harmonic Remaster filterchain & level clamping
  4. Multi-Profile EBU R128 Smart Loudnorm (broadcast, podcast, background, party)
  5. Synthetic Audio Chimes (aevalsrc pure math generation)
  6. AudioEffectsProcessor integration & filter ordering
  7. GuildPlayer DSP state lifecycle & reset
  8. Slash Command execution & DJ/voice permission checks
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
import discord

from core.audio import (
    AudioEffectsProcessor,
    build_chime_lavfi_source,
    build_chime_ffmpeg_options,
)
from core.player import GuildPlayer

from vocal.filter import build_vocal_filter, MIN_STEREO_LEVEL
from vocal.cog import VocalCog

from spatial.filter import build_spatial_filter
from spatial.cog import SpatialCog

from remaster.filter import build_clarity_filter, build_remaster_filter
from remaster.cog import RemasterCog

from loudnorm.filter import build_loudnorm_filter

from cogs.playback_cog import PlaybackCog


async def _invoke_cmd(cmd: Any, cog: Any, interaction: Any, **kwargs: Any) -> Any:
    """Invoke an app_commands.Command unbound callback cleanly for mypy/Pylance."""
    cb: Any = cmd.callback
    return await cb(cog, interaction, **kwargs)


# ── 1. Vocal Remover & Acapella Tests ─────────────────────────────────────────

class TestVocalDSP:
    def test_vocal_remove_100_percent(self):
        f = build_vocal_filter("remove", 100)
        assert f is not None
        assert f"stereotools=mlev={MIN_STEREO_LEVEL:.6f}:slev=1.0" == f

    def test_vocal_remove_50_percent(self):
        f = build_vocal_filter("remove", 50)
        assert f is not None
        # ratio 0.5 -> mlev ~ 0.507812
        assert "stereotools=mlev=0.507812:slev=1.0" in f

    def test_vocal_remove_boundary_clamping(self):
        # suppression < 1 clamps to 1
        f_low = build_vocal_filter("remove", 0)
        f_1 = build_vocal_filter("remove", 1)
        assert f_low == f_1

        # suppression > 100 clamps to 100
        f_high = build_vocal_filter("remove", 150)
        assert f_high == f"stereotools=mlev={MIN_STEREO_LEVEL:.6f}:slev=1.0"

    def test_vocal_acapella_isolate(self):
        f = build_vocal_filter("isolate")
        assert f is not None
        assert f"stereotools=mlev=1.0:slev={MIN_STEREO_LEVEL:.6f}" in f
        assert "bandpass=frequency=1200:width_type=h:width=2800" in f

    def test_vocal_off_and_none(self):
        assert build_vocal_filter("off") is None
        assert build_vocal_filter(None) is None
        assert build_vocal_filter("disabled") is None


# ── 2. Spatial 3D & Binaural Virtualizer Tests ────────────────────────────────

class TestSpatialDSP:
    def test_spatial_binaural_earwax(self):
        f = build_spatial_filter("binaural")
        assert f == "earwax"

    def test_spatial_hall_preset(self):
        f = build_spatial_filter("hall")
        assert f == "aecho=0.8:0.88:60|120:0.4|0.28,surround=chl_out=stereo"

    def test_spatial_studio_preset(self):
        f = build_spatial_filter("studio")
        assert f == "aecho=0.8:0.7:20:0.25"

    def test_spatial_club_preset(self):
        f = build_spatial_filter("club")
        assert f == "aecho=0.8:0.88:40|80:0.45|0.35,bass=g=4"

    def test_spatial_off(self):
        assert build_spatial_filter("off") is None
        assert build_spatial_filter(None) is None
        assert build_spatial_filter("invalid_xyz") is None


# ── 3. Clarity & Remaster Tests ───────────────────────────────────────────────

class TestRemasterDSP:
    def test_clarity_levels(self):
        assert build_clarity_filter(1) == "crystalizer=i=1.4"
        assert build_clarity_filter(2) == "crystalizer=i=1.8"
        assert build_clarity_filter(3) == "crystalizer=i=2.2"
        assert build_clarity_filter(4) == "crystalizer=i=2.6"
        assert build_clarity_filter(5) == "crystalizer=i=3.0"

    def test_clarity_clamping_safety(self):
        # Must never exceed 3.0 to prevent high frequency noise distortion
        assert build_clarity_filter(10) == "crystalizer=i=3.0"
        assert build_clarity_filter(0) == "crystalizer=i=1.4"

    def test_remaster_enabled_combines_filters(self):
        f = build_remaster_filter(True, clarity_level=3)
        assert f is not None
        assert "crystalizer=i=2.2" in f
        assert "equalizer=f=45:t=q:w=1.2:g=4.5" in f
        assert "compand=attacks=0.05:decays=0.2" in f

    def test_remaster_disabled(self):
        assert build_remaster_filter(False) is None


# ── 4. Multi-Profile EBU R128 Loudnorm Tests ──────────────────────────────────

class TestLoudnormDSP:
    def test_loudnorm_default_broadcast(self):
        f = build_loudnorm_filter()
        assert f == "loudnorm=I=-16.0:TP=-1.5:LRA=11.0"

    def test_loudnorm_podcast_profile(self):
        f = build_loudnorm_filter(profile="podcast")
        assert f == "loudnorm=I=-14.0:TP=-1.0:LRA=7.0"

    def test_loudnorm_background_profile(self):
        f = build_loudnorm_filter(profile="background")
        assert f == "loudnorm=I=-20.0:TP=-2.0:LRA=14.0"

    def test_loudnorm_party_profile(self):
        f = build_loudnorm_filter(profile="party")
        assert f == "loudnorm=I=-12.0:TP=-0.5:LRA=8.0"

    def test_loudnorm_custom_override(self):
        f = build_loudnorm_filter(integrated_loudness=-15.5, true_peak=-0.8, loudness_range=10.0)
        assert f == "loudnorm=I=-15.5:TP=-0.8:LRA=10.0"


# ── 5. Synthetic Audio Chimes Tests ───────────────────────────────────────────

class TestSyntheticChimes:
    def test_chime_source_math_expression(self):
        src = build_chime_lavfi_source()
        assert src.startswith("aevalsrc=")
        assert "880*t" in src
        assert "1760*t" in src
        assert "d=0.35" in src
        assert "c=stereo" in src

    def test_chime_options(self):
        opts = build_chime_ffmpeg_options()
        assert opts["before_options"] == "-nostdin -f lavfi"
        assert opts["options"] == "-vn"


# ── 6. AudioEffectsProcessor Integration Tests ────────────────────────────────

class TestAudioProcessorDSPIntegration:
    def test_filter_ordering_pipeline(self):
        proc = AudioEffectsProcessor()
        opts = proc.build_ffmpeg_options(
            silence_trim=True,
            pitch_semitones=2,
            speed=1.25,
            vocal_filter="stereotools=mlev=0.015625:slev=1.0",
            equalizer_filter="bass=g=5",
            spatial_filter="earwax",
            pan_filter="pan=stereo|c0=0.8*c0|c1=1.0*c1",
            stereo_filter="extrastereo=m=1.5",
            remaster_filter="crystalizer=i=2.0",
            loudnorm_filter="loudnorm=I=-14.0:TP=-1.0:LRA=7.0",
            volume=0.9,
            gapless=True,
        )

        af = opts["options"]
        assert "-af " in af

        # Verify correct acoustic processing sequence
        pos_trim = af.find("silenceremove")
        pos_pitch = af.find("asetrate")
        pos_speed = af.find("atempo")
        pos_vocal = af.find("stereotools")
        pos_eq = af.find("bass=g=5")
        pos_spatial = af.find("earwax")
        pos_pan = af.find("pan=stereo")
        pos_stereo = af.find("extrastereo")
        pos_remaster = af.find("crystalizer")
        pos_loudnorm = af.find("loudnorm=I=-14.0")
        pos_vol = af.find("volume=0.90")

        assert pos_trim < pos_pitch < pos_speed < pos_vocal < pos_eq < pos_spatial < pos_pan < pos_stereo < pos_remaster < pos_loudnorm < pos_vol

        # Verify gapless buffer tuning in before_options
        assert "-probesize 32768" in opts["before_options"]
        assert "-reconnect_delay_max 2" in opts["before_options"]

    def test_standard_buffering_when_not_gapless(self):
        proc = AudioEffectsProcessor()
        opts = proc.build_ffmpeg_options(gapless=False)
        assert "-probesize 65536" in opts["before_options"]
        assert "-reconnect_delay_max 5" in opts["before_options"]


# ── 7. GuildPlayer DSP State & Reset Tests ────────────────────────────────────

class TestGuildPlayerDSPState:
    def test_default_dsp_state(self):
        p = GuildPlayer(12345)
        assert p.vocal_mode is None
        assert p.vocal_suppression == 100
        assert p.spatial_preset is None
        assert p.gapless is False
        assert p.remaster is False
        assert p.clarity_level == 2
        assert p.loudnorm_profile == "broadcast"
        assert p.chimes_enabled is False

    def test_dsp_reset(self):
        p = GuildPlayer(12345)
        p.vocal_mode = "remove"
        p.vocal_suppression = 80
        p.spatial_preset = "hall"
        p.gapless = True
        p.remaster = True
        p.clarity_level = 4
        p.loudnorm_profile = "party"
        p.chimes_enabled = True

        p.reset()

        assert p.vocal_mode is None
        assert p.vocal_suppression == 100
        assert p.spatial_preset is None
        assert p.gapless is False
        assert p.remaster is False
        assert p.clarity_level == 2
        assert p.loudnorm_profile == "broadcast"
        assert p.chimes_enabled is False


# ── 8. Slash Command Logic & Execution Tests ──────────────────────────────────

class TestDSPSlashCommands:
    @pytest.mark.asyncio
    async def test_vocal_command_execution(self):
        bot = MagicMock()
        cog = VocalCog(bot)
        player = GuildPlayer(1001)
        bot.get_player.return_value = player
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(dj_role_id=None))

        interaction = MagicMock()
        interaction.guild_id = 1001
        member = MagicMock(spec=discord.Member)
        member.voice.channel = MagicMock()
        member.guild_permissions.administrator = True
        interaction.user = member
        interaction.guild.voice_client = MagicMock(channel=member.voice.channel)
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        # Execute vocal command with remove mode and 85% suppression
        with patch("vocal.cog.get_locale", return_value="en"):
            await _invoke_cmd(cog.vocal, cog, interaction, mode="remove", suppression=85)

        assert player.vocal_mode == "remove"
        assert player.vocal_suppression == 85
        interaction.followup.send.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_spatial_command_execution(self):
        bot = MagicMock()
        cog = SpatialCog(bot)
        player = GuildPlayer(1001)
        bot.get_player.return_value = player
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(dj_role_id=None))

        interaction = MagicMock()
        interaction.guild_id = 1001
        member = MagicMock(spec=discord.Member)
        member.voice.channel = MagicMock()
        member.guild_permissions.administrator = True
        interaction.user = member
        interaction.guild.voice_client = MagicMock(channel=member.voice.channel)
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        # Execute spatial command with binaural
        with patch("spatial.cog.get_locale", return_value="en"):
            await _invoke_cmd(cog.spatial, cog, interaction, preset="binaural")

        assert player.spatial_preset == "binaural"
        interaction.followup.send.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_remaster_and_clarity_command_execution(self):
        bot = MagicMock()
        cog = RemasterCog(bot)
        player = GuildPlayer(1001)
        bot.get_player.return_value = player
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(dj_role_id=None))

        interaction = MagicMock()
        interaction.guild_id = 1001
        member = MagicMock(spec=discord.Member)
        member.voice.channel = MagicMock()
        member.guild_permissions.administrator = True
        interaction.user = member
        interaction.guild.voice_client = MagicMock(channel=member.voice.channel)
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        # Execute clarity level 4
        with patch("remaster.cog.get_locale", return_value="en"):
            await _invoke_cmd(cog.clarity, cog, interaction, level=4)

        assert player.clarity_level == 4
        assert player.remaster is True

        # Toggle remaster off
        with patch("remaster.cog.get_locale", return_value="en"):
            await _invoke_cmd(cog.remaster, cog, interaction, enabled=False)

        assert player.remaster is False

    @pytest.mark.asyncio
    async def test_gapless_and_chimes_command_execution(self):
        bot = MagicMock()
        cog = PlaybackCog(bot)
        player = GuildPlayer(1001)
        bot.get_player.return_value = player
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(dj_role_id=None))

        interaction = MagicMock()
        interaction.guild_id = 1001
        member = MagicMock(spec=discord.Member)
        member.voice.channel = MagicMock()
        member.guild_permissions.administrator = True
        interaction.user = member
        interaction.guild.voice_client = MagicMock(channel=member.voice.channel)
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        # Toggle gapless
        with patch("cogs.playback_cog.get_locale", return_value="en"):
            await _invoke_cmd(cog.gapless, cog, interaction, enabled=True)
        assert player.gapless is True

        # Toggle chimes
        with patch("cogs.playback_cog.get_locale", return_value="en"):
            await _invoke_cmd(cog.chimes, cog, interaction, enabled=True)
        assert player.chimes_enabled is True


# ═════════════════════════════════════════════════════════════════════════════
# Gen 6.0 Domain 1: Next-Generation Psychoacoustics & Local FFmpeg DSP (1.1–1.19)
# ═════════════════════════════════════════════════════════════════════════════

class TestGen6MathOps:
    """Verify every pure-Python stdlib mathematical operator for Features 1.1–1.19."""

    def test_1_1_bpm_autocorrelation_and_smoothstep(self):
        import array
        import math
        from dsp.math_ops import (
            estimate_bpm_autocorr,
            extract_onset_envelope,
            fold_bpm_ratio,
            smoothstep_tempo_ratio,
        )

        # Synthesize a 10-second 8 kHz mono 120 BPM click track (1 pulse every 0.5s)
        sr = 8000
        dur = 10
        buf = array.array("h", [0] * (sr * dur))
        for beat_idx in range(dur * 2):
            pos = int(beat_idx * 0.5 * sr)
            for k in range(min(160, len(buf) - pos)):
                val = int(28000 * math.exp(-k / 40.0) * math.sin(2.0 * math.pi * 440.0 * k / sr))
                buf[pos + k] = val
        env, env_fs = extract_onset_envelope(buf.tobytes(), sample_rate=sr, hop_ms=10.0)
        bpm = estimate_bpm_autocorr(env, env_fs=env_fs)
        assert bpm is not None
        assert 118.0 <= bpm <= 122.0

        # Smoothstep boundary identities: α(0) == 1.0, α(T) == BPM_B / BPM_A, midpoint == avg
        assert smoothstep_tempo_ratio(0.0, 5.0, 120.0, 132.0) == pytest.approx(1.0)
        assert smoothstep_tempo_ratio(5.0, 5.0, 120.0, 132.0) == pytest.approx(1.10)
        assert smoothstep_tempo_ratio(2.5, 5.0, 120.0, 132.0) == pytest.approx(1.05)
        # Half/double-time octave folding: 70 BPM -> 140 BPM folds to 1.0
        assert fold_bpm_ratio(70.0, 140.0) == pytest.approx(1.0)

    def test_1_2_exponential_ducking_envelope(self):
        from dsp.math_ops import envelope_coeff, step_ducking_envelope

        assert 0.0 < envelope_coeff(0.25, 48000.0) < 1.0
        g = 1.0
        for _ in range(50):  # 1.0 second speaking (4 * τ_a)
            g = step_ducking_envelope(g, speaking=True, duck_level=0.20, attack_ms=250.0, release_ms=1200.0)
        assert 0.20 <= g < 0.24
        for _ in range(200):  # 4.0 seconds silent
            g = step_ducking_envelope(g, speaking=False, duck_level=0.20, attack_ms=250.0, release_ms=1200.0)
        assert 0.96 < g <= 1.0

    def test_1_3_soft_knee_compander_continuity(self):
        from dsp.math_ops import soft_knee_compand_db

        # Below knee: 1:1 linear
        assert soft_knee_compand_db(-50.0, threshold_db=-24.0, ratio=4.0, knee_width_db=12.0) == pytest.approx(-50.0)
        # Above knee: T + (x - T) / R
        assert soft_knee_compand_db(0.0, threshold_db=-24.0, ratio=4.0, knee_width_db=12.0) == pytest.approx(-18.0)
        # Inside knee: smooth monotonic compression
        y_mid = soft_knee_compand_db(-24.0, threshold_db=-24.0, ratio=4.0, knee_width_db=12.0)
        assert -27.0 < y_mid < -24.0

    def test_1_4_hrir_71_speaker_geometry(self):
        from dsp.math_ops import build_71_speaker_layout, compute_woodworth_itd_ms

        layout = build_71_speaker_layout()
        assert len(layout) == 8
        assert compute_woodworth_itd_ms(0.0) == pytest.approx(0.0)
        assert compute_woodworth_itd_ms(90.0) > 0.5  # ~0.65ms human interaural delay
        assert compute_woodworth_itd_ms(-90.0) == pytest.approx(-compute_woodworth_itd_ms(90.0))

    def test_1_5_and_1_14_rbj_biquad_eq_and_notch(self):
        from dsp.math_ops import narrowband_notch_biquad, rbj_peaking_eq

        # +6 dB peaking EQ at 1 kHz should have magnitude ≈ 2.0 at 1 kHz and ≈ 1.0 far away
        eq = rbj_peaking_eq(1000.0, +6.0, q=1.41, sample_rate=48000.0)
        assert eq.magnitude_at(1000.0, 48000.0) == pytest.approx(10 ** (6.0 / 20.0), rel=0.02)
        assert eq.magnitude_at(50.0, 48000.0) == pytest.approx(1.0, rel=0.02)
        assert eq.to_ffmpeg_biquad().startswith("biquad=b0=")

        # Q=35 notch at 50 Hz deeply notches 50 Hz while passing 1 kHz untouched
        notch = narrowband_notch_biquad(50.0, q=35.0, sample_rate=48000.0)
        assert notch.magnitude_at(50.0, 48000.0) < 0.01
        assert notch.magnitude_at(1000.0, 48000.0) == pytest.approx(1.0, rel=0.01)

    def test_1_7_chebyshev_and_1_11_true_peak_and_1_12_sabine(self):
        from dsp.math_ops import (
            ROOM_ENVIRONMENTS,
            TRUE_PEAK_CEILING_LINEAR,
            chebyshev_exciter_sample,
            chebyshev_t2,
            chebyshev_t3,
            sabine_rt60,
            schroeder_tap_gain,
            sinc_interpolate_4x_peak,
        )

        # Chebyshev identities
        assert chebyshev_t2(0.5) == pytest.approx(-0.5)
        assert chebyshev_t3(0.5) == pytest.approx(-1.0)
        assert chebyshev_exciter_sample(0.5, 0.5, 0.2, 0.1) == pytest.approx(0.5 + 0.2 * (-0.5) + 0.1 * (-1.0))

        # True-peak ceiling ≈ -1.0 dBTP (0.89125) and 4x oversampled peak detects intersample peak > 1.0
        assert TRUE_PEAK_CEILING_LINEAR == pytest.approx(0.89125, abs=1e-4)
        intersample_wave = [0.0, -0.9, 0.9, 0.9, -0.9, 0.0]
        assert sinc_interpolate_4x_peak(intersample_wave) > 0.9

        # Sabine RT60 & Schroeder decay monotonicity
        assert sabine_rt60(1000.0, 161.0) == pytest.approx(1.0)
        assert schroeder_tap_gain(0.5, 1.0) < schroeder_tap_gain(0.1, 1.0) < 1.0
        assert ROOM_ENVIRONMENTS["cathedral"].rt60_seconds > ROOM_ENVIRONMENTS["car"].rt60_seconds

    def test_1_9_sibilance_1_13_cepstrum_1_15_hilbert(self):
        import math
        from dsp.math_ops import compute_cepstrum, compute_sibilance_ratio, hilbert_analytic_envelope

        sr = 48000.0
        # 6 kHz pure sine -> almost 100% energy inside [4kHz, 8kHz]
        s_6k = [math.sin(2.0 * math.pi * 6000.0 * n / sr) for n in range(256)]
        assert compute_sibilance_ratio(s_6k, sample_rate=sr) > 0.95

        # 500 Hz pure sine -> near 0% sibilance ratio
        s_500 = [math.sin(2.0 * math.pi * 500.0 * n / sr) for n in range(256)]
        assert compute_sibilance_ratio(s_500, sample_rate=sr) < 0.05

        # Discrete Hilbert transform of A*sin(ωn) -> analytic envelope ≈ A (interior samples)
        s_hilb = [0.75 * math.sin(2.0 * math.pi * 4.0 * n / 128) for n in range(128)]
        _, env = hilbert_analytic_envelope(s_hilb)
        assert len(env) == 128
        for v in env[16:112]:
            assert v == pytest.approx(0.75, abs=0.05)

        # Cepstrum returns same length real sequence
        ceps = compute_cepstrum(s_hilb)
        assert len(ceps) == 128

    def test_1_16_fletcher_munson_1_17_phase_1_18_lr4_1_19_rms(self):
        from dsp.math_ops import (
            fletcher_munson_compensation,
            linkwitz_riley_4th_hpf_mag_sq,
            rms_gain_delta_db,
            stereo_phase_correlation,
        )

        # ISO 226 Fletcher-Munson: inactive >= 60%, active with bass/air lift at 20%
        assert fletcher_munson_compensation(0.60) == {}
        assert fletcher_munson_compensation(1.00) == {}
        low_vol = fletcher_munson_compensation(0.20)
        assert low_vol[60.0] > low_vol[10000.0] > 0.0

        # Pearson stereo correlation
        assert stereo_phase_correlation([1.0, -1.0, 0.5], [1.0, -1.0, 0.5]) == pytest.approx(1.0)
        assert stereo_phase_correlation([1.0, -1.0, 0.5], [-1.0, 1.0, -0.5]) == pytest.approx(-1.0)

        # Linkwitz-Riley 4th-order HPF: |H(jω_c)|^2 == 0.25 (-6.02 dB), near 1.0 in passband
        assert linkwitz_riley_4th_hpf_mag_sq(25.0, 25.0) == pytest.approx(0.25)
        assert linkwitz_riley_4th_hpf_mag_sq(250.0, 25.0) > 0.999
        assert linkwitz_riley_4th_hpf_mag_sq(5.0, 25.0) < 1e-5

        # RMS gain delta: 2x ratio -> +6.02 dB
        assert rms_gain_delta_db(0.4, 0.2) == pytest.approx(6.02, abs=0.02)
        assert rms_gain_delta_db(0.2, 0.4) == pytest.approx(-6.02, abs=0.02)


class TestGen6FFmpegPipeline:
    """Verify linear -af preservation, -filter_complex compilation, and real FFmpeg execution."""

    def test_linear_dsp_keeps_af_flag(self):
        from dsp import DSPState

        proc = AudioEffectsProcessor()
        dsp = DSPState(
            rumble_filter=True,
            dehum=50,
            nightmode="standard",
            deesser="balanced",
            crossfeed="default",
            true_peak_limiter=True,
            environment="studio",
            formant="warm",
            loudness_contour=True,
            eq10_bands={"62": 3.0, "4k": 2.0},
            surround_71="hrir71",
        )
        opts = proc.build_ffmpeg_options(dsp_state=dsp, current_volume=0.25)
        af = opts["options"]
        assert "-af " in af
        assert "-filter_complex" not in af
        assert "highpass=f=25.0:poles=2,highpass=f=25.0:poles=2" in af
        assert "compand=" in af
        assert "deesser=" in af
        assert "crossfeed=" in af
        assert "aresample=192000,alimiter=" in af
        assert "aecho=" in af

    def test_complex_dsp_promotes_to_filter_complex(self):
        from dsp import DSPState

        proc = AudioEffectsProcessor()
        dsp = DSPState(
            beatmatch=True,
            lofi="vinyl",
            bass_exciter="punch",
            binaural_state="alpha",
            sidechain="edm",
            rumble_filter=True,
        )
        opts = proc.build_ffmpeg_options(
            dsp_state=dsp,
            prev_bpm=120.0,
            track_bpm=128.0,
            track_duration=180,
        )
        out = opts["options"]
        assert "-filter_complex " in out
        assert "-map [aout]" in out
        assert "anoisesrc=" in out
        assert "aevalsrc=" in out
        assert "sidechaincompress=" in out
        assert "concat=n=5:v=0:a=1" in out

    def test_1_19_compare_dry_mode_bypasses_dsp_with_makeup_gain(self):
        from dsp import DSPState

        proc = AudioEffectsProcessor()
        dsp = DSPState(
            nightmode="standard",
            lofi="tape",
            compare_dry_mode=True,
            last_dry_rms_db=-20.0,
            last_wet_rms_db=-16.5,
            compare_makeup_db=3.5,
        )
        opts = proc.build_ffmpeg_options(dsp_state=dsp)
        af = opts["options"]
        assert "compand=" not in af
        assert "anoisesrc=" not in af
        assert "volume=+3.50dB" in af

    def test_real_ffmpeg_executes_compiled_gen6_filtergraphs(self):
        import shlex
        import shutil
        import subprocess
        from dsp import DSPState

        if not shutil.which("ffmpeg"):
            pytest.skip("ffmpeg not installed in PATH")

        proc = AudioEffectsProcessor()
        # Test 1: All linear Domain 1 features stacked together
        linear_dsp = DSPState(
            rumble_filter=True,
            dehum=50,
            formant="bright",
            eq10_bands={"31": 2.0, "1k": -1.5, "8k": 3.0},
            loudness_contour=True,
            deesser="balanced",
            surround_71="hrir71",
            environment="car",
            crossfeed="meier",
            nightmode="standard",
            true_peak_limiter=True,
        )
        opts_lin = proc.build_ffmpeg_options(dsp_state=linear_dsp, current_volume=0.25)
        cmd_lin = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-t", "0.15", "-i", "anullsrc=r=48000:cl=stereo",
            "-f", "s16le", "-ar", "48000", "-ac", "2",
            *shlex.split(opts_lin["options"]),
            "-f", "null", "-",
        ]
        res_lin = subprocess.run(cmd_lin, capture_output=True, text=True, timeout=15)
        assert res_lin.returncode == 0, f"Linear DSP FFmpeg failed: {res_lin.stderr}"

        # Test 2: All multi-branch -filter_complex features stacked together
        complex_dsp = DSPState(
            rumble_filter=True,
            beatmatch=True,
            bass_exciter="punch",
            lofi="vinyl",
            sidechain="edm",
            binaural_state="alpha",
            true_peak_limiter=True,
        )
        opts_cplx = proc.build_ffmpeg_options(
            dsp_state=complex_dsp,
            prev_bpm=120.0,
            track_bpm=126.0,
            track_duration=180,
        )
        cmd_cplx = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-t", "0.2", "-i", "anullsrc=r=48000:cl=stereo",
            "-f", "s16le", "-ar", "48000", "-ac", "2",
            *shlex.split(opts_cplx["options"]),
            "-f", "null", "-",
        ]
        res_cplx = subprocess.run(cmd_cplx, capture_output=True, text=True, timeout=15)
        assert res_cplx.returncode == 0, f"Complex DSP FFmpeg failed: {res_cplx.stderr}"


class TestGen6PCMEngineAndVoiceDucker:
    """Verify real-time PCM transformer (ducking, phase guard, RMS telemetry) & VoiceDucker."""

    def _make_stereo_frame(self, left_val: int, right_val: int, n_samples: int = 960) -> bytes:
        import array
        arr = array.array("h", [0] * (n_samples * 2))
        for i in range(n_samples):
            arr[2 * i] = left_val
            arr[2 * i + 1] = right_val
        return arr.tobytes()

    def test_pcm_ducking_attenuates_and_recovers(self):
        import array
        from dsp import DSPState
        from dsp.pcm_engine import PsychoacousticPCMTransformer

        frame = self._make_stereo_frame(10000, 10000)

        class _StubSource(discord.AudioSource):
            def read(self) -> bytes:
                return frame

        dsp = DSPState(voice_ducking=True, duck_level=0.20, duck_attack_ms=100.0, duck_release_ms=200.0)
        speaking = {"on": True}
        xf = PsychoacousticPCMTransformer(_StubSource(), dsp, is_dj_speaking=lambda: speaking["on"])

        out = b""
        for _ in range(30):
            out = xf.read()
        samples = array.array("h")
        samples.frombytes(out)
        assert abs(samples[0]) < 3500  # Smoothly ducked toward 20% (2000)

        speaking["on"] = False
        for _ in range(60):
            out = xf.read()
        samples_rec = array.array("h")
        samples_rec.frombytes(out)
        assert abs(samples_rec[0]) > 9000  # Smoothly restored toward 100%

    def test_pcm_phase_guard_detects_and_clamps_inverted_stereo(self):
        import array
        from dsp import DSPState
        from dsp.pcm_engine import PsychoacousticPCMTransformer

        # Completely out-of-phase stereo (L = +12000, R = -12000 -> ρ_LR = -1.0)
        inverted = self._make_stereo_frame(12000, -12000)

        class _InvertedSource(discord.AudioSource):
            def read(self) -> bytes:
                return inverted

        dsp = DSPState(phase_guard=True)
        xf = PsychoacousticPCMTransformer(_InvertedSource(), dsp)

        out = b""
        for _ in range(25):  # 500ms -> triggers 100ms correlation checks
            out = xf.read()
        assert dsp.last_phase_corr < -0.25
        assert dsp.phase_clamp_active is True
        samples = array.array("h")
        samples.frombytes(out)
        # Side channel was attenuated to 35% -> |L| drops from 12000 to ~4200
        assert abs(samples[0]) < 5000

    def test_voice_ducker_manual_talkover_and_clear(self):
        from dsp.voice_ducker import VoiceDucker

        bot = MagicMock()
        ducker = VoiceDucker(bot)
        assert ducker.is_speaking(1001) is False
        ducker.set_manual_talkover(1001, True, duration_seconds=10.0)
        assert ducker.is_speaking(1001) is True
        ducker.clear_guild(1001)
        assert ducker.is_speaking(1001) is False


class TestGen6DSPCogAndIntegration:
    """Verify /dsp cog subcommands, preset serialization, reset, and Discord command limits."""

    def test_discord_subcommand_budget(self):
        from dsp.cog import DSPCog

        # Discord max 25 subcommands per top-level group
        assert len(DSPCog.dsp_group.commands) <= 25
        assert len(DSPCog.dsp_group.commands) == 22

    def test_player_reset_and_preset_roundtrip(self):
        from cogs.presets_cog import _apply_preset, _player_to_preset

        player = GuildPlayer(777)
        player.dsp.nightmode = "standard"
        player.dsp.lofi = "tape"
        player.dsp.eq10_bands = {"62": 4.0, "8k": 2.5}
        player.dsp.dehum = 50
        player.dsp.rumble_filter = True

        saved = _player_to_preset(player, "high")
        assert saved["dsp"]["nightmode"] == "standard"
        assert saved["dsp"]["dehum"] == 50

        player.reset()
        assert player.dsp.nightmode is None
        assert player.dsp.lofi is None
        assert player.dsp.eq10_bands == {}
        assert player.dsp.dehum is None
        assert player.dsp.rumble_filter is False

        _apply_preset(player, saved)
        assert player.dsp.nightmode == "standard"
        assert player.dsp.lofi == "tape"
        assert player.dsp.eq10_bands["62"] == 4.0
        assert player.dsp.dehum == 50
        assert player.dsp.rumble_filter is True

    @pytest.mark.asyncio
    async def test_dsp_cog_commands_execute_and_hot_reload(self):
        from dsp.cog import DSPCog

        bot = MagicMock()
        bot.seek = MagicMock()
        bot.seek.hot_reload = AsyncMock()
        bot.track_task = MagicMock(side_effect=lambda coro, **kw: asyncio.create_task(coro))
        bot.voice_ducker = MagicMock()
        player = GuildPlayer(2026)
        bot.get_player.return_value = player
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(dj_role_id=None))

        cog = DSPCog(bot)
        interaction = MagicMock()
        interaction.guild_id = 2026
        member = MagicMock(spec=discord.Member)
        member.voice.channel = MagicMock()
        member.guild_permissions.administrator = True
        interaction.user = member
        interaction.guild.voice_client = MagicMock(channel=member.voice.channel, source=None)
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        with patch("dsp.cog.get_locale", return_value="en"):
            await _invoke_cmd(cog.dsp_nightmode, cog, interaction, mode="standard")
            assert player.dsp.nightmode == "standard"

            await _invoke_cmd(cog.dsp_lofi, cog, interaction, mode="vinyl")
            assert player.dsp.lofi == "vinyl"

            await _invoke_cmd(cog.dsp_dehum, cog, interaction, mains="50")
            assert player.dsp.dehum == 50

            await _invoke_cmd(cog.dsp_rumble, cog, interaction, enabled=True, cutoff=25)
            assert player.dsp.rumble_filter is True

            await _invoke_cmd(cog.dsp_compare, cog, interaction)
            assert player.dsp.compare_dry_mode is True

            await _invoke_cmd(cog.dsp_status, cog, interaction)
            await _invoke_cmd(cog.dsp_reset, cog, interaction)
            assert player.dsp.nightmode is None
            assert player.dsp.lofi is None
            assert player.dsp.dehum is None
            assert player.dsp.rumble_filter is False
            assert player.dsp.compare_dry_mode is False


# ═════════════════════════════════════════════════════════════════════════════
# Gen 6.0 Domain 2: Algorithmic Music Intelligence & Spectral ML (2.1–2.13)
# ═════════════════════════════════════════════════════════════════════════════

def _synth_mono_pcm(freqs: list[float], duration_sec: float = 4.0, amp: float = 0.5, sr: int = 8000) -> bytes:
    import array
    import math
    n = int(sr * duration_sec)
    buf = array.array("h", [0] * n)
    scale = (amp / max(1, len(freqs))) * 32767.0
    for i in range(n):
        t = i / float(sr)
        v = sum(math.sin(2.0 * math.pi * f * t) for f in freqs)
        s = int(v * scale)
        buf[i] = 32767 if s > 32767 else (-32768 if s < -32768 else s)
    return buf.tobytes()


class TestGen6Domain2SpectralAndQueueAI:
    """Verify Features 2.1, 2.2, 2.4, 2.5, 2.6, 2.7, 2.8, 2.9, 2.12, 2.13."""

    def test_2_1_perceptual_audio_fingerprinting(self):
        from intelligence.spectral import (
            extract_constellation_fingerprint,
            fingerprint_jaccard,
            is_audio_fingerprint_duplicate,
        )

        # Two versions of same harmonic motif vs completely different signal
        pcm_a = _synth_mono_pcm([261.63, 329.63, 392.00, 523.25], duration_sec=3.0, amp=0.6)
        pcm_b = _synth_mono_pcm([261.63, 329.63, 392.00, 523.25], duration_sec=3.0, amp=0.45)
        pcm_diff = _synth_mono_pcm([146.83, 622.25, 1174.66, 2489.02], duration_sec=3.0, amp=0.6)

        fp_a = extract_constellation_fingerprint(pcm_a)
        fp_b = extract_constellation_fingerprint(pcm_b)
        fp_diff = extract_constellation_fingerprint(pcm_diff)

        assert len(fp_a) > 10
        assert is_audio_fingerprint_duplicate(fp_a, fp_b) is True
        assert fingerprint_jaccard(fp_a, fp_diff) < 0.35

    def test_2_2_acoustic_mood_mahalanobis_clustering(self):
        from intelligence.spectral import classify_mood, compute_acoustic_vector

        # Quiet warm low-frequency tone -> chill
        chill_pcm = _synth_mono_pcm([180.0, 360.0], duration_sec=2.0, amp=0.06)
        v_chill = compute_acoustic_vector(chill_pcm)
        mood_chill, _ = classify_mood(v_chill)
        assert mood_chill in ("chill", "focus")

        # Bright loud high-frequency signal -> party / high_energy
        bright_pcm = _synth_mono_pcm([1200.0, 2200.0, 3100.0], duration_sec=2.0, amp=0.65)
        v_bright = compute_acoustic_vector(bright_pcm)
        mood_bright, _ = classify_mood(v_bright)
        assert mood_bright in ("party", "high_energy")

    def test_2_4_camelot_key_and_harmonic_distance(self):
        from intelligence.spectral import camelot_distance, detect_camelot_key

        # C major triad (C4, E4, G4, C5) -> Camelot 8B
        c_maj_pcm = _synth_mono_pcm([261.63, 329.63, 392.00, 523.25], duration_sec=2.0, amp=0.6)
        cam_c, name_c, conf_c = detect_camelot_key(c_maj_pcm)
        assert cam_c == "8B"
        assert "C" in name_c and conf_c > 0.5

        # Camelot Wheel distance identities
        assert camelot_distance("8A", "8A") == 0
        assert camelot_distance("8A", "8B") == 1
        assert camelot_distance("12A", "1A") == 1
        assert camelot_distance("8A", "9A") == 1
        assert camelot_distance("8A", "2B") == 7

    def test_2_5_viterbi_hmm_chord_detection(self):
        from intelligence.spectral import detect_chords_viterbi, format_chord_progression

        # 2s C major -> 2s A minor -> 2s G major
        c_pcm = _synth_mono_pcm([261.63, 329.63, 392.00], duration_sec=2.0, amp=0.55)
        am_pcm = _synth_mono_pcm([220.00, 261.63, 329.63], duration_sec=2.0, amp=0.55)
        g_pcm = _synth_mono_pcm([196.00, 246.94, 293.66], duration_sec=2.0, amp=0.55)
        chords = detect_chords_viterbi(c_pcm + am_pcm + g_pcm, sample_rate=8000, frame_sec=0.5)
        assert len(chords) >= 2
        prog = format_chord_progression(chords)
        assert "➔" in prog

    def test_2_6_dynamic_range_crest_factor_score(self):
        import array
        import math
        from intelligence.spectral import compute_dr_score

        sr = 8000
        # Heavily compressed square wave (crest factor ~ 0 dB -> DR <= 3)
        sq = array.array("h", [25000 if (i % 40) < 20 else -25000 for i in range(sr * 9)]).tobytes()
        dr_sq, _, _ = compute_dr_score(sq, sample_rate=sr)
        assert dr_sq <= 3

        # High dynamic range sparse impulse/acoustic audio (crest factor >= 12 dB -> DR >= 10)
        dyn = array.array("h", [0] * (sr * 9))
        for b in range(18):
            pos = b * (sr // 2)
            for k in range(120):
                dyn[pos + k] = int(30000 * math.exp(-k / 20.0) * math.sin(2 * math.pi * 440 * k / sr))
        dr_dyn, _, _ = compute_dr_score(dyn.tobytes(), sample_rate=sr)
        assert dr_dyn >= 10

    def test_2_7_and_2_12_foote_segmentation_and_spectral_flux_onsets(self):
        import array
        import math
        from intelligence.spectral import (
            detect_spectral_flux_onsets,
            find_drop_timestamp,
            segment_track_structure,
            snap_to_nearest_onset,
        )

        # 8s quiet low verse + 8s loud bright chorus/drop -> Foote boundary near 8s
        verse = _synth_mono_pcm([220.0], duration_sec=8.0, amp=0.08)
        drop = _synth_mono_pcm([440.0, 659.25, 880.0, 1318.5], duration_sec=8.0, amp=0.70)
        segs = segment_track_structure(verse + drop, sample_rate=8000, frame_sec=1.0, kernel_half_width=2)
        assert len(segs) >= 2
        assert any("Drop" in s.label or "Chorus" in s.label for s in segs)

        # Click track at 0.5s, 1.0s, 1.5s, 2.0s -> Spectral Flux onsets within ±25ms
        sr = 8000
        clicks = array.array("h", [0] * (sr * 3))
        for beat in (0.5, 1.0, 1.5, 2.0):
            p = int(beat * sr)
            for k in range(120):
                clicks[p + k] = int(28000 * math.exp(-k / 25.0) * math.sin(2 * math.pi * 1000 * k / sr))
        onsets = detect_spectral_flux_onsets(clicks.tobytes(), sample_rate=sr)
        assert len(onsets) >= 3
        snapped = snap_to_nearest_onset(1.06, onsets, max_window_sec=0.25)
        assert abs(snapped - 1.0) <= 0.04
        assert find_drop_timestamp(segs, onsets) is not None

    def test_2_8_dj_flow_2opt_and_2_9_fuzzy_and_2_13_dedupe(self):
        from intelligence import TrackAudioProfile
        from intelligence.queue_ai import (
            LocalFuzzySearchIndex,
            canonicalize_title,
            damerau_levenshtein,
            deduplicate_queue,
            optimize_dj_flow,
            sort_queue_by_mood,
        )
        from models.track import Track

        # 2.8 DJ Flow 2-Opt reduces transition cost
        def _mk(title, bpm, cam, energy):
            tr = Track(title=title, url=f"https://example.com/{title}", duration=200)
            tr.detected_bpm = bpm
            tr.audio_profile = TrackAudioProfile(
                camelot_key=cam,
                acoustic_vector=(1500.0, 0.1, energy * 0.25),
                bpm=bpm,
            )
            return tr

        scrambled = [
            _mk("t1", 90.0, "2A", 0.2),
            _mk("t2", 140.0, "8B", 0.9),
            _mk("t3", 92.0, "2B", 0.25),
            _mk("t4", 138.0, "8A", 0.85),
            _mk("t5", 115.0, "5A", 0.55),
        ]
        ordered, before_c, after_c = optimize_dj_flow(scrambled)
        assert len(ordered) == 5
        assert after_c <= before_c

        # 2.2 Mood sort puts low-energy chill track first
        chill_sorted = sort_queue_by_mood(scrambled, "chill")
        assert chill_sorted[0].title in ("t1", "t3")

        # 2.9 Local Fuzzy typo autocorrection (< 1ms)
        assert damerau_levenshtein("bohemien", "bohemian") == 1
        idx = LocalFuzzySearchIndex()
        idx.add_document("u1", "Bohemian Rhapsody - Queen")
        idx.add_document("u2", "Hotel California - Eagles")
        idx.add_document("u3", "Blinding Lights - The Weeknd")
        hits = idx.query("bohemien rapsody queen")
        assert hits and hits[0][0] == "u1"

        # 2.13 Cross-Version Deduplicator
        assert canonicalize_title("Queen - Bohemian Rhapsody (Official Music Video)") == "queen bohemian rhapsody"
        v1 = Track(title="Daft Punk - Get Lucky (Official Audio)", url="https://yt/1", duration=248)
        v2 = Track(title="Daft Punk - Get Lucky (Lyrics)", url="https://yt/2", duration=250)
        v3 = Track(title="Daft Punk - Get Lucky [Slowed + Reverb]", url="https://yt/3", duration=295)
        distinct = Track(title="Daft Punk - Instant Crush", url="https://yt/4", duration=337)
        kept, removed = deduplicate_queue([v1, v2, v3, distinct])
        assert len(kept) == 2
        assert len(removed) == 2

    @pytest.mark.asyncio
    async def test_discord_global_command_cap_strictly_100(self):
        import main
        from discord.ext import commands as dcommands

        bot = dcommands.Bot(command_prefix="!", intents=discord.Intents.default())
        for cog_name in main._COGS:
            mod = __import__(cog_name, fromlist=["setup"])
            await mod.setup(bot)
        cmds = bot.tree.get_commands()
        assert len(cmds) <= 100, f"Exceeded Discord 100 top-level command limit: {len(cmds)}"
        analytics_grp = next(c for c in cmds if c.name == "analytics")
        assert isinstance(analytics_grp, discord.app_commands.Group)
        sub_names = {s.name for s in analytics_grp.commands}
        assert {"mixguide", "chords", "drscore", "recommend", "dedupe", "intelligence"}.issubset(sub_names)



