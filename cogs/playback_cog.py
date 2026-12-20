# -*- coding: utf-8 -*-
"""
cogs/playback_cog.py — Advanced playback controls for Music Bot V3.

Tier A+ Features:
  F21: /speed  — Playback speed (0.75x, 1.0x, 1.25x, 1.5x, 2.0x)
  F22: /pitch  — Pitch shift in semitones (-2, -1, 0, +1, +2)
  F23: /crossfade — Crossfade duration between tracks (off, 3s, 5s, 8s)
  F24: /silencetrim — Toggle silence trim (remove leading/trailing silence)
  F25: /replaygain  — Toggle replay gain / loudness normalization

All effects are applied purely via FFmpeg — no external APIs required.
Changing any setting restarts the current FFmpeg process so it takes effect
immediately on the playing track.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Optional

import discord
from discord import app_commands
from discord.ext import commands

from core.i18n import get_locale, get_locale_sync, t
from utils.embeds import error_embed

if TYPE_CHECKING:
    from main import MusicBot

logger = logging.getLogger(__name__)


class PlaybackCog(commands.Cog, name="Playback"):
    """Advanced playback control commands (speed, pitch, crossfade, silence trim, replay gain)."""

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

    async def _check_dj(self, interaction: discord.Interaction) -> bool:
        guild_id = interaction.guild_id
        if guild_id is None:
            return False
        cfg = await self.bot.db.get_server_config(guild_id)
        if not cfg.dj_role_id:
            return True
        member = interaction.user
        perms = getattr(member, "guild_permissions", None)
        if perms and getattr(perms, "administrator", False):
            return True
        roles = getattr(member, "roles", [])
        if any(r.id == cfg.dj_role_id for r in roles):
            return True
        from utils.error_handler import dj_required_embed
        await interaction.followup.send(embed=dj_required_embed(interaction), ephemeral=True)
        return False

    def _restart_audio(self, guild_id: int, position: Optional[int] = None) -> None:
        """
        Seamlessly hot-reload FFmpeg with updated options at the current position.
        """
        import asyncio
        if hasattr(self.bot, "seek") and self.bot.seek:
            coro = (
                self.bot.seek.hot_reload(guild_id, position=position)
                if position is not None
                else self.bot.seek.hot_reload(guild_id)
            )
            if hasattr(self.bot, "track_task"):
                self.bot.track_task(coro, name=f"playback_hot_reload_{guild_id}")
            else:
                asyncio.create_task(coro)
        else:
            guild = self.bot.get_guild(guild_id)
            if not guild:
                return
            vc: Any = guild.voice_client
            if vc and (vc.is_playing() or vc.is_paused()):
                vc.stop()

    # ── F21: Playback Speed ───────────────────────────────────────────────────

    @app_commands.command(name="speed", description="Set playback speed (pure FFmpeg atempo — no pitch change)")
    @app_commands.describe(rate="Speed multiplier")
    @app_commands.choices(rate=[
        app_commands.Choice(name="0.75x  (Slowed)",       value=0.75),
        app_commands.Choice(name="1.0x   (Normal)",        value=1.0),
        app_commands.Choice(name="1.25x  (Slightly Fast)", value=1.25),
        app_commands.Choice(name="1.5x   (Fast)",          value=1.5),
        app_commands.Choice(name="2.0x   (Double Speed)",  value=2.0),
    ])
    async def speed(self, interaction: discord.Interaction, rate: float) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None or not await self._check_dj(interaction):
            return

        locale = await get_locale(guild_id, self.bot.db)
        player = self.bot.get_player(guild_id)
        old    = player.playback_speed
        current_pos = player.elapsed_seconds
        player.playback_speed = rate

        if abs(rate - old) > 0.001:
            self._restart_audio(guild_id, position=current_pos)

        emoji = "🐢" if rate < 1.0 else ("🚀" if rate > 1.0 else "▶️")
        embed = discord.Embed(
            title       = f"{emoji}  Playback Speed",
            description = (
                f"{t('speed.set', locale, rate=rate)}\n"
                f"*Pitch is unchanged — pure `atempo` FFmpeg chain*"
            ),
            color       = 0x5865F2,
        )
        if player.now_playing:
            embed.set_footer(text=f"Restarting: {player.now_playing.short_title}")
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── F22: Pitch Shift ──────────────────────────────────────────────────────

    @app_commands.command(name="pitch", description="Shift pitch in semitones (speed stays constant via atempo correction)")
    @app_commands.describe(semitones="Semitone shift (negative = lower, positive = higher)")
    @app_commands.choices(semitones=[
        app_commands.Choice(name="-2  (Much Lower)",   value=-2),
        app_commands.Choice(name="-1  (Lower)",         value=-1),
        app_commands.Choice(name=" 0  (Normal)",        value=0),
        app_commands.Choice(name="+1  (Higher)",        value=1),
        app_commands.Choice(name="+2  (Much Higher)",   value=2),
    ])
    async def pitch(self, interaction: discord.Interaction, semitones: int) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None or not await self._check_dj(interaction):
            return

        locale = await get_locale(guild_id, self.bot.db)
        player = self.bot.get_player(guild_id)
        old    = player.pitch_semitones
        player.pitch_semitones = semitones

        if semitones != old:
            self._restart_audio(guild_id)

        emoji = "🎵" if semitones == 0 else ("🔼" if semitones > 0 else "🔽")
        embed = discord.Embed(
            title       = f"{emoji}  Pitch Shift",
            description = (
                f"{t('pitch.set', locale, semitones=semitones)}\n"
                f"*Speed stays constant via `asetrate + atempo` correction*"
            ),
            color       = 0xFF6B81,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── F23: Crossfade ────────────────────────────────────────────────────────

    @app_commands.command(name="crossfade", description="Fade between tracks smoothly (fade-out + fade-in via FFmpeg)")
    @app_commands.describe(seconds="Crossfade duration in seconds (0 = disabled)")
    @app_commands.choices(seconds=[
        app_commands.Choice(name="Off   (No crossfade)",  value=0),
        app_commands.Choice(name="3s    (Short)",          value=3),
        app_commands.Choice(name="5s    (Medium)",         value=5),
        app_commands.Choice(name="8s    (Long / Smooth)",  value=8),
    ])
    async def crossfade(self, interaction: discord.Interaction, seconds: int) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None or not await self._check_dj(interaction):
            return

        locale = await get_locale(guild_id, self.bot.db)
        player = self.bot.get_player(guild_id)
        player.crossfade_seconds = seconds

        if seconds == 0:
            desc  = t("crossfade.off", locale)
            color = 0x2F3136
        else:
            desc  = (
                f"{t('crossfade.set', locale, secs=seconds)}\n"
                f"Each track fades out over `{seconds}s`, and the next fades in — applied via `afade` FFmpeg filter."
            )
            color = 0x1DB954

        embed = discord.Embed(
            title       = "🎚️  Crossfade",
            description = desc,
            color       = color,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── F24: Silence Trim ─────────────────────────────────────────────────────

    @app_commands.command(name="silencetrim", description="Toggle automatic silence removal from track intro/outro")
    async def silencetrim(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None or not await self._check_dj(interaction):
            return

        player = self.bot.get_player(guild_id)
        player.silence_trim = not player.silence_trim
        state = player.silence_trim

        self._restart_audio(guild_id)

        locale = get_locale_sync(guild_id)
        desc = t("playback.silence_trim_enabled", locale) if state else t("playback.silence_trim_disabled", locale)
        embed = discord.Embed(
            title       = t("playback.silence_trim_title", locale),
            description = desc,
            color       = 0x2ED573 if state else 0x747F8D,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── F25: Replay Gain / Normalize ──────────────────────────────────────────

    @app_commands.command(name="replaygain", description="Toggle loudness normalization across all tracks (dynaudnorm)")
    async def replaygain(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None or not await self._check_dj(interaction):
            return

        player = self.bot.get_player(guild_id)
        player.replay_gain = not player.replay_gain
        state = player.replay_gain

        self._restart_audio(guild_id)

        locale = get_locale_sync(guild_id)
        desc = t("playback.replay_gain_enabled", locale) if state else t("playback.replay_gain_disabled", locale)
        embed = discord.Embed(
            title       = t("playback.replay_gain_title", locale),
            description = desc,
            color       = 0x2ED573 if state else 0x747F8D,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── Gen 5.0: Gapless Audio Mixing ─────────────────────────────────────────

    @app_commands.command(name="gapless", description="Toggle seamless gapless audio mixing between tracks (no dead air)")
    @app_commands.describe(enabled="Enable or disable gapless transition (leave blank to toggle)")
    async def gapless(self, interaction: discord.Interaction, enabled: Optional[bool] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None or not await self._check_dj(interaction):
            return

        locale = await get_locale(guild_id, self.bot.db)
        player = self.bot.get_player(guild_id)

        if enabled is None:
            player.gapless = not player.gapless
        else:
            player.gapless = enabled

        state = player.gapless
        desc = t("gapless.enabled", locale) if state else t("gapless.disabled", locale)
        embed = discord.Embed(
            title="📻 Gapless Audio Mixing",
            description=desc,
            color=0x2ED573 if state else 0x747F8D,
        )
        if state:
            embed.set_footer(text="Pre-buffers incoming stream for near-zero dead air transition.")
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── Gen 5.0: Synthetic Audio Chimes ───────────────────────────────────────

    @app_commands.command(name="chimes", description="Toggle fileless synthesized notification chimes on track skip / completion")
    @app_commands.describe(enabled="Enable or disable synthetic chimes (leave blank to toggle)")
    async def chimes(self, interaction: discord.Interaction, enabled: Optional[bool] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None or not await self._check_dj(interaction):
            return

        locale = await get_locale(guild_id, self.bot.db)
        player = self.bot.get_player(guild_id)

        if enabled is None:
            player.chimes_enabled = not player.chimes_enabled
        else:
            player.chimes_enabled = enabled

        state = player.chimes_enabled
        desc = t("chimes.enabled", locale) if state else t("chimes.disabled", locale)
        embed = discord.Embed(
            title="🔔 Synthetic Audio Chimes",
            description=desc,
            color=0x2ED573 if state else 0x747F8D,
        )
        if state:
            embed.set_footer(text="Pure math harmonic sine synthesis (A5 + A6) via FFmpeg aevalsrc.")
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── Gen 5.0: Audio Clip Cutter & Ringer Generator ─────────────────────────

    @app_commands.command(name="clip", description="Cut a 10–30s high-quality MP3 audio clip of the currently playing track")
    @app_commands.describe(duration="Clip duration in seconds (10 to 30, default: 15)")
    async def clip(self, interaction: discord.Interaction, duration: int = 15) -> None:
        await interaction.response.defer()
        guild_id = interaction.guild_id
        if not guild_id:
            return

        player = self.bot.get_player(guild_id)
        locale = await get_locale(guild_id, self.bot.db)

        if not player.now_playing:
            await interaction.followup.send(
                embed=error_embed(t("title.nothing_playing", locale), t("error.not_playing", locale)),
                ephemeral=True,
            )
            return

        track = player.now_playing
        clamped_dur = max(10, min(30, int(duration)))
        start_sec = max(0, int(player.elapsed_seconds))
        if track.duration and start_sec + clamped_dur > track.duration:
            start_sec = max(0, int(track.duration - clamped_dur))

        # Resolve stream URL (respecting TTL expiry and non-YouTube sources)
        import time as _time
        stream_url = None
        if track.stream_url_cache and (
            track.stream_url_expires is None or _time.monotonic() < track.stream_url_expires - 60
        ):
            stream_url = track.stream_url_cache
        if not stream_url:
            try:
                sources_cog = self.bot.cogs.get("Sources") if hasattr(self.bot, "cogs") else None
                if sources_cog and hasattr(sources_cog, "router") and sources_cog.router.is_supported(track.url):
                    stream_url = await sources_cog.router.get_stream_url(track.url)
                else:
                    stream_url = await self.bot.youtube.get_stream_url(track.url, track)
            except Exception as e:
                logger.error("Clip URL resolve failed: %s", e)

        if not stream_url:
            await interaction.followup.send(
                embed=error_embed("Clip Failed", t("clip.failed", locale)), ephemeral=True
            )
            return

        import tempfile
        import os
        import subprocess

        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            tmp_path = tmp.name

        from core.audio import build_ffmpeg_header_args

        discord_file = None
        try:
            def _run_clip_ffmpeg(url_in: str, hdrs: Optional[dict]) -> int:
                cmd = [
                    "ffmpeg", "-nostdin", "-y",
                    "-reconnect", "1",
                    "-reconnect_streamed", "1",
                    "-reconnect_delay_max", "3",
                    "-reconnect_on_network_error", "1",
                    "-reconnect_on_http_error", "4xx,5xx",
                    *build_ffmpeg_header_args(hdrs, quote=False),
                    "-ss", str(start_sec),
                    "-i", url_in,
                    "-t", str(clamped_dur),
                    "-vn", "-acodec", "libmp3lame", "-b:a", "192k",
                    tmp_path,
                ]
                proc = subprocess.run(
                    cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False
                )
                return proc.returncode

            loop = asyncio.get_running_loop()
            rc = await loop.run_in_executor(None, _run_clip_ffmpeg, stream_url, getattr(track, "http_headers", None))

            # Auto-retry once with a freshly re-extracted URL if YouTube returned 403/expired
            if rc != 0 or not (os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 0):
                track.stream_url_cache = None
                track.stream_url_expires = None
                fresh_url = None
                try:
                    sources_cog = self.bot.cogs.get("Sources") if hasattr(self.bot, "cogs") else None
                    if sources_cog and hasattr(sources_cog, "router") and sources_cog.router.is_supported(track.url):
                        fresh_url = await sources_cog.router.get_stream_url(track.url)
                    else:
                        fresh_url = await self.bot.youtube.get_stream_url(track.url, track)
                except Exception as retry_exc:
                    logger.debug("Clip fresh URL retry failed: %s", retry_exc)
                if fresh_url:
                    await loop.run_in_executor(None, _run_clip_ffmpeg, fresh_url, getattr(track, "http_headers", None))

            if os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 0:
                safe_title = "".join(c for c in track.title if c.isalnum() or c in (" ", "_", "-")).rstrip()[:30]
                discord_file = discord.File(tmp_path, filename=f"clip_{safe_title}.mp3")
                embed = discord.Embed(
                    title="✂️ Audio Clip Ready",
                    description=t("clip.success", locale, duration=clamped_dur, title=track.title, start=start_sec),
                    color=0x2ED573,
                )
                embed.set_footer(text=f"Exported at 192kbps MP3 • Range: {start_sec}s - {start_sec + clamped_dur}s")
                await interaction.followup.send(embed=embed, file=discord_file)
            else:
                await interaction.followup.send(
                    embed=error_embed("Clip Failed", t("clip.failed", locale)), ephemeral=True
                )
        except Exception as e:
            logger.error("Clip ffmpeg failed: %s", e)
            await interaction.followup.send(
                embed=error_embed("Clip Failed", t("clip.failed", locale)), ephemeral=True
            )
        finally:
            if discord_file is not None:
                try:
                    discord_file.close()
                except Exception:
                    pass
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    # ── Status: show all A+ settings ─────────────────────────────────────────

    @app_commands.command(name="playbackinfo", description="Show current playback enhancement settings")
    async def playbackinfo(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None:
            return
        player = self.bot.get_player(guild_id)

        def toggle_str(val: bool) -> str:
            return "✅ Enabled" if val else "❌ Disabled"

        embed = discord.Embed(
            title = "🎛️  Playback Settings",
            color = 0x5865F2,
        )
        embed.add_field(name="⚡ Speed",        value=f"`{player.playback_speed}x`",          inline=True)
        embed.add_field(name="🎵 Pitch",        value=f"`{player.pitch_semitones:+d} st`",     inline=True)
        embed.add_field(name="🎚️ Crossfade",   value=f"`{player.crossfade_seconds}s`" if player.crossfade_seconds else "`Off`", inline=True)
        embed.add_field(name="✂️ Silence Trim", value=toggle_str(player.silence_trim),         inline=True)
        embed.add_field(name="📊 Replay Gain",  value=toggle_str(player.replay_gain),           inline=True)
        embed.add_field(name="📻 Gapless",      value=toggle_str(player.gapless),               inline=True)
        embed.add_field(name="🔔 Chimes",       value=toggle_str(player.chimes_enabled),        inline=True)
        embed.set_footer(text="Use /speed, /pitch, /crossfade, /silencetrim, /replaygain, /gapless, /chimes to change settings.")
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: "MusicBot") -> None:
    await bot.add_cog(PlaybackCog(bot))
