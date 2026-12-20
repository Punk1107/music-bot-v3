# -*- coding: utf-8 -*-
"""
sources/cog.py — SoundCloud & Bandcamp native source commands for Music Bot V3 Feature 1.3.

Commands:
  /scsearch <query>  — Search SoundCloud and pick from results
  /play (extended)   — Existing /play now transparently supports SoundCloud & Bandcamp URLs

Integration:
  The MultiSourceRouter is attached to the bot instance as bot.sources_router.
  The MusicCog's /play command detects SoundCloud / Bandcamp URLs and delegates
  to this module via bot.sources_router.resolve().
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import TYPE_CHECKING, Any, Optional

import discord
from discord import app_commands
from discord.ext import commands

from sources.router import MultiSourceRouter, SourceKind, classify
from core.i18n import t, get_locale, get_locale_sync
from utils.embeds import error_embed, success_embed, info_embed, playlist_added_embed
from utils.formatters import truncate, format_duration

if TYPE_CHECKING:
    from main import MusicBot

logger = logging.getLogger(__name__)

_TIMEOUT = 60  # seconds for search result View


# ── SoundCloud Search Results View ──────────────────────────────────────────

class SCSearchSelect(discord.ui.Select):
    """Dropdown to pick one track from SoundCloud search results."""

    def __init__(
        self,
        bot:     "MusicBot",
        guild_id: int,
        tracks:  list,
    ) -> None:
        self.bot      = bot
        self.guild_id = guild_id
        self.tracks   = tracks

        options = [
            discord.SelectOption(
                label       = truncate(t.title, 95),
                value       = str(i),
                description = truncate(f"{t.uploader} • {t.duration_str}" if t.duration else (t.uploader or ""), 100),
                emoji       = "🔊",
            )
            for i, t in enumerate(tracks)
        ]
        locale = get_locale_sync(guild_id)
        super().__init__(
            placeholder = t("sources.sc_select_placeholder", locale),
            min_values  = 1,
            max_values  = 1,
            options     = options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)

        idx   = int(self.values[0])
        track = self.tracks[idx]

        # Ensure user is in a voice channel
        locale = await get_locale(self.guild_id, self.bot.db)
        member = interaction.guild.get_member(interaction.user.id) if interaction.guild else None
        if not member or not member.voice or not member.voice.channel:
            await interaction.followup.send(
                embed=error_embed(t("title.not_in_voice", locale), t("error.not_in_voice", locale)),
                ephemeral=True,
            )
            return

        # Add attribution
        track.requested_by_id   = interaction.user.id
        track.requested_by_name = interaction.user.display_name

        # Get or create player
        music_cog: Any = self.bot.cogs.get("Music")
        if not music_cog:
            await interaction.followup.send(
                embed=error_embed("Internal Error", "Music system not available."),
                ephemeral=True,
            )
            return

        import inspect
        player = self.bot.get_player(self.guild_id)
        if inspect.iscoroutinefunction(getattr(music_cog, "check_enqueue_guards", None)):
            if not await music_cog.check_enqueue_guards(interaction, [track], locale=locale):
                return
        elif (
            isinstance(getattr(player, "per_user_limit", 0), int)
            and player.per_user_limit > 0
            and player.user_track_count(interaction.user.id) >= player.per_user_limit
        ):
            await interaction.followup.send(
                embed=error_embed("Queue Limit", t("queue.user_limit_exceeded", locale, limit=player.per_user_limit)),
                ephemeral=True,
            )
            return

        vc: Any = await music_cog._ensure_voice(interaction)
        if not vc:
            return

        pos = await player.enqueue(track)
        if player.queue_mode == "fair":
            await player.reorder_fair_share()
        if vc and vc.channel and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
            self.bot.track_task(
                self.bot.db.save_queue(self.guild_id, vc.channel.id, player.queue)
            )

        embed = discord.Embed(
            title       = f"🔊  {t('embed.added_to_queue', locale)}",
            description = f"**{discord.utils.escape_markdown(track.title)}**\n"
                          f"by *{discord.utils.escape_markdown(track.uploader)}*",
            color       = 0xFF5500,   # SoundCloud orange
        )
        embed.add_field(name=t("embed.duration", locale), value=track.duration_str, inline=True)
        embed.add_field(name=t("embed.position", locale), value=f"#{pos}",         inline=True)
        if track.thumbnail:
            embed.set_thumbnail(url=track.thumbnail)

        # Disable all items in the parent view
        if self.view:
            for child in self.view.children:
                setattr(child, "disabled", True)
        if interaction.message:
            try:
                await interaction.message.edit(view=self.view)
            except Exception:
                pass

        await interaction.followup.send(embed=embed, ephemeral=True)

        if not vc.is_playing() and not vc.is_paused():
            if hasattr(self.bot, "track_task"):
                self.bot.track_task(music_cog._play_next(self.guild_id), name=f"sc_play_next_{self.guild_id}")
            else:
                asyncio.create_task(music_cog._play_next(self.guild_id))
        else:
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(self.guild_id))


class SCSearchView(discord.ui.View):
    """View wrapper for the SoundCloud search select dropdown."""

    def __init__(self, bot: "MusicBot", guild_id: int, tracks: list) -> None:
        super().__init__(timeout=_TIMEOUT)
        self.add_item(SCSearchSelect(bot=bot, guild_id=guild_id, tracks=tracks))

    async def on_timeout(self) -> None:
        for child in self.children:
            setattr(child, "disabled", True)


# ── Sources Cog ──────────────────────────────────────────────────────────────

class SourcesCog(commands.Cog, name="Sources"):
    """Feature 1.3 — SoundCloud & Bandcamp native source support."""

    def __init__(self, bot: "MusicBot") -> None:
        self.bot    = bot
        self.router = MultiSourceRouter()
        # Attach router to bot so other cogs (e.g. MusicCog) can reach it
        bot.sources_router = self.router

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id is None:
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

    # ── /scsearch ────────────────────────────────────────────────────────────

    @app_commands.command(
        name        = "scsearch",
        description = "Search SoundCloud and choose a track to play",
    )
    @app_commands.describe(query="Keywords to search on SoundCloud")
    async def scsearch(self, interaction: discord.Interaction, query: str) -> None:
        await interaction.response.defer(thinking=True)

        query = query.strip()
        if not query:
            await interaction.followup.send(
                embed=error_embed("Empty Query", "Please provide a search query."),
                ephemeral=True,
            )
            return

        try:
            tracks = await asyncio.wait_for(
                self.router._sc.search(query, max_results=5),
                timeout=20.0,
            )
        except asyncio.TimeoutError:
            await interaction.followup.send(
                embed=error_embed("Timed Out", "SoundCloud search timed out. Please try again."),
                ephemeral=True,
            )
            return

        if not tracks:
            await interaction.followup.send(
                embed=info_embed(
                    "No Results",
                    f"No SoundCloud tracks found for **{discord.utils.escape_markdown(query)}**.",
                ),
            )
            return

        guild_id = interaction.guild_id
        if guild_id is None:
            return
        locale = get_locale_sync(guild_id)
        embed = discord.Embed(
            title       = f"🔊  SoundCloud Search: {discord.utils.escape_markdown(query[:50])}",
            description = "\n".join(
                f"**{i+1}.** {discord.utils.escape_markdown(t.title)} "
                f"— *{discord.utils.escape_markdown(t.uploader)}* `[{t.duration_str}]`"
                for i, t in enumerate(tracks)
            ),
            color       = 0xFF5500,
        )
        embed.set_footer(text=t("sources.sc_select_footer", locale))

        view = SCSearchView(bot=self.bot, guild_id=guild_id, tracks=tracks)
        await interaction.followup.send(embed=embed, view=view)

    # ── /play integration helper ─────────────────────────────────────────────
    # This method is called by the extended play logic inside SourcesCog.handle_play()
    # and can be invoked from cogs/music.py's /play command after checking router.is_supported()

    async def handle_play(
        self,
        interaction: discord.Interaction,
        query:       str,
        shuffle:     bool = False,
    ) -> bool:
        """
        Handle a /play call for SoundCloud or Bandcamp sources.

        Returns True if this method handled the query (caller should return).
        Returns False if the query is not a supported source (caller should continue).
        """
        if not self.router.is_supported(query):
            return False

        if not interaction.response.is_done():
            await interaction.response.defer()

        guild_id = interaction.guild_id
        if guild_id is None:
            return True

        locale = await get_locale(guild_id, self.bot.db)
        kind = classify(query)

        # Resolve tracks
        max_tracks = 50
        try:
            tracks = await asyncio.wait_for(
                self.router.resolve(query, max_tracks=max_tracks),
                timeout=30.0,
            )
        except asyncio.TimeoutError:
            await interaction.followup.send(
                embed=error_embed("Timed Out", "Could not load the track. Please try again."),
                ephemeral=True,
            )
            return True

        if not tracks:
            source_name = "SoundCloud" if "soundcloud" in query.lower() else "Bandcamp"
            await interaction.followup.send(
                embed=error_embed(f"{source_name} Error", "Could not retrieve any tracks from that URL."),
                ephemeral=True,
            )
            return True

        # Ensure voice connection
        music_cog: Any = self.bot.cogs.get("Music")
        if not music_cog:
            await interaction.followup.send(
                embed=error_embed("Internal Error", "Music system not available."),
                ephemeral=True,
            )
            return True

        vc: Any = await music_cog._ensure_voice(interaction)
        if not vc:
            return True

        import inspect
        player = self.bot.get_player(guild_id)

        if inspect.iscoroutinefunction(getattr(music_cog, "check_enqueue_guards", None)):
            if not await music_cog.check_enqueue_guards(interaction, tracks, locale=locale):
                return True
        elif (
            isinstance(getattr(player, "per_user_limit", 0), int)
            and player.per_user_limit > 0
            and player.user_track_count(interaction.user.id) >= player.per_user_limit
        ):
            await interaction.followup.send(
                embed=error_embed("Queue Limit", t("queue.user_limit_exceeded", locale, limit=player.per_user_limit)),
                ephemeral=True,
            )
            return True

        if isinstance(getattr(player, "per_user_limit", 0), int) and player.per_user_limit > 0:
            rem = max(0, player.per_user_limit - player.user_track_count(interaction.user.id))
            tracks = tracks[:rem]

        # Attribute and enqueue
        for t_item in tracks:
            t_item.requested_by_id   = interaction.user.id
            t_item.requested_by_name = interaction.user.display_name

        if len(tracks) == 1:
            await player.enqueue(tracks[0])
            embed = discord.Embed(
                title       = f"🔊  {t('embed.added_to_queue', locale)}",
                description = f"**{discord.utils.escape_markdown(tracks[0].title)}**\n"
                              f"*{discord.utils.escape_markdown(tracks[0].uploader)}*",
                color       = 0xFF5500 if is_soundcloud_source(kind) else 0x1DA0C3,
            )
            if tracks[0].thumbnail:
                embed.set_thumbnail(url=tracks[0].thumbnail)
            embed.add_field(name=t("embed.duration", locale), value=tracks[0].duration_str, inline=True)
        else:
            if shuffle and len(tracks) > 1:
                random.shuffle(tracks)
            await player.extend(tracks)
            embed = playlist_added_embed(len(tracks), shuffled=shuffle, locale=locale)

        if player.queue_mode == "fair":
            await player.reorder_fair_share()
        if vc and vc.channel and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
            self.bot.track_task(
                self.bot.db.save_queue(guild_id, vc.channel.id, player.queue)
            )

        await interaction.followup.send(embed=embed)

        if not vc.is_playing() and not vc.is_paused():
            self.bot.track_task(music_cog._play_next(guild_id), name=f"sc_play_next_{guild_id}")
        else:
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(guild_id))

        return True


def is_soundcloud_source(kind: SourceKind) -> bool:
    return kind in (SourceKind.SOUNDCLOUD, SourceKind.SOUNDCLOUD_SET, SourceKind.SOUNDCLOUD_SEARCH)


async def setup(bot: "MusicBot") -> None:
    await bot.add_cog(SourcesCog(bot))
