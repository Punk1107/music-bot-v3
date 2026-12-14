# -*- coding: utf-8 -*-
"""podcast/views.py — Interactive episode selection view for podcasts."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Awaitable
import discord

from utils.formatters import truncate, format_duration

if TYPE_CHECKING:
    from podcast.parser import PodcastEpisode, PodcastShow


class PodcastEpisodeSelect(discord.ui.Select):
    """Dropdown menu for selecting an episode from a podcast feed."""

    def __init__(
        self,
        show: "PodcastShow",
        episodes: list["PodcastEpisode"],
        on_select: Callable[[discord.Interaction, "PodcastEpisode"], Awaitable[None]],
    ) -> None:
        self.show = show
        self.episodes = episodes[:25]
        self.on_select = on_select

        options = []
        for i, ep in enumerate(self.episodes):
            dur_str = f" • {format_duration(ep.duration)}" if ep.duration else ""
            date_str = f"{ep.pub_date[:16]}" if ep.pub_date else ""
            desc = f"{date_str}{dur_str}"[:100] or "Podcast Episode"
            options.append(
                discord.SelectOption(
                    label=f"{i + 1}. {truncate(ep.title, 90)}",
                    value=str(i),
                    description=desc,
                    emoji="🎙️",
                )
            )

        super().__init__(
            placeholder="Select a podcast episode to stream...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        idx = int(self.values[0])
        chosen = self.episodes[idx]
        await self.on_select(interaction, chosen)


class PodcastEpisodeSelectView(discord.ui.View):
    """View container for podcast episode selection dropdown."""

    def __init__(
        self,
        show: "PodcastShow",
        episodes: list["PodcastEpisode"],
        on_select: Callable[[discord.Interaction, "PodcastEpisode"], Awaitable[None]],
    ) -> None:
        super().__init__(timeout=120)
        self.add_item(PodcastEpisodeSelect(show, episodes, on_select))



class LongFormResumeView(discord.ui.View):
    """
    Gen 6.0 Feature 6.3: Interactive ▶ Resume / ⏮ Restart prompt buttons
    for long-form podcasts & audiobooks (> 15 min).
    """

    def __init__(
        self,
        bot,
        guild_id: int,
        user_id: int,
        track_url: str,
        title: str,
        position_sec: int,
    ) -> None:
        super().__init__(timeout=120)
        self.bot = bot
        self.guild_id = guild_id
        self.user_id = user_id
        self.track_url = track_url
        self.title = title
        self.position_sec = max(0, int(position_sec))

    @discord.ui.button(label="Resume", style=discord.ButtonStyle.success, emoji="▶")
    async def resume_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True)
        seek_svc = getattr(self.bot, "seek", None)
        if seek_svc and hasattr(seek_svc, "seek_to"):
            await seek_svc.seek_to(self.guild_id, self.position_sec)
        await interaction.followup.send(
            f"▶ Resumed **{truncate(self.title, 60)}** at `{format_duration(self.position_sec)}`.",
            ephemeral=True,
        )
        self.stop()

    @discord.ui.button(label="Restart", style=discord.ButtonStyle.secondary, emoji="⏮")
    async def restart_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True)
        if hasattr(self.bot, "db") and hasattr(self.bot.db, "clear_longform_checkpoint"):
            await self.bot.db.clear_longform_checkpoint(self.guild_id, self.user_id, self.track_url)
        seek_svc = getattr(self.bot, "seek", None)
        if seek_svc and hasattr(seek_svc, "seek_to"):
            await seek_svc.seek_to(self.guild_id, 0)
        await interaction.followup.send(
            f"⏮ Restarted **{truncate(self.title, 60)}** from `0:00`.",
            ephemeral=True,
        )
        self.stop()
