# -*- coding: utf-8 -*-
"""
utils/views.py — Discord UI Views (Buttons, Selects) for Music Bot V3.

V3 additions:
  - FavoriteView: quick ❤️ / ➕ Queue button on now-playing message
  - QueueManageSelect: dropdown in queue view to remove/move tracks
  - MusicControlView: updated with ❤️ favorite button
  - All buttons fully typed and state-synced

Tier-S additions:
  - VoteSkipView: live voting UI with progress bar (Feature 1)
  - HistoryView: paginated history with Replay buttons (Feature 4)
  - QueueSearchResultView: Jump/Remove/Move buttons on search results (Feature 7)
"""

from __future__ import annotations

import logging
import math
from typing import cast, TYPE_CHECKING, Optional
import discord

from core.i18n import t, get_locale_sync
from utils.embeds import (
    error_embed, success_embed, info_embed, queue_embed,
    now_playing_embed, favorite_added_embed,
    vote_skip_embed, vote_clear_embed, vote_shuffle_embed,
    history_embed,
)
from utils.formatters import truncate, format_duration

if TYPE_CHECKING:
    from main import MusicBot

logger = logging.getLogger(__name__)

ITEMS_PER_PAGE = 10


# ─────────────────────────── Music Control View ───────────────────────────────

class MusicControlView(discord.ui.View):
    """
    Persistent playback-control bar shown under the now-playing embed.

    Row 0:  ⏸/▶ Pause  |  ⏭ Skip  |  🔁 Loop: Off  |  🔀 Shuffle  |  ⏹ Stop
    Row 1:  ⏪ -15s     |  ⏩ +15s  |  🔇 -10%       |  🔊 +10%     |  ❤️ Favorite

    Labels are intentionally short so they never truncate on mobile Discord.
    """

    def __init__(self, bot: "MusicBot", guild_id: int) -> None:
        super().__init__(timeout=None)
        self.bot      = bot
        self.guild_id = guild_id
        self._sync_buttons()

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _vc(self, interaction: discord.Interaction) -> Optional[discord.VoiceClient]:
        guild = self.bot.get_guild(self.guild_id)
        if guild is None or guild.voice_client is None:
            return None
        return cast(discord.VoiceClient, guild.voice_client)

    def _sync_buttons(self) -> None:
        player     = self.bot.get_player(self.guild_id)
        queue_size = len(player)
        locale     = get_locale_sync(self.guild_id)

        # Detect actual voice client state
        guild = self.bot.get_guild(self.guild_id)
        vc_client = guild.voice_client if guild else None
        is_paused  = bool(vc_client and vc_client.is_paused())
        vc_active  = bool(vc_client and (vc_client.is_playing() or vc_client.is_paused()))
        # Fallback: treat as active if player thinks something is playing
        is_playing = vc_active or (player.now_playing is not None)

        for child in self.children:
            if not hasattr(child, "custom_id"):
                continue
            cid = child.custom_id

            if cid == "mb_skip":
                # Show queue count if non-empty, keep it short
                skip_label = t("btn.skip", locale)
                child.label    = f"{skip_label}" + (f" ({queue_size})" if queue_size else "")
                child.disabled = not is_playing

            elif cid == "mb_shuffle":
                child.label    = t("btn.shuffle", locale)
                child.disabled = queue_size < 2

            elif cid == "mb_stop":
                child.label = t("btn.stop", locale)

            elif cid == "mb_rewind":
                child.label    = t("btn.rewind", locale)
                child.disabled = not is_playing

            elif cid == "mb_forward":
                child.label    = t("btn.forward", locale)
                child.disabled = not is_playing

            elif cid == "mb_vol_down":
                child.label    = t("btn.vol_down", locale)
                child.disabled = player.volume <= 0.0

            elif cid == "mb_vol_up":
                child.label    = t("btn.vol_up", locale)
                child.disabled = player.volume >= 2.0

            elif cid == "mb_favorite":
                child.label = t("btn.favorite", locale)

            elif cid == "mb_grab":
                child.label = "📩 Grab"
                child.disabled = not is_playing

            elif cid == "mb_loop":
                mode = player.loop_mode.value
                if mode == "off":
                    child.label = t("btn.loop_off", locale)
                    child.style = discord.ButtonStyle.secondary
                elif mode == "track":
                    child.label = t("btn.loop_track", locale)
                    child.style = discord.ButtonStyle.primary
                else:
                    child.label = t("btn.loop_queue", locale)
                    child.style = discord.ButtonStyle.primary

            elif cid == "mb_pause":
                if is_paused:
                    child.label = t("btn.resume", locale)
                    child.style = discord.ButtonStyle.success
                else:
                    child.label = t("btn.pause", locale)
                    child.style = discord.ButtonStyle.secondary
                child.disabled = not is_playing

    async def _check(self, interaction: discord.Interaction, require_dj: bool = True) -> bool:
        """Verify user is in the same voice channel (and has DJ role when configured)."""
        locale = get_locale_sync(self.guild_id)
        vc = self._vc(interaction)
        if not vc:
            await interaction.response.send_message(
                embed=error_embed(t("title.not_connected", locale), t("error.not_connected", locale)), ephemeral=True
            )
            return False
        if not interaction.user.voice:
            await interaction.response.send_message(
                embed=error_embed(t("title.not_in_voice", locale), t("error.not_in_voice", locale)), ephemeral=True
            )
            return False
        if vc.channel and interaction.user.voice.channel != vc.channel:
            await interaction.response.send_message(
                embed=error_embed(t("title.wrong_channel", locale), t("error.wrong_channel", locale, channel=getattr(vc.channel, "name", "voice"))), ephemeral=True
            )
            return False
        if require_dj and isinstance(interaction.user, discord.Member):
            if not interaction.user.guild_permissions.administrator and hasattr(self.bot, "db") and self.bot.db:
                try:
                    cfg = await self.bot.db.get_server_config(self.guild_id)
                    if getattr(cfg, "dj_role_id", None):
                        if not any(r.id == cfg.dj_role_id for r in interaction.user.roles):
                            from utils.error_handler import dj_required_embed
                            await interaction.response.send_message(embed=dj_required_embed(locale), ephemeral=True)
                            return False
                except Exception:
                    pass
        return True

    async def _refresh_message(self, interaction: discord.Interaction) -> None:
        """Synchronise controls and edit the interaction message."""
        self._sync_buttons()
        try:
            await interaction.response.edit_message(view=self)
        except discord.InteractionResponded:
            try:
                await interaction.message.edit(view=self)
            except Exception:
                pass
        except discord.NotFound:
            pass
        except Exception:
            pass

    # ── Row 0: Core controls ──────────────────────────────────────────────────

    @discord.ui.button(label="⏸ Pause", style=discord.ButtonStyle.secondary, custom_id="mb_pause", row=0)
    async def pause_resume(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        locale = get_locale_sync(self.guild_id)
        vc = self._vc(interaction)
        if not vc:
            await interaction.response.send_message(
                embed=error_embed(t("title.not_connected", locale), t("error.not_connected", locale)), ephemeral=True
            )
            return
        player = self.bot.get_player(self.guild_id)
        if vc.is_playing():
            vc.pause()
            player.pause()
            now_paused = True
        elif vc.is_paused():
            vc.resume()
            player.resume()
            now_paused = False
        else:
            await interaction.response.send_message(
                embed=error_embed(t("title.nothing_playing", locale), t("error.not_playing", locale)), ephemeral=True
            )
            return

        if player.now_playing and player.now_playing_msg:
            try:
                color = getattr(player, "_cached_base_color", None) or 0x5865F2
                embed = now_playing_embed(
                    player, color, self.bot.user,
                    paused=now_paused,
                    theme=getattr(player, "embed_theme", "classic"),
                    locale=locale,
                )
                self._sync_buttons()
                await interaction.response.edit_message(embed=embed, view=self)
                return
            except Exception:
                pass
        await self._refresh_message(interaction)

    @discord.ui.button(label="⏭ Skip", style=discord.ButtonStyle.primary, custom_id="mb_skip", row=0)
    async def skip(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        await interaction.response.defer()
        player = self.bot.get_player(self.guild_id)
        player.cancel_prefetch()
        if getattr(player, "is_radio_mode", False) and len(player) == 0:
            player.is_radio_mode = False
            if getattr(self.bot, "radio_watchdog", None):
                self.bot.radio_watchdog.unregister(self.guild_id)
        vc = self._vc(interaction)
        if vc and (vc.is_playing() or vc.is_paused()):
            player._was_skipped = True
            player._bypass_track_loop_once = True
            vc.stop()
        self._sync_buttons()

    @discord.ui.button(label="🔁 Loop: Off", style=discord.ButtonStyle.secondary, custom_id="mb_loop", row=0)
    async def loop(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        player = self.bot.get_player(self.guild_id)
        player.loop_mode = player.loop_mode.next()
        vc = self._vc(interaction)
        if player.now_playing and player.now_playing_msg:
            try:
                color = getattr(player, "_cached_base_color", None) or 0x5865F2
                locale = get_locale_sync(self.guild_id)
                embed = now_playing_embed(
                    player, color, self.bot.user,
                    paused=bool(vc and vc.is_paused()),
                    theme=getattr(player, "embed_theme", "classic"),
                    locale=locale,
                )
                self._sync_buttons()
                await interaction.response.edit_message(embed=embed, view=self)
                return
            except Exception:
                pass
        await self._refresh_message(interaction)

    @discord.ui.button(label="🔀 Shuffle", style=discord.ButtonStyle.secondary, custom_id="mb_shuffle", row=0)
    async def shuffle(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        locale = get_locale_sync(self.guild_id)
        player = self.bot.get_player(self.guild_id)
        player.undo_push("shuffle")
        player.cancel_prefetch()
        await player.shuffle()
        vc = self._vc(interaction)
        if vc and vc.channel and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
            self.bot.track_task(self.bot.db.save_queue(self.guild_id, vc.channel.id, player.queue))
        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(self.guild_id))
        await interaction.response.send_message(
            embed=success_embed("Shuffled", t("queue.shuffled", locale, count=len(player))), ephemeral=True
        )

    @discord.ui.button(label="⏹ Stop", style=discord.ButtonStyle.danger, custom_id="mb_stop", row=0)
    async def btn_stop(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        locale = get_locale_sync(self.guild_id)
        vc = self._vc(interaction)
        player = self.bot.get_player(self.guild_id)
        player.cancel_prefetch()
        if getattr(player, "is_radio_mode", False):
            player.is_radio_mode = False
            if getattr(self.bot, "radio_watchdog", None):
                self.bot.radio_watchdog.unregister(self.guild_id)
        player.reset()
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()
        self.bot.track_task(self.bot.db.clear_queue(self.guild_id))
        if hasattr(self.bot.db, "clear_session_state"):
            self.bot.track_task(self.bot.db.clear_session_state(self.guild_id))
        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(self.guild_id))
        await interaction.response.send_message(
            embed=success_embed(t("title.stopped", locale), t("leave.manual", locale)), ephemeral=True
        )

    # ── Row 1: Seek + Volume + Favorite ───────────────────────────────────────

    @discord.ui.button(label="⏪ -15s", style=discord.ButtonStyle.secondary, custom_id="mb_rewind", row=1)
    async def rewind(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        await interaction.response.defer()
        if hasattr(self.bot, "seek") and self.bot.seek:
            await self.bot.seek.rewind(self.guild_id, 15)
        await self._refresh_message(interaction)

    @discord.ui.button(label="⏩ +15s", style=discord.ButtonStyle.secondary, custom_id="mb_forward", row=1)
    async def forward(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        await interaction.response.defer()
        if hasattr(self.bot, "seek") and self.bot.seek:
            await self.bot.seek.forward(self.guild_id, 15)
        await self._refresh_message(interaction)

    @discord.ui.button(label="🔇 -10%", style=discord.ButtonStyle.secondary, custom_id="mb_vol_down", row=1)
    async def vol_down(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        player = self.bot.get_player(self.guild_id)
        new_vol = max(0.0, round(player.volume - 0.1, 2))
        gov = getattr(self.bot, "governance", None)
        if gov is not None and hasattr(gov, "get_guild"):
            new_vol = gov.get_guild(self.guild_id).curfew.clamp_volume(new_vol)
        player.volume = new_vol
        vc = self._vc(interaction)
        if vc and vc.source and hasattr(vc.source, "volume"):
            vc.source.volume = player.volume
        if getattr(player, "dsp", None) and player.dsp.loudness_contour:
            seek_svc = getattr(self.bot, "seek", None)
            if seek_svc and hasattr(seek_svc, "hot_reload"):
                self.bot.track_task(seek_svc.hot_reload(self.guild_id))
        if player.now_playing and player.now_playing_msg:
            try:
                color = getattr(player, "_cached_base_color", None) or 0x5865F2
                locale = get_locale_sync(self.guild_id)
                embed = now_playing_embed(
                    player, color, self.bot.user,
                    paused=bool(vc and vc.is_paused()),
                    theme=getattr(player, "embed_theme", "classic"),
                    locale=locale,
                )
                self._sync_buttons()
                await interaction.response.edit_message(embed=embed, view=self)
                return
            except Exception:
                pass
        await self._refresh_message(interaction)

    @discord.ui.button(label="🔊 +10%", style=discord.ButtonStyle.secondary, custom_id="mb_vol_up", row=1)
    async def vol_up(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        player = self.bot.get_player(self.guild_id)
        new_vol = min(2.0, round(player.volume + 0.1, 2))
        gov = getattr(self.bot, "governance", None)
        if gov is not None and hasattr(gov, "get_guild"):
            new_vol = gov.get_guild(self.guild_id).curfew.clamp_volume(new_vol)
        player.volume = new_vol
        vc = self._vc(interaction)
        if vc and vc.source and hasattr(vc.source, "volume"):
            vc.source.volume = player.volume
        if getattr(player, "dsp", None) and player.dsp.loudness_contour:
            seek_svc = getattr(self.bot, "seek", None)
            if seek_svc and hasattr(seek_svc, "hot_reload"):
                self.bot.track_task(seek_svc.hot_reload(self.guild_id))
        if player.now_playing and player.now_playing_msg:
            try:
                color = getattr(player, "_cached_base_color", None) or 0x5865F2
                locale = get_locale_sync(self.guild_id)
                embed = now_playing_embed(
                    player, color, self.bot.user,
                    paused=bool(vc and vc.is_paused()),
                    theme=getattr(player, "embed_theme", "classic"),
                    locale=locale,
                )
                self._sync_buttons()
                await interaction.response.edit_message(embed=embed, view=self)
                return
            except Exception:
                pass
        await self._refresh_message(interaction)

    @discord.ui.button(label="📩 Grab", style=discord.ButtonStyle.secondary, custom_id="mb_grab", row=2)
    async def grab(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        """Instant DM delivery of currently playing track info and links."""
        player = self.bot.get_player(self.guild_id)
        locale = get_locale_sync(self.guild_id)
        if not player.now_playing:
            await interaction.response.send_message(
                embed=error_embed(t("title.nothing_playing", locale), t("error.not_playing", locale)),
                ephemeral=True,
            )
            return

        import inspect
        deferred = False
        if (
            inspect.iscoroutinefunction(getattr(interaction.response, "defer", None))
            and not interaction.response.is_done()
        ):
            await interaction.response.defer(ephemeral=True)
            deferred = True

        track = player.now_playing
        dm_embed = discord.Embed(
            title=f"🎵 {truncate(track.title, 250)}",
            url=track.url,
            color=0x1DB954,
        )
        if track.thumbnail:
            dm_embed.set_image(url=track.thumbnail)

        guild = self.bot.get_guild(self.guild_id)
        guild_name = guild.name if guild else "Discord Server"
        artist = getattr(track, "uploader", None) or getattr(track, "author", None) or "Unknown"
        dm_embed.description = (
            f"**Author / Artist:** `{artist}`\n"
            f"**Duration:** `{format_duration(track.duration)}`\n"
            f"**Caught From:** `{guild_name}`\n\n"
            f"🔗 [Listen on Web / YouTube]({track.url})"
        )
        dm_embed.set_footer(text="Song Catcher • Music Bot Gen 5.0")

        async def _reply(msg: str) -> None:
            if deferred:
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)

        try:
            await interaction.user.send(embed=dm_embed)
            await _reply(t("grab.success", locale, title=track.title))
        except discord.Forbidden:
            await _reply(t("grab.dm_closed", locale))

    @discord.ui.button(label="❤️ Favorite", style=discord.ButtonStyle.secondary, custom_id="mb_favorite", row=1)
    async def favorite(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        """Quick-save the currently playing track as a favorite."""
        player = self.bot.get_player(self.guild_id)
        locale = get_locale_sync(self.guild_id)
        if not player.now_playing:
            await interaction.response.send_message(
                embed=error_embed(t("title.nothing_playing", locale), t("error.not_playing", locale)), ephemeral=True
            )
            return
        track = player.now_playing
        # Use track title as default name
        name  = track.title[:50]
        user  = interaction.user
        ok    = await self.bot.db.add_favorite(user.id, self.guild_id, name, track)
        if ok:
            await interaction.response.send_message(
                embed=favorite_added_embed(name, track), ephemeral=True
            )
        else:
            await interaction.response.send_message(
                embed=error_embed(
                    "Favorite Failed",
                    "Name already exists or favorites limit reached. Use `/favorite add <name>` with a custom name.",
                ),
                ephemeral=True,
            )



# ─────────────────────────── Queue View ──────────────────────────────────────

class QueueView(discord.ui.View):
    """Paginated queue display with ◀ ▶ navigation and track management."""

    def __init__(self, bot: "MusicBot", guild_id: int, page: int = 1) -> None:
        super().__init__(timeout=120)
        self.bot      = bot
        self.guild_id = guild_id
        self.page     = page
        self._sync_nav()

    def _total_pages(self) -> int:
        player = self.bot.get_player(self.guild_id)
        return max(1, math.ceil(len(player) / ITEMS_PER_PAGE))

    def _sync_nav(self) -> None:
        total = self._total_pages()
        locale = get_locale_sync(self.guild_id)
        for child in self.children:
            if not hasattr(child, "custom_id"):
                continue
            if child.custom_id == "q_prev":
                child.disabled = self.page <= 1
            elif child.custom_id == "q_next":
                child.disabled = self.page >= total
            elif child.custom_id == "q_shuffle":
                child.label = t("btn.shuffle", locale)
            elif child.custom_id == "q_clear":
                child.label = t("btn.clear", locale)

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary, custom_id="q_prev")
    async def prev_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = max(1, self.page - 1)
        self._sync_nav()
        player = self.bot.get_player(self.guild_id)
        color  = 0x5865F2
        locale = get_locale_sync(self.guild_id)
        embed  = queue_embed(player, self.page, ITEMS_PER_PAGE, color, locale=locale)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary, custom_id="q_next")
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = min(self._total_pages(), self.page + 1)
        self._sync_nav()
        player = self.bot.get_player(self.guild_id)
        color  = 0x5865F2
        locale = get_locale_sync(self.guild_id)
        embed  = queue_embed(player, self.page, ITEMS_PER_PAGE, color, locale=locale)
        await interaction.response.edit_message(embed=embed, view=self)

    async def _check_queue_control(self, interaction: discord.Interaction) -> bool:
        """Verify user is in the same voice channel (and has DJ/Admin if required)."""
        locale = get_locale_sync(self.guild_id)
        member = interaction.user
        if not isinstance(member, discord.Member):
            return True
        if member.guild_permissions.administrator:
            return True
        guild = interaction.guild or self.bot.get_guild(self.guild_id)
        vc = guild.voice_client if guild else None
        if vc and vc.channel:
            user_voice = getattr(member, "voice", None)
            if not user_voice or not user_voice.channel:
                await interaction.response.send_message(
                    embed=error_embed(t("title.not_in_voice", locale), t("error.not_in_voice", locale)),
                    ephemeral=True,
                )
                return False
            if user_voice.channel != vc.channel:
                await interaction.response.send_message(
                    embed=error_embed(t("title.wrong_channel", locale), t("error.wrong_channel", locale, channel=getattr(vc.channel, "name", "voice"))),
                    ephemeral=True,
                )
                return False
        if hasattr(self.bot, "db") and self.bot.db:
            try:
                cfg = await self.bot.db.get_server_config(self.guild_id)
                if getattr(cfg, "dj_only", False) and getattr(cfg, "dj_role_id", None):
                    roles = getattr(member, "roles", [])
                    if not any(r.id == cfg.dj_role_id for r in roles):
                        from utils.error_handler import dj_required_embed
                        await interaction.response.send_message(embed=dj_required_embed(locale), ephemeral=True)
                        return False
            except Exception:
                pass
        return True

    @discord.ui.button(label="🔀 Shuffle", style=discord.ButtonStyle.primary, custom_id="q_shuffle")
    async def shuffle(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check_queue_control(interaction):
            return
        player = self.bot.get_player(self.guild_id)
        player.undo_push("shuffle")
        player.cancel_prefetch()
        await player.shuffle()
        if player.last_channel_id and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
            self.bot.track_task(self.bot.db.save_queue(self.guild_id, player.last_channel_id, player.queue))
        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(self.guild_id))
        locale = get_locale_sync(self.guild_id)
        embed = queue_embed(player, self.page, ITEMS_PER_PAGE, locale=locale)
        self._sync_nav()
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="🗑 Clear", style=discord.ButtonStyle.danger, custom_id="q_clear")
    async def clear_queue(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check_queue_control(interaction):
            return
        player = self.bot.get_player(self.guild_id)
        if len(player) > 0:
            player.undo_push("clear")
        player.cancel_prefetch()
        count  = await player.clear()
        await self.bot.db.clear_queue(self.guild_id)
        if not player.now_playing and hasattr(self.bot.db, "clear_session_state"):
            self.bot.track_task(self.bot.db.clear_session_state(self.guild_id))
        if hasattr(self.bot, "update_clean_board"):
            self.bot.track_task(self.bot.update_clean_board(self.guild_id))
        locale = get_locale_sync(self.guild_id)
        clear_title = t("btn.clear", locale).replace("🗑️ ", "").replace("🗑 ", "")
        await interaction.response.edit_message(
            embed=success_embed(clear_title, t("queue.cleared", locale, count=count)), view=None
        )

    async def on_timeout(self) -> None:
        """Bug 5: disable all buttons and clear bot reference to prevent memory leak."""
        for child in self.children:
            child.disabled = True
        self.bot = None  # type: ignore[assignment]


# ─────────────────────────── Search Select View ───────────────────────────────

class SearchSelectView(discord.ui.View):
    """Dropdown to select one of N search results."""

    def __init__(
        self,
        bot:      "MusicBot",
        guild_id: int,
        tracks:   list,
        callback,          # async callable(interaction, selected_track)
    ) -> None:
        super().__init__(timeout=60)
        self.bot      = bot
        self.guild_id = guild_id
        self.tracks   = tracks
        self._cb      = callback

        options = [
            discord.SelectOption(
                label       = truncate(t.title, 100),
                description = f"{t.duration_str} · {truncate(t.uploader or '', 50)}",
                value       = str(i),
            )
            for i, t in enumerate(tracks[:10])
        ]
        self.select = discord.ui.Select(
            placeholder = "Choose a track…",
            options     = options,
            custom_id   = "search_select",
        )
        self.select.callback = self._on_select
        self.add_item(self.select)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        index = int(self.select.values[0])
        track = self.tracks[index]
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        await self._cb(interaction, track)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        self.tracks = []
        self._cb = None
        self.bot = None  # type: ignore[assignment]


# ─────────────────────────── Favorites Pagination View ───────────────────────

class FavoritesView(discord.ui.View):
    """Paginated favorites list."""

    def __init__(
        self,
        bot:       "MusicBot",
        user:      discord.User,
        guild_id:  int,
        favorites: list[dict],
        page:      int = 1,
    ) -> None:
        super().__init__(timeout=90)
        self.bot       = bot
        self.user      = user
        self.guild_id  = guild_id
        self.favorites = favorites
        self.page      = page
        self._sync()

    def _total_pages(self) -> int:
        return max(1, math.ceil(len(self.favorites) / ITEMS_PER_PAGE))

    def _sync(self) -> None:
        total = self._total_pages()
        for child in self.children:
            if not hasattr(child, "custom_id"):
                continue
            if child.custom_id == "fav_prev":
                child.disabled = self.page <= 1
            elif child.custom_id == "fav_next":
                child.disabled = self.page >= total

    @discord.ui.button(label="◄", style=discord.ButtonStyle.secondary, custom_id="fav_prev")
    async def prev(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        from utils.embeds import favorites_list_embed
        self.page = max(1, self.page - 1)
        self._sync()
        embed = favorites_list_embed(self.favorites, self.user, self.page)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="►", style=discord.ButtonStyle.secondary, custom_id="fav_next")
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        from utils.embeds import favorites_list_embed
        self.page = min(self._total_pages(), self.page + 1)
        self._sync()
        embed = favorites_list_embed(self.favorites, self.user, self.page)
        await interaction.response.edit_message(embed=embed, view=self)

    async def on_timeout(self) -> None:
        """Bug 5: disable buttons and clear references."""
        for child in self.children:
            child.disabled = True
        self.bot  = None  # type: ignore[assignment]
        self.user = None  # type: ignore[assignment]


# ─────────────────────────── Vote Skip View (Tier-S #1) ────────────────────────────

# ─────────────────────────── Voice Voting Views (Feature 1 & Feature 3.3) ────────────────────────────

class VoteSkipView(discord.ui.View):
    """
    Interactive vote-skip panel (Feature 1).
    - Shows real-time vote count + ASCII progress bar.
    - Auto-expires after 60 seconds.
    """

    def __init__(
        self,
        bot:       "MusicBot",
        guild_id:  int,
        threshold: int,
        track_title: str,
        locale:    str = "en",
    ) -> None:
        super().__init__(timeout=60)
        self.bot         = bot
        self.guild_id    = guild_id
        self.threshold   = threshold
        self.track_title = track_title
        self.locale      = locale
        self._message: Optional[discord.Message] = None
        for child in self.children:
            if hasattr(child, "custom_id"):
                if child.custom_id == "vs_vote":
                    child.label = t("btn.vote_skip", self.locale)
                elif child.custom_id == "vs_cancel":
                    child.label = t("btn.cancel_vote", self.locale)

    def set_message(self, msg: discord.Message) -> None:
        self._message = msg

    def _voter_names(self, guild: discord.Guild) -> list[str]:
        player = self.bot.get_player(self.guild_id)
        names = []
        for uid in player.skip_votes:
            member = guild.get_member(uid)
            names.append(member.display_name if member else f"User#{uid}")
        return names

    async def _refresh_vote_message(self, interaction: discord.Interaction) -> None:
        player = self.bot.get_player(self.guild_id)
        guild  = self.bot.get_guild(self.guild_id)
        embed  = vote_skip_embed(
            track_title = self.track_title,
            votes       = player.skip_votes,
            threshold   = self.threshold,
            voters      = self._voter_names(guild) if guild else [],
            locale      = self.locale,
        )
        try:
            await interaction.response.edit_message(embed=embed, view=self)
        except discord.InteractionResponded:
            if self._message:
                await self._message.edit(embed=embed, view=self)

    @discord.ui.button(label="⏭️ Vote Skip", style=discord.ButtonStyle.danger, custom_id="vs_vote")
    async def vote(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        player  = self.bot.get_player(self.guild_id)
        user_id = interaction.user.id
        guild   = self.bot.get_guild(self.guild_id)
        vc      = guild.voice_client if guild else None

        if not interaction.user.voice:
            await interaction.response.send_message(
                embed=error_embed(t("title.not_in_voice", self.locale), t("error.not_in_voice", self.locale)), ephemeral=True
            )
            return
        if vc and vc.channel and interaction.user.voice.channel != vc.channel:
            await interaction.response.send_message(
                embed=error_embed(t("title.wrong_channel", self.locale), t("error.wrong_channel", self.locale, channel=getattr(vc.channel, "name", "voice"))), ephemeral=True
            )
            return

        if user_id in player.skip_votes:
            await interaction.response.send_message(
                embed=error_embed(t("title.already_voted", self.locale), t("vote.already_voted", self.locale)), ephemeral=True
            )
            return

        player.skip_votes.add(user_id)
        await self._refresh_vote_message(interaction)

        if len(player.skip_votes) >= self.threshold:
            self.stop()
            player.skip_votes.clear()
            player.cancel_prefetch()
            if getattr(player, "is_radio_mode", False) and len(player) == 0:
                player.is_radio_mode = False
                if getattr(self.bot, "radio_watchdog", None):
                    self.bot.radio_watchdog.unregister(self.guild_id)
            if vc and (vc.is_playing() or vc.is_paused()):
                player._was_skipped = True
                player._bypass_track_loop_once = True
                vc.stop()
            if self._message:
                try:
                    await self._message.edit(
                        embed=success_embed("Skipped! ⏭", t("vote.threshold_reached", self.locale, threshold=self.threshold)),
                        view=None,
                    )
                except Exception:
                    pass

    @discord.ui.button(label="❌ Cancel Vote", style=discord.ButtonStyle.secondary, custom_id="vs_cancel")
    async def cancel_vote(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        player  = self.bot.get_player(self.guild_id)
        user_id = interaction.user.id

        if user_id not in player.skip_votes:
            await interaction.response.send_message(
                embed=error_embed(t("title.not_voted", self.locale), t("vote.not_voted", self.locale)), ephemeral=True
            )
            return

        player.skip_votes.discard(user_id)
        await self._refresh_vote_message(interaction)

    async def on_timeout(self) -> None:
        player = self.bot.get_player(self.guild_id) if self.bot else None
        if player:
            player.skip_votes.clear()
        for child in self.children:
            child.disabled = True
        if self._message:
            try:
                await self._message.edit(
                    embed=info_embed("Vote Expired", t("vote.expired", self.locale)),
                    view=None,
                )
            except Exception:
                pass
        self._message = None
        self.bot      = None  # type: ignore[assignment]


class VoteClearView(discord.ui.View):
    """
    Interactive vote-clear panel (Feature 3.3).
    - Real-time vote count + ASCII progress bar.
    - Clears queue upon reaching threshold.
    """

    def __init__(
        self,
        bot:       "MusicBot",
        guild_id:  int,
        threshold: int,
        queue_size: int = 0,
        locale:    str = "en",
    ) -> None:
        super().__init__(timeout=60)
        self.bot        = bot
        self.guild_id   = guild_id
        self.threshold  = threshold
        self.queue_size = queue_size
        self.locale     = locale
        self._message: Optional[discord.Message] = None
        for child in self.children:
            if hasattr(child, "custom_id"):
                if child.custom_id == "vc_vote":
                    child.label = t("btn.vote_clear", self.locale)
                elif child.custom_id == "vc_cancel":
                    child.label = t("btn.cancel_vote", self.locale)

    def set_message(self, msg: discord.Message) -> None:
        self._message = msg

    def _voter_names(self, guild: discord.Guild) -> list[str]:
        player = self.bot.get_player(self.guild_id)
        names = []
        for uid in player.clear_votes:
            member = guild.get_member(uid)
            names.append(member.display_name if member else f"User#{uid}")
        return names

    async def _refresh_vote_message(self, interaction: discord.Interaction) -> None:
        player = self.bot.get_player(self.guild_id)
        guild  = self.bot.get_guild(self.guild_id)
        embed  = vote_clear_embed(
            queue_size  = self.queue_size,
            votes       = player.clear_votes,
            threshold   = self.threshold,
            voters      = self._voter_names(guild) if guild else [],
            locale      = self.locale,
        )
        try:
            await interaction.response.edit_message(embed=embed, view=self)
        except discord.InteractionResponded:
            if self._message:
                await self._message.edit(embed=embed, view=self)

    @discord.ui.button(label="🗑️ Vote Clear", style=discord.ButtonStyle.danger, custom_id="vc_vote")
    async def vote(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        player  = self.bot.get_player(self.guild_id)
        user_id = interaction.user.id
        guild   = self.bot.get_guild(self.guild_id)
        vc      = guild.voice_client if guild else None

        if not interaction.user.voice:
            await interaction.response.send_message(
                embed=error_embed(t("title.not_in_voice", self.locale), t("error.not_in_voice", self.locale)), ephemeral=True
            )
            return
        if vc and vc.channel and interaction.user.voice.channel != vc.channel:
            await interaction.response.send_message(
                embed=error_embed(t("title.wrong_channel", self.locale), t("error.wrong_channel", self.locale, channel=getattr(vc.channel, "name", "voice"))), ephemeral=True
            )
            return

        if user_id in player.clear_votes:
            await interaction.response.send_message(
                embed=error_embed(t("title.already_voted", self.locale), t("vote.already_voted", self.locale)), ephemeral=True
            )
            return

        player.clear_votes.add(user_id)
        await self._refresh_vote_message(interaction)

        if len(player.clear_votes) >= self.threshold:
            self.stop()
            player.clear_votes.clear()
            player.undo_push("clear")
            player.cancel_prefetch()
            await player.clear()
            await self.bot.db.clear_queue(self.guild_id)
            if not player.now_playing and hasattr(self.bot.db, "clear_session_state"):
                self.bot.track_task(self.bot.db.clear_session_state(self.guild_id))
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(self.guild_id))
            if self._message:
                try:
                    await self._message.edit(
                        embed=success_embed(
                            "Queue Cleared! 🗑️",
                            t("vote.clear_success", self.locale, threshold=self.threshold)
                        ),
                        view=None,
                    )
                except Exception:
                    pass

    @discord.ui.button(label="❌ Cancel Vote", style=discord.ButtonStyle.secondary, custom_id="vc_cancel")
    async def cancel_vote(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        player  = self.bot.get_player(self.guild_id)
        user_id = interaction.user.id

        if user_id not in player.clear_votes:
            await interaction.response.send_message(
                embed=error_embed(t("title.not_voted", self.locale), t("vote.not_voted", self.locale)), ephemeral=True
            )
            return

        player.clear_votes.discard(user_id)
        await self._refresh_vote_message(interaction)

    async def on_timeout(self) -> None:
        player = self.bot.get_player(self.guild_id) if self.bot else None
        if player:
            player.clear_votes.clear()
        for child in self.children:
            child.disabled = True
        if self._message:
            try:
                await self._message.edit(
                    embed=info_embed("Vote Expired", t("vote.expired", self.locale)),
                    view=None,
                )
            except Exception:
                pass
        self._message = None
        self.bot      = None  # type: ignore[assignment]


class VoteShuffleView(discord.ui.View):
    """
    Interactive vote-shuffle panel (Feature 3.3).
    - Real-time vote count + ASCII progress bar.
    - Shuffles queue upon reaching threshold.
    """

    def __init__(
        self,
        bot:       "MusicBot",
        guild_id:  int,
        threshold: int,
        queue_size: int = 0,
        locale:    str = "en",
    ) -> None:
        super().__init__(timeout=60)
        self.bot        = bot
        self.guild_id   = guild_id
        self.threshold  = threshold
        self.queue_size = queue_size
        self.locale     = locale
        self._message: Optional[discord.Message] = None
        for child in self.children:
            if hasattr(child, "custom_id"):
                if child.custom_id == "vsh_vote":
                    child.label = t("btn.vote_shuffle", self.locale)
                elif child.custom_id == "vsh_cancel":
                    child.label = t("btn.cancel_vote", self.locale)

    def set_message(self, msg: discord.Message) -> None:
        self._message = msg

    def _voter_names(self, guild: discord.Guild) -> list[str]:
        player = self.bot.get_player(self.guild_id)
        names = []
        for uid in player.shuffle_votes:
            member = guild.get_member(uid)
            names.append(member.display_name if member else f"User#{uid}")
        return names

    async def _refresh_vote_message(self, interaction: discord.Interaction) -> None:
        player = self.bot.get_player(self.guild_id)
        guild  = self.bot.get_guild(self.guild_id)
        embed  = vote_shuffle_embed(
            queue_size  = self.queue_size,
            votes       = player.shuffle_votes,
            threshold   = self.threshold,
            voters      = self._voter_names(guild) if guild else [],
            locale      = self.locale,
        )
        try:
            await interaction.response.edit_message(embed=embed, view=self)
        except discord.InteractionResponded:
            if self._message:
                await self._message.edit(embed=embed, view=self)

    @discord.ui.button(label="🔀 Vote Shuffle", style=discord.ButtonStyle.primary, custom_id="vsh_vote")
    async def vote(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        player  = self.bot.get_player(self.guild_id)
        user_id = interaction.user.id
        guild   = self.bot.get_guild(self.guild_id)
        vc      = guild.voice_client if guild else None

        if not interaction.user.voice:
            await interaction.response.send_message(
                embed=error_embed(t("title.not_in_voice", self.locale), t("error.not_in_voice", self.locale)), ephemeral=True
            )
            return
        if vc and vc.channel and interaction.user.voice.channel != vc.channel:
            await interaction.response.send_message(
                embed=error_embed(t("title.wrong_channel", self.locale), t("error.wrong_channel", self.locale, channel=getattr(vc.channel, "name", "voice"))), ephemeral=True
            )
            return

        if user_id in player.shuffle_votes:
            await interaction.response.send_message(
                embed=error_embed(t("title.already_voted", self.locale), t("vote.already_voted", self.locale)), ephemeral=True
            )
            return

        player.shuffle_votes.add(user_id)
        await self._refresh_vote_message(interaction)

        if len(player.shuffle_votes) >= self.threshold:
            self.stop()
            player.shuffle_votes.clear()
            player.undo_push("shuffle")
            player.cancel_prefetch()
            await player.shuffle()
            channel_id = (vc.channel.id if vc and vc.channel else (player.last_channel_id or 0))
            if channel_id and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
                self.bot.track_task(self.bot.db.save_queue(self.guild_id, channel_id, player.queue))
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(self.guild_id))
            if self._message:
                try:
                    await self._message.edit(
                        embed=success_embed(
                            "Queue Shuffled! 🔀",
                            t("vote.shuffle_success", self.locale, threshold=self.threshold)
                        ),
                        view=None,
                    )
                except Exception:
                    pass

    @discord.ui.button(label="❌ Cancel Vote", style=discord.ButtonStyle.secondary, custom_id="vsh_cancel")
    async def cancel_vote(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        player  = self.bot.get_player(self.guild_id)
        user_id = interaction.user.id

        if user_id not in player.shuffle_votes:
            await interaction.response.send_message(
                embed=error_embed(t("title.not_voted", self.locale), t("vote.not_voted", self.locale)), ephemeral=True
            )
            return

        player.shuffle_votes.discard(user_id)
        await self._refresh_vote_message(interaction)

    async def on_timeout(self) -> None:
        player = self.bot.get_player(self.guild_id) if self.bot else None
        if player:
            player.shuffle_votes.clear()
        for child in self.children:
            child.disabled = True
        if self._message:
            try:
                await self._message.edit(
                    embed=info_embed("Vote Expired", t("vote.expired", self.locale)),
                    view=None,
                )
            except Exception:
                pass
        self._message = None
        self.bot      = None  # type: ignore[assignment]


# ─────────────────────────── History View (Tier-S #4) ─────────────────────────────

class HistoryView(discord.ui.View):
    """Paginated play-history view with Replay buttons."""

    def __init__(
        self,
        bot:      "MusicBot",
        guild_id: int,
        rows:     list[dict],
        play_cb,              # async callable(interaction, Track)
        page:     int = 1,
    ) -> None:
        super().__init__(timeout=120)
        self.bot      = bot
        self.guild_id = guild_id
        self.rows     = rows
        self._cb      = play_cb
        self.page     = page
        self._rebuild()

    ITEMS_PER_PAGE = 5

    def _total_pages(self) -> int:
        return max(1, math.ceil(len(self.rows) / self.ITEMS_PER_PAGE))

    def _rebuild(self) -> None:
        """Rebuild buttons: nav + replay buttons for current page items."""
        self.clear_items()
        from models.track import Track as T

        total = self._total_pages()
        start = (self.page - 1) * self.ITEMS_PER_PAGE
        items = self.rows[start:start + self.ITEMS_PER_PAGE]

        # Replay buttons (row 0-2)
        for idx, row in enumerate(items):
            try:
                track = T.from_json(row["track_data"])
            except Exception:
                continue
            btn = discord.ui.Button(
                label    = f"🔄 {truncate(track.title, 40)}",
                style    = discord.ButtonStyle.primary,
                custom_id= f"hist_replay_{start + idx}",
                row      = idx % 4,
            )
            # Capture loop variable
            def make_callback(tr: T):
                async def _cb(inter: discord.Interaction, _btn: Optional[discord.ui.Button] = None) -> None:
                    await inter.response.defer()
                    await self._cb(inter, tr)
                return _cb
            btn.callback = make_callback(track)
            self.add_item(btn)

        # Nav buttons (last row)
        prev_btn = discord.ui.Button(
            label    = "◄",
            style    = discord.ButtonStyle.secondary,
            custom_id= "hist_prev",
            disabled = self.page <= 1,
            row      = 4,
        )
        prev_btn.callback = self._prev
        self.add_item(prev_btn)

        next_btn = discord.ui.Button(
            label    = "►",
            style    = discord.ButtonStyle.secondary,
            custom_id= "hist_next",
            disabled = self.page >= total,
            row      = 4,
        )
        next_btn.callback = self._next
        self.add_item(next_btn)

    async def _prev(self, interaction: discord.Interaction, button: Optional[discord.ui.Button] = None) -> None:
        self.page = max(1, self.page - 1)
        self._rebuild()
        embed = history_embed(self.rows, self.guild_id, self.page, self.ITEMS_PER_PAGE)
        await interaction.response.edit_message(embed=embed, view=self)

    async def _next(self, interaction: discord.Interaction, button: Optional[discord.ui.Button] = None) -> None:
        self.page = min(self._total_pages(), self.page + 1)
        self._rebuild()
        embed = history_embed(self.rows, self.guild_id, self.page, self.ITEMS_PER_PAGE)
        await interaction.response.edit_message(embed=embed, view=self)

    async def on_timeout(self) -> None:
        """Bug 5: disable all buttons and clear heavy references."""
        self.clear_items()  # removes all button children
        self._cb  = None  # type: ignore[assignment]
        self.bot  = None  # type: ignore[assignment]
        self.rows = []


# ─────────────────────────── Queue Search Result View (Tier-S #7) ────────────────────

class QueueSearchResultView(discord.ui.View):
    """
    Shows up to 5 queue-search results with Jump / Remove buttons per track.
    """

    def __init__(
        self,
        bot:      "MusicBot",
        guild_id: int,
        results:  list[tuple[int, object]],  # (1-based position, Track)
        jump_cb,                             # async callable(interaction, 1-based pos)
        remove_cb,                           # async callable(interaction, 1-based pos)
    ) -> None:
        super().__init__(timeout=60)
        self.bot       = bot
        self.guild_id  = guild_id
        self.results   = results
        self._jump_cb  = jump_cb
        self._rm_cb    = remove_cb
        self._build()

    def _build(self) -> None:
        self.clear_items()
        for row_idx, (pos, track) in enumerate(self.results[:4]):
            jump_btn = discord.ui.Button(
                label    = f"↪ #{pos}",
                style    = discord.ButtonStyle.primary,
                custom_id= f"qs_jump_{pos}",
                row      = row_idx,
            )
            rm_btn = discord.ui.Button(
                label    = "🗑 Remove",
                style    = discord.ButtonStyle.danger,
                custom_id= f"qs_rm_{pos}",
                row      = row_idx,
            )

            def make_jump(p: int):
                async def _j(inter: discord.Interaction, _btn: Optional[discord.ui.Button] = None) -> None:
                    await inter.response.defer()
                    await self._jump_cb(inter, p)
                return _j

            def make_rm(p: int):
                async def _r(inter: discord.Interaction, _btn: Optional[discord.ui.Button] = None) -> None:
                    await inter.response.defer()
                    await self._rm_cb(inter, p)
                return _r

            jump_btn.callback = make_jump(pos)
            rm_btn.callback   = make_rm(pos)
            self.add_item(jump_btn)
            self.add_item(rm_btn)

    async def on_timeout(self) -> None:
        """Bug 5: disable all buttons and clear callback references."""
        for child in self.children:
            child.disabled = True
        self._jump_cb = None  # type: ignore[assignment]
        self._rm_cb   = None  # type: ignore[assignment]
        self.bot      = None  # type: ignore[assignment]


# ─────────────────────────── Clean Board Control View ─────────────────────────

class CleanBoardControlView(discord.ui.View):
    """
    Single-Message Clean Player Channel Board Controls (Phase 5).
    Persistent view designed to remain attached to the pinned player message.
    Never mutates shared singleton button labels across guilds.
    """

    def __init__(
        self,
        bot: "MusicBot",
        guild_id: Optional[int] = None,
        paused: Optional[bool] = None,
    ) -> None:
        super().__init__(timeout=None)
        self.bot = bot
        self.guild_id = guild_id
        if guild_id is not None and bot is not None:
            self._sync_guild_labels(guild_id, paused=paused)

    def _sync_guild_labels(self, gid: int, paused: Optional[bool] = None) -> None:
        try:
            guild = self.bot.get_guild(gid)
            vc = guild.voice_client if guild else None
            player = self.bot.get_player(gid)
            is_paused = paused if paused is not None else bool(vc and vc.is_paused())
            for child in self.children:
                cid = getattr(child, "custom_id", None)
                if cid == "board_playpause":
                    child.label = "▶ Resume" if is_paused else "⏸ Pause"
                elif cid == "board_loop":
                    child.label = f"🔁 Loop: {player.loop_mode.value.capitalize()}"
        except Exception:
            pass

    def _get_gid(self, interaction: discord.Interaction) -> Optional[int]:
        return interaction.guild_id or self.guild_id

    async def _check_board_access(self, interaction: discord.Interaction, gid: int) -> bool:
        """Require user in bot's voice channel (and DJ role if dj_only enabled)."""
        locale = get_locale_sync(gid)
        member = interaction.user
        if not isinstance(member, discord.Member):
            return True
        if member.guild_permissions.administrator:
            return True
        guild = self.bot.get_guild(gid)
        vc = guild.voice_client if guild else None
        if vc and vc.channel:
            user_voice = getattr(member, "voice", None)
            if not user_voice or not user_voice.channel:
                await interaction.response.send_message(
                    embed=error_embed(t("title.not_in_voice", locale), t("error.not_in_voice", locale)),
                    ephemeral=True,
                )
                return False
            if user_voice.channel != vc.channel:
                await interaction.response.send_message(
                    embed=error_embed(t("title.wrong_channel", locale), t("error.wrong_channel", locale, channel=getattr(vc.channel, "name", "voice"))),
                    ephemeral=True,
                )
                return False
        if hasattr(self.bot, "db") and self.bot.db:
            try:
                cfg = await self.bot.db.get_server_config(gid)
                if getattr(cfg, "dj_only", False) and getattr(cfg, "dj_role_id", None):
                    roles = getattr(member, "roles", [])
                    if not any(r.id == cfg.dj_role_id for r in roles):
                        from utils.error_handler import dj_required_embed
                        await interaction.response.send_message(embed=dj_required_embed(locale), ephemeral=True)
                        return False
            except Exception:
                pass
        return True

    @discord.ui.button(label="⏯ Pause", style=discord.ButtonStyle.primary, custom_id="board_playpause", row=0)
    async def btn_playpause(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        gid = self._get_gid(interaction)
        if not gid or not await self._check_board_access(interaction, gid):
            return
        guild = self.bot.get_guild(gid)
        vc = guild.voice_client if guild else None
        player = self.bot.get_player(gid)
        paused_override: Optional[bool] = None
        if vc and vc.is_playing():
            vc.pause()
            player.pause()
            paused_override = True
            if self.guild_id is not None:
                button.label = "▶ Resume"
        elif vc and vc.is_paused():
            vc.resume()
            player.resume()
            paused_override = False
            if self.guild_id is not None:
                button.label = "⏸ Pause"
        await self._update_board(interaction, paused_override=paused_override)

    @discord.ui.button(label="⏭ Skip", style=discord.ButtonStyle.secondary, custom_id="board_skip", row=0)
    async def btn_skip(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        gid = self._get_gid(interaction)
        if not gid or not await self._check_board_access(interaction, gid):
            return
        player = self.bot.get_player(gid)
        player.cancel_prefetch()
        if getattr(player, "is_radio_mode", False) and len(player) == 0:
            player.is_radio_mode = False
            if getattr(self.bot, "radio_watchdog", None):
                self.bot.radio_watchdog.unregister(gid)
        guild = self.bot.get_guild(gid)
        vc = guild.voice_client if guild else None
        if vc and (vc.is_playing() or vc.is_paused()):
            player._was_skipped = True
            player._bypass_track_loop_once = True
            vc.stop()
        await self._update_board(interaction)

    @discord.ui.button(label="⏹ Stop", style=discord.ButtonStyle.danger, custom_id="board_stop", row=0)
    async def btn_stop(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        gid = self._get_gid(interaction)
        if not gid or not await self._check_board_access(interaction, gid):
            return
        player = self.bot.get_player(gid)
        player.cancel_prefetch()
        if getattr(player, "is_radio_mode", False):
            player.is_radio_mode = False
            if getattr(self.bot, "radio_watchdog", None):
                self.bot.radio_watchdog.unregister(gid)
        await player.clear()
        player.reset()
        guild = self.bot.get_guild(gid)
        vc = guild.voice_client if guild else None
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()
        if hasattr(self.bot, "db"):
            if hasattr(self.bot.db, "clear_queue"):
                self.bot.track_task(self.bot.db.clear_queue(gid))
            if hasattr(self.bot.db, "clear_session_state"):
                self.bot.track_task(self.bot.db.clear_session_state(gid))
        await self._update_board(interaction)

    @discord.ui.button(label="🔀 Shuffle", style=discord.ButtonStyle.secondary, custom_id="board_shuffle", row=0)
    async def btn_shuffle(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        gid = self._get_gid(interaction)
        if not gid or not await self._check_board_access(interaction, gid):
            return
        player = self.bot.get_player(gid)
        player.undo_push("shuffle")
        player.cancel_prefetch()
        await player.shuffle()
        if player.last_channel_id and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
            self.bot.track_task(self.bot.db.save_queue(gid, player.last_channel_id, player.queue))
        await self._update_board(interaction)

    @discord.ui.button(label="🔁 Loop", style=discord.ButtonStyle.secondary, custom_id="board_loop", row=0)
    async def btn_loop(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        gid = self._get_gid(interaction)
        if not gid or not await self._check_board_access(interaction, gid):
            return
        from models.enums import LoopMode
        player = self.bot.get_player(gid)
        modes = [LoopMode.OFF, LoopMode.TRACK, LoopMode.QUEUE]
        idx = (modes.index(player.loop_mode) + 1) % len(modes)
        player.loop_mode = modes[idx]
        if self.guild_id is not None:
            button.label = f"🔁 Loop: {player.loop_mode.value.capitalize()}"
        await self._update_board(interaction)

    async def _update_board(
        self,
        interaction: discord.Interaction,
        paused_override: Optional[bool] = None,
    ) -> None:
        from utils.embeds import request_channel_board_embed
        gid = self._get_gid(interaction)
        if not gid:
            return
        player = self.bot.get_player(gid)
        locale = "en"
        if hasattr(self.bot, "db") and self.bot.db:
            try:
                from core.i18n import get_locale
                locale = await get_locale(gid, self.bot.db)
            except Exception:
                pass
        embed = request_channel_board_embed(player, locale=locale)
        board_lock = getattr(player, "_board_lock", None)
        if board_lock is None:
            import asyncio as _asyncio
            board_lock = _asyncio.Lock()
            player._board_lock = board_lock
        async with board_lock:
            old_bv = getattr(player, "_board_view", None)
            if old_bv is not None and old_bv is not self and hasattr(old_bv, "stop"):
                try:
                    old_bv.stop()
                except Exception:
                    pass
            fresh_view = CleanBoardControlView(self.bot, gid, paused=paused_override)
            player._board_view = fresh_view
            if not interaction.response.is_done():
                await interaction.response.edit_message(embed=embed, view=fresh_view)
            else:
                try:
                    if interaction.message:
                        await interaction.message.edit(embed=embed, view=fresh_view)
                except Exception:
                    pass

