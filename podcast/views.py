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

    async def _seek_or_enqueue(self, interaction: discord.Interaction, target_pos: int) -> bool:
        """Seek if this exact track is currently playing, otherwise connect & enqueue with resume offset."""
        player = self.bot.get_player(self.guild_id) if hasattr(self.bot, "get_player") else None
        now = getattr(player, "now_playing", None)
        if now is not None and getattr(now, "url", None) == self.track_url:
            seek_svc = getattr(self.bot, "seek", None)
            if seek_svc and hasattr(seek_svc, "seek_to"):
                return bool(await seek_svc.seek_to(self.guild_id, target_pos))
            return False

        music_cog = self.bot.cogs.get("Music") if hasattr(self.bot, "cogs") else None
        if not music_cog or not hasattr(music_cog, "_ensure_voice"):
            return False
        vc = await music_cog._ensure_voice(interaction)
        if not vc or player is None:
            self._already_notified = True
            return False

        # Require DJ/Admin permission before interrupting another active track
        if (vc.is_playing() or vc.is_paused()) and isinstance(interaction.user, discord.Member):
            if not interaction.user.guild_permissions.administrator and hasattr(self.bot, "db") and self.bot.db:
                try:
                    cfg = await self.bot.db.get_server_config(self.guild_id)
                    if getattr(cfg, "dj_role_id", None):
                        if not any(r.id == cfg.dj_role_id for r in interaction.user.roles):
                            await interaction.followup.send(
                                "❌ DJ role required to interrupt the currently playing track.",
                                ephemeral=True,
                            )
                            self._already_notified = True
                            return False
                except Exception:
                    pass

        from models.track import Track
        is_direct_audio = not any(
            host in (self.track_url or "").lower()
            for host in ("youtube.com", "youtu.be", "soundcloud.com", "bandcamp.com", "spotify.com")
        )
        tr = Track(
            title=self.title,
            url=self.track_url,
            requested_by_id=interaction.user.id,
            requested_by_name=interaction.user.display_name,
            stream_url_cache=self.track_url if is_direct_audio else None,
        )
        tr._resume_offset = target_pos
        await player.enqueue_next(tr)
        if vc.is_playing() or vc.is_paused():
            player._bypass_track_loop_once = True
            vc.stop()
        else:
            self.bot.track_task(music_cog._play_next(self.guild_id))
        return True

    @discord.ui.button(label="Resume", style=discord.ButtonStyle.success, emoji="▶")
    async def resume_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True)
        self._already_notified = False
        ok = await self._seek_or_enqueue(interaction, self.position_sec)
        if ok:
            await interaction.followup.send(
                f"▶ Resumed **{truncate(self.title, 60)}** at `{format_duration(self.position_sec)}`.",
                ephemeral=True,
            )
            self.stop()
        elif not self._already_notified:
            await interaction.followup.send(
                f"❌ Could not resume **{truncate(self.title, 60)}** — please join a voice channel first.",
                ephemeral=True,
            )

    @discord.ui.button(label="Restart", style=discord.ButtonStyle.secondary, emoji="⏮")
    async def restart_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True)
        self._already_notified = False
        ok = await self._seek_or_enqueue(interaction, 0)
        if ok:
            if hasattr(self.bot, "db") and hasattr(self.bot.db, "clear_longform_checkpoint"):
                await self.bot.db.clear_longform_checkpoint(self.guild_id, self.user_id, self.track_url)
            await interaction.followup.send(
                f"⏮ Restarted **{truncate(self.title, 60)}** from `0:00`.",
                ephemeral=True,
            )
            self.stop()
        elif not self._already_notified:
            await interaction.followup.send(
                f"❌ Could not restart **{truncate(self.title, 60)}** — please join a voice channel first.",
                ephemeral=True,
            )
