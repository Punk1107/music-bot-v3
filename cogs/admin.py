# -*- coding: utf-8 -*-
"""
cogs/admin.py — Admin / server configuration commands for Music Bot V3 (NEW).

Commands:
  /djset role @role     — Set DJ role (admin only)
  /djset clear          — Remove DJ role restriction
  /requestchannel set   — Set dedicated music request channel
  /requestchannel clear — Remove request channel
  /autoplaylist on/off  — Toggle auto-playlist for this guild
  /idletimeout <secs>   — Set idle auto-disconnect timer
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

from core.i18n import get_locale, t
from utils.embeds import (
    error_embed, success_embed, info_embed,
    dj_set_embed, dj_cleared_embed,
    request_channel_set_embed,
)

if TYPE_CHECKING:
    from main import MusicBot

logger = logging.getLogger(__name__)


def _is_admin(member: discord.abc.User) -> bool:
    perms = getattr(member, "guild_permissions", None)
    return bool(perms and perms.administrator)


class AdminCog(commands.Cog, name="Admin"):
    """Server configuration commands (administrator only)."""

    def __init__(self, bot: "MusicBot") -> None:
        self.bot = bot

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

    # ── /djset ────────────────────────────────────────────────────────────────

    djset_group = app_commands.Group(
        name              = "djset",
        description       = "Configure DJ role for this server",
        default_permissions = discord.Permissions(administrator=True),
    )

    @djset_group.command(name="role", description="Set the DJ role (only this role can control the bot)")
    @app_commands.describe(role="Role to designate as DJ")
    async def djset_role(self, interaction: discord.Interaction, role: discord.Role) -> None:
        await interaction.response.defer(ephemeral=True)
        locale = await get_locale(interaction.guild_id, self.bot.db)
        if not _is_admin(interaction.user):
            await interaction.followup.send(
                embed=error_embed(t("title.permission_denied", locale), "Administrator permission required."), ephemeral=True
            )
            return

        cfg = await self.bot.db.get_server_config(interaction.guild_id)
        cfg.dj_role_id = role.id
        cfg.dj_only    = True
        await self.bot.db.save_server_config(cfg)

        locale = await get_locale(interaction.guild_id, self.bot.db)
        await interaction.followup.send(embed=dj_set_embed(role, locale=locale), ephemeral=True)

    @djset_group.command(name="clear", description="Remove DJ role restriction (everyone can control the bot)")
    async def djset_clear(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        locale = await get_locale(interaction.guild_id, self.bot.db)
        if not _is_admin(interaction.user):
            await interaction.followup.send(
                embed=error_embed(t("title.permission_denied", locale), "Administrator permission required."), ephemeral=True
            )
            return

        cfg = await self.bot.db.get_server_config(interaction.guild_id)
        cfg.dj_role_id = None
        cfg.dj_only    = False
        await self.bot.db.save_server_config(cfg)

        locale = await get_locale(interaction.guild_id, self.bot.db)
        await interaction.followup.send(embed=dj_cleared_embed(locale=locale), ephemeral=True)

    # ── /requestchannel ───────────────────────────────────────────────────────

    rc_group = app_commands.Group(
        name              = "requestchannel",
        description       = "Configure the dedicated music request channel",
        default_permissions = discord.Permissions(administrator=True),
    )

    @rc_group.command(name="set", description="Set a channel where users type song names to play")
    @app_commands.describe(
        channel="Text channel to designate as the request channel",
        clean_mode="Enable clean mode (single message board, user query auto-deleted)",
    )
    async def rc_set(
        self,
        interaction: discord.Interaction,
        channel:     discord.TextChannel,
        clean_mode:  bool = False,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        locale = await get_locale(interaction.guild_id, self.bot.db)
        if not _is_admin(interaction.user):
            await interaction.followup.send(
                embed=error_embed(t("title.permission_denied", locale), "Administrator permission required."), ephemeral=True
            )
            return

        cfg = await self.bot.db.get_server_config(interaction.guild_id)
        # Delete old board message if present
        if cfg.request_channel_id and cfg.board_message_id and interaction.guild:
            try:
                ch = interaction.guild.get_channel(cfg.request_channel_id)
                if isinstance(ch, discord.TextChannel):
                    old_msg = await ch.fetch_message(cfg.board_message_id)
                    await old_msg.delete()
            except Exception as e:
                logger.debug("Failed deleting old board message on rc_set: %s", e)
        cfg.board_message_id = None
        cfg.request_channel_id = channel.id
        cfg.clean_mode = clean_mode

        if clean_mode:
            from utils.embeds import request_channel_board_embed
            from utils.views import CleanBoardControlView
            player = self.bot.get_player(interaction.guild_id)
            embed = request_channel_board_embed(player, locale=locale)
            view = CleanBoardControlView(self.bot, interaction.guild_id)
            try:
                board_msg = await channel.send(embed=embed, view=view)
                cfg.board_message_id = board_msg.id
            except Exception as e:
                logger.warning("Failed sending clean board message: %s", e)

        await self.bot.db.save_server_config(cfg)

        locale = await get_locale(interaction.guild_id, self.bot.db)
        await interaction.followup.send(embed=request_channel_set_embed(channel, locale=locale), ephemeral=True)

    @rc_group.command(name="clean_mode", description="Toggle single-message clean player board mode")
    @app_commands.describe(enabled="Enable or disable clean player board mode")
    async def rc_clean_mode(
        self,
        interaction: discord.Interaction,
        enabled: bool = True,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        locale = await get_locale(interaction.guild_id, self.bot.db)
        if not _is_admin(interaction.user):
            await interaction.followup.send(
                embed=error_embed(t("title.permission_denied", locale), "Administrator permission required."), ephemeral=True
            )
            return

        cfg = await self.bot.db.get_server_config(interaction.guild_id)
        if not cfg.request_channel_id:
            await interaction.followup.send("❌ Please set a request channel first with `/requestchannel set`.", ephemeral=True)
            return

        cfg.clean_mode = enabled
        if enabled and interaction.guild:
            channel = interaction.guild.get_channel(cfg.request_channel_id)
            if channel and isinstance(channel, discord.TextChannel):
                if cfg.board_message_id:
                    try:
                        old_msg = await channel.fetch_message(cfg.board_message_id)
                        await old_msg.delete()
                    except Exception as e:
                        logger.debug("Failed deleting old board message on rc_clean_mode enable: %s", e)
                    cfg.board_message_id = None
                from utils.embeds import request_channel_board_embed
                from utils.views import CleanBoardControlView
                player = self.bot.get_player(interaction.guild_id)
                embed = request_channel_board_embed(player, locale=locale)
                view = CleanBoardControlView(self.bot, interaction.guild_id)
                try:
                    board_msg = await channel.send(embed=embed, view=view)
                    cfg.board_message_id = board_msg.id
                except Exception as e:
                    logger.warning("Failed sending clean board message: %s", e)
        elif not enabled:
            if cfg.board_message_id and interaction.guild and cfg.request_channel_id:
                try:
                    ch = interaction.guild.get_channel(cfg.request_channel_id)
                    if isinstance(ch, discord.TextChannel):
                        old_msg = await ch.fetch_message(cfg.board_message_id)
                        await old_msg.delete()
                except Exception as e:
                    logger.debug("Failed deleting old board message on disable: %s", e)
            cfg.board_message_id = None

        await self.bot.db.save_server_config(cfg)
        status_text = "enabled" if enabled else "disabled"
        desc = t("clean_mode.updated", locale, status=status_text, channel=cfg.request_channel_id)
        await interaction.followup.send(
            embed=success_embed("Clean Mode", desc),
            ephemeral=True,
        )

    @rc_group.command(name="clear", description="Remove the request channel")
    async def rc_clear(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        locale = await get_locale(interaction.guild_id, self.bot.db)
        if not _is_admin(interaction.user):
            await interaction.followup.send(
                embed=error_embed(t("title.permission_denied", locale), "Administrator permission required."), ephemeral=True
            )
            return

        cfg = await self.bot.db.get_server_config(interaction.guild_id)
        if cfg.board_message_id and interaction.guild and cfg.request_channel_id:
            try:
                ch = interaction.guild.get_channel(cfg.request_channel_id)
                if isinstance(ch, discord.TextChannel):
                    old_msg = await ch.fetch_message(cfg.board_message_id)
                    await old_msg.delete()
            except Exception as e:
                logger.debug("Failed deleting old board message on clear: %s", e)

        cfg.request_channel_id = None
        cfg.board_message_id = None
        cfg.clean_mode = False
        await self.bot.db.save_server_config(cfg)

        await interaction.followup.send(embed=success_embed("Request Channel Cleared"), ephemeral=True)

    # ── /autoplaylist ─────────────────────────────────────────────────────────

    @app_commands.command(
        name        = "autoplaylist",
        description = "Toggle auto-playlist (fills queue from history when empty)",
    )
    @app_commands.describe(enabled="on or off")
    @app_commands.default_permissions(administrator=True)
    async def autoplaylist(self, interaction: discord.Interaction, enabled: str) -> None:
        await interaction.response.defer(ephemeral=True)
        locale = await get_locale(interaction.guild_id, self.bot.db)
        if not _is_admin(interaction.user):
            await interaction.followup.send(
                embed=error_embed(t("title.permission_denied", locale), "Administrator permission required."), ephemeral=True
            )
            return

        val = enabled.strip().lower()
        if val not in ("on", "off", "true", "false", "1", "0"):
            await interaction.followup.send(
                embed=error_embed(t("title.invalid_value", locale), 'Use "on" or "off".'), ephemeral=True
            )
            return

        is_on = val in ("on", "true", "1")
        cfg   = await self.bot.db.get_server_config(interaction.guild_id)
        cfg.auto_playlist = is_on
        await self.bot.db.save_server_config(cfg)

        # Also toggle the live player flag
        player = self.bot.get_player(interaction.guild_id)
        player.auto_playlist_mode = is_on

        status = "enabled ✅" if is_on else "disabled ❌"
        await interaction.followup.send(
            embed=success_embed("Auto-Playlist", f"Auto-playlist has been **{status}** for this server."),
            ephemeral=True,
        )

    @autoplaylist.autocomplete("enabled")
    async def autoplaylist_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice]:
        return [
            app_commands.Choice(name="On",  value="on"),
            app_commands.Choice(name="Off", value="off"),
        ]

    # ── /idletimeout ──────────────────────────────────────────────────────────

    @app_commands.command(
        name        = "idletimeout",
        description = "Set idle auto-disconnect timeout (seconds)",
    )
    @app_commands.describe(seconds="Seconds before auto-disconnect when idle (60-3600)")
    @app_commands.default_permissions(administrator=True)
    async def idletimeout(self, interaction: discord.Interaction, seconds: int) -> None:
        await interaction.response.defer(ephemeral=True)
        locale = await get_locale(interaction.guild_id, self.bot.db)
        if not _is_admin(interaction.user):
            await interaction.followup.send(
                embed=error_embed(t("title.permission_denied", locale), "Administrator permission required."), ephemeral=True
            )
            return

        if not 60 <= seconds <= 3600:
            await interaction.followup.send(
                embed=error_embed(t("title.invalid_value", locale), "Idle timeout must be between 60 and 3600 seconds."),
                ephemeral=True,
            )
            return

        cfg = await self.bot.db.get_server_config(interaction.guild_id)
        cfg.idle_timeout = seconds
        await self.bot.db.save_server_config(cfg)

        from utils.formatters import format_duration
        await interaction.followup.send(
            embed=success_embed(
                "Idle Timeout Set",
                f"Bot will auto-disconnect after **{format_duration(seconds)}** of silence.",
            ),
            ephemeral=True,
        )

    # ── /autoresume ───────────────────────────────────────────────────────────

    @app_commands.command(
        name="autoresume",
        description="Configure automatic voice reconnection and playback resumption on reboot",
    )
    @app_commands.describe(state="Enable or disable auto-resume on bot restart (on/off)")
    @app_commands.choices(state=[
        app_commands.Choice(name="On (Automatically resume playback)", value="on"),
        app_commands.Choice(name="Off (Disabled)", value="off"),
    ])
    @app_commands.default_permissions(administrator=True)
    async def autoresume(
        self,
        interaction: discord.Interaction,
        state: str = "on",
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        locale = await get_locale(interaction.guild_id, self.bot.db)
        if not _is_admin(interaction.user):
            await interaction.followup.send(
                embed=error_embed(t("title.permission_denied", locale), "Administrator permission required."),
                ephemeral=True,
            )
            return

        is_on = state.lower().strip() == "on"
        cfg = await self.bot.db.get_server_config(interaction.guild_id)
        cfg.auto_resume = is_on
        await self.bot.db.save_server_config(cfg)
        if not is_on and hasattr(self.bot.db, "clear_session_state"):
            await self.bot.db.clear_session_state(interaction.guild_id)

        status_str = "enabled" if is_on else "disabled"
        desc = t("autoresume.status", locale, status=status_str)
        embed = success_embed("Auto-Resume 2.0", desc)
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── Gen 6.0 Domain 4: Governance, RBAC, Merkle Audit & Policy Subcommands ─

    @djset_group.command(name="rbac", description="4.3 Configure 64-bit bitwise RBAC allow/deny capability masks per role")
    @app_commands.describe(
        role="Target Discord role",
        action="grant, deny, or clear",
        capability="Capability flag (play, skip, volume, dsp, queue_manage, panic, audit_view, all_standard)",
    )
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Grant Capability", value="grant"),
            app_commands.Choice(name="Deny Capability (Overrides Allow)", value="deny"),
            app_commands.Choice(name="Clear Role Masks", value="clear"),
        ],
        capability=[
            app_commands.Choice(name="PLAY", value="play"),
            app_commands.Choice(name="SKIP", value="skip"),
            app_commands.Choice(name="VOLUME", value="volume"),
            app_commands.Choice(name="DSP", value="dsp"),
            app_commands.Choice(name="QUEUE_MANAGE", value="queue_manage"),
            app_commands.Choice(name="BLACKLIST_BYPASS", value="blacklist_bypass"),
            app_commands.Choice(name="PANIC", value="panic"),
            app_commands.Choice(name="AUDIT_VIEW", value="audit_view"),
            app_commands.Choice(name="ALL_STANDARD", value="all_standard"),
        ],
    )
    async def djset_rbac(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
        action: str = "grant",
        capability: str = "all_standard",
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        from governance.rbac_audit import CAPABILITY_NAMES
        gov = getattr(self.bot, "governance", None)
        if gov is None:
            await interaction.followup.send(embed=error_embed("Unavailable", "GovernanceHub not initialized."), ephemeral=True)
            return
        gst = gov.get_guild(interaction.guild_id)
        if action == "clear":
            gst.rbac.clear_role(role.id)
            await self.bot.db.save_role_rbac(interaction.guild_id, role.id, 0, 0)
            await gov.record_audit(interaction.guild_id, interaction.user.id, "rbac_clear", f"role:{role.id}")
            await interaction.followup.send(embed=success_embed("🔐 RBAC Cleared", f"Cleared bitwise masks for {role.mention}."), ephemeral=True)
            return
        cap = CAPABILITY_NAMES.get(capability.lower())
        if not cap:
            await interaction.followup.send(embed=error_embed("Invalid Capability", f"Unknown flag `{capability}`."), ephemeral=True)
            return
        a_mask, d_mask = gst.rbac.grant(role.id, cap) if action == "grant" else gst.rbac.deny(role.id, cap)
        await self.bot.db.save_role_rbac(interaction.guild_id, role.id, a_mask, d_mask)
        await gov.record_audit(
            interaction.guild_id, interaction.user.id, f"rbac_{action}", f"role:{role.id}",
            {"capability": capability, "allow_mask": hex(a_mask), "deny_mask": hex(d_mask)},
        )
        await interaction.followup.send(
            embed=success_embed(
                "🔐 64-Bit Bitwise RBAC Updated",
                f"Role {role.mention} → **{action.upper()}** `{capability.upper()}`\n"
                f"`Allow={hex(a_mask)}` · `Deny={hex(d_mask)}`",
            ),
            ephemeral=True,
        )

    @djset_group.command(name="audit", description="4.4 & 4.8 Inspect immutable security audit log & verify SHA-256 Merkle chain")
    @app_commands.describe(limit="Number of recent entries (1–20)")
    async def djset_audit(self, interaction: discord.Interaction, limit: int = 10) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        gov = getattr(self.bot, "governance", None)
        if gov is None:
            await interaction.followup.send(embed=error_embed("Unavailable", "GovernanceHub not initialized."), ephemeral=True)
            return
        audit = gov.get_guild(interaction.guild_id).audit
        valid, bad_seq = audit.verify_chain()
        recs = audit.recent(limit=max(1, min(20, int(limit))))
        chain_badge = "✅ SHA-256 Merkle Chain VERIFIED" if valid else f"🚨 TAMPER DETECTED at seq #{bad_seq}"
        lines = [
            f"`#{r.seq}` `{r.action}` on `{r.entity}` by <@{r.actor_id}> (`{r.record_hash[:12]}…`)"
            for r in recs
        ] or ["*No audit records yet.*"]
        embed = discord.Embed(
            title="🛡️ Immutable Security Audit Log",
            description=f"**Integrity:** {chain_badge}\n**Tip Hash:** `{audit.tip_hash[:16]}…`\n\n" + "\n".join(lines),
            color=0x2ED573 if valid else 0xFF4757,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @djset_group.command(name="blacklist", description="4.6 Manage O(n) Aho-Corasick / Regex song & artist blacklist")
    @app_commands.describe(
        action="add, remove, or list",
        pattern="Literal keyword/artist or regex pattern",
        is_regex="Treat pattern as regular expression (default: False = Aho-Corasick)",
    )
    @app_commands.choices(action=[
        app_commands.Choice(name="Add Pattern", value="add"),
        app_commands.Choice(name="Remove Pattern", value="remove"),
        app_commands.Choice(name="List Patterns", value="list"),
    ])
    async def djset_blacklist(
        self,
        interaction: discord.Interaction,
        action: str = "list",
        pattern: Optional[str] = None,
        is_regex: bool = False,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        gov = getattr(self.bot, "governance", None)
        if gov is None:
            await interaction.followup.send(embed=error_embed("Unavailable", "GovernanceHub not initialized."), ephemeral=True)
            return
        bl = gov.get_guild(interaction.guild_id).blacklist
        if action == "add" and pattern:
            ok = bl.add_pattern(pattern, is_regex=is_regex)
            if not ok:
                await interaction.followup.send(embed=error_embed("Invalid Pattern", "Could not compile blacklist pattern."), ephemeral=True)
                return
            await gov.record_audit(interaction.guild_id, interaction.user.id, "blacklist_add", pattern, {"regex": is_regex})
            await interaction.followup.send(embed=success_embed("🚫 Blacklist Updated", f"Added `{pattern}` (regex={is_regex})."), ephemeral=True)
        elif action == "remove" and pattern:
            removed = bl.remove_pattern(pattern)
            if removed:
                await gov.record_audit(interaction.guild_id, interaction.user.id, "blacklist_remove", pattern)
            await interaction.followup.send(
                embed=success_embed("🚫 Blacklist Updated", f"{'Removed' if removed else 'Not found:'} `{pattern}`."),
                ephemeral=True,
            )
        else:
            pats = bl.list_patterns()
            desc = "\n".join(f"• `{p}`" for p in pats[:25]) if pats else "*Blacklist is empty.*"
            await interaction.followup.send(embed=info_embed(f"🚫 Server Blacklist ({len(pats)})", desc), ephemeral=True)

    @djset_group.command(name="panic", description="4.10 Emergency Panic Killswitch & Safe-Mode Recovery (< 50 ms)")
    @app_commands.describe(
        action="trigger (cut audio + freeze + backup) or restore (unfreeze + restore queue)",
        reason="Incident reason for Merkle audit log",
    )
    @app_commands.choices(action=[
        app_commands.Choice(name="🚨 TRIGGER PANIC KILLSWITCH", value="trigger"),
        app_commands.Choice(name="✅ Restore From Panic Backup", value="restore"),
    ])
    async def djset_panic(
        self,
        interaction: discord.Interaction,
        action: str = "trigger",
        reason: str = "Emergency admin killswitch",
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        gov = getattr(self.bot, "governance", None)
        if gov is None:
            await interaction.followup.send(embed=error_embed("Unavailable", "GovernanceHub not initialized."), ephemeral=True)
            return
        player = self.bot.get_player(interaction.guild_id)
        panic = gov.get_guild(interaction.guild_id).panic

        if action == "trigger":
            snap = panic.trigger(player, interaction.user.id, reason=reason)
            player.cancel_prefetch()
            if getattr(player, "is_radio_mode", False):
                player.is_radio_mode = False
                rw = getattr(self.bot, "radio_watchdog", None)
                if rw:
                    rw.unregister(interaction.guild_id)
            player._play_seq += 1
            player.now_playing = None
            vc = interaction.guild.voice_client if interaction.guild else None
            if vc and (vc.is_playing() or vc.is_paused()):
                vc.stop()
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
            await gov.record_audit(
                interaction.guild_id, interaction.user.id, "panic_trigger", snap.backup_id,
                {"reason": reason, "saved_tracks": len(snap.queue) + (1 if snap.now_playing else 0)},
            )
            await interaction.followup.send(
                embed=error_embed(
                    "🚨 EMERGENCY PANIC ACTIVATED",
                    f"Audio cut & queue frozen immediately.\n**Recovery Snapshot:** `{snap.backup_id}`\n"
                    f"Run `/djset panic action:restore` to recover the queue.",
                ),
                ephemeral=True,
            )
        else:
            restored = panic.restore(player)
            vc = interaction.guild.voice_client if interaction.guild else None
            ch_id = vc.channel.id if (vc and vc.channel) else (player.last_channel_id or 0)
            if restored and ch_id and hasattr(self.bot, "db") and hasattr(self.bot.db, "save_queue"):
                self.bot.track_task(self.bot.db.save_queue(interaction.guild_id, ch_id, player.queue))
            if restored and vc and vc.is_connected() and not vc.is_playing() and not vc.is_paused() and len(player) > 0:
                music_cog = self.bot.cogs.get("Music")
                if music_cog and hasattr(music_cog, "_play_next"):
                    self.bot.track_task(music_cog._play_next(interaction.guild_id))
            if hasattr(self.bot, "update_clean_board"):
                self.bot.track_task(self.bot.update_clean_board(interaction.guild_id))
            await gov.record_audit(
                interaction.guild_id, interaction.user.id, "panic_restore",
                restored.backup_id if restored else "none",
            )
            msg = f"Safe-Mode lifted & restored snapshot `{restored.backup_id}`." if restored else "Safe-Mode lifted (no pending snapshot)."
            await interaction.followup.send(embed=success_embed("✅ Panic Recovery Complete", msg), ephemeral=True)

    @djset_group.command(name="multizone", description="4.1 Manage Multi-Zone Audio Mirroring (shared 20ms monotonic clock)")
    @app_commands.choices(action=[
        app_commands.Choice(name="Add Zone Channel", value="add"),
        app_commands.Choice(name="Remove Zone Channel", value="remove"),
        app_commands.Choice(name="Status", value="status"),
        app_commands.Choice(name="Clear All Zones", value="clear"),
    ])
    async def djset_multizone(
        self,
        interaction: discord.Interaction,
        action: str = "status",
        channel: Optional[discord.VoiceChannel] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        gov = getattr(self.bot, "governance", None)
        if gov is None:
            await interaction.followup.send(embed=error_embed("Unavailable", "GovernanceHub not initialized."), ephemeral=True)
            return
        mz = gov.get_guild(interaction.guild_id).multizone
        if action == "add" and channel:
            mz.add_zone(channel.id)
            await gov.record_audit(interaction.guild_id, interaction.user.id, "multizone_add", f"vc:{channel.id}")
            vc = interaction.guild.voice_client if interaction.guild else None
            if vc and (vc.is_playing() or vc.is_paused()):
                from dsp.pcm_engine import PsychoacousticPCMTransformer
                if not isinstance(getattr(vc, "source", None), PsychoacousticPCMTransformer):
                    seek_svc = getattr(self.bot, "seek", None)
                    if seek_svc and hasattr(seek_svc, "hot_reload"):
                        self.bot.track_task(seek_svc.hot_reload(interaction.guild_id))
        elif action == "remove" and channel:
            mz.remove_zone(channel.id)
        elif action == "clear":
            mz.clear()
        zones = ", ".join(f"<#{cid}>" for cid in mz.zone_ids) or "*None*"
        await interaction.followup.send(
            embed=info_embed("📡 Multi-Zone Audio Mirroring", f"**Active:** `{mz.active}`\n**Zones:** {zones}\n**Clock Frames:** `{mz.frame_index}`"),
            ephemeral=True,
        )

    @djset_group.command(name="followme", description="4.5 Toggle Smart Follow-Me auto-migration (r_mig ≥ 0.60 for 5s)")
    async def djset_followme(self, interaction: discord.Interaction, enabled: Optional[bool] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        gov = getattr(self.bot, "governance", None)
        if gov is None:
            await interaction.followup.send(embed=error_embed("Unavailable", "GovernanceHub not initialized."), ephemeral=True)
            return
        fm = gov.get_guild(interaction.guild_id).follow_me
        fm.enabled = (not fm.enabled) if enabled is None else enabled
        if fm.enabled and interaction.guild and interaction.guild.voice_client and interaction.guild.voice_client.channel:
            fm.snapshot_current_listeners([m.id for m in interaction.guild.voice_client.channel.members if not m.bot])
        await interaction.followup.send(
            embed=success_embed("🧭 Smart Follow-Me Migration", f"Auto-migration is **{'ENABLED' if fm.enabled else 'DISABLED'}** (`r_mig ≥ 60%` for `5.0s`)."),
            ephemeral=True,
        )

    @djset_group.command(name="quota", description="4.7 Configure monthly network egress data quota & 85% bitrate throttling")
    @app_commands.describe(limit_mb="Monthly egress cap in MB (0 = unlimited)")
    async def djset_quota(self, interaction: discord.Interaction, limit_mb: Optional[int] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        gov = getattr(self.bot, "governance", None)
        if gov is None:
            await interaction.followup.send(embed=error_embed("Unavailable", "GovernanceHub not initialized."), ephemeral=True)
            return
        q = gov.get_guild(interaction.guild_id).quota
        if limit_mb is not None:
            q.monthly_limit_bytes = max(0, int(limit_mb)) * 1024 * 1024
            await gov.record_audit(interaction.guild_id, interaction.user.id, "quota_set", f"mb:{limit_mb}")
            if q.monthly_limit_bytes > 0:
                vc = interaction.guild.voice_client if interaction.guild else None
                if vc and (vc.is_playing() or vc.is_paused()):
                    from dsp.pcm_engine import PsychoacousticPCMTransformer
                    if not isinstance(getattr(vc, "source", None), PsychoacousticPCMTransformer):
                        seek_svc = getattr(self.bot, "seek", None)
                        if seek_svc and hasattr(seek_svc, "hot_reload"):
                            self.bot.track_task(seek_svc.hot_reload(interaction.guild_id))
        used_mb = q.used_bytes / (1024 * 1024)
        lim_str = f"{q.monthly_limit_bytes / (1024 * 1024):.0f} MB" if q.monthly_limit_bytes else "Unlimited"
        kbps = q.recommended_opus_kbps()
        await interaction.followup.send(
            embed=info_embed(
                "📊 Metered Network Data Quota",
                f"**Month:** `{q.month_key}`\n**Used:** `{used_mb:.2f} MB` / `{lim_str}` (`{q.usage_fraction * 100:.1f}%`)\n"
                f"**Active Opus Bitrate Target:** `{kbps} kbps`",
            ),
            ephemeral=True,
        )

    @djset_group.command(name="stage", description="4.11 Toggle Discord Stage Channel Auto-Speaker & Dynamic Topic Manager")
    async def djset_stage(self, interaction: discord.Interaction, enabled: Optional[bool] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        gov = getattr(self.bot, "governance", None)
        if gov is None:
            await interaction.followup.send(embed=error_embed("Unavailable", "GovernanceHub not initialized."), ephemeral=True)
            return
        st = gov.get_guild(interaction.guild_id).stage
        st.enabled = (not st.enabled) if enabled is None else enabled
        await interaction.followup.send(
            embed=success_embed("🎙️ Stage Channel Auto-Speaker", f"Stage Auto-Speaker & Dynamic Topic Manager is **{'ENABLED' if st.enabled else 'DISABLED'}**."),
            ephemeral=True,
        )

    # ── Gen 6.0 Domain 6: Recording, GFS Backup & .mbotpkg Bundle ────────────

    @djset_group.command(name="record", description="6.1 Multi-Track Voice Session Recorder (FLAC/MP3)")
    @app_commands.choices(
        action=[
            app_commands.Choice(name="start", value="start"),
            app_commands.Choice(name="stop", value="stop"),
            app_commands.Choice(name="status", value="status"),
        ],
        format=[
            app_commands.Choice(name="FLAC (Lossless)", value="flac"),
            app_commands.Choice(name="MP3 (Compact)", value="mp3"),
        ],
    )
    async def djset_record(
        self,
        interaction: discord.Interaction,
        action: str,
        format: str = "flac",
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        from storage import StorageHub
        hub = getattr(self.bot, "storage", None)
        if not isinstance(hub, StorageHub):
            hub = StorageHub(self.bot)
            self.bot.storage = hub

        if action == "start":
            sess = hub.recorder.start(interaction.guild_id, format_ext=format)
            await interaction.followup.send(
                embed=success_embed("🔴 Recording Started", f"Per-SSRC multi-track `{sess.format_ext.upper()}` session active."),
                ephemeral=True,
            )
        elif action == "stop":
            import asyncio
            res = await asyncio.to_thread(hub.recorder.stop_and_export, interaction.guild_id)
            if not res.get("success"):
                await interaction.followup.send(embed=error_embed("Not Recording", res.get("error", "No active session")), ephemeral=True)
                return
            await interaction.followup.send(
                embed=success_embed(
                    "⏹️ Recording Saved",
                    f"Exported **{res.get('ssrc_count', 0)}** SSRC track(s) in `{res.get('format', 'flac').upper()}` "
                    f"(`{res.get('duration_sec', 0)}s`).\nManifest: `{res.get('manifest')}`",
                ),
                ephemeral=True,
            )
        else:
            sess = hub.recorder.get(interaction.guild_id)
            msg = f"🔴 Active (`{sess.format_ext.upper()}`, {len(sess.ssrc_buffers)} speaker SSRC(s))" if sess else "⚪ Idle"
            await interaction.followup.send(embed=info_embed("🎙️ Recorder Status", msg), ephemeral=True)

    @djset_group.command(name="backup", description="6.7 Automated Offline DB Backup (SHA-256 GFS) & Point-in-Time Rollback")
    @app_commands.choices(action=[
        app_commands.Choice(name="create", value="create"),
        app_commands.Choice(name="list", value="list"),
        app_commands.Choice(name="restore", value="restore"),
        app_commands.Choice(name="prune (30-day GFS)", value="prune"),
    ])
    async def djset_backup(
        self,
        interaction: discord.Interaction,
        action: str,
        snapshot: Optional[str] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        from storage import StorageHub
        hub = getattr(self.bot, "storage", None)
        if not isinstance(hub, StorageHub):
            hub = StorageHub(self.bot)
            self.bot.storage = hub

        if action == "create":
            cfg = await self.bot.db.get_server_config(interaction.guild_id)
            payload = {"guild_id": interaction.guild_id, "server_config": cfg.to_dict() if cfg else {}}
            snap = hub.backups.create_snapshot(payload, label=f"g{interaction.guild_id}")
            await interaction.followup.send(
                embed=success_embed("💾 Snapshot Created", f"File: `{snap['name']}`\nSHA-256: `{snap['sha256'][:24]}…`"),
                ephemeral=True,
            )
        elif action == "list":
            snaps = hub.backups.list_snapshots()[:10]
            lines = [f"• `{s['name']}` (`{s['sha256'][:12]}…`, {s['bytes']} B)" for s in snaps]
            await interaction.followup.send(
                embed=info_embed("📦 Database Snapshots", "\n".join(lines) or "No snapshots found."),
                ephemeral=True,
            )
        elif action == "restore":
            if not snapshot:
                await interaction.followup.send(embed=error_embed("Missing Snapshot", "Provide `snapshot` filename."), ephemeral=True)
                return
            ok, payload, msg = hub.backups.verify_and_load_snapshot(snapshot)
            if not ok or not payload:
                await interaction.followup.send(embed=error_embed("Rollback Failed", msg), ephemeral=True)
                return
            restored_cfg = False
            sc_dict = payload.get("server_config") if isinstance(payload, dict) else None
            if isinstance(sc_dict, dict) and sc_dict:
                from models.server_config import ServerConfig
                sc_data = dict(sc_dict)
                sc_data["guild_id"] = interaction.guild_id
                await self.bot.db.save_server_config(ServerConfig.from_dict(sc_data))
                restored_cfg = True
            await interaction.followup.send(
                embed=success_embed(
                    "⏪ Point-in-Time Rollback Applied",
                    f"Verified SHA-256 and restored `{snapshot}` (config applied=`{restored_cfg}`).",
                ),
                ephemeral=True,
            )
        else:
            pruned = hub.backups.apply_gfs_retention()
            await interaction.followup.send(
                embed=info_embed("🧹 GFS Retention Applied", f"Pruned `{pruned}` expired snapshot(s) (30-day GFS policy)."),
                ephemeral=True,
            )

    @djset_group.command(name="exportpkg", description="6.9 Export Portable Encrypted Guild Bundle (.mbotpkg)")
    async def djset_exportpkg(self, interaction: discord.Interaction, passphrase: Optional[str] = None) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        import io
        from storage import export_mbotpkg
        cfg = await self.bot.db.get_server_config(interaction.guild_id)
        playlists_meta = await self.bot.db.list_playlists(interaction.user.id, interaction.guild_id, include_public=True)
        pl_sem = asyncio.Semaphore(8)

        async def _load_one_pl(pl: dict) -> dict:
            pl_copy = dict(pl)
            async with pl_sem:
                try:
                    owner_uid = int(pl_copy.get("user_id") or interaction.user.id)
                    pl_tracks = await self.bot.db.load_playlist(
                        owner_uid, interaction.guild_id, str(pl_copy.get("name", "")), increment_play_count=False
                    )
                    pl_copy["tracks"] = [tr.to_dict() for tr in (pl_tracks or [])]
                except Exception:
                    pl_copy["tracks"] = []
            return pl_copy

        playlists = list(await asyncio.gather(*(_load_one_pl(pl) for pl in playlists_meta)))
        bundle = {
            "guild_id": interaction.guild_id,
            "server_config": cfg.to_dict() if cfg else {},
            "playlists": playlists,
        }
        raw = await asyncio.to_thread(export_mbotpkg, bundle, passphrase=passphrase)
        file = discord.File(io.BytesIO(raw), filename=f"guild_{interaction.guild_id}.mbotpkg")
        await interaction.followup.send(
            embed=success_embed(
                "📦 Exported .mbotpkg Bundle",
                f"SHA-256 verified archive (`{len(raw)} bytes`, encrypted=`{bool(passphrase)}`).",
            ),
            file=file,
            ephemeral=True,
        )

    @djset_group.command(name="importpkg", description="6.9 Import & Verify Portable Guild Bundle (.mbotpkg)")
    async def djset_importpkg(
        self,
        interaction: discord.Interaction,
        package: discord.Attachment,
        passphrase: Optional[str] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not _is_admin(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Administrator permission required."), ephemeral=True)
            return
        from storage import import_mbotpkg
        raw = await package.read()
        ok, data, msg = await asyncio.to_thread(import_mbotpkg, raw, passphrase=passphrase)
        if not ok or not data:
            await interaction.followup.send(embed=error_embed("Import Failed", msg), ephemeral=True)
            return
        applied_cfg = False
        sc_dict = data.get("server_config") if isinstance(data, dict) else None
        if isinstance(sc_dict, dict) and sc_dict:
            from models.server_config import ServerConfig
            sc_data = dict(sc_dict)
            sc_data["guild_id"] = interaction.guild_id
            await self.bot.db.save_server_config(ServerConfig.from_dict(sc_data))
            applied_cfg = True
        imported_pls = 0
        for pl in (data.get("playlists") or []):
            if not isinstance(pl, dict) or not pl.get("name"):
                continue
            from models.track import Track
            raw_tracks = pl.get("tracks") or []
            tr_objs = [Track.from_dict(t_d) for t_d in raw_tracks if isinstance(t_d, dict) and t_d.get("url")]
            try:
                created = await self.bot.db.create_playlist(
                    user_id=interaction.user.id,
                    guild_id=interaction.guild_id,
                    name=str(pl["name"])[:100],
                    tracks=tr_objs,
                    description=str(pl.get("description") or "")[:200],
                    scope=str(pl.get("scope") or "guild"),
                    is_public=bool(pl.get("is_public", True)),
                )
                if created:
                    imported_pls += 1
            except Exception:
                pass
        await interaction.followup.send(
            embed=success_embed(
                "✅ .mbotpkg Imported",
                f"SHA-256 verified! Applied config=`{applied_cfg}` & imported `{imported_pls}`/{len(data.get('playlists', []))} playlist(s).",
            ),
            ephemeral=True,
        )

    # ── Gen 6.0 Domain 7: Graceful Drain (7.12) & Zero-Downtime Hot-Reload (7.4)

    @djset_group.command(name="drain", description="7.12 Graceful Drain & Zero-Interruption Rolling Maintenance Mode")
    @app_commands.choices(action=[
        app_commands.Choice(name="start", value="start"),
        app_commands.Choice(name="cancel", value="cancel"),
        app_commands.Choice(name="status", value="status"),
    ])
    async def djset_drain(
        self,
        interaction: discord.Interaction,
        action: str,
        reason: str = "Rolling maintenance",
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self.bot.is_owner(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Bot owner permission required."), ephemeral=True)
            return
        from core.cluster import HARuntimeHub
        ha = getattr(self.bot, "ha", None)
        if not isinstance(ha, HARuntimeHub):
            ha = HARuntimeHub(self.bot)
            self.bot.ha = ha

        if action == "start":
            st = ha.drain.start_drain(reason=reason)
            flushed = await ha.drain.flush_kahan_checkpoints()
            await interaction.followup.send(
                embed=success_embed(
                    "🛠️ Graceful Drain Enabled",
                    f"Rejecting new queue requests; allowing `{st['active_guilds']}` active guild(s) to finish naturally.\n"
                    f"Flushed `{len(flushed)}` Kahan ms checkpoint(s). Ready to exit: `{st['ready_to_exit']}`.",
                ),
                ephemeral=True,
            )
        elif action == "cancel":
            ha.drain.cancel_drain()
            await interaction.followup.send(
                embed=success_embed("▶️ Drain Cancelled", "Bot resumed accepting new queue requests."),
                ephemeral=True,
            )
        else:
            st = ha.drain.status()
            await interaction.followup.send(
                embed=info_embed(
                    "🛠️ Drain Status",
                    f"Draining: `{st['draining']}` | Active guilds: `{st['active_guilds']}` | Ready to exit (code 0): `{st['ready_to_exit']}`",
                ),
                ephemeral=True,
            )

    @djset_group.command(name="hotreload", description="7.4 Zero-Downtime Cog Hot-Reload (preserves active voice streams)")
    @app_commands.describe(extension="Cog module name (e.g. cogs.info, cogs.effects)")
    async def djset_hotreload(self, interaction: discord.Interaction, extension: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self.bot.is_owner(interaction.user):
            await interaction.followup.send(embed=error_embed("Permission Denied", "Bot owner permission required."), ephemeral=True)
            return
        from core.cluster import HARuntimeHub
        ha = getattr(self.bot, "ha", None)
        if not isinstance(ha, HARuntimeHub):
            ha = HARuntimeHub(self.bot)
            self.bot.ha = ha
        res = await ha.hotreload.reload_cog(extension.strip())
        if res.get("success"):
            await interaction.followup.send(
                embed=success_embed(
                    "⚡ Zero-Downtime Hot-Reload",
                    f"Reloaded `{res['extension']}` in `{res['elapsed_ms']} ms` — preserved `{res['preserved_voice_guilds']}` active voice connection(s).",
                ),
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                embed=error_embed("Hot-Reload Failed", res.get("error", "Unknown error")),
                ephemeral=True,
            )


async def setup(bot: "MusicBot") -> None:
    await bot.add_cog(AdminCog(bot))
