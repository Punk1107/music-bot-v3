# -*- coding: utf-8 -*-
"""
cogs/health_cog.py — Health Report (Feature 35) for Music Bot V3 (Gen 5.0 MySQL).

Displays a comprehensive system status embed showing:
  - Voice connections status
  - MySQL 8.0+ database pool & ping status
  - LRU Cache stats (metadata / thumbnail / search) — F31
  - Memory usage (RAM %) — F32
  - CPU usage
  - Reconnect / circuit-breaker status
  - Startup self-test results — F34
  - Bot uptime and active guilds

Commands:
  /health — Show full health report (Admin/DJ only)
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from core.lru_cache import combined_stats as lru_combined_stats
from core import metrics as metrics_module
from utils.embeds import error_embed

if TYPE_CHECKING:
    from main import MusicBot

logger = logging.getLogger(__name__)


def _try_psutil():
    try:
        import importlib
        return importlib.import_module("psutil")
    except ImportError:
        return None


def _uptime_str(start_time: datetime) -> str:
    delta = datetime.now(timezone.utc) - start_time
    total = int(delta.total_seconds())
    d, r  = divmod(total, 86400)
    h, r  = divmod(r, 3600)
    m, s  = divmod(r, 60)
    parts = []
    if d: parts.append(f"{d}d")
    if h: parts.append(f"{h}h")
    if m: parts.append(f"{m}m")
    parts.append(f"{s}s")
    return " ".join(parts)


def _status_icon(ok: bool) -> str:
    return "✅" if ok else "❌"


class HealthCog(commands.Cog, name="Health"):
    """Health Report commands (F35)."""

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

    async def _check_dj(self, interaction: discord.Interaction) -> bool:
        try:
            cfg = (
                await self.bot.db.get_server_config(interaction.guild_id)
                if interaction.guild_id is not None
                else None
            )
        except Exception:
            cfg = None
        user = interaction.user
        perms = getattr(user, "guild_permissions", None)
        if perms and getattr(perms, "administrator", False):
            return True
        roles = getattr(user, "roles", [])
        if cfg and cfg.dj_role_id and any(r.id == cfg.dj_role_id for r in roles):
            return True
        await interaction.followup.send(
            embed=error_embed("Permission Denied", "Only **Admins** or **DJs** can view the health report."),
            ephemeral=True,
        )
        return False

    @app_commands.command(name="health", description="Show bot health report (Admin/DJ only)")
    async def health(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_dj(interaction):
            return

        from core.i18n import get_locale_sync, t
        locale = get_locale_sync(interaction.guild_id)
        psutil = _try_psutil()
        embed  = discord.Embed(
            title       = t("health.title", locale),
            description = f"Uptime: **{_uptime_str(self.bot.start_time)}**  •  Guilds: **{len(self.bot.guilds)}**",
            color       = 0x2ED573,
            timestamp   = datetime.now(timezone.utc),
        )

        # ── Voice Connections ──────────────────────────────────────────────────
        voice_clients = [
            g.voice_client for g in self.bot.guilds
            if g.voice_client is not None and getattr(g.voice_client, "is_connected", lambda: False)()
        ]
        active_vc    = len(voice_clients)
        playing      = sum(1 for vc in voice_clients if getattr(vc, "is_playing", lambda: False)())
        embed.add_field(
            name   = "🎤  Voice",
            value  = f"**{active_vc}** connected  •  **{playing}** playing",
            inline = True,
        )

        # ── MySQL 8.0+ (live ping & pool stats) ───────────────────────────────
        try:
            db_latency = await asyncio.wait_for(self.bot.db.ping(), timeout=5.0)
            db_icon    = "✅" if db_latency < 100 else ("⚠️" if db_latency < 200 else "🔴")
            pool_detail = ""
            if hasattr(self.bot.db, "pool_stats"):
                ps = self.bot.db.pool_stats()
                bk = ps.get("backup", {})
                bk_detail = ""
                if bk.get("total_backups", 0) > 0:
                    bk_detail = f"\nBackup: `{bk.get('total_backups')}` saved (latest `{bk.get('latest_backup_mb')}MB`)"
                elif bk.get("backup_enabled"):
                    bk_detail = f"\nBackup: {t('health.backup_none', locale)}"

                if ps.get("status") == "connected":
                    pool_detail = (
                        f"\nPool: `{ps.get('used', 0)}/{ps.get('size', 0)}` active (max `{ps.get('maxsize', 25)}`, peak `{ps.get('peak_busy', 0)}`)"
                        f"\nQueries: `{ps.get('total_queries', 0)}` (avg `{ps.get('avg_query_ms', 0.0)}ms`, slow `{ps.get('slow_queries_count', 0)}`)"
                        f"{bk_detail}"
                    )
                else:
                    pool_detail = f"\nMode: `{ps.get('mode', 'sqlite_fallback')}`{bk_detail}"
            db_status  = f"{db_icon} {db_latency:.0f}ms ping{pool_detail}"
        except asyncio.TimeoutError:
            db_status = "❌ Timed out (>5s)"
        except Exception as exc:
            db_status = f"❌ Error: {str(exc)[:60]}"

        embed.add_field(name="🗄️  MySQL 8.0+",  value=db_status, inline=True)

        # ── Discord Gateway (WebSocket Latency & Resilience) ───────────────────
        gw_monitor = getattr(self.bot, "gateway_monitor", None)
        if gw_monitor:
            gw_stats = gw_monitor.stats()
            quality = gw_stats["quality"].lower()
            quality_badge = t(f"health.gateway_{quality}", locale)
            gw_details = t(
                "health.gateway_details",
                locale,
                current=gw_stats["current_ms"],
                avg=gw_stats["avg_ms"],
                jitter=gw_stats["jitter_ms"],
                resumes=gw_stats["resumes"],
                reconnects=gw_stats["connects"],
            )
            embed.add_field(
                name   = f"📡  {t('health.gateway', locale)} ({quality_badge})",
                value  = gw_details,
                inline = False,
            )

        # ── Memory (psutil with stdlib /proc fallback) ────────────────────────
        try:
            import config as _cfg
            _light = float(getattr(_cfg, "MEMORY_PRESSURE_MB_LIGHT", 400))
            _agg   = float(getattr(_cfg, "MEMORY_PRESSURE_MB_AGGRESSIVE", 900))
        except Exception:
            _light, _agg = 400.0, 900.0

        if psutil:
            import os as _os
            vm          = psutil.virtual_memory()
            sys_ram_pct = vm.percent
            sys_ram_used = vm.used  // (1024 * 1024)
            sys_ram_tot  = vm.total // (1024 * 1024)

            try:
                proc    = psutil.Process(_os.getpid())
                rss_mb  = proc.memory_info().rss / (1024 * 1024)
                bot_icon = "✅" if rss_mb < _light else ("⚠️" if rss_mb < _agg else "🔴")
                bot_mem_str = f"{bot_icon} **{rss_mb:.0f} MiB** (bot process RSS)"
            except Exception:
                bot_mem_str = "⚠️ process RSS unavailable"

            sys_icon = "✅" if sys_ram_pct < 70 else ("⚠️" if sys_ram_pct < 90 else "🔴")
            embed.add_field(
                name  = "🧠  Memory",
                value = (
                    f"{bot_mem_str}\n"
                    f"{sys_icon} System: **{sys_ram_pct:.1f}%** ({sys_ram_used}MB / {sys_ram_tot}MB) — diagnostic"
                ),
                inline = False,
            )
        else:
            from core.stability import read_process_memory_mb, read_system_memory_info
            rss_mb, _ = read_process_memory_mb(prefer_psutil=False)
            sys_mem = read_system_memory_info(prefer_psutil=False)
            if rss_mb > 0.0 or sys_mem:
                lines_mem: list[str] = []
                if rss_mb > 0.0:
                    bot_icon = "✅" if rss_mb < _light else ("⚠️" if rss_mb < _agg else "🔴")
                    lines_mem.append(f"{bot_icon} **{rss_mb:.0f} MiB** (bot process RSS)")
                if sys_mem:
                    sys_ram_pct = sys_mem["percent"]
                    sys_icon = "✅" if sys_ram_pct < 70 else ("⚠️" if sys_ram_pct < 90 else "🔴")
                    lines_mem.append(
                        f"{sys_icon} System: **{sys_ram_pct:.1f}%** "
                        f"({int(sys_mem['used_mb'])}MB / {int(sys_mem['total_mb'])}MB)"
                    )
                embed.add_field(name="🧠  Memory", value="\n".join(lines_mem), inline=False)
            else:
                embed.add_field(name="🧠  Memory", value="ℹ️ N/A (stdlib mode)", inline=True)

        # ── CPU ───────────────────────────────────────────────────────────────
        if psutil:
            cpu_pct  = psutil.cpu_percent(interval=None)
            cpu_icon = "✅" if cpu_pct < 60 else ("⚠️" if cpu_pct < 85 else "🔴")
            embed.add_field(name="⚙️  CPU", value=f"{cpu_icon} **{cpu_pct:.1f}%**", inline=True)
        else:
            cpu_str = "ℹ️ N/A (stdlib mode)"
            try:
                import os as _os
                if hasattr(_os, "getloadavg"):
                    l1, l5, _ = _os.getloadavg()
                    cpu_str = f"✅ Load **{l1:.2f}** / {l5:.2f}"
            except OSError:
                pass
            embed.add_field(name="⚙️  CPU", value=cpu_str, inline=True)

        # ── LRU Cache Stats ───────────────────────────────────────────────────
        try:
            cache_data = await lru_combined_stats()
            cache_lines = []
            for name, s in cache_data.items():
                hit_rate = f"{s['hit_rate']*100:.0f}%"
                cache_lines.append(
                    f"**{name.title()}**: {s['size']}/{s['max_size']} entries  •  hit rate {hit_rate}"
                )
            cache_text = "\n".join(cache_lines) if cache_lines else "—"
        except Exception:
            cache_text = "❌ Error reading cache stats"

        embed.add_field(
            name   = "📦  LRU Caches",
            value  = cache_text,
            inline = False,
        )

        # ── Circuit Breakers ──────────────────────────────────────────────────
        yt_cb = self.bot.yt_breaker
        sp_cb = self.bot.sp_breaker
        yt_icon = "✅" if not yt_cb.is_open else "🔴"
        sp_icon = "✅" if not sp_cb.is_open else "🔴"
        embed.add_field(
            name  = "🔌  Circuit Breakers",
            value = (
                f"{yt_icon} YouTube: **{'OPEN (degraded)' if yt_cb.is_open else 'Closed'}**  "
                f"  {sp_icon} Spotify: **{'OPEN' if sp_cb.is_open else 'Closed'}**"
            ),
            inline = False,
        )

        # ── Startup Self-Test Results (F34) ───────────────────────────────────
        report = getattr(self.bot, "self_test_report", None)
        if report:
            lines = []
            for chk in report.checks:
                icon   = "✅" if chk.ok else "❌"
                detail = f" — {chk.detail[:60]}" if chk.detail else ""
                lat    = f" ({chk.latency*1000:.0f}ms)" if chk.latency else ""
                lines.append(f"{icon} **{chk.name}**{detail}{lat}")
            st_text = "\n".join(lines)
            st_text += f"\n*Ran {report.total_secs:.1f}s after startup*"
        else:
            st_text = "⏳ Self-test not yet complete"

        embed.add_field(
            name   = "🔍  Startup Self-Test",
            value  = st_text,
            inline = False,
        )

        embed.set_footer(text="Music Bot V3  •  /health")

        # ── Runtime Metrics Snapshot ──────────────────────────────────────────────────
        snap = metrics_module.get_latest_snapshot()
        if snap:
            ws_icon = "✅" if snap.ws_latency_ms < 150 else ("⚠️" if snap.ws_latency_ms < 300 else "🔴")
            metrics_val = (
                f"**Guilds:** {snap.guild_count}  •  "
                f"**Players:** {snap.active_players} active / {snap.voice_connections} in VC\n"
                f"**Queue:** {snap.total_queue_length} tracks total  •  "
                f"**Tasks:** {snap.asyncio_task_count}\n"
                f"{ws_icon} **WebSocket:** {snap.ws_latency_ms:.0f}ms  •  "
                f"**Last snapshot:** {snap.timestamp_iso()}"
            )
        else:
            metrics_val = "⏳ No snapshot yet (runs every 5 min)"

        embed.add_field(
            name   = "📊  Runtime Metrics",
            value  = metrics_val,
            inline = False,
        )

        # Gen 6.0 Domain 9: 9.1 Kalman Predicted Latency + 9.13 Erlang-C Capacity Forecast
        gw = getattr(self.bot, "gateway_monitor", None)
        if gw is not None and hasattr(gw, "predicted_latency_ms"):
            from core.math_engine import erlang_c_metrics
            active_n = len(getattr(self.bot, "_players", {}) or {})
            erl = erlang_c_metrics(arrival_rate_lam=max(0.1, active_n * 0.2), service_rate_mu=2.0, servers_c=4)
            embed.add_field(
                name="🧮  Math Core Forecast (Kalman & Erlang-C)",
                value=(
                    f"Kalman 5-step WS forecast: `{gw.predicted_latency_ms:.1f}ms` (drift `{gw.latency_drift_ms:+.2f}ms`)\n"
                    f"Erlang-C saturation ρ=`{erl['rho']:.2f}` · P(wait)=`{erl['p_wait']*100:.1f}%` · E[Wq]=`{erl['expected_wait_sec']*1000:.1f}ms`"
                ),
                inline=False,
            )

        # ── Memory Trend ────────────────────────────────────────────────────────────
        mem_detector = getattr(self.bot, "mem_leak_detector", None)
        if mem_detector and mem_detector.latest:
            latest  = mem_detector.latest
            history = mem_detector.history
            if len(history) >= 2:
                oldest      = history[0]
                rss_delta   = latest.rss_mb - oldest.rss_mb
                elapsed_min = (latest.ts - oldest.ts) / 60.0
                trend_icon  = "🔴" if rss_delta > 50 else ("⚠️" if rss_delta > 20 else "✅")
                trend_text  = (
                    f"{trend_icon} RSS **{latest.rss_mb:.0f}MiB**  "
                    f"(Δ{rss_delta:+.1f}MiB over {elapsed_min:.0f}min)\n"
                    f"Threads: **{latest.thread_count}**  •  "
                    f"asyncio tasks: **{latest.task_count}**  •  "
                    f"GC objects: **{latest.gc_objects:,}**"
                )
            else:
                trend_text = f"✅ RSS **{latest.rss_mb:.0f}MiB**  (only 1 snapshot so far)"
        else:
            trend_text = "⏳ No memory snapshots yet (runs every 30 min)"

        embed.add_field(
            name   = "🧠  Memory Trend (30-min window)",
            value  = trend_text,
            inline = False,
        )

        # ── Dead Task Watchdog ────────────────────────────────────────────────────────
        watchdog = getattr(self.bot, "task_watchdog", None)
        if watchdog:
            watched_tasks = getattr(watchdog, "_tasks", [])
            wt_lines = []
            for wt in watched_tasks:
                icon   = "✅" if wt.loop.is_running() else "🔴"
                rcount = f"  (restarted {wt.restart_count}×)" if wt.restart_count else ""
                wt_lines.append(f"{icon} **{wt.name}**{rcount}")
            wd_text = "\n".join(wt_lines) if wt_lines else "—"
        else:
            wd_text = "⏳ Watchdog not initialised"

        embed.add_field(
            name   = "🐕  Dead Task Watchdog",
            value  = wd_text,
            inline = False,
        )

        embed.set_footer(text="Music Bot V3  •  /health")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="cacheinfo", description="Show detailed LRU cache statistics (Admin/DJ)")
    async def cacheinfo(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._check_dj(interaction):
            return

        try:
            data = await lru_combined_stats()
        except Exception as exc:
            await interaction.followup.send(
                embed=error_embed("Cache Error", str(exc)), ephemeral=True
            )
            return

        embed = discord.Embed(title="📦  LRU Cache Statistics", color=0x70A1FF)
        for name, s in data.items():
            hit_rate = f"{s['hit_rate']*100:.1f}%"
            embed.add_field(
                name  = f"**{name.title()}** Cache",
                value = (
                    f"Size: `{s['size']}/{s['max_size']}`  TTL: `{int(s['ttl'])}s`\n"
                    f"Hits: `{s['hits']}`  Misses: `{s['misses']}`  Rate: `{hit_rate}`\n"
                    f"Sets: `{s['sets']}`  Evictions: `{s['evictions']}`"
                ),
                inline = False,
            )
        embed.set_footer(text="Use /health for full system status")
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: "MusicBot") -> None:
    await bot.add_cog(HealthCog(bot))
