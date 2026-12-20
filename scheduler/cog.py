# -*- coding: utf-8 -*-
"""
scheduler/cog.py — Discord Slash Commands for Server Music Scheduler & Alarm Clock.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

from core.i18n import t, get_locale
from scheduler.service import MusicSchedulerService

if TYPE_CHECKING:
    from main import MusicBot

logger = logging.getLogger(__name__)


def _is_admin(user: discord.Member | discord.User) -> bool:
    if isinstance(user, discord.Member):
        return user.guild_permissions.administrator
    return False


class SchedulerCog(commands.Cog, name="Scheduler"):
    """Server Music Scheduler & Alarm Clock Cog."""

    def __init__(self, bot: "MusicBot") -> None:
        self.bot = bot
        self.service = MusicSchedulerService(bot)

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

    schedule_group = app_commands.Group(
        name="schedule",
        description="Server Music Scheduler & Alarm Clock powered by MySQL",
        default_permissions=discord.Permissions(administrator=True),
    )

    @schedule_group.command(name="add", description="Schedule music to play automatically at a specific time")
    @app_commands.describe(
        time="Alarm time in 24hr format HH:MM (e.g., 08:00 or 18:30)",
        query="Song title, artist, or direct URL to play",
        voice_channel="Voice channel for the bot to join (defaults to your current voice channel)",
        repeat="Repeat interval (daily, weekdays, weekends, or once)",
    )
    @app_commands.choices(repeat=[
        app_commands.Choice(name="Daily (Every day)", value="daily"),
        app_commands.Choice(name="Weekdays (Monday to Friday)", value="weekdays"),
        app_commands.Choice(name="Weekends (Saturday and Sunday)", value="weekends"),
        app_commands.Choice(name="Once (Play once and finish)", value="once"),
    ])
    async def schedule_add(
        self,
        interaction: discord.Interaction,
        time: str,
        query: str,
        voice_channel: Optional[discord.VoiceChannel | discord.StageChannel] = None,
        repeat: str = "daily",
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if not guild:
            await interaction.followup.send("❌ This command can only be used in a server.", ephemeral=True)
            return

        locale = await get_locale(guild.id, self.bot.db) if hasattr(self.bot, "db") else "en"
        if not _is_admin(interaction.user):
            await interaction.followup.send(f"❌ {t('error.dj_required', locale)}", ephemeral=True)
            return

        # Voice channel resolution
        target_vc = voice_channel
        if not target_vc and isinstance(interaction.user, discord.Member) and interaction.user.voice:
            target_vc = interaction.user.voice.channel

        if not target_vc:
            await interaction.followup.send(
                "❌ Please specify a `voice_channel` or join a voice channel first.",
                ephemeral=True,
            )
            return

        try:
            task = await self.service.add_task(
                guild_id=guild.id,
                voice_channel_id=target_vc.id,
                text_channel_id=interaction.channel_id or 0,
                user_id=interaction.user.id,
                time_str=time,
                query=query,
                repeat_mode=repeat,
            )
        except ValueError as err:
            await interaction.followup.send(f"❌ {err}", ephemeral=True)
            return
        except Exception as exc:
            logger.error("Failed adding schedule task: %s", exc)
            await interaction.followup.send("❌ Internal database error while creating schedule.", ephemeral=True)
            return

        locale = await get_locale(guild.id, self.bot.db) if hasattr(self.bot, "db") else "en"
        embed = discord.Embed(
            title="⏰ Scheduled Music Alarm",
            description=t("schedule.created", locale, query=task.query, time=task.scheduled_time, repeat=task.days_of_week),
            color=0x2ED573,
        )
        embed.add_field(name="🕒 Time", value=f"`{task.scheduled_time}`", inline=True)
        embed.add_field(name="🔁 Repeat", value=f"`{task.days_of_week.capitalize()}`", inline=True)
        embed.add_field(name="🔊 Voice Channel", value=f"<#{task.voice_channel_id}>", inline=True)
        embed.set_footer(text=f"Task ID #{task.id} · Stored in MySQL scheduled_tasks")

        await interaction.followup.send(embed=embed, ephemeral=True)

    @schedule_group.command(name="list", description="List all scheduled music alarms for this server")
    async def schedule_list(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if not guild:
            await interaction.followup.send("❌ Server only.", ephemeral=True)
            return

        locale = await get_locale(guild.id, self.bot.db) if hasattr(self.bot, "db") else "en"
        if not _is_admin(interaction.user):
            await interaction.followup.send(f"❌ {t('error.dj_required', locale)}", ephemeral=True)
            return
        tasks = await self.service.list_tasks(guild.id)
        if not tasks:
            await interaction.followup.send(t("schedule.empty", locale), ephemeral=True)
            return

        embed = discord.Embed(
            title=t("schedule.list_title", locale, count=len(tasks)),
            color=0x5865F2,
        )
        lines = []
        for task_item in tasks:
            status = "🟢 Active" if task_item.is_active else "⚪ Inactive"
            lines.append(
                f"**#{task_item.id}** `[{task_item.scheduled_time}]` ({task_item.days_of_week.capitalize()}) — **{task_item.query[:35]}**\n"
                f"└ Channel: <#{task_item.voice_channel_id}> · Status: {status}"
            )
        desc = "\n\n".join(lines)
        if len(desc) > 4096:
            desc = desc[:4080].rsplit("\n", 1)[0] + "\n*…truncated*"
        embed.description = desc
        embed.set_footer(text="Use /schedule remove <task_id> to delete an alarm.")

        await interaction.followup.send(embed=embed, ephemeral=True)

    @schedule_group.command(name="remove", description="Remove or delete a scheduled music alarm by ID")
    @app_commands.describe(task_id="The ID number of the scheduled task to remove")
    async def schedule_remove(self, interaction: discord.Interaction, task_id: int) -> None:
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if not guild:
            await interaction.followup.send("❌ Server only.", ephemeral=True)
            return

        locale = await get_locale(guild.id, self.bot.db) if hasattr(self.bot, "db") else "en"
        if not _is_admin(interaction.user):
            await interaction.followup.send(f"❌ {t('error.dj_required', locale)}", ephemeral=True)
            return
        ok = await self.service.delete_task(guild.id, task_id)
        if ok:
            await interaction.followup.send(t("schedule.deleted", locale, task_id=task_id), ephemeral=True)
        else:
            await interaction.followup.send(t("schedule.not_found", locale, task_id=task_id), ephemeral=True)

    # ── Gen 6.0 Feature 4.2: Time-Based Channel Curfews & Quiet Hours ────────

    @schedule_group.command(name="curfew", description="4.2 Configure Quiet Hours volume cap & DSP curfew (e.g. 23:00–07:00)")
    @app_commands.describe(
        enabled="Enable or disable Quiet Hours curfew",
        start_hour="Start hour 0–23 UTC (default: 23)",
        end_hour="End hour 0–23 UTC (default: 7)",
        max_volume_percent="Maximum volume % during curfew (10–80%, default: 35%)",
    )
    async def schedule_curfew(
        self,
        interaction: discord.Interaction,
        enabled: bool = True,
        start_hour: int = 23,
        end_hour: int = 7,
        max_volume_percent: int = 35,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if not guild:
            await interaction.followup.send("❌ Server only.", ephemeral=True)
            return
        locale = await get_locale(guild.id, self.bot.db) if hasattr(self.bot, "db") else "en"
        if not _is_admin(interaction.user):
            await interaction.followup.send(f"❌ {t('error.dj_required', locale)}", ephemeral=True)
            return

        gov = getattr(self.bot, "governance", None)
        if gov is None:
            await interaction.followup.send("❌ GovernanceHub unavailable.", ephemeral=True)
            return
        curfew = gov.get_guild(guild.id).curfew
        curfew.enabled = enabled
        curfew.start_hour = max(0, min(23, int(start_hour)))
        curfew.end_hour = max(0, min(23, int(end_hour)))
        curfew.max_volume = max(0.10, min(0.80, int(max_volume_percent) / 100.0))
        await gov.record_audit(
            guild.id, interaction.user.id, "curfew_update", "curfew",
            {"enabled": enabled, "window": f"{curfew.start_hour:02d}:00-{curfew.end_hour:02d}:00", "max_vol": curfew.max_volume},
        )
        state = f"**ENABLED** (`{curfew.start_hour:02d}:00–{curfew.end_hour:02d}:00 UTC`, max volume `{int(curfew.max_volume * 100)}%`)" if enabled else "**DISABLED**"
        await interaction.followup.send(f"🌙 Quiet Hours Curfew is now {state}.", ephemeral=True)

    # ── Gen 6.0 Domain 8: LocalFlow Visual Automation Slash Subcommands ──────

    def _get_flow_hub(self):
        from localflow import LocalFlowHub
        hub = getattr(self.bot, "localflow", None)
        if isinstance(hub, LocalFlowHub):
            return hub
        hub = LocalFlowHub(self.bot)
        self.bot.localflow = hub
        return hub

    @schedule_group.command(name="flow_list", description="8.1 List all LocalFlow automation workflows for this server")
    async def flow_list(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None:
            return
        hub = self._get_flow_hub()
        flows = hub.list_workflows(guild_id)
        if not flows:
            await interaction.followup.send("⚡ No LocalFlow workflows installed yet. Try `/schedule flow_template`!", ephemeral=True)
            return
        lines = [f"• `{bp.flow_id}` — **{bp.name}** (`v{bp.version}`, {len(bp.nodes)} nodes, enabled=`{bp.enabled}`)" for bp in flows[:15]]
        await interaction.followup.send("⚡ **LocalFlow Workflows:**\n" + "\n".join(lines), ephemeral=True)

    @schedule_group.command(name="flow_template", description="8.20 Install a zero-setup built-in LocalFlow automation template")
    @app_commands.choices(template=[
        app_commands.Choice(name="Auto-Night-Mode Curfew", value="auto_night_curfew"),
        app_commands.Choice(name="Smart BPM Energy Matcher", value="smart_bpm_energy"),
        app_commands.Choice(name="VIP Entry Theme", value="vip_entry_theme"),
        app_commands.Choice(name="Anti-AFK Queue Archiver", value="anti_afk_archiver"),
        app_commands.Choice(name="Network Self-Healer", value="network_self_healer"),
        app_commands.Choice(name="Friday Sunset Synthwave Lounge (NOAA)", value="friday_sunset_synthwave"),
    ])
    async def flow_template(self, interaction: discord.Interaction, template: str) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None:
            return
        if not _is_admin(interaction.user):
            await interaction.followup.send("❌ Administrator permission required.", ephemeral=True)
            return
        hub = self._get_flow_hub()
        bp = hub.install_template(guild_id, template)
        if bp is None:
            await interaction.followup.send(f"❌ Template `{template}` not found.", ephemeral=True)
            return
        await interaction.followup.send(
            f"✅ Installed LocalFlow template **{bp.name}** (`{bp.flow_id}`, {len(bp.nodes)} nodes).",
            ephemeral=True,
        )

    @schedule_group.command(name="flow_test", description="8.18 Dry-Run Simulator & Mock Event Injector for a LocalFlow workflow")
    async def flow_test(self, interaction: discord.Interaction, flow_id: str) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None:
            return
        hub = self._get_flow_hub()
        bp = hub.get_workflow(guild_id, flow_id)
        if bp is None:
            await interaction.followup.send(f"❌ Workflow `{flow_id}` not found.", ephemeral=True)
            return
        rec = await hub.engine.execute(bp, {"bpm": 135, "simulated": True}, dry_run=True)
        await interaction.followup.send(
            f"🧪 Dry-Run `{bp.flow_id}` → status=`{rec.status}`, steps=`{len(rec.traces)}`, duration=`{rec.duration_ms}ms`.",
            ephemeral=True,
        )

    @schedule_group.command(name="flow_verify", description="8.40 Run LocalFlow built-in offline unit test suite across all guild workflows")
    async def flow_verify(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None:
            return
        hub = self._get_flow_hub()
        flows = hub.list_workflows(guild_id)
        if not flows:
            await interaction.followup.send("ℹ️ No workflows to verify.", ephemeral=True)
            return
        passed_flows = 0
        lines = []
        for bp in flows:
            rep = await hub.engine.verify_workflow(bp)
            if rep["all_passed"]:
                passed_flows += 1
            icon = "✅" if rep["all_passed"] else "❌"
            lines.append(f"{icon} `{bp.flow_id}`: {rep['passed']}/{rep['total']} fixture(s)")
        await interaction.followup.send(
            f"🧪 **LocalFlow Verify-All ({passed_flows}/{len(flows)} passed):**\n" + "\n".join(lines[:15]),
            ephemeral=True,
        )

    @schedule_group.command(name="flow_dlq", description="8.16 View or replay Dead-Letter Queue (DLQ) failed LocalFlow runs")
    async def flow_dlq(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        hub = self._get_flow_hub()
        items = [d for d in hub.engine.dlq if d.get("guild_id") == interaction.guild_id][-10:]
        if not items:
            await interaction.followup.send("✅ LocalFlow Dead-Letter Queue is empty.", ephemeral=True)
            return
        lines = [f"• `{it['flow_id']}` failed at `{it['failed_node']}`: {it['error'][:60]}" for it in items]
        await interaction.followup.send("📮 **LocalFlow DLQ:**\n" + "\n".join(lines), ephemeral=True)

    @schedule_group.command(name="macro", description="8.22 Execute a Declarative LocalFlow Slash Macro workflow")
    async def flow_macro(self, interaction: discord.Interaction, name: str, args: str = "") -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild_id
        if guild_id is None:
            return
        hub = self._get_flow_hub()
        bp = hub.get_macro_workflow(guild_id, name)
        if bp is None:
            await interaction.followup.send(f"❌ Macro workflow `{name}` not found.", ephemeral=True)
            return
        rec = await hub.engine.execute(bp, {"args": args, "user_id": interaction.user.id})
        await interaction.followup.send(
            f"⚡ Macro **{bp.name}** finished (`{rec.status}` in `{rec.duration_ms}ms`).",
            ephemeral=True,
        )


async def setup(bot: "MusicBot") -> None:
    await bot.add_cog(SchedulerCog(bot))

