# -*- coding: utf-8 -*-
"""playlist/cog.py — Discord Slash Commands for Multi-Playlist Personal Manager."""

from __future__ import annotations

import asyncio
import random
from typing import TYPE_CHECKING, Any, Optional

import discord
from discord import app_commands
from discord.ext import commands

from core.i18n import get_locale, t
from playlist.service import PlaylistService
from utils.embeds import error_embed, success_embed

if TYPE_CHECKING:
    from main import MusicBot


class PlaylistCog(commands.Cog, name="Playlist"):
    """Multi-Playlist Personal Manager powered by MySQL 8.0+ relational tables."""

    def __init__(self, bot: "MusicBot") -> None:
        self.bot = bot
        self.service = PlaylistService(bot)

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

    playlist_group = app_commands.Group(name="playlist", description="Multi-Playlist Personal Manager")

    @playlist_group.command(name="create", description="Create a new personal or shared playlist")
    @app_commands.describe(
        name="Unique playlist name",
        description="Optional description for the playlist",
        from_queue="Import currently active server queue tracks into this playlist (default: False)",
        is_public="Make playlist publicly accessible to guild members (default: False)",
    )
    async def create(
        self,
        interaction: discord.Interaction,
        name: str,
        description: Optional[str] = None,
        from_queue: bool = False,
        is_public: bool = False,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if not guild_id:
            return

        locale = await get_locale(guild_id, self.bot.db)
        tracks = []
        if from_queue:
            player = self.bot.get_player(guild_id)
            if player.now_playing:
                tracks.append(player.now_playing)
            tracks.extend(player.queue)

        ok = await self.bot.db.create_playlist(
            user_id=interaction.user.id,
            guild_id=guild_id,
            name=name,
            tracks=tracks,
            description=description,
            scope="guild" if is_public else "personal",
            is_public=is_public,
        )

        if ok:
            embed = success_embed(
                "Playlist Created",
                t(
                    "playlist.created",
                    locale,
                    name=name,
                    id=ok if isinstance(ok, int) and not isinstance(ok, bool) else name,
                    is_public="Yes" if is_public else "No",
                ),
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.followup.send(
                embed=error_embed(
                    "Creation Failed",
                    "A playlist with that name already exists, or your limit was reached.",
                ),
                ephemeral=True,
            )

    @playlist_group.command(name="add", description="Add a track to your playlist")
    @app_commands.describe(
        name="Playlist name",
        query="Song title, YouTube URL, or 'current' to save currently playing track",
    )
    async def add(
        self,
        interaction: discord.Interaction,
        name: str,
        query: str,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if not guild_id:
            return

        locale = await get_locale(guild_id, self.bot.db)
        track = None
        if query.strip().lower() == "current":
            player = self.bot.get_player(guild_id)
            track = player.now_playing
            if not track:
                await interaction.followup.send(
                    embed=error_embed("Nothing Playing", t("error.not_playing", locale)),
                    ephemeral=True,
                )
                return
        else:
            from core.circuit_breaker import CircuitBreakerOpen
            q_str = query.strip()
            router = getattr(self.bot, "sources_router", None)
            try:
                if router and hasattr(router, "is_supported") and router.is_supported(q_str):
                    resolved = await router.resolve(q_str, max_tracks=1)
                    track = resolved[0] if resolved else None
                elif hasattr(self.bot, "spotify") and self.bot.spotify and self.bot.spotify.is_spotify_url(q_str) and self.bot.http_session:
                    if hasattr(self.bot, "sp_breaker") and self.bot.sp_breaker:
                        sp_tracks = await self.bot.sp_breaker.call(
                            self.bot.spotify.resolve, q_str, self.bot.http_session, self.bot.youtube
                        )
                    else:
                        sp_tracks = await self.bot.spotify.resolve(q_str, self.bot.http_session, self.bot.youtube)
                    track = sp_tracks[0] if sp_tracks else None
                elif hasattr(self.bot, "youtube"):
                    if hasattr(self.bot.youtube, "is_youtube_url") and self.bot.youtube.is_youtube_url(q_str):
                        if hasattr(self.bot, "yt_breaker") and self.bot.yt_breaker:
                            track = await self.bot.yt_breaker.call(self.bot.youtube.get_track, q_str)
                        else:
                            track = await self.bot.youtube.get_track(q_str)
                    elif hasattr(self.bot.youtube, "search"):
                        if hasattr(self.bot, "yt_breaker") and self.bot.yt_breaker:
                            results = await self.bot.yt_breaker.call(self.bot.youtube.search, q_str, 1)
                        else:
                            results = await self.bot.youtube.search(q_str, 1)
                        track = results[0] if results else None
                    elif hasattr(self.bot.youtube, "extract_tracks"):
                        tracks, _ = await self.bot.youtube.extract_tracks(q_str, interaction.user)
                        track = tracks[0] if tracks else None
            except CircuitBreakerOpen:
                await interaction.followup.send(
                    embed=error_embed("Service Busy", t("error.circuit_open", locale)),
                    ephemeral=True,
                )
                return
            if not track:
                await interaction.followup.send(
                    embed=error_embed("Track Not Found", "Could not resolve audio for that query."),
                    ephemeral=True,
                )
                return

        ok = await self.bot.db.add_track_to_playlist(
            user_id=interaction.user.id,
            guild_id=guild_id,
            name=name,
            track=track,
        )

        if ok:
            embed = success_embed(
                "Track Added",
                t("playlist.track_added", locale, title=track.title, name=name),
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.followup.send(
                embed=error_embed("Add Failed", f"Playlist `{name}` was not found in your library."),
                ephemeral=True,
            )

    @playlist_group.command(name="remove", description="Remove a track by position from your playlist")
    @app_commands.describe(
        name="Playlist name",
        position="Position of the track in playlist (1-based)",
    )
    async def remove(
        self,
        interaction: discord.Interaction,
        name: str,
        position: int,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if not guild_id:
            return

        locale = await get_locale(guild_id, self.bot.db)
        ok = await self.bot.db.remove_track_from_playlist(
            user_id=interaction.user.id,
            guild_id=guild_id,
            name=name,
            position=position,
        )

        if ok:
            embed = success_embed(
                "Track Removed",
                t("playlist.track_removed", locale, position=position, name=name),
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.followup.send(
                embed=error_embed("Remove Failed", "Invalid position or playlist not found."),
                ephemeral=True,
            )

    @playlist_group.command(name="play", description="Load and play tracks from a playlist")
    @app_commands.describe(
        name="Playlist name",
        shuffle="Shuffle tracks before queueing (default: False)",
    )
    async def play(
        self,
        interaction: discord.Interaction,
        name: str,
        shuffle: bool = False,
    ) -> None:
        await interaction.response.defer()
        guild_id = interaction.guild_id
        if not guild_id:
            return

        locale = await get_locale(guild_id, self.bot.db)
        member = interaction.user
        member_voice: Any = getattr(member, "voice", None)
        if not member_voice or not member_voice.channel:
            await interaction.followup.send(
                embed=error_embed(t("title.not_in_voice", locale), t("error.not_in_voice", locale)),
                ephemeral=True,
            )
            return

        tracks = await self.bot.db.load_playlist(
            user_id=interaction.user.id,
            guild_id=guild_id,
            name=name,
            increment_play_count=True,
        )

        if not tracks:
            await interaction.followup.send(
                embed=error_embed("Playlist Not Found", t("playlist.not_found", locale, name=name)),
                ephemeral=True,
            )
            return

        import inspect
        music_cog_guard: Any = self.bot.cogs.get("Music")
        if music_cog_guard and inspect.iscoroutinefunction(getattr(music_cog_guard, "check_enqueue_guards", None)):
            if not await music_cog_guard.check_enqueue_guards(interaction, tracks, locale=locale):
                return

        channel = member_voice.channel
        guild = interaction.guild
        vc: Any = guild.voice_client if guild else None
        if not vc or not vc.is_connected():
            if vc is not None:
                try:
                    await vc.disconnect(force=True)
                except Exception:
                    pass
            try:
                vc = await channel.connect(timeout=10.0, self_deaf=True)
            except (asyncio.TimeoutError, discord.ClientException, discord.Forbidden) as exc:
                await interaction.followup.send(
                    embed=error_embed("Connection Failed", f"Could not connect to voice channel: {exc}"),
                    ephemeral=True,
                )
                return
        elif vc.channel and vc.channel != channel:
            ch_name = getattr(vc.channel, "name", "voice")
            await interaction.followup.send(
                embed=error_embed(t("title.wrong_channel", locale), t("error.wrong_channel", locale, channel=ch_name)),
                ephemeral=True,
            )
            return

        if shuffle:
            random.shuffle(tracks)

        # Stamp requester
        for t_obj in tracks:
            t_obj.requested_by_id = interaction.user.id
            t_obj.requested_by_name = interaction.user.display_name

        player = self.bot.get_player(guild_id)
        player.intentional_disconnect = False
        player.is_radio_mode = False
        rw = getattr(self.bot, "radio_watchdog", None)
        if rw:
            rw.unregister(guild_id)
        user_limit = getattr(player, "per_user_limit", 0)
        if user_limit > 0:
            user_queued = player.user_track_count(interaction.user.id)
            remaining_slots = max(0, user_limit - user_queued)
            if remaining_slots == 0:
                await interaction.followup.send(
                    embed=error_embed(
                        "Queue Limit",
                        t("queue.user_limit_exceeded", locale, limit=user_limit),
                    ),
                    ephemeral=True,
                )
                return
            tracks = tracks[:remaining_slots]

        player.last_channel_id = channel.id
        if isinstance(interaction.channel, discord.TextChannel):
            player.text_channel = interaction.channel
        was_empty = (len(player) == 0 and player.now_playing is None)
        await player.extend(tracks)
        if getattr(player, "queue_mode", "fifo") == "fair":
            await player.reorder_fair_share()
        if hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
            self.bot.track_task(self.bot.db.save_queue(guild_id, channel.id, player.queue))

        # Trigger playback if idle
        if was_empty or (not vc.is_playing() and not vc.is_paused()):
            music_cog: Any = self.bot.cogs.get("Music")
            if music_cog:
                self.bot.track_task(music_cog._play_next(guild_id))
        elif hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(guild_id))

        embed = success_embed(
            "Playlist Queued",
            t("playlist.loaded", locale, count=len(tracks), name=name),
        )
        await interaction.followup.send(embed=embed)

    @playlist_group.command(name="share", description="Toggle or set public visibility of your playlist")
    @app_commands.describe(
        name="Playlist name",
        is_public="Whether playlist can be played by all guild members (default: True)",
    )
    async def share(
        self,
        interaction: discord.Interaction,
        name: str,
        is_public: bool = True,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if not guild_id:
            return

        locale = await get_locale(guild_id, self.bot.db)
        ok = await self.bot.db.set_playlist_public(
            user_id=interaction.user.id,
            guild_id=guild_id,
            name=name,
            is_public=is_public,
        )

        if ok:
            status = "Public (Shared with Guild)" if is_public else "Private (Personal Only)"
            embed = success_embed(
                "Visibility Updated",
                t("playlist.shared", locale, name=name, status=status),
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.followup.send(
                embed=error_embed("Update Failed", "Playlist not found or you are not the owner."),
                ephemeral=True,
            )

    @playlist_group.command(name="list", description="List your personal and shared guild playlists")
    @app_commands.describe(include_public="Include public playlists shared by other guild members (default: True)")
    async def list_cmd(
        self,
        interaction: discord.Interaction,
        include_public: bool = True,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if not guild_id:
            return

        playlists = await self.bot.db.list_playlists(
            user_id=interaction.user.id,
            guild_id=guild_id,
            include_public=include_public,
        )

        embed = self.service.build_playlist_list_embed(playlists, interaction.user)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @playlist_group.command(name="delete", description="Permanently delete a playlist from your library")
    @app_commands.describe(name="Playlist name to delete")
    async def delete(
        self,
        interaction: discord.Interaction,
        name: str,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if not guild_id:
            return

        locale = await get_locale(guild_id, self.bot.db)
        ok = await self.bot.db.delete_playlist(
            user_id=interaction.user.id,
            guild_id=guild_id,
            name=name,
        )

        if ok:
            embed = success_embed(
                "Playlist Deleted",
                t("playlist.deleted", locale, name=name),
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.followup.send(
                embed=error_embed("Delete Failed", "Playlist not found or you are not the owner."),
                ephemeral=True,
            )

    # ── Gen 6.0 Features 6.10 (Dead-Link Healer) & 6.2/6.5/6.6 (Local Library)

    @playlist_group.command(name="heal", description="6.10 Scan & Auto-Heal dead/404 links in a saved playlist")
    @app_commands.describe(name="Playlist name to heal")
    async def heal(self, interaction: discord.Interaction, name: str) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if not guild_id:
            await interaction.followup.send(
                embed=error_embed("Server Only", "This command can only be used in a server."),
                ephemeral=True,
            )
            return
        from storage import StorageHub
        hub = getattr(self.bot, "storage", None)
        if not isinstance(hub, StorageHub):
            hub = StorageHub(self.bot)
            self.bot.storage = hub

        tracks = await self.bot.db.load_playlist(
            user_id=interaction.user.id,
            guild_id=guild_id,
            name=name,
            increment_play_count=False,
        )
        if not tracks:
            await interaction.followup.send(embed=error_embed("Not Found", f"Playlist `{name}` is empty or not found."), ephemeral=True)
            return

        healed = 0
        http_sess = getattr(self.bot, "http_session", None)
        probe_sem = asyncio.Semaphore(10)

        async def _probe_dead(tr) -> bool:
            if (not tr.url) or tr.url.startswith("dead://"):
                return True
            if tr.url.startswith(("http://", "https://")) and http_sess is not None:
                async with probe_sem:
                    try:
                        import aiohttp
                        async with http_sess.head(
                            tr.url,
                            timeout=aiohttp.ClientTimeout(total=4.0),
                            allow_redirects=True,
                        ) as resp:
                            return resp.status in (404, 410, 451)
                    except Exception:
                        return False
            return False

        dead_flags = await asyncio.gather(*(_probe_dead(tr) for tr in tracks))
        for idx, is_dead in enumerate(dead_flags):
            if is_dead:
                rep = await hub.healer.find_replacement(tracks[idx])
                if rep:
                    tracks[idx] = rep
                    healed += 1
        if healed > 0 and hasattr(self.bot.db, "replace_playlist_tracks"):
            await self.bot.db.replace_playlist_tracks(interaction.user.id, guild_id, name, tracks)
        await interaction.followup.send(
            embed=success_embed("🩺 Dead-Link Auto-Healer", f"Scanned `{len(tracks)}` track(s) in **{name}** — healed `{healed}` dead link(s)."),
            ephemeral=True,
        )

    @playlist_group.command(name="library", description="6.2/6.5/6.6 Browse or queue lossless local media & .cue albums")
    @app_commands.choices(action=[
        app_commands.Choice(name="list", value="list"),
        app_commands.Choice(name="play", value="play"),
    ])
    async def library(self, interaction: discord.Interaction, action: str, query: Optional[str] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        from storage import StorageHub
        hub = getattr(self.bot, "storage", None)
        if not isinstance(hub, StorageHub):
            hub = StorageHub(self.bot)
            self.bot.storage = hub

        if action == "list":
            items = hub.library.list_items()[:15]
            lines = [f"• `{it['filename']}` — **{it['title']}** ({it['size_bytes']} B)" for it in items]
            await interaction.followup.send(
                embed=success_embed("💿 Local Lossless Media Library", "\n".join(lines) or "Library is empty. Upload via `/api/v1/storage/upload`."),
                ephemeral=True,
            )
            return

        if not query:
            await interaction.followup.send(embed=error_embed("Missing Query", "Provide a filename or `.cue` sheet name."), ephemeral=True)
            return
        guild_id = interaction.guild_id
        if not guild_id:
            await interaction.followup.send(embed=error_embed("Server Only", "This command can only be used in a server."), ephemeral=True)
            return
        tracks = hub.library.resolve_tracks(query)
        if not tracks:
            await interaction.followup.send(embed=error_embed("Not Found", f"No local media matched `{query}`."), ephemeral=True)
            return
        import inspect
        music_cog: Any = self.bot.cogs.get("Music")
        if music_cog and inspect.iscoroutinefunction(getattr(music_cog, "check_enqueue_guards", None)):
            if not await music_cog.check_enqueue_guards(interaction, tracks):
                return
        vc = None
        if music_cog and inspect.iscoroutinefunction(getattr(music_cog, "_ensure_voice", None)):
            vc = await music_cog._ensure_voice(interaction)
            if not vc:
                return
        player = self.bot.get_player(guild_id)
        for tr in tracks:
            tr.requested_by_id = interaction.user.id
            tr.requested_by_name = interaction.user.display_name
        await player.extend(tracks)
        if vc and getattr(vc, "channel", None) and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
            self.bot.track_task(self.bot.db.save_queue(guild_id, vc.channel.id, player.queue))
        if vc and not vc.is_playing() and not vc.is_paused() and music_cog:
            self.bot.track_task(music_cog._play_next(guild_id))
        await interaction.followup.send(
            embed=success_embed("💿 Queued from Local Library", f"Added **{len(tracks)}** lossless/CUE track(s) to queue."),
            ephemeral=True,
        )

    @playlist_group.command(name="fit", description="9.26 0/1 Knapsack Time-Budget Playlist Optimizer (exact target duration)")
    @app_commands.describe(name="Saved playlist name", minutes="Target duration budget in minutes (e.g. 45 for Pomodoro)")
    async def fit(self, interaction: discord.Interaction, name: str, minutes: int) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if not guild_id:
            await interaction.followup.send(embed=error_embed("Server Only", "This command can only be used in a server."), ephemeral=True)
            return
        from core.math_engine import knapsack_time_budget_pack
        tracks = await self.bot.db.load_playlist(
            user_id=interaction.user.id,
            guild_id=guild_id,
            name=name,
            increment_play_count=False,
        )
        if not tracks:
            await interaction.followup.send(embed=error_embed("Not Found", f"Playlist `{name}` is empty or not found."), ephemeral=True)
            return
        budget_sec = max(60, min(7200, minutes * 60))
        weighted = [(tr, tr.duration or 180, float(len(tracks) - i)) for i, tr in enumerate(tracks)]
        chosen, total_dur, _val = knapsack_time_budget_pack(weighted, budget_seconds=budget_sec, step_seconds=5)
        if not chosen:
            await interaction.followup.send(embed=error_embed("No Fit", f"No tracks fit within `{minutes} min`."), ephemeral=True)
            return
        import inspect
        music_cog: Any = self.bot.cogs.get("Music")
        if music_cog and inspect.iscoroutinefunction(getattr(music_cog, "check_enqueue_guards", None)):
            if not await music_cog.check_enqueue_guards(interaction, chosen):
                return
        vc = None
        if music_cog and inspect.iscoroutinefunction(getattr(music_cog, "_ensure_voice", None)):
            vc = await music_cog._ensure_voice(interaction)
            if not vc:
                return
        player = self.bot.get_player(guild_id)
        for tr in chosen:
            tr.requested_by_id = interaction.user.id
            tr.requested_by_name = interaction.user.display_name
        await player.extend(chosen)
        if vc and getattr(vc, "channel", None) and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
            self.bot.track_task(self.bot.db.save_queue(guild_id, vc.channel.id, player.queue))
        if vc and not vc.is_playing() and not vc.is_paused() and music_cog:
            self.bot.track_task(music_cog._play_next(guild_id))
        mins, secs = divmod(total_dur, 60)
        await interaction.followup.send(
            embed=success_embed(
                "🎒 Knapsack Time-Budget Fit",
                f"Packed **{len(chosen)}** optimal track(s) from **{name}** into `{mins}:{secs:02d}` (budget `{minutes}:00`, Δ=`{budget_sec - total_dur}s`).",
            ),
            ephemeral=True,
        )


async def setup(bot: "MusicBot") -> None:
    await bot.add_cog(PlaylistCog(bot))

