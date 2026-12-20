# -*- coding: utf-8 -*-
"""
dsp/cog.py — Gen 6.0 Domain 1: Next-Generation Psychoacoustics & Local FFmpeg DSP Cog.

Exposes all 19 features (1.1 – 1.19) plus `status` and `reset` under a SINGLE top-level
slash command group `/dsp` (21/25 subcommands) so the bot stays strictly within Discord's
100 global application command cap.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

from core.i18n import get_locale, t
from dsp import ISO_10BAND_LABELS
from dsp.filters import (
    DEESSER_PRESETS,
    EQ10_PRESETS,
    FORMANT_PRESETS,
    NIGHTMODE_PRESETS,
    SURROUND_71_PRESETS,
    estimate_dsp_gain_delta_db,
)
from dsp.math_ops import (
    BINAURAL_BANDS,
    CROSSFEED_PROFILES,
    ROOM_ENVIRONMENTS,
    fletcher_munson_compensation,
)
from utils.embeds import error_embed, success_embed
from utils.error_handler import dj_required_embed

if TYPE_CHECKING:
    from main import MusicBot


def _render_eq_bar(gain: float, lo: float = -12.0, hi: float = 12.0, width: int = 10) -> str:
    ratio = max(0.0, min(1.0, (gain - lo) / (hi - lo)))
    filled = int(round(ratio * width))
    return f"`[{'█' * filled}{'░' * (width - filled)}]`"


def _render_phase_meter(rho: float, width: int = 12) -> str:
    """Visual meter for Pearson stereo phase correlation ρ_LR ∈ [-1.0, +1.0]."""
    clamped = max(-1.0, min(1.0, float(rho)))
    pos = int(round(((clamped + 1.0) / 2.0) * (width - 1)))
    chars = ["─"] * width
    chars[width // 2] = "│"
    chars[pos] = "●"
    return f"`-1 [{''.join(chars)}] +1`"


class DSPCog(commands.Cog, name="DSP"):
    """Gen 6.0 Domain 1: Next-Generation Psychoacoustics & Local FFmpeg DSP."""

    def __init__(self, bot: "MusicBot") -> None:
        self.bot = bot

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild_id:
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "❌ This command can only be used in a server.", ephemeral=True
                )
            else:
                await interaction.followup.send(
                    "❌ This command can only be used in a server.", ephemeral=True
                )
            return False
        return True

    async def _check_permissions(self, interaction: discord.Interaction) -> bool:
        member = interaction.user
        if not isinstance(member, discord.Member):
            return False

        locale = await get_locale(interaction.guild_id, self.bot.db)
        if not member.voice or not member.voice.channel:
            await interaction.followup.send(
                embed=error_embed(t("title.not_in_voice", locale), t("error.not_in_voice", locale)),
                ephemeral=True,
            )
            return False

        guild = interaction.guild
        vc = guild.voice_client if guild else None
        if vc and vc.channel and vc.channel != member.voice.channel:
            await interaction.followup.send(
                embed=error_embed(
                    t("title.wrong_channel", locale),
                    t("error.wrong_channel", locale, channel=getattr(vc.channel, "name", "voice")),
                ),
                ephemeral=True,
            )
            return False

        cfg = await self.bot.db.get_server_config(interaction.guild_id)
        if not cfg.dj_role_id:
            return True
        if member.guild_permissions.administrator:
            return True
        if any(r.id == cfg.dj_role_id for r in member.roles):
            return True

        await interaction.followup.send(embed=dj_required_embed(interaction), ephemeral=True)
        return False

    def _restart_audio(self, guild_id: int) -> None:
        """Seamlessly hot-reload FFmpeg with updated Gen 6.0 DSP graph."""
        if hasattr(self.bot, "seek") and self.bot.seek:
            if hasattr(self.bot, "track_task"):
                self.bot.track_task(
                    self.bot.seek.hot_reload(guild_id),
                    name=f"dsp_hot_reload_{guild_id}",
                )
            else:
                asyncio.create_task(self.bot.seek.hot_reload(guild_id))
        else:
            guild = self.bot.get_guild(guild_id)
            if guild and guild.voice_client:
                vc = guild.voice_client
                if vc.is_playing() or vc.is_paused():
                    vc.stop()

    # ── Single Top-Level Group: /dsp (21 / 25 subcommands) ────────────────────

    dsp_group = app_commands.Group(
        name="dsp",
        description="Gen 6.0 Psychoacoustics & Advanced Local FFmpeg DSP Studio",
    )

    # ── 1.1 Dynamic Beatmatching & Tempo Blending ─────────────────────────────

    @dsp_group.command(name="beatmatch", description="1.1 Toggle dynamic BPM beatmatching & smoothstep tempo blending")
    @app_commands.describe(
        enabled="Enable or disable beatmatching (blank to toggle)",
        window="Crossfade tempo-blend window in seconds (4–6s)",
    )
    async def dsp_beatmatch(
        self,
        interaction: discord.Interaction,
        enabled: Optional[bool] = None,
        window: Optional[float] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        locale = await get_locale(interaction.guild_id, self.bot.db)
        player = self.bot.get_player(interaction.guild_id)
        player.dsp.beatmatch = (not player.dsp.beatmatch) if enabled is None else enabled
        if window is not None:
            player.dsp.beatmatch_window = max(4.0, min(6.0, float(window)))
        status = t("dsp.enabled", locale) if player.dsp.beatmatch else t("dsp.disabled", locale)
        await interaction.followup.send(
            embed=success_embed(
                "🎛️ Dynamic BPM Beatmatching",
                f"Beatmatching is **{status}** (smoothstep blend window: `{player.dsp.beatmatch_window:.1f}s`).\n"
                f"BPM is detected locally via 10s PCM onset autocorrelation during prefetch.",
            ),
            ephemeral=True,
        )

    # ── 1.2 Smart Voice Ducking & DJ Auto-Talkover ────────────────────────────

    @dsp_group.command(name="ducking", description="1.2 Smart DJ voice ducking & auto-talkover envelope (250ms/1200ms)")
    @app_commands.describe(
        enabled="Enable or disable voice ducking (blank to toggle)",
        duck_percent="Target music volume while DJ speaks (10–50%, default 20%)",
        talkover="Manually trigger/release instant DJ talkover ducking (15s auto-release)",
    )
    async def dsp_ducking(
        self,
        interaction: discord.Interaction,
        enabled: Optional[bool] = None,
        duck_percent: Optional[int] = None,
        talkover: Optional[bool] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        locale = await get_locale(interaction.guild_id, self.bot.db)
        player = self.bot.get_player(interaction.guild_id)
        if duck_percent is not None:
            player.dsp.duck_level = max(0.10, min(0.50, duck_percent / 100.0))
        if enabled is not None:
            player.dsp.voice_ducking = enabled
        elif talkover is None:
            player.dsp.voice_ducking = not player.dsp.voice_ducking

        ducker = getattr(self.bot, "voice_ducker", None)
        if talkover is not None and ducker:
            if talkover:
                player.dsp.voice_ducking = True
            ducker.set_manual_talkover(interaction.guild_id, talkover, duration_seconds=15.0)
            # Ensure real-time PCM transformer is attached if playback is active
            guild = interaction.guild
            vc = guild.voice_client if guild else None
            if vc and vc.source and not hasattr(vc.source, "current_duck_gain"):
                self._restart_audio(interaction.guild_id)
        elif player.dsp.voice_ducking:
            guild = interaction.guild
            vc = guild.voice_client if guild else None
            if ducker and vc:
                ducker.attach_voice_client_hook(interaction.guild_id, vc)
            if vc and vc.source and not hasattr(vc.source, "current_duck_gain"):
                self._restart_audio(interaction.guild_id)

        status = t("dsp.enabled", locale) if player.dsp.voice_ducking else t("dsp.disabled", locale)
        extra = f"\n🎙️ Manual talkover: **{'Active (15s)' if talkover else 'Released'}**" if talkover is not None else ""
        await interaction.followup.send(
            embed=success_embed(
                "🎙️ Smart Voice Ducking",
                f"DJ Voice Ducking is **{status}** → attenuates to **{int(player.dsp.duck_level * 100)}%** "
                f"(attack `250ms`, release `1200ms`).{extra}",
            ),
            ephemeral=True,
        )

    # ── 1.3 Night Mode Dynamic Range Compander ────────────────────────────────

    @dsp_group.command(name="nightmode", description="1.3 Soft-knee dynamic range compander for late-night listening")
    @app_commands.choices(mode=[
        app_commands.Choice(name="🌙 Soft (Gentle Peak Taming)", value="soft"),
        app_commands.Choice(name="🌃 Standard (Balanced Night Mode)", value="standard"),
        app_commands.Choice(name="🎧 Heavy (Whisper-Quiet Compression)", value="heavy"),
        app_commands.Choice(name="❌ Off", value="off"),
    ])
    async def dsp_nightmode(self, interaction: discord.Interaction, mode: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        norm = mode.lower().strip()
        player.dsp.nightmode = None if norm == "off" else (norm if norm in NIGHTMODE_PRESETS else "standard")
        self._restart_audio(interaction.guild_id)
        state_str = f"**{player.dsp.nightmode.upper()}**" if player.dsp.nightmode else "**OFF**"
        await interaction.followup.send(
            embed=success_embed("🌙 Night Mode Compander", f"Dynamic Range Compander set to {state_str}."),
            ephemeral=True,
        )

    # ── 1.4 True 7.1 Surround Sound HRIR Virtualizer ──────────────────────────

    @dsp_group.command(name="surround", description="1.4 True 7.1 Surround Sound HRIR binaural virtualizer")
    @app_commands.choices(mode=[
        app_commands.Choice(name="🌐 7.1 HRIR Reference", value="hrir71"),
        app_commands.Choice(name="🏟️ 7.1 Wide Stage", value="wide71"),
        app_commands.Choice(name="🎬 7.1 Cinema LFE", value="cinema71"),
        app_commands.Choice(name="❌ Off", value="off"),
    ])
    async def dsp_surround(self, interaction: discord.Interaction, mode: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        norm = mode.lower().strip()
        player.dsp.surround_71 = None if norm == "off" else (norm if norm in SURROUND_71_PRESETS else "hrir71")
        self._restart_audio(interaction.guild_id)
        state_str = f"**{player.dsp.surround_71.upper()}**" if player.dsp.surround_71 else "**OFF**"
        await interaction.followup.send(
            embed=success_embed("🌐 7.1 Surround HRIR Virtualizer", f"7.1 Binaural Surround set to {state_str}."),
            ephemeral=True,
        )

    # ── 1.5 Parametric 10-Band Graphic Studio Equalizer ───────────────────────

    @dsp_group.command(name="eq10", description="1.5 Parametric 10-Band ISO Studio Equalizer (-12 to +12 dB, custom Q)")
    @app_commands.describe(
        preset="Apply a 10-band studio preset (or studio_flat to reset)",
        band="Single ISO band to adjust (31, 62, 125, 250, 500, 1k, 2k, 4k, 8k, 16k)",
        gain="Band gain in dB (-12.0 to +12.0)",
        q="Bandwidth Q factor (0.3 to 10.0, default 1.41)",
    )
    @app_commands.choices(
        preset=[
            app_commands.Choice(name="Studio Flat (Reset)", value="studio_flat"),
            app_commands.Choice(name="Audiophile V-Shape", value="audiophile_v"),
            app_commands.Choice(name="Vocal Presence", value="vocal_presence"),
            app_commands.Choice(name="Sub Theater", value="sub_theater"),
            app_commands.Choice(name="Acoustic Warm", value="acoustic_warm"),
        ],
        band=[
            app_commands.Choice(name="31.25 Hz (Sub)", value="31"),
            app_commands.Choice(name="62.5 Hz (Deep Bass)", value="62"),
            app_commands.Choice(name="125 Hz (Upper Bass)", value="125"),
            app_commands.Choice(name="250 Hz (Warmth)", value="250"),
            app_commands.Choice(name="500 Hz (Body)", value="500"),
            app_commands.Choice(name="1 kHz (Mid)", value="1k"),
            app_commands.Choice(name="2 kHz (Upper Mid)", value="2k"),
            app_commands.Choice(name="4 kHz (Presence)", value="4k"),
            app_commands.Choice(name="8 kHz (Brilliance)", value="8k"),
            app_commands.Choice(name="16 kHz (Air)", value="16k"),
        ],
    )
    async def dsp_eq10(
        self,
        interaction: discord.Interaction,
        preset: Optional[str] = None,
        band: Optional[str] = None,
        gain: Optional[float] = None,
        q: Optional[float] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        changed = False

        if preset:
            key = preset.lower().strip()
            if key == "studio_flat":
                player.dsp.eq10_bands = {}
                player.dsp.eq10_q = {}
                player.dsp.eq10_preset = None
                changed = True
            elif key in EQ10_PRESETS:
                player.dsp.eq10_bands = dict(EQ10_PRESETS[key])
                player.dsp.eq10_preset = key
                changed = True

        if band and band in ISO_10BAND_LABELS:
            g_val = max(-12.0, min(12.0, float(gain if gain is not None else 0.0)))
            player.dsp.eq10_bands[band] = g_val
            if q is not None:
                player.dsp.eq10_q[band] = max(0.3, min(10.0, float(q)))
            player.dsp.eq10_preset = "custom"
            changed = True

        if changed:
            self._restart_audio(interaction.guild_id)

        lines = [f"**Preset:** `{player.dsp.eq10_preset or 'Flat'}`\n"]
        for k, freq in ISO_10BAND_LABELS.items():
            g = player.dsp.eq10_bands.get(k, 0.0)
            qv = player.dsp.eq10_q.get(k, 1.41)
            freq_lbl = f"{freq/1000:.0f}kHz" if freq >= 1000 else f"{freq:g}Hz"
            lines.append(f"`{freq_lbl:>6}` {_render_eq_bar(g)} `{g:+5.1f} dB` *(Q={qv:.2f})*")
        embed = discord.Embed(
            title="🎚️ 10-Band Parametric Studio EQ (RBJ Biquads)",
            description="\n".join(lines),
            color=0x5865F2,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── 1.6 Physical Modeling Lo-Fi Tape & Vinyl Simulator ────────────────────

    @dsp_group.command(name="lofi", description="1.6 Physical modeling Lo-Fi Tape & Vinyl simulator (zero sample files)")
    @app_commands.choices(mode=[
        app_commands.Choice(name="📼 Warm Analog Tape (tanh + wow/flutter)", value="tape"),
        app_commands.Choice(name="💿 Classic Vinyl (sin-clip + crackle)", value="vinyl"),
        app_commands.Choice(name="📻 Vintage Cassette (narrow bandpass + hiss)", value="cassette"),
        app_commands.Choice(name="❌ Off", value="off"),
    ])
    async def dsp_lofi(self, interaction: discord.Interaction, mode: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        norm = mode.lower().strip()
        player.dsp.lofi = None if norm == "off" else norm
        self._restart_audio(interaction.guild_id)
        state_str = f"**{player.dsp.lofi.upper()}**" if player.dsp.lofi else "**OFF**"
        await interaction.followup.send(
            embed=success_embed("📼 Lo-Fi Tape & Vinyl Simulator", f"Physical modeling Lo-Fi set to {state_str}."),
            ephemeral=True,
        )

    # ── 1.7 Harmonic Bass Exciter & Sub-Harmonic Generator ────────────────────

    @dsp_group.command(name="bassexciter", description="1.7 Chebyshev harmonic bass exciter (Missing Fundamental Effect)")
    @app_commands.choices(mode=[
        app_commands.Choice(name="🔉 Subtle Harmonics (Mobile/Earbuds)", value="subtle"),
        app_commands.Choice(name="🔊 Punchy 2f₀/3f₀ Exciter", value="punch"),
        app_commands.Choice(name="🔥 Deep Sub-Harmonic Drive", value="deep"),
        app_commands.Choice(name="❌ Off", value="off"),
    ])
    async def dsp_bassexciter(self, interaction: discord.Interaction, mode: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        norm = mode.lower().strip()
        player.dsp.bass_exciter = None if norm == "off" else norm
        self._restart_audio(interaction.guild_id)
        state_str = f"**{player.dsp.bass_exciter.upper()}**" if player.dsp.bass_exciter else "**OFF**"
        await interaction.followup.send(
            embed=success_embed("🔊 Chebyshev Harmonic Bass Exciter", f"Bass Exciter set to {state_str}."),
            ephemeral=True,
        )

    # ── 1.8 Binaural Beats & Brainwave Entrainment Generator ──────────────────

    @dsp_group.command(name="binaural", description="1.8 Pure-math binaural beats entrainment layer (Delta/Theta/Alpha/Beta/Gamma)")
    @app_commands.describe(
        state="Target brainwave frequency band",
        intensity="Subtle mix level (1–20%, default 6%)",
    )
    @app_commands.choices(state=[
        app_commands.Choice(name="🌊 Delta (2.5 Hz — Deep Sleep)", value="delta"),
        app_commands.Choice(name="🧘 Theta (6.0 Hz — Meditation)", value="theta"),
        app_commands.Choice(name="📚 Alpha (10.0 Hz — Study / Focus)", value="alpha"),
        app_commands.Choice(name="⚡ Beta (18.0 Hz — Concentration)", value="beta"),
        app_commands.Choice(name="🧠 Gamma (40.0 Hz — Peak Cognition)", value="gamma"),
        app_commands.Choice(name="❌ Off", value="off"),
    ])
    async def dsp_binaural(
        self,
        interaction: discord.Interaction,
        state: str,
        intensity: Optional[int] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        norm = state.lower().strip()
        player.dsp.binaural_state = None if norm == "off" else (norm if norm in BINAURAL_BANDS else None)
        if intensity is not None:
            player.dsp.binaural_level = max(0.01, min(0.20, intensity / 100.0))
        self._restart_audio(interaction.guild_id)
        if player.dsp.binaural_state:
            info = BINAURAL_BANDS[player.dsp.binaural_state]
            desc = (
                f"**{info['label']}** (`200 Hz` L / `{200 + float(info['beat']):.1f} Hz` R, "
                f"Δf=`{info['beat']} Hz`, mix=`{int(player.dsp.binaural_level * 100)}%`).\n"
                f"🎧 Stereo headphones recommended."
            )
        else:
            desc = "Binaural entrainment layer turned **OFF**."
        await interaction.followup.send(
            embed=success_embed("🧠 Binaural Beats Generator", desc),
            ephemeral=True,
        )

    # ── 1.9 Intelligent Vocal De-Esser & Sibilance Tamer ──────────────────────

    @dsp_group.command(name="deesser", description="1.9 Split-band 4–8 kHz vocal de-esser & sibilance tamer")
    @app_commands.choices(mode=[
        app_commands.Choice(name="✨ Gentle (Subtle Air Preservation)", value="gentle"),
        app_commands.Choice(name="🎙️ Balanced (Vocal/Podcast)", value="balanced"),
        app_commands.Choice(name="📻 Broadcast (Strong Sibilance Control)", value="broadcast"),
        app_commands.Choice(name="❌ Off", value="off"),
    ])
    async def dsp_deesser(self, interaction: discord.Interaction, mode: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        norm = mode.lower().strip()
        player.dsp.deesser = None if norm == "off" else (norm if norm in DEESSER_PRESETS else "balanced")
        self._restart_audio(interaction.guild_id)
        state_str = f"**{player.dsp.deesser.upper()}**" if player.dsp.deesser else "**OFF**"
        await interaction.followup.send(
            embed=success_embed("🎙️ Vocal De-Esser", f"4–8 kHz Sibilance Tamer set to {state_str}."),
            ephemeral=True,
        )

    # ── 1.10 Stereo Crossfeed for Headphone Fatigue Reduction ─────────────────

    @dsp_group.command(name="crossfeed", description="1.10 Bauer bs2b stereo crossfeed for long headphone sessions")
    @app_commands.choices(mode=[
        app_commands.Choice(name="🎧 Default Bauer (700 Hz / 260 μs)", value="default"),
        app_commands.Choice(name="🕊️ Chu Moy (Gentle)", value="cmoy"),
        app_commands.Choice(name="🌿 Jan Meier (Natural)", value="meier"),
        app_commands.Choice(name="🎛️ Studio Reference", value="jan"),
        app_commands.Choice(name="❌ Off", value="off"),
    ])
    async def dsp_crossfeed(self, interaction: discord.Interaction, mode: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        norm = mode.lower().strip()
        player.dsp.crossfeed = None if norm == "off" else (norm if norm in CROSSFEED_PROFILES else "default")
        self._restart_audio(interaction.guild_id)
        if player.dsp.crossfeed:
            prof = CROSSFEED_PROFILES[player.dsp.crossfeed]
            desc = f"Headphone Crossfeed set to **{prof.name}** (cutoff `{prof.cutoff_hz:.0f} Hz`, ITD `~{prof.itd_us:.0f} μs`)."
        else:
            desc = "Headphone Crossfeed turned **OFF**."
        await interaction.followup.send(embed=success_embed("🎧 Bauer Stereo Crossfeed", desc), ephemeral=True)

    # ── 1.11 Multi-Band True-Peak Anti-Intersample Limiter ────────────────────

    @dsp_group.command(name="truepeak", description="1.11 Toggle 4× oversampled ITU-R BS.1770 ≤ −1.0 dBTP limiter")
    @app_commands.describe(enabled="Enable or disable True-Peak limiter (blank to toggle)")
    async def dsp_truepeak(self, interaction: discord.Interaction, enabled: Optional[bool] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        locale = await get_locale(interaction.guild_id, self.bot.db)
        player = self.bot.get_player(interaction.guild_id)
        player.dsp.true_peak_limiter = (not player.dsp.true_peak_limiter) if enabled is None else enabled
        self._restart_audio(interaction.guild_id)
        status = t("dsp.enabled", locale) if player.dsp.true_peak_limiter else t("dsp.disabled", locale)
        await interaction.followup.send(
            embed=success_embed(
                "🛡️ True-Peak Anti-Intersample Limiter",
                f"4× Oversampled True-Peak Limiter (ceiling `≤ -1.0 dBTP`) is **{status}**.",
            ),
            ephemeral=True,
        )

    # ── 1.12 Environmental Reverb & Acoustic Room Re-Targeting ────────────────

    @dsp_group.command(name="environment", description="1.12 Sabine RT60 acoustic room reverb re-targeting")
    @app_commands.choices(preset=[
        app_commands.Choice(name="🚗 Car Cabin (Tight Reflections)", value="car"),
        app_commands.Choice(name="🎙️ Acoustic Studio (Controlled RT60)", value="studio"),
        app_commands.Choice(name="⛪ Grand Cathedral (Long Decay)", value="cathedral"),
        app_commands.Choice(name="🏟️ Open Stadium (Expansive)", value="stadium"),
        app_commands.Choice(name="❌ Off", value="off"),
    ])
    async def dsp_environment(self, interaction: discord.Interaction, preset: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        norm = preset.lower().strip()
        player.dsp.environment = None if norm == "off" else (norm if norm in ROOM_ENVIRONMENTS else None)
        self._restart_audio(interaction.guild_id)
        if player.dsp.environment:
            room = ROOM_ENVIRONMENTS[player.dsp.environment]
            desc = f"Acoustic room set to **{room.name}** (Sabine `RT60 ≈ {room.rt60_seconds:.2f}s`, damping `{room.damping_hz} Hz`)."
        else:
            desc = "Environmental Reverb turned **OFF**."
        await interaction.followup.send(embed=success_embed("🏛️ Acoustic Room Environment", desc), ephemeral=True)

    # ── 1.13 Vocal Formant Shifter ────────────────────────────────────────────

    @dsp_group.command(name="formant", description="1.13 Pitch-locked vocal formant timbre shifter (deep/bright/ethereal/warm)")
    @app_commands.choices(preset=[
        app_commands.Choice(name="🎙️ Deep (Rich Chest Resonance)", value="deep"),
        app_commands.Choice(name="✨ Bright (Airy Upper Formants)", value="bright"),
        app_commands.Choice(name="🌌 Ethereal (Shimmering Timbre)", value="ethereal"),
        app_commands.Choice(name="🔥 Warm (Smooth Vintage Body)", value="warm"),
        app_commands.Choice(name="❌ Off", value="off"),
    ])
    async def dsp_formant(self, interaction: discord.Interaction, preset: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        norm = preset.lower().strip()
        player.dsp.formant = None if norm == "off" else (norm if norm in FORMANT_PRESETS else None)
        self._restart_audio(interaction.guild_id)
        state_str = f"**{player.dsp.formant.upper()}**" if player.dsp.formant else "**OFF**"
        await interaction.followup.send(
            embed=success_embed("🗣️ Vocal Formant Shifter", f"Formant envelope set to {state_str} (pitch & tempo locked)."),
            ephemeral=True,
        )

    # ── 1.14 Mains Electrical Hum Notch Filter ────────────────────────────────

    @dsp_group.command(name="dehum", description="1.14 High-Q (Q=35) 50/60 Hz mains electrical hum 4-harmonic notch filter")
    @app_commands.choices(mains=[
        app_commands.Choice(name="⚡ 50 Hz (Asia / Europe / Thailand)", value="50"),
        app_commands.Choice(name="⚡ 60 Hz (Americas / East Japan)", value="60"),
        app_commands.Choice(name="❌ Off", value="off"),
    ])
    async def dsp_dehum(self, interaction: discord.Interaction, mains: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        player.dsp.dehum = int(mains) if mains in ("50", "60") else None
        self._restart_audio(interaction.guild_id)
        if player.dsp.dehum:
            hz = player.dsp.dehum
            desc = f"Notching `{hz} / {2*hz} / {3*hz} / {4*hz} Hz` with `Q = 35` IIR biquads."
        else:
            desc = "Mains Hum Notch Filter turned **OFF**."
        await interaction.followup.send(embed=success_embed("⚡ Electrical De-Hum Filter", desc), ephemeral=True)

    # ── 1.15 Hilbert Envelope Follower & Dynamic Sidechain Pumper ─────────────

    @dsp_group.command(name="sidechain", description="1.15 Rhythmic EDM sidechain pumper + Hilbert analytic envelope meter")
    @app_commands.describe(
        mode="Sidechain pumping depth",
        bpm="Beat tempo in BPM (60–200; auto-uses detected BPM if omitted)",
    )
    @app_commands.choices(mode=[
        app_commands.Choice(name="〰️ Subtle Groove", value="subtle"),
        app_commands.Choice(name="🎛️ Classic EDM Pump", value="edm"),
        app_commands.Choice(name="💥 Heavy Club Duck", value="heavy"),
        app_commands.Choice(name="❌ Off", value="off"),
    ])
    async def dsp_sidechain(
        self,
        interaction: discord.Interaction,
        mode: str,
        bpm: Optional[float] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        norm = mode.lower().strip()
        player.dsp.sidechain = None if norm == "off" else norm
        if bpm is not None:
            player.dsp.sidechain_bpm = max(60.0, min(200.0, float(bpm)))
        elif player.now_playing and getattr(player.now_playing, "detected_bpm", None):
            player.dsp.sidechain_bpm = float(player.now_playing.detected_bpm)
        self._restart_audio(interaction.guild_id)
        if player.dsp.sidechain:
            desc = f"Sidechain Pumper set to **{player.dsp.sidechain.upper()}** at `{player.dsp.sidechain_bpm:.1f} BPM`."
        else:
            desc = "Dynamic Sidechain Pumper turned **OFF**."
        await interaction.followup.send(embed=success_embed("📈 Dynamic Sidechain Pumper", desc), ephemeral=True)

    # ── 1.16 ISO 226 Fletcher-Munson Equal-Loudness Contour ───────────────────

    @dsp_group.command(name="loudnesscontour", description="1.16 Toggle ISO 226 Fletcher-Munson low-volume warmth compensation")
    @app_commands.describe(enabled="Enable or disable ISO 226 contour (blank to toggle)")
    async def dsp_loudnesscontour(self, interaction: discord.Interaction, enabled: Optional[bool] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        locale = await get_locale(interaction.guild_id, self.bot.db)
        player = self.bot.get_player(interaction.guild_id)
        player.dsp.loudness_contour = (not player.dsp.loudness_contour) if enabled is None else enabled
        self._restart_audio(interaction.guild_id)
        status = t("dsp.enabled", locale) if player.dsp.loudness_contour else t("dsp.disabled", locale)
        gains = fletcher_munson_compensation(player.volume) if player.dsp.loudness_contour else {}
        curve_note = (
            "Active lift: " + ", ".join(f"`{int(f)}Hz +{g:.1f}dB`" for f, g in gains.items())
            if gains
            else f"Standby (triggers automatically when `/volume` drops below `60%`; current: `{int(player.volume * 100)}%`)."
        )
        await interaction.followup.send(
            embed=success_embed("👂 ISO 226 Fletcher-Munson Contour", f"Loudness Contour is **{status}**.\n{curve_note}"),
            ephemeral=True,
        )

    # ── 1.17 Phase-Coherent Mono Compatibility & Stereo Correlation Guard ─────

    @dsp_group.command(name="phasecheck", description="1.17 Inspect live stereo phase correlation ρ_LR & toggle mono-safe guard")
    @app_commands.describe(guard="Enable or disable automatic phase-cancellation guard (clamps when ρ_LR < -0.25)")
    async def dsp_phasecheck(self, interaction: discord.Interaction, guard: Optional[bool] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        player = self.bot.get_player(interaction.guild_id)
        if guard is not None:
            if not await self._check_permissions(interaction):
                return
            player.dsp.phase_guard = guard
            self._restart_audio(interaction.guild_id)

        rho = player.dsp.last_phase_corr
        verdict = (
            "✅ Mono-Safe (Phase Coherent)" if rho >= 0.0
            else ("⚠️ Wide / Slight Out-of-Phase" if rho >= -0.25 else "🛑 Phase Cancellation Detected (Guard Clamping)")
        )
        embed = discord.Embed(
            title="📐 Stereo Phase Correlation & Mono Guard",
            description=(
                f"**Correlation ρ_LR:** `{rho:+.3f}`  {_render_phase_meter(rho)}\n"
                f"**Status:** {verdict}\n"
                f"**Auto-Guard (`ρ < -0.25`):** `{'ON' if player.dsp.phase_guard else 'OFF'}`"
            ),
            color=0x2ED573 if rho >= 0.0 else (0xFFA502 if rho >= -0.25 else 0xFF4757),
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── 1.18 Linkwitz-Riley 4th-Order Subsonic Rumble Filter ──────────────────

    @dsp_group.command(name="rumble", description="1.18 Toggle 24 dB/oct Linkwitz-Riley 4th-order subsonic HPF (Opus clarity boost)")
    @app_commands.describe(
        enabled="Enable or disable subsonic rumble filter (blank to toggle)",
        cutoff="High-pass cutoff frequency in Hz (default 25 Hz)",
    )
    @app_commands.choices(cutoff=[
        app_commands.Choice(name="20 Hz (Ultra-Deep Sub Preserve)", value=20),
        app_commands.Choice(name="25 Hz (Optimal Opus Bit-Budget, Default)", value=25),
        app_commands.Choice(name="30 Hz (Tight Punch / Podcast)", value=30),
    ])
    async def dsp_rumble(
        self,
        interaction: discord.Interaction,
        enabled: Optional[bool] = None,
        cutoff: Optional[int] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        locale = await get_locale(interaction.guild_id, self.bot.db)
        player = self.bot.get_player(interaction.guild_id)
        if cutoff is not None:
            player.dsp.rumble_cutoff_hz = float(cutoff)
        player.dsp.rumble_filter = (not player.dsp.rumble_filter) if enabled is None else enabled
        self._restart_audio(interaction.guild_id)
        status = t("dsp.enabled", locale) if player.dsp.rumble_filter else t("dsp.disabled", locale)
        await interaction.followup.send(
            embed=success_embed(
                "💎 Linkwitz-Riley 4th-Order Rumble Filter",
                f"24 dB/oct Subsonic HPF at `{player.dsp.rumble_cutoff_hz:.0f} Hz` is **{status}**.",
            ),
            ephemeral=True,
        )

    # ── 1.19 Loudness-Matched Instant A/B DSP Compare Toggle ──────────────────

    @dsp_group.command(name="compare", description="1.19 Loudness-matched instant A/B compare toggle (DRY vs WET DSP)")
    async def dsp_compare(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        player.dsp.compare_dry_mode = not player.dsp.compare_dry_mode
        if player.dsp.compare_dry_mode and (player.dsp.last_dry_rms_db is None or player.dsp.last_wet_rms_db is None):
            player.dsp.compare_makeup_db = estimate_dsp_gain_delta_db(player.dsp, remaster=player.remaster)
        self._restart_audio(interaction.guild_id)
        if player.dsp.compare_dry_mode:
            desc = (
                f"Auditioning **DRY (Bypassed)** with automatic RMS loudness match "
                f"(`ΔG_RMS = {player.dsp.compare_makeup_db:+.2f} dB`).\n"
                f"Run `/dsp compare` again to switch back to **WET**."
            )
            color = 0xFFA502
        else:
            desc = "Switched back to **WET (Full Active DSP Chain)**."
            color = 0x2ED573
        embed = discord.Embed(title="⚖️ Loudness-Matched A/B DSP Compare", description=desc, color=color)
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── Unified Status & Reset Subcommands ────────────────────────────────────

    @dsp_group.command(name="status", description="Show all active Gen 6.0 Psychoacoustic DSP modules & live telemetry")
    async def dsp_status(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        player = self.bot.get_player(interaction.guild_id)
        active = player.dsp.active_labels()
        bpm_txt = (
            f"`{player.now_playing.detected_bpm:.1f} BPM`"
            if (player.now_playing and getattr(player.now_playing, "detected_bpm", None))
            else (f"`{player.dsp.last_track_bpm:.1f} BPM (prev)`" if player.dsp.last_track_bpm else "`—`")
        )
        rms_txt = (
            f"Wet `{player.dsp.last_wet_rms_db:+.1f} dBFS` / Dry `{player.dsp.last_dry_rms_db:+.1f} dBFS`"
            if (player.dsp.last_wet_rms_db is not None and player.dsp.last_dry_rms_db is not None)
            else (f"`{player.dsp.last_wet_rms_db:+.1f} dBFS`" if player.dsp.last_wet_rms_db is not None else "`—`")
        )
        embed = discord.Embed(
            title="🎛️ Gen 6.0 Psychoacoustic DSP Studio",
            description="\n".join(f"• {lbl}" for lbl in active) if active else "No Domain 1 DSP modules active.",
            color=0x5865F2,
        )
        embed.add_field(name="🥁 Detected BPM", value=bpm_txt, inline=True)
        embed.add_field(name="📐 Stereo Phase ρ_LR", value=f"`{player.dsp.last_phase_corr:+.3f}`", inline=True)
        embed.add_field(name="📊 RMS / Hilbert", value=f"{rms_txt} (H=`{player.dsp.last_analytic_rms:.3f}`)", inline=False)
        embed.set_footer(text="100% Local Native FFmpeg & Pure-Python Math • Zero Third-Party APIs")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @dsp_group.command(name="reset", description="Disable and reset all Gen 6.0 Domain 1 DSP processors")
    async def dsp_reset(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        locale = await get_locale(interaction.guild_id, self.bot.db)
        player = self.bot.get_player(interaction.guild_id)
        player.dsp.reset()
        ducker = getattr(self.bot, "voice_ducker", None)
        if ducker:
            ducker.clear_guild(interaction.guild_id)
        self._restart_audio(interaction.guild_id)
        await interaction.followup.send(
            embed=success_embed("🎛️ DSP Studio Reset", t("dsp.reset", locale)),
            ephemeral=True,
        )

    @dsp_group.command(name="denoise", description="9.30 Minimum-MSE Wiener Spectral Subtraction Denoiser (live/podcast hiss)")
    @app_commands.choices(level=[
        app_commands.Choice(name="Light (-12 dB floor)", value="light"),
        app_commands.Choice(name="Medium (-20 dB floor)", value="medium"),
        app_commands.Choice(name="Strong (-30 dB floor)", value="strong"),
        app_commands.Choice(name="Off", value="off"),
    ])
    async def dsp_denoise(self, interaction: discord.Interaction, level: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_permissions(interaction):
            return
        player = self.bot.get_player(interaction.guild_id)
        player.dsp.denoise = None if level == "off" else level
        self._restart_audio(interaction.guild_id)
        status = f"**{level.upper()}**" if player.dsp.denoise else "**OFF**"
        await interaction.followup.send(
            embed=success_embed("🔇 Wiener Spectral Denoiser", f"Minimum-MSE Spectral Subtraction Denoiser set to {status}."),
            ephemeral=True,
        )


async def setup(bot: "MusicBot") -> None:
    await bot.add_cog(DSPCog(bot))
