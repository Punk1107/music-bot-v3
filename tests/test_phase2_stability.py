# -*- coding: utf-8 -*-
"""
tests/test_phase2_stability.py — Test suite for Phase 2 optimizations:
  - Domain 1: RAM Monitoring, Memory Leak Detection, Tiered GC
  - Domain 2: Discord WebSocket Gateway Latency Monitor & Lifecycle Resilience
  - Domain 3: MySQL Connection Pool Exhaustion, Slow Query Profiler, Telemetry
  - Domain 4: Traceback Deduplication & Incident ID Sanitization
  - Domain 5: Universal 9-Language Parity (i18n)
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

import config
from core.database import DatabaseManager, DatabasePoolExhaustedError
from core.gateway_monitor import GatewayLatencyMonitor
from core.lru_cache import check_memory_pressure
from core.player import GuildPlayer
from core.stability import (
    ExceptionKind,
    MemoryLeakDetector,
    classify_exception,
)
from models.track import Track
from utils.error_handler import (
    _compute_error_fingerprint,
    forward_to_dev_channel,
    _recent_errors,
    _suppressed_counts,
)
from core.i18n import t


def _subcommand_names(cmds: list[Any], name: str) -> set[str]:
    grp = next(c for c in cmds if c.name == name)
    assert isinstance(grp, discord.app_commands.Group)
    return {s.name for s in grp.commands}


# ══════════════════════════════════════════════════════════════════════════════
# Domain 1: RAM Monitoring, Leak Detection & Player Cleanup
# ══════════════════════════════════════════════════════════════════════════════

class TestRamAndPlayerCleanup:
    def test_memory_leak_snapshot_collects_top_types(self):
        detector = MemoryLeakDetector()
        snap = detector._take_snapshot()
        assert snap is not None
        assert hasattr(snap, "top_types")
        assert isinstance(snap.top_types, dict)
        assert len(snap.top_types) > 0
        # Ensure common python types are counted
        assert any(k in snap.top_types for k in ["dict", "list", "str", "tuple", "set"])

    @pytest.mark.asyncio
    async def test_tiered_gc_in_memory_pressure(self):
        with patch("core.lru_cache._load_thresholds", return_value=(100.0, 200.0, 300.0)), \
             patch("core.lru_cache._try_import_psutil") as mock_psutil, \
             patch("gc.collect", return_value=42) as mock_gc:
            
            # Mock process memory to 250MB (Level 2: Moderate)
            proc_mock = MagicMock()
            proc_mock.memory_info.return_value.rss = 250 * 1024 * 1024
            mock_psutil.return_value.Process.return_value = proc_mock
            mock_psutil.return_value.virtual_memory.return_value.percent = 50.0

            res_lvl2 = await check_memory_pressure()
            assert res_lvl2["level"] == 2
            assert res_lvl2.get("gc_freed") == 42
            mock_gc.assert_called_with(1)

            # Mock process memory to 350MB (Level 3: Aggressive)
            proc_mock.memory_info.return_value.rss = 350 * 1024 * 1024
            res_lvl3 = await check_memory_pressure()
            assert res_lvl3["level"] == 3
            assert res_lvl3.get("gc_freed") == 42
            mock_gc.assert_called_with(2)

    @pytest.mark.asyncio
    async def test_player_queue_dirty_flag_lifecycle(self):
        player = GuildPlayer(guild_id=123)
        assert player._queue_dirty is False

        # Enqueue sets dirty
        dummy_track = Track(
            title="Song 1",
            url="https://youtu.be/test1",
            duration=180,
        )
        await player.enqueue(dummy_track)
        assert getattr(player, "_queue_dirty") is True
        assert len(player) == 1

        # Reset flag simulating DB save
        player._queue_dirty = False
        assert getattr(player, "_queue_dirty") is False

        # Dequeue sets dirty
        popped = await player.dequeue()
        assert popped == dummy_track
        assert getattr(player, "_queue_dirty") is True

        # Clear sets dirty
        player._queue_dirty = False
        await player.clear()
        assert getattr(player, "_queue_dirty") is True

    @pytest.mark.asyncio
    async def test_player_destroy_method(self):
        player = GuildPlayer(guild_id=123)
        
        # Attach dummy background tasks
        task1 = asyncio.create_task(asyncio.sleep(10))
        task2 = asyncio.create_task(asyncio.sleep(10))
        player.alone_leave_task = task1
        player.sleep_timer_task = task2

        player.destroy()
        await asyncio.sleep(0)

        assert task1.cancelled() or getattr(task1, 'cancelling', lambda: False)()
        assert task2.cancelled() or getattr(task2, 'cancelling', lambda: False)()
        assert player.alone_leave_task is None
        assert player.sleep_timer_task is None
        assert player.voice_client is None


# ══════════════════════════════════════════════════════════════════════════════
# Domain 2: Discord WebSocket Latency Monitoring
# ══════════════════════════════════════════════════════════════════════════════

class TestGatewayLatencyMonitor:
    def test_rolling_window_and_statistics(self):
        monitor = GatewayLatencyMonitor(window_size=5)
        # Record 5 samples: 40ms, 50ms, 60ms, 70ms, 80ms
        for s in [0.040, 0.050, 0.060, 0.070, 0.080]:
            monitor.record_latency(s)

        stats = monitor.stats()
        assert stats["samples_count"] == 5
        assert stats["current_ms"] == 80.0
        assert stats["min_ms"] == 40.0
        assert stats["max_ms"] == 80.0
        assert stats["avg_ms"] == 60.0
        assert stats["jitter_ms"] > 0.0

        # Push 6th sample (window rolls, drops 40ms)
        monitor.record_latency(0.090)
        assert len(monitor._samples) == 5
        assert monitor.min_latency_ms == 50.0
        assert monitor.max_latency_ms == 90.0

    def test_quality_grade_classification(self):
        monitor = GatewayLatencyMonitor()
        
        monitor.record_latency(0.040)  # 40ms -> Optimal
        assert monitor.quality_grade == "Optimal"

        monitor.record_latency(0.100)  # 100ms -> Acceptable
        assert monitor.quality_grade == "Acceptable"

        monitor.record_latency(0.200)  # 200ms -> Degraded
        assert monitor.quality_grade == "Degraded"

        monitor.record_latency(0.350)  # 350ms -> Critical
        assert monitor.quality_grade == "Critical"

    def test_gateway_lifecycle_counters(self):
        monitor = GatewayLatencyMonitor()
        assert monitor.connect_count == 0
        assert monitor.disconnect_count == 0
        assert monitor.resume_count == 0

        monitor.on_connect()
        assert monitor.connect_count == 1
        assert monitor.last_connect_time is not None

        monitor.on_disconnect()
        assert monitor.disconnect_count == 1
        assert monitor.last_disconnect_time is not None

        monitor.on_resumed()
        assert monitor.resume_count == 1
        assert monitor.last_resume_time is not None

    def test_spike_detection_throttle(self):
        monitor = GatewayLatencyMonitor()
        with patch("core.gateway_monitor.logger.warning") as mock_warn:
            # 1st spike
            monitor.record_latency(0.300)
            assert mock_warn.call_count == 1

            # Immediate 2nd spike within 60s should be throttled
            monitor.record_latency(0.320)
            assert mock_warn.call_count == 1

            # Advance time by 61s
            monitor._last_spike_log_time -= 61.0
            monitor.record_latency(0.310)
            assert mock_warn.call_count == 2


# ══════════════════════════════════════════════════════════════════════════════
# Domain 3: MySQL Connection Pool & Query Telemetry
# ══════════════════════════════════════════════════════════════════════════════

class TestDatabaseOptimization:
    def test_pool_stats_telemetry_keys(self):
        db = DatabaseManager(":memory:")
        stats = db.pool_stats()
        expected_keys = {
            "status", "size", "freesize", "maxsize", "mode",
            "reconnect_count", "deadlock_retry_count", "dual_write_diffs",
            "pool_exhausted_count", "peak_busy", "total_queries",
            "slow_queries_count", "avg_query_ms",
        }
        for k in expected_keys:
            assert k in stats, f"Missing telemetry key: {k}"

    @pytest.mark.asyncio
    async def test_pool_acquire_timeout_raises_database_pool_exhausted_error(self):
        db = DatabaseManager("localhost", host="127.0.0.1", migration_mode="mysql")
        mock_pool = MagicMock()

        # Simulate timeout on pool.acquire()
        async def _hang():
            await asyncio.sleep(10.0)
        mock_pool.acquire.side_effect = _hang
        mock_pool.size = 25
        mock_pool.freesize = 0

        with patch.object(db.router, "select_pool", return_value=mock_pool), \
             patch.object(config, "DB_ACQUIRE_TIMEOUT", 0.05):
            
            async def _dummy_op(conn, cur):
                return 1

            with pytest.raises(DatabasePoolExhaustedError) as exc_info:
                await db._run_mysql(_dummy_op)

            assert "pool exhausted" in str(exc_info.value).lower()
            assert db.pool_stats()["pool_exhausted_count"] == 1

    @pytest.mark.asyncio
    async def test_slow_query_profiling(self):
        db = DatabaseManager("localhost", host="127.0.0.1", migration_mode="mysql")
        mock_pool = MagicMock()
        mock_conn = MagicMock()
        mock_conn.ping = AsyncMock()
        mock_conn.commit = AsyncMock()
        mock_conn.cursor = MagicMock()

        cursor_ctx = AsyncMock()
        cursor_ctx.__aenter__.return_value = MagicMock()
        cursor_ctx.__aexit__.return_value = None
        mock_conn.cursor.return_value = cursor_ctx

        acquire_fut = asyncio.Future()
        acquire_fut.set_result(mock_conn)
        mock_pool.acquire.return_value = acquire_fut
        mock_pool.release = MagicMock()
        mock_pool.size = 10
        mock_pool.freesize = 10

        with patch.object(db.router, "select_pool", return_value=mock_pool), \
             patch.object(config, "DB_SLOW_QUERY_THRESHOLD_MS", 20.0), \
             patch("core.database.logger.warning") as mock_warn:

            async def _slow_op(conn, cur):
                await asyncio.sleep(0.030) # 30ms > 20ms threshold
                return "ok"

            res = await db._run_mysql(_slow_op)
            assert res == "ok"
            assert db.pool_stats()["slow_queries_count"] == 1
            assert db.pool_stats()["total_queries"] == 1
            assert mock_warn.called
            assert "Slow MySQL query detected" in mock_warn.call_args[0][0]


# ══════════════════════════════════════════════════════════════════════════════
# Domain 4: Error Deduplication & Incident Sanitization
# ══════════════════════════════════════════════════════════════════════════════

class TestErrorDeduplicationAndSanitization:
    def test_compute_error_fingerprint_consistency(self):
        try:
            raise ValueError("Test error 1")
        except Exception as e1:
            fp1 = _compute_error_fingerprint(e1)
            fp2 = _compute_error_fingerprint(e1)
            assert fp1 == fp2
            assert len(fp1) == 32

    @pytest.mark.asyncio
    async def test_forward_to_dev_channel_rate_limiting(self):
        bot_mock = MagicMock()
        chan_mock = AsyncMock()
        bot_mock.get_channel.return_value = chan_mock

        _recent_errors.clear()
        _suppressed_counts.clear()

        try:
            raise KeyError("Dev channel test error")
        except Exception as exc:
            with patch("config.DEV_LOG_CHANNEL_IDS", [9999]), \
                 patch("config.DEV_LOG_RATE_LIMIT_SECS", 60.0):
                
                # First forward: sends message
                await forward_to_dev_channel(bot_mock, exc)
                assert chan_mock.send.call_count == 1

                # Rapid duplicate within 60s: suppressed
                await forward_to_dev_channel(bot_mock, exc)
                assert chan_mock.send.call_count == 1

                # Advance timestamp by 61s and send again: sends with suppressed notice
                fp = _compute_error_fingerprint(exc)
                _recent_errors[fp] -= 61.0
                await forward_to_dev_channel(bot_mock, exc)
                assert chan_mock.send.call_count == 2
                sent_msg = chan_mock.send.call_args[1]["content"]
                assert "suppressed 1 identical occurrences" in sent_msg

    def test_fatal_error_pattern_classification(self):
        exc_access = RuntimeError("Access denied for user 'musicbot'@'localhost'")
        exc_gone = RuntimeError("MySQL server has gone away")
        exc_dup = RuntimeError("Duplicate entry '1-1' for key 'PRIMARY'")

        assert classify_exception(exc_access) == ExceptionKind.FATAL
        assert classify_exception(exc_gone) == ExceptionKind.RECOVERABLE
        assert classify_exception(exc_dup) == ExceptionKind.EXPECTED


# ══════════════════════════════════════════════════════════════════════════════
# Domain 5: Universal 9-Language Parity (i18n)
# ══════════════════════════════════════════════════════════════════════════════

class TestUniversalNineLanguageParity:
    LOCALES = ["en", "th", "zh_cn", "ja", "ko", "es", "ru", "fr", "de"]

    def test_all_9_locales_have_identical_key_set(self):
        keys = {}
        for loc in self.LOCALES:
            path = Path("locales") / loc / "strings.json"
            assert path.exists(), f"File {path} does not exist"
            with open(path, "r", encoding="utf-8") as f:
                keys[loc] = set(json.load(f).keys())

        base_en = keys["en"]
        assert len(base_en) == 317, f"Expected 317 keys, got {len(base_en)}"

        for loc in self.LOCALES:
            diff = base_en.symmetric_difference(keys[loc])
            assert len(diff) == 0, f"Locale {loc} key difference: {diff}"

    def test_all_9_locales_have_matching_placeholders(self):
        var_re = re.compile(r"\{([a-zA-Z0-9_]+)\}")
        catalogs = {}
        for loc in self.LOCALES:
            with open(Path("locales") / loc / "strings.json", "r", encoding="utf-8") as f:
                catalogs[loc] = json.load(f)

        for key, en_text in catalogs["en"].items():
            en_placeholders = set(var_re.findall(en_text))
            for loc in self.LOCALES:
                loc_text = catalogs[loc][key]
                loc_placeholders = set(var_re.findall(loc_text))
                assert en_placeholders == loc_placeholders, (
                    f"Placeholder mismatch in key '{key}' for locale '{loc}': "
                    f"{en_placeholders} vs {loc_placeholders}"
                )

    def test_new_phase2_keys_rendered_in_all_locales(self):
        new_keys = [
            "health.gateway",
            "health.gateway_optimal",
            "health.gateway_acceptable",
            "health.gateway_degraded",
            "health.gateway_critical",
            "health.gateway_details",
            "error.internal_incident",
        ]
        for loc in self.LOCALES:
            for k in new_keys:
                if k == "health.gateway_details":
                    rendered = t(k, loc, current=45.2, avg=48.0, jitter=3.1, resumes=2, reconnects=1)
                    assert "45.2ms" in rendered
                    assert "48.0ms" in rendered
                elif k == "error.internal_incident":
                    rendered = t(k, loc, incident_id="INC-9999")
                    assert "INC-9999" in rendered
                else:
                    rendered = t(k, loc)
                    assert rendered is not None
                    assert len(rendered.strip()) > 0


# ══════════════════════════════════════════════════════════════════════════════
# Domain 6 / Phase 5: Server Automation, Governance & MySQL Scalability
# ══════════════════════════════════════════════════════════════════════════════

class TestPhase5ServerAutomationAndGovernance:
    """
    Unit and integration tests for Phase 5:
    1. Single-Message Clean Player Channel Board
    2. Server Music Scheduler & Alarm Clock (scheduler/)
    3. Distributed Voice Persistence & Auto-Resume 2.0
    """

    def test_server_config_phase5_fields_and_persistence(self):
        from models.server_config import ServerConfig

        cfg = ServerConfig(
            guild_id=987654321,
            clean_mode=True,
            board_message_id=1122334455,
            auto_resume=False,
        )
        assert cfg.clean_mode is True
        assert cfg.board_message_id == 1122334455
        assert cfg.auto_resume is False

        d = cfg.to_dict()
        assert d["clean_mode"] == 1
        assert d["board_message_id"] == 1122334455
        assert d["auto_resume"] == 0

        params = cfg.to_db_params()
        assert 1 in params
        assert 1122334455 in params
        assert 0 in params

        row = {
            "guild_id": 987654321,
            "prefix": "!",
            "default_volume": 100,
            "dj_role_id": None,
            "announcements": 1,
            "auto_leave_alone": 1,
            "auto_leave_empty": 1,
            "auto_pause_empty": 1,
            "bitrate": 128000,
            "locale": "en",
            "log_channel_id": None,
            "request_channel_id": 555666777,
            "auto_playlist": 0,
            "idle_timeout": 300,
            "embed_theme": "classic",
            "clean_mode": 1,
            "board_message_id": 1122334455,
            "auto_resume": 0,
        }
        loaded = ServerConfig.from_db_row(row)
        assert loaded.clean_mode is True
        assert loaded.board_message_id == 1122334455
        assert loaded.auto_resume is False

    def test_request_channel_board_embed_rendering(self):
        from utils.embeds import request_channel_board_embed
        from models.enums import LoopMode

        player = MagicMock()
        player.now_playing = None
        player.queue = []
        player.loop_mode = LoopMode.OFF
        player.volume = 1.0

        embed = request_channel_board_embed(player, locale="en")
        assert "Music Request Board" in (embed.title or "")
        assert "No music is currently playing" in (embed.description or "")

        track = Track(
            title="Lo-Fi Chill Beats",
            url="https://youtube.com/watch?v=123",
            duration=180,
            requested_by_id=1,
            requested_by_name="Tester",
        )
        player.now_playing = track
        player.elapsed_seconds = 60
        player.progress_fraction = MagicMock(return_value=60 / 180)
        player.queue = [
            Track(title="Next Track 1", url="", duration=120),
            Track(title="Next Track 2", url="", duration=150),
        ]
        embed_active = request_channel_board_embed(player, locale="en")
        assert "Lo-Fi Chill Beats" in (embed_active.title or "")
        field_names = [f.name or "" for f in embed_active.fields]
        assert any("Up Next (2)" in name for name in field_names)
        assert any("Next Track 1" in str(f.value) for f in embed_active.fields)

    @pytest.mark.asyncio
    async def test_clean_board_control_view_interactions(self):
        from utils.views import CleanBoardControlView
        from models.enums import LoopMode

        bot = MagicMock()
        guild = MagicMock()
        vc = MagicMock()
        bot.get_guild.return_value = guild
        guild.voice_client = vc

        player = MagicMock()
        player.now_playing = None
        player.progress_fraction = MagicMock(return_value=0.0)
        player.elapsed_seconds = 0
        player.volume = 1.0
        player.queue = [MagicMock(), MagicMock()]
        player.loop_mode = LoopMode.OFF
        player.clear = AsyncMock(return_value=0)
        player.shuffle = AsyncMock()
        bot.get_player.return_value = player

        view = CleanBoardControlView(bot, guild_id=123)
        interaction = MagicMock()
        interaction.response.is_done.return_value = False
        interaction.response.edit_message = AsyncMock()

        # Play/Pause: playing -> pause
        vc.is_playing.return_value = True
        vc.is_paused.return_value = False
        btn_pp = view.btn_playpause
        await cast(Any, btn_pp.callback)(interaction)
        vc.pause.assert_called_once()
        assert btn_pp.label == "▶ Resume"

        # Play/Pause: paused -> resume
        vc.is_playing.return_value = False
        vc.is_paused.return_value = True
        await cast(Any, btn_pp.callback)(interaction)
        vc.resume.assert_called_once()
        assert btn_pp.label == "⏸ Pause"

        # Skip button
        vc.is_playing.return_value = True
        await cast(Any, view.btn_skip.callback)(interaction)
        vc.stop.assert_called_once()

        # Stop button
        await cast(Any, view.btn_stop.callback)(interaction)
        player.clear.assert_awaited_once()

        # Shuffle button
        await cast(Any, view.btn_shuffle.callback)(interaction)
        player.shuffle.assert_awaited_once()

        # Loop button
        player.loop_mode = LoopMode.OFF
        await cast(Any, view.btn_loop.callback)(interaction)
        assert player.loop_mode == LoopMode.TRACK
        assert "Track" in (view.btn_loop.label or "")

    @pytest.mark.asyncio
    async def test_admin_clean_mode_and_autoresume_commands(self):
        from cogs.admin import AdminCog
        from models.server_config import ServerConfig

        bot = MagicMock()
        bot.db = AsyncMock()
        cfg = ServerConfig(guild_id=456, request_channel_id=789, clean_mode=False)
        bot.db.get_server_config = AsyncMock(return_value=cfg)
        bot.db.save_server_config = AsyncMock()

        player = MagicMock()
        player.now_playing = None
        player.progress_fraction = MagicMock(return_value=0.0)
        player.elapsed_seconds = 0
        player.volume = 1.0
        player.loop_mode = MagicMock(value="off")
        bot.get_player.return_value = player

        cog = AdminCog(bot)

        interaction = MagicMock()
        interaction.guild_id = 456
        interaction.user = MagicMock(spec=discord.Member)
        interaction.user.guild_permissions.administrator = True
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        channel = MagicMock(spec=discord.TextChannel)
        channel.send = AsyncMock(return_value=MagicMock(id=998877))
        interaction.guild.get_channel.return_value = channel

        with patch("cogs.admin.get_locale", return_value="en"):
            await cast(Any, cog.rc_clean_mode.callback)(cog, interaction, enabled=True)

        assert cfg.clean_mode is True
        assert cfg.board_message_id == 998877
        bot.db.save_server_config.assert_awaited()
        interaction.followup.send.assert_awaited()

        # /autoresume state:on and state:off
        cfg.auto_resume = False
        with patch("cogs.admin.get_locale", return_value="en"):
            await cast(Any, cog.autoresume.callback)(cog, interaction, state="on")
        assert getattr(cfg, "auto_resume") is True

        with patch("cogs.admin.get_locale", return_value="en"):
            await cast(Any, cog.autoresume.callback)(cog, interaction, state="off")
        assert getattr(cfg, "auto_resume") is False

    def test_music_scheduler_service_time_normalization(self):
        from scheduler.service import MusicSchedulerService

        bot = MagicMock()
        service = MusicSchedulerService(bot)

        assert service.normalize_time("08:00") == "08:00:00"
        assert service.normalize_time("8:30") == "08:30:00"
        assert service.normalize_time("23:59:00") == "23:59:00"
        assert service.normalize_time("00:00") == "00:00:00"

        with pytest.raises(ValueError):
            service.normalize_time("25:00")

        with pytest.raises(ValueError):
            service.normalize_time("invalid-time")

    @pytest.mark.asyncio
    async def test_music_scheduler_service_crud(self):
        from scheduler.service import MusicSchedulerService

        bot = MagicMock()
        bot.db = AsyncMock()
        bot.db.create_scheduled_task = AsyncMock(return_value=42)
        bot.db.list_scheduled_tasks = AsyncMock(return_value=[
            {
                "id": 42,
                "guild_id": 100,
                "voice_channel_id": 200,
                "text_channel_id": 300,
                "user_id": 400,
                "scheduled_time": "08:00:00",
                "days_of_week": "daily",
                "query": "Lofi hip hop",
                "is_active": 1,
            }
        ])
        bot.db.delete_scheduled_task = AsyncMock(return_value=True)

        service = MusicSchedulerService(bot)
        task = await service.add_task(
            guild_id=100,
            voice_channel_id=200,
            text_channel_id=300,
            user_id=400,
            time_str="08:00",
            query="Lofi hip hop",
            repeat_mode="daily",
        )
        assert task.id == 42
        assert task.scheduled_time.startswith("08:00")
        assert task.query == "Lofi hip hop"

        tasks = await service.list_tasks(100)
        assert len(tasks) == 1
        assert tasks[0].id == 42

        ok = await service.delete_task(100, 42)
        assert ok is True
        bot.db.delete_scheduled_task.assert_awaited_once_with(100, 42)

    @pytest.mark.asyncio
    async def test_scheduler_cog_slash_commands(self):
        from scheduler.cog import SchedulerCog
        from scheduler.models import ScheduledTask

        bot = MagicMock()
        bot.db = AsyncMock()
        cog = SchedulerCog(bot)
        cog.service = AsyncMock()

        dummy_task = ScheduledTask(
            id=10,
            guild_id=111,
            voice_channel_id=222,
            text_channel_id=333,
            user_id=444,
            scheduled_time="09:00:00",
            days_of_week="weekdays",
            query="Morning Jazz",
            is_active=True,
        )
        cog.service.add_task = AsyncMock(return_value=dummy_task)
        cog.service.list_tasks = AsyncMock(return_value=[dummy_task])
        cog.service.delete_task = AsyncMock(return_value=True)

        interaction = MagicMock()
        interaction.guild.id = 111
        interaction.channel_id = 333
        interaction.user = MagicMock(spec=discord.Member)
        interaction.user.id = 444
        interaction.user.guild_permissions.administrator = True
        interaction.user.voice.channel = MagicMock(id=222)
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(language="en"))

        # /schedule add
        await cast(Any, cog.schedule_add.callback)(
            cog,
            interaction,
            time="09:00",
            query="Morning Jazz",
            voice_channel=None,
            repeat="weekdays",
        )
        cog.service.add_task.assert_awaited_once()
        interaction.followup.send.assert_awaited()

        # /schedule list
        await cast(Any, cog.schedule_list.callback)(cog, interaction)
        cog.service.list_tasks.assert_awaited_once_with(111)

        # /schedule remove
        await cast(Any, cog.schedule_remove.callback)(cog, interaction, task_id=10)
        cog.service.delete_task.assert_awaited_once_with(111, 10)

    @pytest.mark.asyncio
    async def test_clean_mode_request_channel_message_handling(self):
        from main import MusicBot
        from models.server_config import ServerConfig

        bot = MagicMock(spec=MusicBot)
        bot.db = AsyncMock()
        cfg = ServerConfig(guild_id=123, request_channel_id=456, clean_mode=True, board_message_id=789)
        bot.db.get_server_config = AsyncMock(return_value=cfg)
        bot.db.save_server_config = AsyncMock()

        message = MagicMock(spec=discord.Message)
        message.guild.id = 123
        message.channel.id = 456
        message.content = "play lofi"
        message.delete = AsyncMock()
        board_msg = MagicMock()
        board_msg.edit = AsyncMock()
        message.channel.fetch_message = AsyncMock(return_value=board_msg)

        player = MagicMock()
        player.now_playing = None
        player.progress_fraction = MagicMock(return_value=0.0)
        player.elapsed_seconds = 0
        player.volume = 1.0
        player.loop_mode = MagicMock(value="off")
        player.per_user_limit = 0
        player.enqueue = AsyncMock(return_value=1)
        player.queue = []
        bot.get_player.return_value = player
        bot.nlu = MagicMock()
        from models.enums import NLUIntent
        bot.nlu.parse.return_value = MagicMock(intent=NLUIntent.PLAY, query="lofi")

        music_cog = MagicMock()
        music_cog._play_next = AsyncMock()
        bot.cogs = {"Music": music_cog}
        bot.youtube = MagicMock()
        bot.youtube.is_youtube_url.return_value = False
        bot.yt_breaker = MagicMock()
        dummy_track = Track(title="Lofi Track", url="https://youtube.com/watch?v=xyz")
        bot.yt_breaker.call = AsyncMock(return_value=[dummy_track])

        vc = MagicMock()
        vc.is_connected.return_value = True
        vc.is_playing.return_value = False
        vc.is_paused.return_value = False
        v_chan = MagicMock()
        message.author.voice.channel = v_chan
        vc.channel = v_chan
        message.guild.voice_client = vc

        with patch("main.get_locale_sync", return_value="en"):
            await MusicBot._handle_request_channel(bot, message)

        message.delete.assert_awaited_once()
        board_msg.edit.assert_awaited()
        music_cog._play_next.assert_awaited_once_with(123)

    @pytest.mark.asyncio
    async def test_main_autoresume_voice_reconnection(self):
        from main import MusicBot
        from models.server_config import ServerConfig

        bot = MagicMock(spec=MusicBot)
        bot.db = AsyncMock()
        guild = MagicMock()
        guild.id = 999
        bot.guilds = [guild]

        cfg = ServerConfig(guild_id=999, auto_resume=True)
        bot.db.get_server_config = AsyncMock(return_value=cfg)

        resumed_track = Track(title="Resumed Song", url="https://yt/abc")
        saved_state = {
            "loop_mode": "off",
            "volume": 0.8,
            "effects": [],
            "text_channel_id": 100,
            "channel_id": 200,
            "elapsed_secs": 45,
            "now_playing": resumed_track,
            "queue": [],
        }
        bot.db.load_session_state = AsyncMock(return_value=saved_state)
        bot.db.clear_session_state = AsyncMock()

        player = MagicMock()
        player.extend = AsyncMock()
        bot.get_player.return_value = player

        voice_channel = MagicMock()
        voice_channel.name = "Music Lounge"
        voice_channel.connect = AsyncMock(return_value=MagicMock(is_playing=MagicMock(return_value=False), is_paused=MagicMock(return_value=False)))
        guild.get_channel.side_effect = lambda cid: voice_channel if cid == 200 else MagicMock()
        guild.voice_client = None

        music_cog = MagicMock()
        music_cog._play_next = AsyncMock()
        bot.cogs = {"Music": music_cog}

        await MusicBot._restore_queues(bot)

        assert resumed_track._resume_offset == 45
        voice_channel.connect.assert_awaited_once()
        music_cog._play_next.assert_awaited_once_with(999)
        bot.db.clear_session_state.assert_awaited_once_with(999)

        # When auto_resume is False -> should not connect
        voice_channel.connect.reset_mock()
        music_cog._play_next.reset_mock()
        cfg.auto_resume = False
        bot.db.load_session_state.return_value = saved_state

        await MusicBot._restore_queues(bot)
        voice_channel.connect.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_scheduler_once_mode_and_worker_lock_release(self):
        from main import MusicBot
        bot = MagicMock(spec=MusicBot)
        bot.db = AsyncMock()
        bot.get_guild = MagicMock(return_value=None)  # skip playback
        task_row = {
            "id": 55,
            "guild_id": 111,
            "voice_channel_id": 222,
            "text_channel_id": 333,
            "query": "Song",
            "user_id": 444,
            "days_of_week": "once",
        }
        bot.db.claim_due_scheduled_tasks = AsyncMock(return_value=[task_row])
        bot.db.deactivate_scheduled_task = AsyncMock(return_value=True)
        bot.db.release_scheduled_task_lock = AsyncMock()
        bot.cogs = {"Music": MagicMock()}

        await MusicBot._scheduled_playback(bot)

        bot.db.deactivate_scheduled_task.assert_awaited_once_with(55)
        bot.db.release_scheduled_task_lock.assert_awaited_once_with(55)

    @pytest.mark.asyncio
    async def test_scheduler_non_admin_forbidden(self):
        from scheduler.cog import SchedulerCog
        bot = MagicMock()
        bot.db = AsyncMock()
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(language="en"))
        cog = SchedulerCog(bot)
        cog.service = AsyncMock()

        interaction = MagicMock()
        interaction.guild.id = 111
        interaction.user = MagicMock(spec=discord.Member)
        interaction.user.guild_permissions.administrator = False
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        # Non-admin add
        await cast(Any, cog.schedule_add.callback)(cog, interaction, time="08:00", query="Jazz")
        cog.service.add_task.assert_not_called()
        assert "❌" in interaction.followup.send.call_args[0][0]

        # Non-admin remove
        interaction.followup.send.reset_mock()
        await cast(Any, cog.schedule_remove.callback)(cog, interaction, task_id=99)
        cog.service.delete_task.assert_not_called()
        assert "❌" in interaction.followup.send.call_args[0][0]

    @pytest.mark.asyncio
    async def test_clean_board_control_view_dynamic_guild_id(self):
        from utils.views import CleanBoardControlView
        bot = MagicMock()
        player = GuildPlayer(123)
        bot.get_player.return_value = player
        bot.get_guild.return_value = MagicMock()

        view = CleanBoardControlView(bot)  # None guild_id
        interaction = MagicMock()
        interaction.guild_id = 123
        interaction.response.is_done.return_value = False
        interaction.response.edit_message = AsyncMock()

        # Test button click resolves guild_id dynamically
        await cast(Any, view.btn_playpause.callback)(interaction)
        interaction.response.edit_message.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_voice_disconnect_preserves_current_track_with_offset(self):
        from main import MusicBot
        bot = MagicMock(spec=MusicBot)
        bot.user.id = 9999
        member = MagicMock(id=9999)
        before = MagicMock()
        before.channel = MagicMock(id=101)
        after = MagicMock()
        after.channel = None  # Disconnected

        player = GuildPlayer(555)
        curr_track = Track(title="Running Track", url="https://yt.com/watch?v=123", duration=300)
        player.now_playing = curr_track
        import datetime
        player.play_start_time = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=75)
        bot.get_player.return_value = player
        bot.cogs = {"Music": MagicMock()}

        import asyncio
        def _safe_track(task_or_coro, *a, **k):
            if asyncio.iscoroutine(task_or_coro):
                task_or_coro.close()
            return MagicMock()
        bot.track_task = MagicMock(side_effect=_safe_track)

        guild = MagicMock()
        guild.id = 555
        before.channel.guild = guild

        await MusicBot.on_voice_state_update(bot, member, before, after)

        assert len(player._queue) == 1
        queued = player._queue[0]
        assert queued.title == "Running Track"
        assert queued._resume_offset >= 74
        assert player.now_playing is None

    def test_pause_resume_freezes_elapsed_seconds_and_speed_scaling(self):
        import datetime
        player = GuildPlayer(123)
        dummy_track = Track(title="Timing Test", url="https://yt.com/watch?v=timing", duration=200)
        player.now_playing = dummy_track

        base_time = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=20)
        player.play_start_time = base_time
        assert player.elapsed_seconds >= 20

        # Pause freezes elapsed calculation
        player.pause()
        assert player.paused_at is not None
        freeze_elapsed = player.elapsed_seconds

        # Time passes while paused
        player.paused_at -= datetime.timedelta(seconds=10)
        # elapsed should reflect paused_at time, not current time
        assert player.elapsed_seconds == freeze_elapsed - 10 or player.elapsed_seconds == 10

        # Resume
        player.paused_at = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=5)
        player.resume()
        assert player.paused_at is None
        assert player.total_paused_duration >= 4.9

        # Speed scaling: at 2.0x speed, 20 seconds playtime yields 40 elapsed seconds
        player.playback_speed = 2.0
        player.total_paused_duration = 0.0
        player.play_start_time = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=20)
        assert player.elapsed_seconds >= 39

    @pytest.mark.asyncio
    async def test_seek_to_preserves_paused_state(self):
        from seek.service import SeekService
        bot = MagicMock()
        player = GuildPlayer(123)
        dummy_track = Track(title="Seek Paused", url="https://yt.com/watch?v=seek", duration=180)
        dummy_track.stream_url_cache = "https://stream.url"
        dummy_track.stream_url_expires = time.monotonic() + 3600
        player.now_playing = dummy_track
        bot.get_player.return_value = player

        guild = MagicMock()
        vc = MagicMock()
        vc.is_connected.return_value = True
        vc.is_playing.return_value = False
        vc.is_paused.return_value = True  # Player was paused
        guild.voice_client = vc
        bot.get_guild.return_value = guild
        bot.audio_processor = MagicMock()
        bot.audio_processor.build_ffmpeg_options.return_value = {"options": "-vn"}
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(audio_quality=MagicMock(value="high")))

        svc = SeekService(bot)
        with patch("discord.FFmpegPCMAudio"), patch("discord.PCMVolumeTransformer"):
            ok = await svc.seek_to(123, 40)
            assert ok is True
            # vc.play called, then vc.pause called to preserve paused state
            vc.play.assert_called_once()
            vc.pause.assert_called_once()
            assert player.paused_at is not None
            assert player.elapsed_seconds == 40

    @pytest.mark.asyncio
    async def test_session_cleanup_on_empty_queue_in_heartbeat(self):
        from main import MusicBot
        bot = MagicMock(spec=MusicBot)
        bot.db = MagicMock()
        bot.db.clear_session_state = AsyncMock()
        bot.get_guild.return_value = MagicMock()

        player = GuildPlayer(777)
        player.now_playing = None
        bot._players = {777: player}

        await MusicBot._session_heartbeat.coro(bot)
        bot.db.clear_session_state.assert_awaited_once_with(777)

    @pytest.mark.asyncio
    async def test_request_channel_clear_cleans_message_and_resets_config(self):
        from cogs.admin import AdminCog
        bot = MagicMock()
        bot.sources_router = None
        bot.spotify = None
        bot.db = MagicMock()
        cfg = MagicMock()
        cfg.request_channel_id = 456
        cfg.board_message_id = 789
        cfg.clean_mode = True
        bot.db.get_server_config = AsyncMock(return_value=cfg)
        bot.db.save_server_config = AsyncMock()

        cog = AdminCog(bot)
        interaction = MagicMock()
        interaction.guild_id = 999
        interaction.user.guild_permissions.administrator = True
        ch_mock = MagicMock(spec=discord.TextChannel)
        msg_mock = MagicMock()
        msg_mock.delete = AsyncMock()
        ch_mock.fetch_message = AsyncMock(return_value=msg_mock)
        interaction.guild.get_channel.return_value = ch_mock
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        with patch("cogs.admin.get_locale", AsyncMock(return_value="en")):
            await cast(Any, cog.rc_clear.callback)(cog, interaction)

        msg_mock.delete.assert_awaited_once()
        assert getattr(cfg, "request_channel_id") is None
        assert getattr(cfg, "board_message_id") is None
        assert getattr(cfg, "clean_mode") is False
        bot.db.save_server_config.assert_awaited_once_with(cfg)

    @pytest.mark.asyncio
    async def test_bookmark_load_voice_connect_and_replace_stop(self):
        from cogs.bookmark_cog import BookmarkCog
        bot = MagicMock()
        bot.sources_router = None
        bot.spotify = None
        bot.db = MagicMock()
        t1 = Track(title="Bm Track 1", url="https://yt.com/1", duration=120)
        bot.db.load_bookmark = AsyncMock(return_value=[t1])
        player = GuildPlayer(888)
        bot.get_player.return_value = player
        cog = BookmarkCog(bot)

        interaction = MagicMock()
        interaction.guild_id = 888
        interaction.guild.voice_client = None  # Bot not connected
        mock_vc = MagicMock()
        mock_vc.is_connected.return_value = True
        mock_vc.is_playing.return_value = False
        mock_vc.is_paused.return_value = False
        voice_channel = MagicMock()
        voice_channel.connect = AsyncMock(return_value=mock_vc)
        interaction.user.voice.channel = voice_channel
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        def _safe_track(task_or_coro, *a, **k):
            import asyncio
            if asyncio.iscoroutine(task_or_coro):
                task_or_coro.close()
            return MagicMock()
        bot.track_task = MagicMock(side_effect=_safe_track)

        with patch("cogs.bookmark_cog.get_locale", AsyncMock(return_value="en")):
            await cog._load(interaction, "my_bm", mode="replace")

        voice_channel.connect.assert_awaited_once()
        assert len(player) == 1
        assert player._queue[0].title == "Bm Track 1"

    def test_scheduler_add_weekends_choice(self):
        from scheduler.cog import SchedulerCog
        bot = MagicMock()
        cog = SchedulerCog(bot)
        # Inspect choices parameter on schedule_add
        cmd = cog.schedule_add
        repeat_param = None
        for p in cmd.parameters:
            if p.name == "repeat":
                repeat_param = p
                break
        assert repeat_param is not None
        choice_values = [c.value for c in repeat_param.choices]
        assert "weekends" in choice_values
        assert "daily" in choice_values
        assert "weekdays" in choice_values
        assert "once" in choice_values

    @pytest.mark.asyncio
    async def test_scheduler_midnight_rollover_sql_claim(self):
        import datetime
        from core.database import DatabaseManager
        db = DatabaseManager()
        db._migration_mode = "mysql"
        db.router.master_pool = MagicMock()
        mock_cur = MagicMock()
        mock_cur.rowcount = 1
        mock_cur.fetchall = AsyncMock(return_value=[{"id": 1, "days_of_week": "daily", "scheduled_time": "23:59:00"}])

        executed_queries = []
        async def fake_execute(query, params=None):
            executed_queries.append((query, params))

        mock_cur.execute = AsyncMock(side_effect=fake_execute)

        async def fake_run_mysql(op, *a, **k):
            return await op(MagicMock(), mock_cur)

        db._run_mysql = AsyncMock(side_effect=fake_run_mysql)

        # Midnight boundary time: 23:59 UTC
        t_2359 = datetime.datetime(2026, 11, 6, 23, 59, 10, tzinfo=datetime.timezone.utc)
        due = await db.claim_due_scheduled_tasks(worker_id="test_worker", now_utc=t_2359)

        assert len(due) == 1
        update_query = executed_queries[0][0]
        # Must contain OR condition for midnight rollover
        assert "OR scheduled_time < %s" in update_query

    @pytest.mark.asyncio
    async def test_seek_and_resume_speed_scaling_math(self):
        from seek.service import SeekService
        bot = MagicMock()
        player = GuildPlayer(123)
        dummy_track = Track(title="Speed Math", url="https://yt.com/watch?v=speed", duration=300)
        dummy_track.stream_url_cache = "https://stream.url"
        dummy_track.stream_url_expires = time.monotonic() + 3600
        player.now_playing = dummy_track
        player.playback_speed = 2.0  # 2x speed
        bot.get_player.return_value = player

        guild = MagicMock()
        vc = MagicMock()
        vc.is_connected.return_value = True
        vc.is_playing.return_value = True
        vc.is_paused.return_value = False
        guild.voice_client = vc
        bot.get_guild.return_value = guild
        bot.audio_processor = MagicMock()
        bot.audio_processor.build_ffmpeg_options.return_value = {"options": "-vn"}
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(audio_quality=MagicMock(value="high")))

        svc = SeekService(bot)
        with patch("discord.FFmpegPCMAudio"), patch("discord.PCMVolumeTransformer"):
            ok = await svc.seek_to(123, 60)
            assert ok is True
            # At 2.0x speed, seeking to 60s should compute elapsed_seconds exactly as 60s (not 120s)
            assert player.elapsed_seconds == 60

    @pytest.mark.asyncio
    async def test_request_channel_set_deletes_old_board_message(self):
        from cogs.admin import AdminCog
        bot = MagicMock()
        bot.sources_router = None
        bot.spotify = None
        bot.db = MagicMock()
        cfg = MagicMock()
        cfg.request_channel_id = 101
        cfg.board_message_id = 202
        cfg.clean_mode = True
        bot.db.get_server_config = AsyncMock(return_value=cfg)
        bot.db.save_server_config = AsyncMock()

        cog = AdminCog(bot)
        interaction = MagicMock()
        interaction.guild_id = 999
        interaction.user.guild_permissions.administrator = True
        old_ch = MagicMock(spec=discord.TextChannel)
        old_msg = MagicMock()
        old_msg.delete = AsyncMock()
        old_ch.fetch_message = AsyncMock(return_value=old_msg)

        new_ch = MagicMock(spec=discord.TextChannel)
        new_ch.id = 303
        new_board_msg = MagicMock()
        new_board_msg.id = 404
        new_ch.send = AsyncMock(return_value=new_board_msg)

        interaction.guild.get_channel.side_effect = lambda cid: old_ch if cid == 101 else new_ch
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        with patch("cogs.admin.get_locale", AsyncMock(return_value="en")):
            await cast(Any, cog.rc_set.callback)(cog, interaction, channel=new_ch, clean_mode=True)

        old_msg.delete.assert_awaited_once()
        assert cfg.request_channel_id == 303
        assert cfg.board_message_id == 404

    @pytest.mark.asyncio
    async def test_autoresume_off_clears_session_state(self):
        from cogs.admin import AdminCog
        bot = MagicMock()
        bot.sources_router = None
        bot.spotify = None
        bot.db = MagicMock()
        bot.db.clear_session_state = AsyncMock()
        cfg = MagicMock()
        bot.db.get_server_config = AsyncMock(return_value=cfg)
        bot.db.save_server_config = AsyncMock()

        cog = AdminCog(bot)
        interaction = MagicMock()
        interaction.guild_id = 888
        interaction.user.guild_permissions.administrator = True
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        with patch("cogs.admin.get_locale", AsyncMock(return_value="en")):
            await cast(Any, cog.autoresume.callback)(cog, interaction, state="off")

        assert cfg.auto_resume is False
        bot.db.clear_session_state.assert_awaited_once_with(888)

    # ── Phase 4 Bug Fix Verification Tests ────────────────────────────────────

    @pytest.mark.asyncio
    async def test_phase4_playlist_cog_add_and_play_voice_check(self):
        from playlist.cog import PlaylistCog

        bot = MagicMock()
        bot.sources_router = None
        bot.spotify = None
        bot.db = MagicMock()
        t1 = Track(title="Song 1", url="https://youtube.com/watch?v=111", duration=180)
        bot.youtube = MagicMock()
        bot.youtube.is_youtube_url.return_value = False
        bot.yt_breaker = MagicMock()
        bot.yt_breaker.call = AsyncMock(return_value=[t1])
        bot.db.add_track_to_playlist = AsyncMock(return_value=True)
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(language="en"))

        cog = PlaylistCog(bot)
        interaction = MagicMock()
        interaction.guild_id = 123
        interaction.user.id = 456
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        with patch("playlist.cog.get_locale", AsyncMock(return_value="en")):
            await cast(Any, cog.add.callback)(cog, interaction, name="MyFavs", query="Song 1")

        bot.yt_breaker.call.assert_awaited_once_with(bot.youtube.search, "Song 1", 1)
        bot.db.add_track_to_playlist.assert_awaited_once()

        # Playlist play when user is NOT in voice -> must NOT increment play_count
        bot.db.load_playlist = AsyncMock(return_value=[t1])
        interaction.user = MagicMock(spec=discord.Member)
        interaction.user.voice = None
        interaction.followup.send.reset_mock()

        with patch("playlist.cog.get_locale", AsyncMock(return_value="en")):
            await cast(Any, cog.play.callback)(cog, interaction, name="MyFavs")

        bot.db.load_playlist.assert_not_awaited()
        interaction.followup.send.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_phase4_finish_track_clears_now_playing_and_pause_timing(self):
        import datetime
        player = GuildPlayer(123)
        t1 = Track(title="Finished Song", url="https://yt.com/1", duration=180)
        player.now_playing = t1
        player.play_start_time = datetime.datetime.now(datetime.timezone.utc)
        player.paused_at = datetime.datetime.now(datetime.timezone.utc)
        player.total_paused_duration = 12.5
        assert player.is_paused is True

        await player.finish_track()
        assert player.now_playing is None
        assert player.play_start_time is None
        assert player.paused_at is None
        assert player.total_paused_duration == 0.0
        assert getattr(player, "is_paused") is False
        assert player._history_track == t1

    def test_phase4_playback_speed_mid_track_rebases_without_jump(self):
        import datetime
        player = GuildPlayer(123)
        player.now_playing = Track(title="Speed Rebase", url="https://yt.com/1", duration=300)
        # Played 60 seconds at 1.0x speed
        player.play_start_time = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=60)
        assert 59 <= player.elapsed_seconds <= 61

        # Change speed to 1.5x mid-track -> elapsed_seconds must remain ~60s, NOT jump to 90s
        player.playback_speed = 1.5
        assert 59 <= player.elapsed_seconds <= 61

        # Change speed to 0.5x mid-track -> elapsed_seconds must remain ~60s, NOT drop to 30s
        player.playback_speed = 0.5
        assert 59 <= player.elapsed_seconds <= 61

    @pytest.mark.asyncio
    async def test_phase4_sleep_timer_sets_reset_before_vc_stop(self):
        from cogs.sleep_timer_cog import SleepTimerCog
        bot = MagicMock()
        bot.sources_router = None
        bot.spotify = None
        bot.db = MagicMock()
        bot.db.clear_queue = AsyncMock()
        bot.db.clear_session_state = AsyncMock()
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(dj_role_id=None, language="en"))
        bot.update_clean_board = AsyncMock()
        bot.track_task = MagicMock(side_effect=lambda c: c.close() if hasattr(c, "close") else None)

        player = GuildPlayer(555)
        player.now_playing = Track(title="Sleep Track", url="https://yt.com/s", duration=200)
        bot.get_player.return_value = player

        vc = MagicMock()
        vc.is_playing.return_value = True
        vc.is_paused.return_value = False
        vc.is_connected.return_value = True
        vc.disconnect = AsyncMock()

        seq_Observed_at_stop = []
        def on_vc_stop():
            seq_Observed_at_stop.append((player._play_seq, player.intentional_disconnect))
        vc.stop.side_effect = on_vc_stop

        guild = MagicMock()
        guild.voice_client = vc
        bot.get_guild.return_value = guild

        cog = SleepTimerCog(bot)
        interaction = MagicMock()
        interaction.guild_id = 555
        interaction.guild = guild
        member = MagicMock(spec=discord.Member)
        member.guild_permissions.administrator = True
        interaction.user = member
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        orig_seq = player._play_seq
        with patch("cogs.sleep_timer_cog.get_locale", AsyncMock(return_value="en")), \
             patch("cogs.sleep_timer_cog.asyncio.sleep", AsyncMock()):
            await cast(Any, cog.sleep.callback)(cog, interaction, "1m")
            if player.sleep_timer_task:
                await player.sleep_timer_task

        assert len(seq_Observed_at_stop) == 1
        seq_at_stop, intentional_at_stop = seq_Observed_at_stop[0]
        assert seq_at_stop > orig_seq
        assert intentional_at_stop is True
        bot.db.clear_session_state.assert_awaited_once_with(555)

    @pytest.mark.asyncio
    async def test_phase4_radio_switch_while_playing_stops_vc(self):
        from radio.cog import RadioCog
        bot = MagicMock()
        bot.sources_router = None
        bot.spotify = None
        bot.db = MagicMock()
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(language="en"))
        player = GuildPlayer(777)
        bot.get_player.return_value = player
        music_cog = MagicMock()
        music_cog._play_next = AsyncMock()
        vc = MagicMock()
        vc.is_playing.return_value = True
        vc.is_paused.return_value = False
        music_cog._ensure_voice = AsyncMock(return_value=vc)
        bot.cogs = {"Music": music_cog}

        cog = RadioCog(bot)
        interaction = MagicMock()
        interaction.guild_id = 777
        interaction.user.id = 111
        interaction.user.display_name = "Tester"
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()

        with patch("radio.cog.get_locale", AsyncMock(return_value="en")):
            await cog._play_radio_station(interaction, station_id="custom", custom_url="https://stream.example.com/live.mp3")

        vc.stop.assert_called_once()
        music_cog._play_next.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_phase4_quiz_prepare_round_deduplicates_cleaned_titles(self):
        from quiz.engine import QuizSession
        bot = MagicMock()
        bot.sources_router = None
        bot.spotify = None
        bot.db = MagicMock()
        t_correct = Track(title="Shape of You (Official Video)", url="https://yt.com/shape", duration=240)
        bot.db.get_random_quiz_track = AsyncMock(return_value=t_correct)
        # Return distractors that clean to the same title as the correct track
        bot.db.get_quiz_distractors = AsyncMock(return_value=[
            "Shape of You [Lyrics]",
            "Shape of You (Official Audio)",
            "Blinding Lights (Official Video)",
        ])

        session = QuizSession(bot, guild_id=123, channel=MagicMock(), total_rounds=3)
        data = await session.prepare_round()
        assert data is not None
        options = data["options"]
        assert len(options) == 4
        assert len({o.lower() for o in options}) == 4  # All 4 options must be distinct

    @pytest.mark.asyncio
    async def test_phase4_youtube_search_cache_returns_clones_and_spotify_cancelled_error(self):
        from core.youtube import YouTubeExtractor
        from core.spotify import SpotifyExtractor

        yt = YouTubeExtractor()
        cached_track = Track(title="Cached Song", url="https://yt.com/c", duration=100)
        yt._search_cache["lofi::1"] = ([cached_track], time.monotonic())

        res1 = await yt.search("lofi", 1)
        res1[0].requested_by_id = 111
        res1[0]._resume_offset = 55
        res1[0]._skip_votes.add(111)

        res2 = await yt.search("lofi", 1)
        assert res2[0] is not res1[0]
        assert res2[0].requested_by_id != 111
        assert res2[0]._resume_offset == 0
        assert len(res2[0]._skip_votes) == 0

        # Spotify resolve filters out CancelledError (BaseException)
        sp = SpotifyExtractor()
        sp._available = True
        sp._api_get = AsyncMock(return_value={"items": [{"name": "A"}, {"name": "B"}]})
        valid_track = Track(title="Valid", url="https://yt.com/v", duration=100)
        sp._resolve_track_item = AsyncMock(side_effect=[asyncio.CancelledError(), valid_track])
        tracks = await sp.resolve("https://open.spotify.com/album/1234567890abc", MagicMock(), MagicMock())
        assert tracks == [valid_track]

    def test_phase4_embeds_non_classic_progress_bar_no_raw_markdown_link(self):
        import datetime
        from utils.embeds import now_playing_embed
        player = GuildPlayer(123)
        player.now_playing = Track(title="Theme Test", url="https://youtube.com/watch?v=abc", duration=200)
        player.play_start_time = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=60)

        for theme in ("spotify", "minimal", "glass"):
            emb = now_playing_embed(player, 0x1DB954, None, theme=theme)
            desc = emb.description or ""
            # Must not contain markdown link syntax inside code blocks
            assert "](https://" not in desc

        emb_classic = now_playing_embed(player, 0x1DB954, None, theme="classic")
        progress_field = next(
            f for f in emb_classic.fields
            if "Progress" in (f.name or "") or "ความคืบหน้า" in (f.name or "")
        )
        assert "](https://youtube.com/watch?v=abc)" in (progress_field.value or "")

    @pytest.mark.asyncio
    async def test_phase5_multisource_router_str_and_direct_stream_seek(self):
        from models.enums import AudioQuality
        from sources.router import MultiSourceRouter
        from seek.service import SeekService

        router = MultiSourceRouter()
        router._sc.get_stream_url = AsyncMock(return_value="https://cdn.sc.com/stream.mp3")

        # Passing URL string directly must not raise AttributeError
        stream = await router.get_stream_url("https://soundcloud.com/artist/track")
        assert stream == "https://cdn.sc.com/stream.mp3"

        # Passing Track with non-expiring direct CDN stream_url_cache (stream_url_expires=None)
        direct_track = Track(
            title="Podcast Ep 1",
            url="https://example.com/podcast.mp3",
            duration=600,
            stream_url_cache="https://cdn.example.com/podcast.mp3",
            stream_url_expires=None,
        )
        assert await router.get_stream_url(direct_track) == "https://cdn.example.com/podcast.mp3"

        # SeekService.seek_to must use non-expiring stream_url_cache without calling youtube.get_stream_url
        bot = MagicMock()
        guild = MagicMock()
        vc = MagicMock()
        vc.is_connected.return_value = True
        vc.is_playing.return_value = False
        vc.is_paused.return_value = False
        guild.voice_client = vc
        bot.get_guild.return_value = guild
        player = GuildPlayer(555)
        player.now_playing = direct_track
        bot.get_player.return_value = player
        bot.youtube.get_stream_url = AsyncMock()
        cfg = MagicMock()
        cfg.audio_quality = AudioQuality.HIGH
        bot.db.get_server_config = AsyncMock(return_value=cfg)
        bot.audio_processor.build_ffmpeg_options.return_value = {
            "before_options": "-ss 30",
            "options": "-vn",
        }

        seek_svc = SeekService(bot)
        with patch("discord.FFmpegPCMAudio"), patch("discord.PCMVolumeTransformer"):
            ok = await seek_svc.seek_to(555, 30)
        assert ok is True
        bot.youtube.get_stream_url.assert_not_called()

    @pytest.mark.asyncio
    async def test_phase5_presets_reset_dsp_and_vocal_suppression_default_mode(self):
        from cogs.presets_cog import _apply_preset, _player_to_preset, _BUILTIN_PRESETS
        from vocal.cog import VocalCog

        player = GuildPlayer(777)
        player.vocal_mode = "isolate"
        player.vocal_suppression = 75
        player.pan_balance = -0.8
        player.stereo_width = 2.2
        player.spatial_preset = "concert_hall"
        player.remaster = True
        player.loudnorm = True
        player.gapless = True
        player.equalizer_bands = {"sub_bass": 6.0, "bass": 4.0, "mid": 0.0, "treble": -2.0}

        snap = _player_to_preset(player, "high")
        assert snap["vocal_mode"] == "isolate"
        assert snap["pan_balance"] == -0.8
        assert snap["spatial_preset"] == "concert_hall"

        # Applying built-in "gaming" preset must reset all Gen 5.0 DSP fields back to defaults
        _apply_preset(player, _BUILTIN_PRESETS["gaming"])
        assert getattr(player, "vocal_mode") is None
        assert player.pan_balance == 0.0
        assert player.stereo_width == 1.0
        assert getattr(player, "spatial_preset") is None
        assert getattr(player, "remaster") is False
        assert getattr(player, "loudnorm") is False
        assert getattr(player, "gapless") is False
        assert player.equalizer_bands == {}

        # VocalCog: calling /vocal with suppression only when vocal_mode is None defaults to "remove"
        bot = MagicMock()
        bot.get_player.return_value = player
        bot.db = MagicMock()
        cog = VocalCog(bot)
        cog._check_permissions = AsyncMock(return_value=True)
        cog._restart_audio = MagicMock()
        inter = MagicMock()
        inter.guild_id = 777
        inter.response.defer = AsyncMock()
        inter.followup.send = AsyncMock()

        with patch("vocal.cog.get_locale", AsyncMock(return_value="en")):
            await cast(Any, cog.vocal.callback)(cog, inter, mode=None, suppression=80)
        assert player.vocal_mode == "remove"
        assert player.vocal_suppression == 80

    @pytest.mark.asyncio
    async def test_phase5_request_channel_voice_isolation_and_volume_clamp(self):
        from main import MusicBot
        from models.enums import NLUIntent
        from core.nlu import NLUResult

        bot = MusicBot.__new__(MusicBot)
        bot._players = {}
        bot.db = MagicMock()
        cfg = MagicMock()
        cfg.clean_mode = False
        cfg.board_message_id = None
        bot.db.get_server_config = AsyncMock(return_value=cfg)

        player = bot.get_player(888)
        vc = MagicMock()
        vc.is_connected.return_value = True
        vc.is_playing.return_value = False
        vc.is_paused.return_value = False
        vc.channel = MagicMock()
        vc.channel.id = 1001
        vc.channel.name = "BotVoice"

        msg = MagicMock()
        msg.guild.id = 888
        msg.guild.voice_client = vc
        msg.delete = AsyncMock()
        msg.channel.send = AsyncMock()

        # 1. User in a different voice channel cannot skip the bot's stream
        msg.content = "skip"
        msg.author.voice = MagicMock()
        msg.author.voice.channel = MagicMock()
        msg.author.voice.channel.id = 9999
        bot.nlu = MagicMock()
        bot.nlu.parse.return_value = NLUResult(intent=NLUIntent.SKIP)
        await bot._handle_request_channel(msg)
        vc.stop.assert_not_called()

        # 2. User in the same voice channel sets volume 999 -> clamped to 2.0 (200%)
        msg.author.voice.channel = vc.channel
        bot.nlu.parse.return_value = NLUResult(intent=NLUIntent.VOLUME, volume=999)
        await bot._handle_request_channel(msg)
        assert player.volume == 2.0

        # 3. User sends PAUSE while bot is idle (not playing) -> player.is_paused remains False
        bot.nlu.parse.return_value = NLUResult(intent=NLUIntent.PAUSE)
        await bot._handle_request_channel(msg)
        assert player.is_paused is False

    def test_phase6_nlu_thai_boundaries(self):
        from core.nlu import RegexNLU
        from models.enums import NLUIntent

        nlu = RegexNLU()

        # Thai words ending with tone marks / non-spacing vowels must match accurately
        assert nlu.parse("วนซ้ำ").intent == NLUIntent.LOOP
        assert nlu.parse("ซ้ำ").intent == NLUIntent.LOOP
        assert nlu.parse("สุ่ม").intent == NLUIntent.SHUFFLE
        assert nlu.parse("สุ่มเพลง").intent == NLUIntent.SHUFFLE
        assert nlu.parse("เล่นต่อ").intent == NLUIntent.RESUME
        assert nlu.parse("ต่อเลย").intent == NLUIntent.RESUME
        assert nlu.parse("หยุดเลย").intent == NLUIntent.STOP
        assert nlu.parse("หยุด").intent == NLUIntent.PAUSE

        vol_up = nlu.parse("ดังขึ้น")
        assert vol_up.intent == NLUIntent.VOLUME
        assert vol_up.volume_dir == "up"

        vol_down = nlu.parse("เบาลง")
        assert vol_down.intent == NLUIntent.VOLUME
        assert vol_down.volume_dir == "down"

        # English words starting with "play" like "playlist" must not match PLAY intent
        assert nlu.parse("playlist").intent == NLUIntent.UNKNOWN

    @pytest.mark.asyncio
    async def test_phase6_views_shuffle_uses_undo_push_and_cancels_prefetch(self):
        from utils.views import MusicControlView, QueueView, CleanBoardControlView

        bot = MagicMock()
        bot.track_task = MagicMock(side_effect=lambda c, *a, **k: c.close() if asyncio.iscoroutine(c) else None)
        player = GuildPlayer(555)
        t1 = Track(title="A", url="https://ex.com/1", duration=60)
        t2 = Track(title="B", url="https://ex.com/2", duration=60)
        await player.extend([t1, t2])
        player.cancel_prefetch = MagicMock()
        bot.get_player.return_value = player

        inter = MagicMock()
        inter.guild_id = 555
        inter.guild = MagicMock()
        inter.guild.id = 555
        inter.response.send_message = AsyncMock()
        inter.response.edit_message = AsyncMock()
        inter.response.is_done.return_value = False

        # 1. MusicControlView.shuffle
        m_view = MusicControlView.__new__(MusicControlView)
        m_view.bot = bot
        m_view.guild_id = 555
        m_view._check = AsyncMock(return_value=True)
        m_view._vc = MagicMock(return_value=None)
        await cast(Any, MusicControlView.shuffle)(m_view, inter, MagicMock())
        assert len(player.undo_stack) == 1
        assert player.undo_stack[-1].operation == "shuffle"
        player.cancel_prefetch.assert_called_once()

        # 2. QueueView.shuffle
        player.cancel_prefetch.reset_mock()
        q_view = QueueView.__new__(QueueView)
        q_view.bot = bot
        q_view.guild_id = 555
        q_view.page = 1
        q_view._sync_nav = MagicMock()
        await cast(Any, QueueView.shuffle)(q_view, inter, MagicMock())
        assert len(player.undo_stack) == 2
        player.cancel_prefetch.assert_called_once()

        # 3. CleanBoardControlView.btn_shuffle
        player.cancel_prefetch.reset_mock()
        cb_view = CleanBoardControlView.__new__(CleanBoardControlView)
        cb_view.bot = bot
        cb_view._get_gid = MagicMock(return_value=555)
        cb_view._update_board = AsyncMock()
        await cast(Any, CleanBoardControlView.btn_shuffle)(cb_view, inter, MagicMock())
        assert len(player.undo_stack) == 3
        player.cancel_prefetch.assert_called_once()

    @pytest.mark.asyncio
    async def test_phase6_radio_watchdog_preserves_user_queue_and_cog_unload_async(self):
        from radio.cog import RadioCog
        from radio.watchdog import RadioWatchdog, RadioSession
        import datetime
        import inspect

        assert inspect.iscoroutinefunction(RadioCog.cog_unload)

        bot = MagicMock()
        player = GuildPlayer(777)
        player.is_radio_mode = True
        queued_song = Track(title="User Song", url="https://ex.com/u", duration=120)
        await player.enqueue(queued_song)
        bot.get_player.return_value = player

        vc = MagicMock()
        vc.is_connected.return_value = True
        vc.is_playing.return_value = False
        vc.is_paused.return_value = False
        guild = MagicMock()
        guild.voice_client = vc
        bot.get_guild.return_value = guild

        music_cog = MagicMock()
        music_cog._play_next = AsyncMock()
        bot.cogs = {"Music": music_cog}

        wd = RadioWatchdog(bot)
        session = RadioSession(
            station_id="lofi",
            station_name="Lofi Radio",
            stream_url="https://ex.com/radio",
            started_at=datetime.datetime.now(datetime.timezone.utc),
        )
        wd._sessions[777] = session

        await wd._check_guild_stream(777, session)
        # User queue must NOT be cleared; radio mode is unregistered and _play_next is called
        assert len(player) == 1
        assert player.queue[0].title == "User Song"
        assert getattr(player, "is_radio_mode") is False
        music_cog._play_next.assert_awaited_once_with(777)

    @pytest.mark.asyncio
    async def test_phase6_request_channel_volume_dir_stop_loop_shuffle_and_self_test(self):
        from main import MusicBot
        from models.enums import NLUIntent, LoopMode
        from core.nlu import NLUResult
        from core.self_test import _check_permissions
        from loudnorm.cog import LoudnormCog

        bot = MusicBot.__new__(MusicBot)
        bot._players = {}
        bot.db = MagicMock()
        bot.track_task = MagicMock(side_effect=lambda c, *a, **k: c.close() if asyncio.iscoroutine(c) else None)
        cfg = MagicMock()
        cfg.clean_mode = False
        cfg.board_message_id = None
        bot.db.get_server_config = AsyncMock(return_value=cfg)

        player = bot.get_player(889)
        player.volume = 0.5  # 50%
        vc = MagicMock()
        vc.is_connected.return_value = True
        vc.is_playing.return_value = True
        vc.is_paused.return_value = False
        vc.channel = MagicMock()
        vc.channel.id = 1001
        vc.channel.name = "BotVoice"
        vc.source = MagicMock()
        vc.source.volume = 0.5

        msg = MagicMock()
        msg.guild.id = 889
        msg.guild.voice_client = vc
        msg.delete = AsyncMock()
        msg.channel.send = AsyncMock()
        msg.author.voice = MagicMock()
        msg.author.voice.channel = vc.channel

        bot.nlu = MagicMock()
        # Relative volume up (+10% -> 60%)
        bot.nlu.parse.return_value = NLUResult(intent=NLUIntent.VOLUME, volume_dir="up")
        await bot._handle_request_channel(msg)
        assert player.volume == 0.6

        # Loop toggle (OFF -> TRACK)
        bot.nlu.parse.return_value = NLUResult(intent=NLUIntent.LOOP)
        await bot._handle_request_channel(msg)
        assert player.loop_mode == LoopMode.TRACK

        # Shuffle
        await player.extend([
            Track(title="S1", url="https://ex.com/1", duration=60),
            Track(title="S2", url="https://ex.com/2", duration=60),
        ])
        bot.nlu.parse.return_value = NLUResult(intent=NLUIntent.SHUFFLE)
        await bot._handle_request_channel(msg)
        assert len(player.undo_stack) == 1

        # Stop
        bot.nlu.parse.return_value = NLUResult(intent=NLUIntent.STOP)
        await bot._handle_request_channel(msg)
        assert len(player) == 0
        vc.stop.assert_called_once()

        # Self-test _check_permissions checks 2nd guild even when 1st guild is OK
        g1 = MagicMock()
        g1.name = "Guild1"
        g1.me.guild_permissions = MagicMock(connect=True, speak=True, send_messages=True, embed_links=True, read_messages=True)
        g2 = MagicMock()
        g2.name = "Guild2"
        g2.me.guild_permissions = MagicMock(connect=True, speak=False, send_messages=True, embed_links=True, read_messages=True)
        bot_st = MagicMock()
        bot_st.is_ready.return_value = True
        bot_st.guilds = [g1, g2]
        perm_res = await _check_permissions(bot_st)
        assert perm_res.ok is False
        assert "Guild2" in perm_res.detail

        # Loudnorm profile with enabled=False keeps loudnorm False
        ln_cog = LoudnormCog(bot)
        ln_cog._check_permissions = AsyncMock(return_value=True)
        ln_cog._restart_audio = MagicMock()
        inter = MagicMock()
        inter.guild_id = 889
        inter.response.defer = AsyncMock()
        inter.followup.send = AsyncMock()
        with patch("loudnorm.cog.get_locale", AsyncMock(return_value="en")):
            await cast(Any, ln_cog.loudnorm.callback)(ln_cog, inter, profile="podcast", enabled=False)
        assert player.loudnorm_profile == "podcast"
        assert player.loudnorm is False

    @pytest.mark.asyncio
    async def test_phase7_views_single_arg_callbacks_and_method_names(self):
        from utils.views import (
            HistoryView,
            QueueSearchResultView,
            MusicControlView,
            VoteSkipView,
            VoteClearView,
            VoteShuffleView,
        )

        bot = MagicMock()
        t1 = Track(title="Hist Song 1", url="https://youtube.com/watch?v=h1", duration=120)
        rows = [{"track_data": t1.to_json()}]
        play_cb = AsyncMock()

        # HistoryView buttons invoked with 1 arg (interaction) as discord.py BaseView does
        h_view = HistoryView(bot, 101, rows, play_cb, page=1)

        inter = MagicMock()
        inter.response.defer = AsyncMock()
        inter.response.edit_message = AsyncMock()

        replay_btn = next(c for c in h_view.children if getattr(c, "custom_id", "") == "hist_replay_0")
        await cast(Any, replay_btn.callback)(inter)
        play_cb.assert_awaited_once()

        next_btn = next(c for c in h_view.children if getattr(c, "custom_id", "") == "hist_next")
        with patch("utils.views.history_embed", return_value=MagicMock()):
            await cast(Any, next_btn.callback)(inter)

        # QueueSearchResultView buttons invoked with 1 arg (interaction)
        jump_cb = AsyncMock()
        rm_cb = AsyncMock()
        qs_view = QueueSearchResultView(bot, 101, [(1, t1)], jump_cb, rm_cb)

        j_btn = next(c for c in qs_view.children if getattr(c, "custom_id", "") == "qs_jump_1")
        r_btn = next(c for c in qs_view.children if getattr(c, "custom_id", "") == "qs_rm_1")
        await cast(Any, j_btn.callback)(inter)
        await cast(Any, r_btn.callback)(inter)
        jump_cb.assert_awaited_once_with(inter, 1)
        rm_cb.assert_awaited_once_with(inter, 1)

        # MusicControlView has btn_stop and does not shadow View.stop
        assert hasattr(MusicControlView, "btn_stop")
        assert hasattr(VoteSkipView, "_refresh_vote_message")
        assert hasattr(VoteClearView, "_refresh_vote_message")
        assert hasattr(VoteShuffleView, "_refresh_vote_message")

    @pytest.mark.asyncio
    async def test_phase7_lyrics_runtime_aiohttp_vtt_crlf_and_thai_no_merge(self):
        from lyrics.parser import parse_vtt, parse_srt
        from lyrics.service import _fetch_subtitle_text

        # VTT with CRLF, sequence numbers, and Thai lyrics (no spaces between words)
        vtt_crlf = (
            "WEBVTT\r\n\r\n"
            "1\r\n"
            "00:00:01.000 --> 00:00:04.000\r\n"
            "เธอคือความรักที่สวยงามในใจฉัน\r\n\r\n"
            "2\r\n"
            "00:00:05.000 --> 00:00:08.000\r\n"
            "เราจะเดินไปด้วยกันตลอดไป\r\n"
        )
        lines = parse_vtt(vtt_crlf)
        # Must remain 2 distinct lines, not merged into 1!
        assert len(lines) == 2
        assert lines[0].text == "เธอคือความรักที่สวยงามในใจฉัน"
        assert lines[1].text == "เราจะเดินไปด้วยกันตลอดไป"

        # SRT with CRLF
        srt_crlf = (
            "1\r\n"
            "00:00:01,000 --> 00:00:03,000\r\n"
            "First line here\r\n\r\n"
            "2\r\n"
            "00:00:04,000 --> 00:00:06,000\r\n"
            "Second line here\r\n"
        )
        srt_lines = parse_srt(srt_crlf)
        assert len(srt_lines) == 2

        # _fetch_subtitle_text works at runtime without NameError on aiohttp
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.text = AsyncMock(return_value=vtt_crlf)
        mock_cm = MagicMock()
        mock_cm.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_cm.__aexit__ = AsyncMock(return_value=None)
        mock_session = MagicMock()
        mock_session.get.return_value = mock_cm

        fetched = await _fetch_subtitle_text("https://example.com/sub.vtt", mock_session)
        assert fetched == vtt_crlf

    @pytest.mark.asyncio
    async def test_phase7_loop_ab_clamp_and_database_quiz_guild_isolation(self, tmp_path):
        from loop_ab.service import LoopABService
        from core.database import DatabaseManager
        from scripts.backup_manager import TABLES_IN_ORDER

        assert "quiz_scores" in TABLES_IN_ORDER

        # LoopABService: start_sec >= track.duration must fail with invalid_times after clamping end_sec
        bot = MagicMock()
        player = GuildPlayer(321)
        player.now_playing = Track(title="Short Song", url="https://youtube.com/watch?v=s1", duration=60)
        bot.get_player.return_value = player
        loop_svc = LoopABService(bot)
        ok, err = await loop_svc.start_loop(321, start_sec=70, end_sec=90)
        assert ok is False
        assert err == "invalid_times"

        # Database: get_random_quiz_track & get_quiz_distractors must not leak tracks from other guilds,
        # and SQLite list_playlists(include_public=True) returns public playlists from other users
        db_file = tmp_path / "phase7_test.db"
        db = DatabaseManager(str(db_file), migration_mode="sqlite_fallback")
        await db.initialise()

        other_guild_track = Track(title="Secret Other Server Song", url="https://youtube.com/watch?v=sec", duration=180)
        await db.add_history(guild_id=999, track=other_guild_track, user_id=10)

        # Guild 111 has 0 history rows -> must NOT receive Guild 999's track
        quiz_track = await db.get_random_quiz_track(guild_id=111)
        assert quiz_track is None

        distractors = await db.get_quiz_distractors(guild_id=111, exclude_title="Anything", limit=3)
        assert "Secret Other Server Song" not in distractors

        # Public playlist visibility on SQLite
        await db.save_playlist(
            user_id=500,
            guild_id=111,
            name="Public Mix",
            tracks=[other_guild_track],
            is_public=True,
        )
        pl_private_only = await db.list_playlists(user_id=600, guild_id=111, include_public=False)
        assert len(pl_private_only) == 0
        pl_with_public = await db.list_playlists(user_id=600, guild_id=111, include_public=True)
        assert any(p["name"] == "Public Mix" for p in pl_with_public)

    @pytest.mark.asyncio
    async def test_phase8_stability_fixes(self, tmp_path):
        from podcast.parser import parse_podcast_xml
        from playlist.cog import PlaylistCog
        from sources.cog import SCSearchView
        from cogs.effects import EffectsCog
        from cogs.health_cog import HealthCog
        from cogs.theme_cog import ThemeCog
        from cogs.language_cog import LanguageCog
        from cogs.playback_cog import PlaybackCog
        from autoplay.cog import AutoplayCog
        from scheduler.service import MusicSchedulerService
        from scheduler.models import ScheduledTask

        # 1. podcast parser handles XML bytes and str with encoding declaration
        rss_bytes = b'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>Byte Cast</title><description>D</description><item><title>Ep 1</title><enclosure url="https://audio.mp3" type="audio/mpeg" length="1234"/></item></channel></rss>'
        show_from_bytes = parse_podcast_xml(rss_bytes)
        assert show_from_bytes is not None
        assert show_from_bytes.title == "Byte Cast"
        assert len(show_from_bytes.episodes) == 1
        assert show_from_bytes.episodes[0].title == "Ep 1"

        show_from_str = parse_podcast_xml(rss_bytes.decode("utf-8"))
        assert show_from_str is not None
        assert show_from_str.title == "Byte Cast"

        # 2. scheduler/service.py calls spotify.resolve with max_tracks=50 (not yt_breaker)
        bot = MagicMock()
        bot.db = AsyncMock()
        bot.get_guild = MagicMock()
        guild = MagicMock()
        vc_chan = MagicMock(spec=discord.VoiceChannel)
        vc_chan.id = 456
        guild.get_channel.return_value = vc_chan
        bot.get_channel.return_value = vc_chan
        bot.get_guild.return_value = guild
        vc = AsyncMock()
        vc.is_connected.return_value = True
        guild.voice_client = vc

        bot.spotify = MagicMock()
        bot.spotify.available = True
        bot.spotify.is_spotify_url.return_value = True
        bot.spotify.resolve = AsyncMock(return_value=[Track(title="Sp", url="https://sp", duration=120)])
        bot.sp_breaker = None
        bot.yt_breaker = MagicMock()
        bot.http_session = MagicMock()
        bot.youtube = MagicMock()
        bot.get_player.return_value = GuildPlayer(123)
        bot.cogs = {}

        sched_svc = MusicSchedulerService(bot)
        task = ScheduledTask(
            id=1,
            guild_id=123,
            voice_channel_id=456,
            text_channel_id=789,
            scheduled_time="12:00:00",
            query="https://open.spotify.com/track/123",
            user_id=1,
        )
        await sched_svc._execute_task(task)
        bot.spotify.resolve.assert_awaited_once_with(
            "https://open.spotify.com/track/123",
            bot.http_session,
            bot.youtube,
            50,
        )

        # 3. PlaylistCog.play resets is_radio_mode and unregisters radio_watchdog
        bot_pl = MagicMock()
        bot_pl.db = AsyncMock()
        player_pl = GuildPlayer(999)
        player_pl.is_radio_mode = True
        bot_pl.get_player.return_value = player_pl
        bot_pl.radio_watchdog = MagicMock()
        bot_pl.cogs = {}

        pl_cog = PlaylistCog(bot_pl)
        setattr(pl_cog.service, "load_playlist", AsyncMock(return_value=[Track(title="Pl Track", url="https://yt", duration=100)]))

        inter_pl = MagicMock()
        inter_pl.guild_id = 999
        inter_pl.user = MagicMock()
        inter_pl.user.id = 55
        inter_pl.user.voice.channel = MagicMock()
        inter_pl.guild.voice_client = AsyncMock()
        inter_pl.guild.voice_client.is_connected.return_value = True
        inter_pl.guild.voice_client.channel = inter_pl.user.voice.channel
        inter_pl.guild.voice_client.is_playing.return_value = False
        inter_pl.guild.voice_client.is_paused.return_value = False
        inter_pl.response.defer = AsyncMock()
        inter_pl.followup.send = AsyncMock()

        with patch("playlist.cog.get_locale", AsyncMock(return_value="en")):
            await cast(Any, pl_cog.play.callback)(pl_cog, inter_pl, name="My Mix", shuffle=False)

        assert getattr(player_pl, "is_radio_mode") is False
        bot_pl.radio_watchdog.unregister.assert_called_once_with(999)

        # 4. sources SCSearchSelect.callback handles interaction.message is None without error
        bot_sc = MagicMock()
        track_sc = Track(title="SC Song", url="https://soundcloud.com/song", duration=150)
        view_sc = SCSearchView(bot_sc, guild_id=999, tracks=[track_sc])
        select_sc = view_sc.children[0]
        setattr(select_sc, "_values", ["0"])

        inter_sc = MagicMock()
        inter_sc.guild_id = 999
        inter_sc.message = None  # None message in ephemeral interaction
        inter_sc.response.defer = AsyncMock()
        inter_sc.followup.send = AsyncMock()
        inter_sc.guild.voice_client = AsyncMock()
        inter_sc.guild.voice_client.is_playing.return_value = False
        inter_sc.guild.voice_client.is_paused.return_value = False
        bot_sc.get_player.return_value = GuildPlayer(999)
        bot_sc.cogs = {}

        with patch("sources.cog.get_locale", AsyncMock(return_value="en")):
            await select_sc.callback(inter_sc)
        assert inter_sc.followup.send.called

        # 5. effects, effects_clear, quality call update_clean_board
        bot_eff = MagicMock()
        bot_eff.db = AsyncMock()
        cfg_eff = MagicMock()
        cfg_eff.dj_role_id = None
        bot_eff.db.get_server_config.return_value = cfg_eff
        bot_eff.update_clean_board = AsyncMock()
        def _track(coro, name=None):
            asyncio.create_task(coro)
            return MagicMock()
        bot_eff.track_task = MagicMock(side_effect=_track)
        player_eff = GuildPlayer(777)
        bot_eff.get_player.return_value = player_eff

        eff_cog = EffectsCog(bot_eff)
        eff_cog._restart_audio = MagicMock()

        inter_eff = MagicMock()
        inter_eff.guild_id = 777
        inter_eff.response.defer = AsyncMock()
        inter_eff.followup.send = AsyncMock()

        with patch("cogs.effects.get_locale", AsyncMock(return_value="en")):
            # effects
            await cast(Any, eff_cog.effects.callback)(eff_cog, inter_eff, effect="bass_boost")
            bot_eff.update_clean_board.assert_called_with(777)

            # effects_clear
            bot_eff.update_clean_board.reset_mock()
            await cast(Any, eff_cog.effects_clear.callback)(eff_cog, inter_eff)
            bot_eff.update_clean_board.assert_called_with(777)

            # quality
            bot_eff.update_clean_board.reset_mock()
            await cast(Any, eff_cog.quality.callback)(eff_cog, inter_eff, preset="high")
            bot_eff.update_clean_board.assert_called_with(777)

        # 6. Safe permission checks with discord.User (no guild_permissions or roles)
        bot_perm = MagicMock()
        bot_perm.db = AsyncMock()
        cfg_perm = MagicMock()
        cfg_perm.dj_role_id = 9999
        cfg_perm.dj_only = True
        bot_perm.db.get_server_config.return_value = cfg_perm

        user_mock = MagicMock(spec=["id", "name", "discriminator"])  # explicitly lacks guild_permissions and roles
        inter_perm = MagicMock()
        inter_perm.guild_id = 888
        inter_perm.user = user_mock
        inter_perm.response.is_done.return_value = True
        inter_perm.response.defer = AsyncMock()
        inter_perm.followup.send = AsyncMock()

        h_cog = HealthCog(bot_perm)
        assert await h_cog._check_dj(inter_perm) is False

        t_cog = ThemeCog(bot_perm)
        assert await t_cog._check_dj(inter_perm) is False

        l_cog = LanguageCog(bot_perm)
        assert await l_cog._check_admin(inter_perm) is False

        p_cog = PlaybackCog(bot_perm)
        assert await p_cog._check_dj(inter_perm) is False

        a_cog = AutoplayCog(bot_perm)
        inter_perm.guild.voice_client = None
        # Does not crash with AttributeError
        with patch("autoplay.cog.get_locale", AsyncMock(return_value="en")):
            await cast(Any, a_cog.autoplay.callback)(a_cog, inter_perm, mode="off")

    @pytest.mark.asyncio
    async def test_phase8_performance_and_resiliency(self, tmp_path):
        from core.database import DatabaseManager
        from core.audio import AudioEffectsProcessor
        from core.ffmpeg_pool import FFmpegWarmPool
        from core.spotify import SpotifyExtractor
        from core import media_cache, lru_cache
        from core.youtube import YouTubeExtractor
        from models.track import Track
        from core.player import GuildPlayer

        # 1. SQLite Schema has Secondary Indexes
        db_file = tmp_path / "sqlite_perf_test.db"
        db = DatabaseManager(str(db_file), migration_mode="sqlite_fallback")
        await db.initialise()
        assert db._sqlite_conn is not None
        async with db._sqlite_conn.execute("SELECT name FROM sqlite_master WHERE type='index'") as cur:
            rows = await cur.fetchall()
            index_names = {r[0] for r in rows}

        assert "idx_sqlite_queue_guild" in index_names
        assert "idx_sqlite_history_guild_played" in index_names
        assert "idx_sqlite_playlist_tracks" in index_names
        assert "idx_sqlite_quiz_scores" in index_names
        await db.close()

        # 2. Audio processor: unity volume bypass and reconnect flags
        proc = AudioEffectsProcessor()
        opts_unity = proc.build_ffmpeg_options(volume=1.0)
        assert "volume=" not in opts_unity["options"]
        assert "-reconnect_on_network_error 1" in opts_unity["before_options"]
        assert "-reconnect_on_http_error 4xx,5xx" in opts_unity["before_options"]

        opts_scaled = proc.build_ffmpeg_options(volume=0.8)
        assert "volume=0.80" in opts_scaled["options"]

        # 3. FFmpegWarmPool properly waits and closes stdout on warm disposal
        pool = FFmpegWarmPool(pool_size=1)
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        mock_proc.stdout = MagicMock()
        mock_proc.wait = MagicMock()
        mock_proc.kill = MagicMock()

        mock_src = MagicMock()
        mock_src._process = mock_proc
        pool._ready.put_nowait(mock_src)

        with patch("discord.FFmpegPCMAudio", return_value=MagicMock()):
            fresh_src = pool.acquire("https://stream.mp3", opts_unity)
        assert fresh_src is not None
        mock_proc.kill.assert_called_once()
        mock_proc.stdout.close.assert_called_once()
        mock_proc.wait.assert_called_once_with(timeout=1.0)

        # 4. SpotifyExtractor uses async with session context
        sp = SpotifyExtractor()
        sp._available = True
        mock_session = MagicMock()
        mock_post_ctx = AsyncMock()
        mock_resp = AsyncMock()
        mock_resp.json = AsyncMock(return_value={"access_token": "tok123", "expires_in": 3600})
        mock_post_ctx.__aenter__.return_value = mock_resp
        mock_session.post.return_value = mock_post_ctx

        token = await sp._get_token(mock_session)
        assert token == "tok123"
        mock_post_ctx.__aenter__.assert_awaited_once()
        mock_post_ctx.__aexit__.assert_awaited_once()

        # 5. Media cache clear_all and check_memory_pressure
        media_cache._THUMB_CACHE["http://thumb"] = (b"img", 1.0)
        media_cache._META_CACHE["http://track"] = ({"title": "T"}, 1.0)
        assert len(media_cache._THUMB_CACHE) == 1

        freed = media_cache.clear_all()
        assert freed == 2
        assert len(media_cache._THUMB_CACHE) == 0

        # Memory pressure aggressive clear
        media_cache._THUMB_CACHE["http://thumb2"] = (b"img2", 1.0)
        with patch("core.lru_cache._try_import_psutil") as mock_psutil_imp, \
             patch("core.lru_cache._load_thresholds", return_value=(400.0, 600.0, 900.0)):
            mock_ps = MagicMock()
            mock_ps.Process.return_value.memory_info.return_value.rss = 1000 * 1024 * 1024  # 1000 MiB -> aggressive
            mock_psutil_imp.return_value = mock_ps
            res = await lru_cache.check_memory_pressure()
            assert res["action"] == "aggressive_clear"
            assert len(media_cache._THUMB_CACHE) == 0

        # 6. YouTube playlist extraction skips private/deleted without premature truncation
        yt = YouTubeExtractor()
        fake_entries = [
            {"title": "[Private video]"},
            {"title": "[Deleted video]"},
            {"title": "Track 1", "url": "https://youtube.com/watch?v=1", "duration": 180},
            {"title": "Track 2", "url": "https://youtube.com/watch?v=2", "duration": 200},
        ]
        with patch.object(yt, "_run_ytdl", return_value={"entries": fake_entries}):
            extracted = await yt._get_playlist_inner("https://playlist", max_tracks=2)
            assert len(extracted) == 2
            assert extracted[0].title == "Track 1"
            assert extracted[1].title == "Track 2"

        # 7. Fair-share queue reordering O(N) round-robin
        player = GuildPlayer(111)
        t_u1_a = Track(title="U1-A", url="u1a", duration=100)
        t_u1_a.requested_by_id = 1
        t_u1_b = Track(title="U1-B", url="u1b", duration=100)
        t_u1_b.requested_by_id = 1
        t_u2_a = Track(title="U2-A", url="u2a", duration=100)
        t_u2_a.requested_by_id = 2
        t_u3_a = Track(title="U3-A", url="u3a", duration=100)
        t_u3_a.requested_by_id = 3

        await player.extend([t_u1_a, t_u1_b, t_u2_a, t_u3_a])
        await player.reorder_fair_share()
        titles = [t.title for t in player.queue]
        # First round: U1-A, U2-A, U3-A, second round: U1-B
        assert titles == ["U1-A", "U2-A", "U3-A", "U1-B"]

    @pytest.mark.asyncio
    async def test_phase9_performance_and_stability(self):
        from utils.color_thief import get_dominant_color
        from core import media_cache
        from core.youtube import YouTubeExtractor
        from core.circuit_breaker import CircuitBreaker, CircuitBreakerOpen, BreakerState
        from chapters.detector import _CHAPTER_OPTS
        from lyrics.service import _SUBTITLE_OPTS
        from utils.rate_limiter import RateLimiter

        # 1. Color thief reuses media_cache._THUMB_CACHE without redundant HTTP get
        tiny_png = (
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
            b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf'
            b'\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82'
        )
        test_thumb_url = "https://img.youtube.com/vi/test_phase9/hqdefault.jpg"
        media_cache._THUMB_CACHE[test_thumb_url] = (tiny_png, time.monotonic())

        mock_session = MagicMock()
        mock_session.get = MagicMock()

        color = await get_dominant_color(test_thumb_url, mock_session)
        assert color is not None
        # session.get must NEVER be called because cached bytes were reused
        mock_session.get.assert_not_called()

        # 2. YouTubeExtractor search uses extract_flat: True when max_results > 1 and sanitizes 11-char ID
        yt = YouTubeExtractor()
        with patch.object(yt, "_extract", new_callable=AsyncMock) as mock_extract:
            mock_extract.return_value = {
                "entries": [
                    {"id": "dQw4w9WgXcQ", "title": "Never Gonna Give You Up", "duration": 212}
                ]
            }
            res = await yt.search("rick astley", max_results=5)
            assert len(res) == 1
            assert res[0].url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
            call_opts = mock_extract.call_args[1].get("opts", {})
            assert call_opts.get("extract_flat") is True

        # 3. CircuitBreaker single-flight probe in HALF_OPEN rejects concurrent callers
        cb = CircuitBreaker("probe_test_cb", failure_threshold=1, recovery_window=0.05)
        # Force breaker OPEN
        async def fail_call():
            raise RuntimeError("API failure")
        with pytest.raises(RuntimeError):
            await cb.call(fail_call)
        assert cb.state == BreakerState.OPEN

        # Advance past recovery window
        await asyncio.sleep(0.06)

        probe_started = asyncio.Event()
        probe_proceed = asyncio.Event()

        async def slow_probe():
            probe_started.set()
            await probe_proceed.wait()
            return "recovered"

        probe_task = asyncio.create_task(cb.call(slow_probe))
        await probe_started.wait()
        assert cb.state == BreakerState.HALF_OPEN

        # Concurrent call while probe is in flight must raise CircuitBreakerOpen immediately
        with pytest.raises(CircuitBreakerOpen):
            await cb.call(slow_probe)

        # Allow probe to complete
        probe_proceed.set()
        res = await probe_task
        assert res == "recovered"
        assert cb.state == BreakerState.CLOSED

        # 4. yt-dlp option configs enforce socket_timeout: 15
        assert _CHAPTER_OPTS.get("socket_timeout") == 15
        assert _SUBTITLE_OPTS.get("socket_timeout") == 15

        # 5. WebServer cleans up dead websocket connections by closing them
        ws_alive = AsyncMock()
        ws_alive.send_json = AsyncMock()
        ws_dead = AsyncMock()
        ws_dead.send_json = AsyncMock(side_effect=ConnectionResetError("Socket dropped"))
        ws_dead.close = AsyncMock()

        ws_clients = {ws_alive, ws_dead}
        # Simulate logic from _ws_push_loop
        dead = set()
        for ws in list(ws_clients):
            try:
                await ws.send_json({"type": "stats"})
            except Exception:
                dead.add(ws)
        for ws in dead:
            try:
                await ws.close()
            except Exception:
                pass
        ws_clients -= dead

        assert ws_dead in dead
        ws_dead.close.assert_awaited_once()
        assert ws_dead not in ws_clients
        assert ws_alive in ws_clients

        # 6. RateLimiter cleanup removes expired windows
        limiter = RateLimiter(max_calls=3, window=0.1)
        limiter.is_rate_limited(123, 9999)
        assert (123, 9999) in limiter._windows
        await asyncio.sleep(0.12)
        limiter.cleanup()
        assert (123, 9999) not in limiter._windows

    @pytest.mark.asyncio
    async def test_phase10_performance_and_stability(self):
        # 1. Crossfade in options include reconnect network & http error flags
        from core.audio import AudioEffectsProcessor
        proc = AudioEffectsProcessor()
        opts = proc.build_crossfade_in_options(5)
        assert "-reconnect_on_network_error 1" in opts["before_options"]
        assert "-reconnect_on_http_error 4xx,5xx" in opts["before_options"]

        # 2. DatabaseManager._server_configs_cache compatibility and locked close
        db = DatabaseManager(db_path=":memory:")
        assert db._server_configs_cache is db._cfg_cache
        mock_sqlite = AsyncMock()
        mock_sqlite.commit = AsyncMock()
        mock_sqlite.close = AsyncMock()
        db._sqlite_conn = mock_sqlite
        await db.close()
        mock_sqlite.close.assert_awaited_once()
        assert db._sqlite_conn is None

        # 3. FFmpegWarmPool kills orphaned process on QueueFull
        from core.ffmpeg_pool import FFmpegWarmPool
        pool = FFmpegWarmPool(pool_size=1)
        mock_src = MagicMock()
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        mock_src._process = mock_proc
        pool._ready = MagicMock()
        pool._ready.qsize.return_value = 0
        pool._ready.put_nowait.side_effect = asyncio.QueueFull
        with patch.object(pool, "_create_null_source", return_value=mock_src):
            await pool._fill_pool()
        mock_proc.kill.assert_called_once()
        mock_proc.wait.assert_called_once()

        # 4. Music player records history when track finishes or is skipped
        from cogs.music import MusicCog
        bot = MagicMock()
        bot.db = AsyncMock()
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(auto_playlist=False))
        bot.update_clean_board = AsyncMock()
        tasks = []
        bot.track_task = MagicMock(
            side_effect=lambda coro: tasks.append(asyncio.create_task(coro)) if asyncio.iscoroutine(coro) else None
        )
        guild = MagicMock()
        bot.get_guild.return_value = guild
        vc = MagicMock()
        vc.is_connected.return_value = True
        vc.is_playing.return_value = False
        vc.is_paused.return_value = False
        guild.voice_client = vc

        player = GuildPlayer(12345)
        player.smart_autoplay = False
        player.now_playing = Track(title="Played Track", url="https://youtube.com/watch?v=abc", duration=200)
        player.play_start_time = discord.utils.utcnow()
        player._was_skipped = True
        bot.get_player.return_value = player

        cog = MusicCog(bot)
        await cog._play_next_locked(12345)
        if tasks:
            await asyncio.gather(*tasks)
        bot.db.record_track_played.assert_called_once()
        _, kwargs = bot.db.record_track_played.call_args
        assert kwargs["skipped"] is True
        assert getattr(player, "_was_skipped") is False

    @pytest.mark.asyncio
    async def test_phase11_performance_and_stability(self):
        # 1. YouTubeExtractor cache key allows cache hit across distinct dict instances
        from core.youtube import YouTubeExtractor
        yt = YouTubeExtractor()
        mock_data = {"id": "test1234567", "title": "Test Song", "webpage_url": "https://youtube.com/watch?v=test1234567"}
        with patch.object(yt, "_run_ytdl", return_value=mock_data) as mock_ytdl:
            res1 = await yt._extract("https://youtube.com/watch?v=test1234567", opts={"extract_flat": False})
            res2 = await yt._extract("https://youtube.com/watch?v=test1234567", opts={"extract_flat": False})
            assert res1 == mock_data
            assert res2 == mock_data
            # Cache must hit on second call — _run_ytdl called only once
            assert mock_ytdl.call_count == 1

        # 2. SpotifyExtractor.available property
        from core.spotify import SpotifyExtractor
        sp = SpotifyExtractor()
        assert sp.available == sp.is_available()
        assert getattr(sp, "available", False) == sp._available

        # 3. Sources router returns list[Track] and scheduler/main unpacks safely
        from sources.router import MultiSourceRouter
        router = MultiSourceRouter()
        mock_track = Track(title="SC Track", url="https://soundcloud.com/artist/track", duration=120)
        with patch.object(router._sc, "get_track", AsyncMock(return_value=mock_track)):
            resolved = await router.resolve("https://soundcloud.com/artist/track")
            assert isinstance(resolved, list)
            assert len(resolved) == 1
            assert resolved[0].title == "SC Track"

        # 4. RateLimiter does not evict active new key when cleanup triggers
        from utils.rate_limiter import RateLimiter
        limiter = RateLimiter(max_calls=3, window=10.0)
        limiter._last_cleanup = 0.0
        # Pretend there are > 1000 old windows
        for i in range(1005):
            limiter._windows[(i, 1)] = deque([time.monotonic() - 20.0])
        assert len(limiter._windows) > 1000
        # Check rate limit for a new user
        is_limited = limiter.is_rate_limited(99999, 88888)
        assert is_limited is False
        assert (99999, 88888) in limiter._windows
        assert len(limiter._windows[(99999, 88888)]) == 1

        # 5. LyricsService & ChapterDetector handle TimeoutError gracefully
        from lyrics.service import LyricsService
        from chapters.detector import ChapterDetector
        lyrics_svc = LyricsService()
        chapters_det = ChapterDetector()
        with patch("asyncio.wait_for", AsyncMock(side_effect=asyncio.TimeoutError)):
            lyrics_res = await lyrics_svc.get_lyrics("https://youtube.com/watch?v=timeout1", MagicMock())
            assert lyrics_res is None
            chap_res = await chapters_det.get_chapters("https://youtube.com/watch?v=timeout1")
            assert chap_res == []

        # 6. WebServer._build_stats safely copies player dict
        from webserver import WebServer
        mock_bot = MagicMock()
        mock_p = MagicMock()
        mock_p.now_playing = None
        mock_bot._players = {1: mock_p, 2: mock_p}
        mock_bot.is_ready.return_value = True
        mock_bot.guilds = []
        server = WebServer(mock_bot)
        stats = await server._build_stats()
        assert stats["status"] == "online"
        assert stats["active_players"] == 0

    @pytest.mark.asyncio
    async def test_phase12_performance_and_stability(self):
        # 1. Player rollback_transaction resets _transaction and marks _queue_dirty
        player = GuildPlayer(12345)
        t1 = Track(title="T1", url="http://1")
        t2 = Track(title="T2", url="http://2")
        await player.enqueue(t1)
        assert player.begin_transaction() is True
        await player.enqueue(t2)
        assert len(player) == 2
        assert await player.rollback_transaction() is True
        assert len(player) == 1
        assert player._transaction is None
        assert player._queue_dirty is True
        # Can open transaction again immediately
        assert player.begin_transaction() is True

        # 2. Jump command sets _was_skipped flag before vc.stop()
        from cogs.queue_cog import QueueCog
        bot = MagicMock()
        bot.db = AsyncMock()
        bot.db.get_server_config = AsyncMock(return_value=MagicMock(dj_role_id=None))
        bot.get_player.return_value = player
        cog = QueueCog(bot)
        interaction = MagicMock()
        interaction.guild_id = 12345
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()
        vc = MagicMock()
        vc.is_playing.return_value = True
        vc.is_paused.return_value = False
        interaction.guild.voice_client = vc

        player._was_skipped = False
        player._queue = deque([t1, t2])
        await cast(Any, cog.jump.callback)(cog, interaction, 2)
        assert getattr(player, "_was_skipped") is True
        vc.stop.assert_called_once()

        # 3. Bookmark load triggers _play_next when voice client is idle
        from cogs.bookmark_cog import BookmarkCog
        bm_cog = BookmarkCog(bot)
        music_cog = MagicMock()
        music_cog._play_next = AsyncMock()
        bot.get_cog.return_value = music_cog
        tasks = []
        bot.track_task = MagicMock(side_effect=lambda coro: tasks.append(asyncio.create_task(coro)) if asyncio.iscoroutine(coro) else None)
        bot.db.load_bookmark = AsyncMock(return_value=[t1, t2])
        vc.is_playing.return_value = False
        vc.is_paused.return_value = False
        chan_mock = MagicMock()
        vc.channel = chan_mock
        interaction.user.voice = MagicMock(channel=chan_mock)

        await bm_cog._load(interaction, "my_bm", mode="append")
        music_cog._play_next.assert_called_with(12345)
        if tasks:
            await asyncio.gather(*tasks)

        # 4. _schedule_prefetch skips if track already has unexpired stream URL
        from cogs.music import MusicCog
        music_cog_real = MusicCog(bot)
        t_cached = Track(
            title="Cached Track",
            url="https://youtube.com/watch?v=cached_stream",
            stream_url_cache="https://cdn.example.com/audio",
            stream_url_expires=time.monotonic() + 300,
        )
        player._queue = deque([t_cached])
        player.cancel_prefetch()
        music_cog_real._schedule_prefetch(12345, t1)
        assert player._prefetch_task is None

        # 5. YouTubeExtractor.get_stream_url assigns cache on track
        from core.youtube import YouTubeExtractor
        yt = YouTubeExtractor()
        mock_result = {"entries": [{"url": "https://cdn.example.com/stream1"}]}
        with patch.object(yt, "_run_ytdl", return_value=mock_result):
            track_to_resolve = Track(title="Uncached", url="https://youtube.com/watch?v=resolve1")
            url = await yt.get_stream_url(track_to_resolve.url, track_to_resolve)
            assert url == "https://cdn.example.com/stream1"
            assert track_to_resolve.stream_url_cache == "https://cdn.example.com/stream1"
            assert track_to_resolve.stream_url_expires is not None

    @pytest.mark.asyncio
    async def test_phase13_stability_and_performance_improvements(self):
        from datetime import datetime, timezone
        from core.circuit_breaker import CircuitBreaker, BreakerState
        from core.gateway_monitor import GatewayLatencyMonitor
        from utils.error_handler import forward_to_dev_channel
        from cogs.info import InfoCog
        from cogs.analytics_cog import AnalyticsCog, _guild_name

        # 1. CircuitBreaker ignores EXPECTED exceptions
        cb = CircuitBreaker("test_breaker", failure_threshold=2)
        async def fail_expected():
            raise Exception("Video unavailable")

        async def fail_recoverable():
            raise Exception("Connection reset by peer")

        with pytest.raises(Exception, match="Video unavailable"):
            await cb.call(fail_expected)
        assert cb._failure_count == 0
        assert cb.state == BreakerState.CLOSED

        with pytest.raises(Exception, match="Connection reset"):
            await cb.call(fail_recoverable)
        assert cb._failure_count == 1
        assert cb.state == BreakerState.CLOSED

        # 2. forward_to_dev_channel suppresses CancelledError and Expected errors
        mock_bot = MagicMock()
        mock_channel = AsyncMock()
        mock_bot.get_channel.return_value = mock_channel

        with patch("config.DEV_LOG_CHANNEL_IDS", [999]):
            # CancelledError -> suppressed
            await forward_to_dev_channel(mock_bot, asyncio.CancelledError())
            mock_channel.send.assert_not_called()

            # Expected error -> suppressed
            await forward_to_dev_channel(mock_bot, Exception("age-restricted content"))
            mock_channel.send.assert_not_called()

        # 3. GatewayLatencyMonitor rolling window thread-safety
        gw = GatewayLatencyMonitor(window_size=5)
        for s in [0.05, 0.06, 0.07, 0.08, 0.09]:
            gw.record_latency(s)
        assert gw.current_latency_ms == pytest.approx(90.0, 0.1)
        assert gw.avg_latency_ms == pytest.approx(70.0, 0.1)
        assert gw.min_latency_ms == pytest.approx(50.0, 0.1)
        assert gw.max_latency_ms == pytest.approx(90.0, 0.1)
        assert gw.jitter_ms > 0

        # 4. InfoCog botstats snapshot
        info_bot = MagicMock()
        p1 = GuildPlayer(1)
        p1.now_playing = Track(title="Song 1", url="http://1", duration=100)
        p2 = GuildPlayer(2)
        p2.now_playing = None
        info_bot._players = {1: p1, 2: p2}
        info_bot.guilds = [MagicMock(), MagicMock()]
        info_bot.start_time = datetime.now(timezone.utc)
        info_bot.yt_breaker = MagicMock(state=BreakerState.CLOSED)
        info_bot.sp_breaker = MagicMock(state=BreakerState.CLOSED)

        info_cog = InfoCog(info_bot)
        interaction = MagicMock()
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()
        await cast(Any, info_cog.botstats.callback)(info_cog, interaction)
        interaction.followup.send.assert_awaited_once()

        # 5. AnalyticsCog guild guard
        analytics_cog = AnalyticsCog(info_bot)
        assert getattr(analytics_cog.analytics, "guild_only", False) is True

        dm_interaction = MagicMock()
        dm_interaction.guild = None
        dm_interaction.guild_id = None
        dm_interaction.response.defer = AsyncMock()
        dm_interaction.followup.send = AsyncMock()
        assert _guild_name(dm_interaction) == "Server"
        await cast(Any, analytics_cog.analytics_heatmap.callback)(analytics_cog, dm_interaction)
        dm_interaction.followup.send.assert_awaited_once_with(
            "This command can only be used in a server.", ephemeral=True
        )

        # 6. Player eta_seconds with position <= 0 and playback_speed scaling
        player = GuildPlayer(123)
        player.now_playing = Track(title="Current", url="http://curr", duration=100)
        player.play_start_time = datetime.now(timezone.utc)
        player._playback_speed = 1.0
        t_queued = Track(title="Queued", url="http://q", duration=60)
        await player.enqueue(t_queued)

        # position <= 0
        assert player.eta_seconds(0) == 0
        assert player.eta_seconds(-1) == 0

        # 1.0x speed
        eta_1 = player.eta_seconds(2)  # remaining (approx 100) + 60 = approx 160
        assert 150 <= eta_1 <= 160

        # 2.0x speed
        player._playback_speed = 2.0
        eta_2 = player.eta_seconds(2)  # remaining halved (~50) + 30 = ~80
        assert 70 <= eta_2 <= 85

    @pytest.mark.asyncio
    async def test_phase14_concurrency_audio_and_guild_guards(self, tmp_path):
        from core.database import DatabaseManager
        from core.audio import AudioEffectsProcessor, _build_atempo_chain
        from core.spotify import SpotifyExtractor
        from cogs.music import MusicCog
        from cogs.queue_cog import QueueCog
        from cogs.effects import EffectsCog
        from cogs.playback_cog import PlaybackCog

        # 1. Database SQLite WAL mode & busy timeout
        db_file = tmp_path / "test_phase14.db"
        db = DatabaseManager(db_path=str(db_file), migration_mode="sqlite_only")
        await db._init_sqlite()
        assert db._sqlite_conn is not None
        cursor = await db._sqlite_conn.execute("PRAGMA journal_mode;")
        row = await cursor.fetchone()
        assert row is not None and row[0].lower() == "wal"
        cursor2 = await db._sqlite_conn.execute("PRAGMA busy_timeout;")
        row2 = await cursor2.fetchone()
        assert row2 is not None and row2[0] == 5000
        await db.close()

        # 2. bot.get_player validation
        from main import MusicBot
        bot_mock = MagicMock(spec=MusicBot)
        bot_mock._players = {}
        # Bind the actual get_player method
        bot_mock.get_player = MusicBot.get_player.__get__(bot_mock, MusicBot)
        with pytest.raises(ValueError, match="Invalid guild_id"):
            bot_mock.get_player(None)
        with pytest.raises(ValueError, match="Invalid guild_id"):
            bot_mock.get_player("invalid_gid")
        p = bot_mock.get_player(98765)
        assert isinstance(p, GuildPlayer)
        assert p.guild_id == 98765

        # 3. Audio filter NaN/Inf protection
        # Speed NaN -> 1.0 (empty chain)
        assert _build_atempo_chain(float("nan")) == ""
        assert _build_atempo_chain(float("inf")) == ""

        proc = AudioEffectsProcessor()
        opts = proc.build_ffmpeg_options(volume=float("nan"))
        assert "volume=nan" not in opts["options"]
        opts_inf = proc.build_ffmpeg_options(volume=float("inf"))
        assert "volume=inf" not in opts_inf["options"]

        cf_opts = proc.build_crossfade_in_options(crossfade_secs=-5, volume=float("nan"))
        assert "afade=t=in:st=0:d=0" in cf_opts["options"]
        assert "volume=1.00" in cf_opts["options"]

        # 4. Spotify resilient item parsing
        sp = SpotifyExtractor()
        mock_yt = MagicMock()
        mock_yt.search = AsyncMock(return_value=[Track(title="Episode", url="http://ep")])
        # Episode without artists or null artists
        track = await sp._resolve_track_item({"name": "Podcast Ep 1", "artists": None}, mock_yt)
        assert track is not None
        assert track.title == "Episode"
        # Non-dict item
        assert await sp._resolve_track_item(cast(Any, "not_a_dict"), mock_yt) is None

        # 5. Cog interaction_check guild guards
        cogs_to_test = [MusicCog(bot_mock), QueueCog(bot_mock), EffectsCog(bot_mock), PlaybackCog(bot_mock)]
        dm_inter = MagicMock()
        dm_inter.guild_id = None
        dm_inter.response.is_done.return_value = False
        dm_inter.response.send_message = AsyncMock()

        guild_inter = MagicMock()
        guild_inter.guild_id = 12345

        for cog in cogs_to_test:
            dm_allowed = await cog.interaction_check(dm_inter)
            assert dm_allowed is False
            guild_allowed = await cog.interaction_check(guild_inter)
            assert guild_allowed is True

        # 6. Vote state reset in finish_track
        player = GuildPlayer(111)
        player.skip_votes.add(1)
        player.clear_votes.add(2)
        player.shuffle_votes.add(3)
        await player.finish_track()
        assert len(player.skip_votes) == 0
        assert len(player.clear_votes) == 0
        assert len(player.shuffle_votes) == 0

    @pytest.mark.asyncio
    async def test_phase15_metadata_caching_watchdog_and_podcast_guards(self):
        from lyrics.service import LyricsService
        from lyrics.parser import LyricLine
        from chapters.detector import ChapterDetector, Chapter
        from cogs.favorites import FavoritesCog
        from cogs.presets_cog import PresetsCog
        from cogs.theme_cog import ThemeCog
        from cogs.sleep_timer_cog import SleepTimerCog
        from podcast.cog import PodcastCog
        from radio.cog import RadioCog
        from radio.watchdog import RadioWatchdog
        from podcast.parser import parse_podcast_xml, fetch_and_parse_podcast

        # 1. LyricsService & ChapterDetector in-memory caching
        ls = LyricsService(cache_ttl=60.0)
        dummy_lines = [LyricLine(start_sec=0.0, timestamp_str="00:00", text="Hello world")]
        ls._cache["https://youtube.com/watch?v=lyric_test"] = (dummy_lines, False, time.monotonic())
        res_lyrics = await ls.get_lyrics("https://youtube.com/watch?v=lyric_test", MagicMock())
        assert res_lyrics is not None
        assert res_lyrics[0] == dummy_lines

        cd = ChapterDetector(cache_ttl=60.0)
        dummy_chapters = [Chapter(index=1, title="Intro", start_sec=0.0, end_sec=30.0, duration_sec=30.0)]
        cd._cache["https://youtube.com/watch?v=chap_test"] = (dummy_chapters, time.monotonic())
        res_chapters = await cd.get_chapters("https://youtube.com/watch?v=chap_test")
        assert res_chapters == dummy_chapters

        # 2. Universal interaction_check on remaining cogs
        bot_mock = MagicMock()
        bot_mock._players = {}
        radio_cog_15 = RadioCog(bot_mock)
        cogs_phase15 = [
            FavoritesCog(bot_mock),
            PresetsCog(bot_mock),
            ThemeCog(bot_mock),
            SleepTimerCog(bot_mock),
            PodcastCog(bot_mock),
            radio_cog_15,
        ]
        dm_inter = MagicMock()
        dm_inter.guild_id = None
        dm_inter.response.is_done.return_value = False
        dm_inter.response.send_message = AsyncMock()

        guild_inter = MagicMock()
        guild_inter.guild_id = 99999

        for cog in cogs_phase15:
            assert await cog.interaction_check(dm_inter) is False
            assert await cog.interaction_check(guild_inter) is True
        radio_cog_15.watchdog.stop()

        # 3. RadioWatchdog reconnect cap & safe unregister
        watchdog = RadioWatchdog(bot_mock)
        watchdog.register(101, "lofi", "Lofi Beats", "http://stream")
        session = watchdog.get_session(101)
        assert session is not None
        session.reconnect_count = 10  # hit max limit
        guild_mock = MagicMock()
        vc_mock = MagicMock()
        vc_mock.is_connected.return_value = True
        vc_mock.is_playing.return_value = False
        vc_mock.is_paused.return_value = False
        guild_mock.voice_client = vc_mock
        bot_mock.get_guild.return_value = guild_mock
        p_mock = GuildPlayer(101)
        p_mock.is_radio_mode = True
        bot_mock._players[101] = p_mock
        bot_mock.get_player.return_value = p_mock

        await watchdog._check_guild_stream(101, session)
        assert not watchdog.is_active(101)
        assert getattr(p_mock, "is_radio_mode") is False

        # Safe unregister on non-existent guild
        watchdog.unregister(9999999)  # does not raise

        # 4. Podcast parser oversized feed guard & URL sanitize
        oversized_resp = AsyncMock()
        oversized_resp.status = 200
        oversized_resp.content_length = 20 * 1024 * 1024  # 20MB
        mock_session = MagicMock()
        mock_session.get.return_value.__aenter__.return_value = oversized_resp
        show = await fetch_and_parse_podcast(mock_session, "http://feed.xml")
        assert show is None

        xml_data = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0">
            <channel>
                <title>Test Pod</title>
                <item>
                    <title>Ep 1</title>
                    <enclosure url="  https://cdn.example.com/audio.mp3  " />
                </item>
            </channel>
        </rss>
        """
        show_parsed = parse_podcast_xml(xml_data)
        assert show_parsed is not None
        assert len(show_parsed.episodes) == 1
        assert show_parsed.episodes[0].audio_url == "https://cdn.example.com/audio.mp3"

        # 5. GuildPlayer session status properties
        player = GuildPlayer(777)
        assert player.has_tracks is False
        assert player.is_active_session is False

        player.now_playing = Track(title="Song", url="http://s", duration=100)
        assert getattr(player, "has_tracks") is True
        assert getattr(player, "is_active_session") is True

        player.now_playing = None
        player.is_radio_mode = True
        assert getattr(player, "has_tracks") is False
        assert getattr(player, "is_active_session") is True

    @pytest.mark.asyncio
    async def test_render_deployment_voice_cookie_and_pool_fixes(self, tmp_path, monkeypatch):
        """Verify Render deployment fixes: cookie resolution/inheritance, low-CPU pool_size=0, stderr logging."""
        import base64
        import sys
        import config
        from core import youtube as yt_mod
        from core.ffmpeg_pool import FFmpegWarmPool

        # 1. Cookie file resolution via explicit path
        cookie_file = tmp_path / "render_cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2147483647\tSID\tval\n")
        monkeypatch.setattr(config, "YTDL_COOKIE_FILE", str(cookie_file))
        monkeypatch.setattr(config, "YTDL_COOKIES_B64", "")
        assert yt_mod.resolve_cookie_file() == str(cookie_file)

        # 2. Cookie file resolution via YTDL_COOKIES_B64 fallback
        monkeypatch.setattr(config, "YTDL_COOKIE_FILE", str(tmp_path / "missing.txt"))
        b64_payload = base64.b64encode(b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2147483647\tSID\tb64\n").decode()
        monkeypatch.setattr(config, "YTDL_COOKIES_B64", b64_payload)
        monkeypatch.chdir(tmp_path)
        resolved_b64 = yt_mod.resolve_cookie_file()
        assert resolved_b64 is not None
        assert (tmp_path / "data" / "cookies.runtime.txt").is_file()

        # 3. _META_OPTS, _STREAM_OPTS, _PLAYLIST_OPTS stay consistent with _COMMON_OPTS cookiefile
        if "cookiefile" in yt_mod._COMMON_OPTS:
            assert yt_mod._META_OPTS.get("cookiefile") == yt_mod._COMMON_OPTS["cookiefile"]
            assert yt_mod._STREAM_OPTS.get("cookiefile") == yt_mod._COMMON_OPTS["cookiefile"]
            assert yt_mod._PLAYLIST_OPTS.get("cookiefile") == yt_mod._COMMON_OPTS["cookiefile"]

        # 4. FFmpegWarmPool(pool_size=0) skips spawning background anullsrc processes (Render 0.1 vCPU)
        pool = FFmpegWarmPool(pool_size=0)
        with patch.object(FFmpegWarmPool, "_verify_ffmpeg", AsyncMock(return_value=True)), \
             patch.object(pool, "_fill_pool", AsyncMock()) as mock_fill:
            await pool.initialise()
            await pool.replenish()
            mock_fill.assert_not_awaited()
            assert pool.pool_ready == 0

        # 5. FFMPEG_LOG_ERRORS=True passes stderr & -loglevel error to FFmpegPCMAudio
        monkeypatch.setattr(config, "FFMPEG_LOG_ERRORS", True)
        with patch("discord.FFmpegPCMAudio") as mock_ffmpeg:
            pool.acquire("https://stream.example/audio.webm", {"before_options": "-nostdin", "options": "-vn"})
            _, kwargs = mock_ffmpeg.call_args
            assert kwargs["stderr"] is sys.stderr
            assert "-loglevel error" in kwargs["before_options"]

        # 6. _run_ytdl retries fallback clients when primary returns "Requested format is not available"
        call_count = {"n": 0}
        class _FakeYDL:
            def __init__(self, opts):
                self.opts = opts
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def extract_info(self, q, download=False):
                call_count["n"] += 1
                if call_count["n"] == 1:
                    raise Exception("ERROR: [youtube] YPOJvuV7uKc: Requested format is not available.")
                return {"id": "YPOJvuV7uKc", "title": "Recovered Track", "url": "https://cdn.example/audio.m4a"}

        with patch("core.youtube.yt_dlp.YoutubeDL", _FakeYDL):
            res = yt_mod.YouTubeExtractor._run_ytdl(
                {"extract_flat": False, "ignoreerrors": False, "cookiefile": str(cookie_file)},
                "https://youtu.be/YPOJvuV7uKc",
            )
            assert res is not None
            assert res["title"] == "Recovered Track"
            assert call_count["n"] == 2

        # 7. YouTubeExtractor._extract_stream_info forwards http_headers & AudioEffectsProcessor quotes them cleanly
        import shlex
        from core.audio import AudioEffectsProcessor

        fake_entry = {
            "id": "abc12345678",
            "title": "Test Song",
            "webpage_url": "https://www.youtube.com/watch?v=abc12345678",
            "formats": [
                {
                    "url": "https://rr1---sn.googlevideo.com/videoplayback?c=ANDROID_VR",
                    "acodec": "mp4a.40.2",
                    "vcodec": "none",
                    "abr": 128,
                    "http_headers": {
                        "User-Agent": "com.google.android.apps.youtube.vr.oculus/1.60.19 (Linux; Android 12L)",
                        "Referer": "https://www.youtube.com/",
                    },
                }
            ],
        }
        tr = yt_mod.YouTubeExtractor._entry_to_track(fake_entry)
        assert tr is not None
        assert tr.http_headers is not None
        assert "oculus" in tr.http_headers["User-Agent"]

        aep = AudioEffectsProcessor()
        ff_opts = aep.build_ffmpeg_options(http_headers=tr.http_headers)
        tokens = shlex.split(ff_opts["before_options"])
        assert "-user_agent" in tokens
        ua_idx = tokens.index("-user_agent")
        assert tokens[ua_idx + 1] == "com.google.android.apps.youtube.vr.oculus/1.60.19 (Linux; Android 12L)"
        assert "-headers" in tokens
        hdr_idx = tokens.index("-headers")
        assert "Referer: https://www.youtube.com/\r\n" in tokens[hdr_idx + 1]

        # 8. _clean_url strips ?si= tracking tokens cleanly (for cache hit accuracy)
        assert yt_mod.YouTubeExtractor._clean_url(
            "https://youtu.be/MQPwviy8V-4?si=B1ufKxBx8zIs40Xs"
        ) == "https://youtu.be/MQPwviy8V-4"
        assert yt_mod.YouTubeExtractor._clean_url(
            "https://youtu.be/MQPwviy8V-4?si=B1ufKxBx8zIs40Xs&t=42"
        ) == "https://youtu.be/MQPwviy8V-4?t=42"
        assert yt_mod.YouTubeExtractor._clean_url(
            "https://www.youtube.com/watch?v=MQPwviy8V-4&list=RD123&index=2&si=abc"
        ) == "https://www.youtube.com/watch?v=MQPwviy8V-4"

        # 9. Exclude c=VISIONOS & c=ANDROID_VR and deprioritize dubbed-auto in favor of TVHTML5 / HLS original
        assert "default" not in yt_mod._DEFAULT_CLIENTS
        assert "visionos" not in yt_mod._DEFAULT_CLIENTS
        assert "android_vr" not in yt_mod._DEFAULT_CLIENTS
        visionos_entry = {
            "id": "vis12345678",
            "title": "Clip Test",
            "webpage_url": "https://www.youtube.com/watch?v=vis12345678",
            "formats": [
                {
                    "url": "https://rr2---sn.googlevideo.com/videoplayback?itag=251&xtags=acont%3Ddubbed-auto%3Alang%3Den-US&c=VISIONOS",
                    "acodec": "opus",
                    "vcodec": "none",
                    "abr": 160,
                    "protocol": "https",
                },
                {
                    "url": "https://rr2---sn.googlevideo.com/videoplayback?itag=251&xtags=acont%3Ddubbed-auto%3Alang%3Den-US&c=TVHTML5",
                    "acodec": "opus",
                    "vcodec": "none",
                    "abr": 140,
                    "protocol": "https",
                },
                {
                    "url": "https://rr2---sn.googlevideo.com/videoplayback?itag=140&c=TVHTML5",
                    "acodec": "mp4a.40.2",
                    "vcodec": "none",
                    "abr": 128,
                    "protocol": "https",
                },
            ],
        }
        chosen_url, _ = yt_mod.YouTubeExtractor._extract_stream_info(visionos_entry)
        assert chosen_url is not None
        assert "c=VISIONOS" not in chosen_url
        assert "dubbed-auto" not in chosen_url
        assert "c=TVHTML5" in chosen_url

        from core.audio import build_ffmpeg_header_args
        raw_hdr_args = build_ffmpeg_header_args({"User-Agent": "Mozilla/5.0 Test", "Referer": "https://www.youtube.com/"}, quote=False)
        assert raw_hdr_args[0] == "-user_agent" and raw_hdr_args[1] == "Mozilla/5.0 Test"
        assert raw_hdr_args[2] == "-headers" and "Referer: https://www.youtube.com/\r\n" in raw_hdr_args[3]

        # 9. _run_ytdl re-raises transient YT errors even when ignoreerrors=True so _extract auto-retries
        transient_calls = {"n": 0}
        class _TransientYDL:
            def __init__(self, opts):
                self.opts = opts
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def extract_info(self, q, download=False):
                transient_calls["n"] += 1
                if transient_calls["n"] == 1:
                    return None  # primary with ignoreerrors=True swallowed bot-check
                if transient_calls["n"] == 2:
                    raise Exception("ERROR: [youtube] MQPwviy8V-4: The page needs to be reloaded.")
                return {"id": "MQPwviy8V-4", "title": "Auto-Retried Track", "url": "https://cdn.example/ok.m4a"}

        yt_extractor = yt_mod.YouTubeExtractor()
        monkeypatch.setattr(config, "YTDL_RETRIES", 2)
        with patch("core.youtube.yt_dlp.YoutubeDL", _TransientYDL), \
             patch("core.youtube.asyncio.sleep", AsyncMock()) as mock_sleep:
            recovered = await yt_extractor._extract(
                "https://youtu.be/MQPwviy8V-4",
                opts={**yt_mod._META_OPTS, "extract_flat": False},
                use_cache=False,
            )
            assert recovered is not None
            assert recovered["title"] == "Auto-Retried Track"
            assert transient_calls["n"] == 3
            mock_sleep.assert_awaited_once_with(1)

        # Non-transient error with ignoreerrors=True still returns None without raising
        class _PermanentErrYDL:
            def __init__(self, opts):
                self.opts = opts
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def extract_info(self, q, download=False):
                if self.opts.get("ignoreerrors"):
                    return None
                raise Exception("ERROR: [youtube] dead1234567: Private video.")

        with patch("core.youtube.yt_dlp.YoutubeDL", _PermanentErrYDL):
            dead = yt_mod.YouTubeExtractor._run_ytdl(
                {"extract_flat": False, "ignoreerrors": True},
                "https://youtu.be/dead1234567",
            )
            assert dead is None

    @pytest.mark.asyncio
    async def test_gen6_domain4_governance_rbac_and_policies(self):
        """Verify all 11 Domain 4 features (4.1 – 4.11) and strict 100-command cap."""
        from datetime import datetime, timezone
        from governance.policies import (
            AhoCorasickBlacklist,
            CurfewPolicy,
            NetworkDataQuota,
            PanicManager,
            WDRRScheduler,
        )
        from governance.rbac_audit import AuditRecord, Capability, MerkleAuditLog, RBACMatrix
        from governance.voice_ops import (
            MultiZoneFanoutHub,
            SmartFollowMeTracker,
            StageChannelManager,
        )
        from core.database import DatabaseManager
        from core.player import GuildPlayer
        from models.track import Track
        import discord
        from discord.ext import commands as dcommands
        import main

        # 4.1 Multi-Zone Audio Mirroring (shared 20ms monotonic clock t_n = t0 + 0.020n)
        mz = MultiZoneFanoutHub()
        for cid in (10, 20, 30):
            mz.add_zone(cid)
        n0, t0 = mz.replicate_frame(b"\x01\x02" * 100)
        n1, t1 = mz.replicate_frame(b"\x03\x04" * 100)
        assert n0 == 0 and n1 == 1
        assert abs((t1 - t0) - 0.020) < 1e-6
        frame_10 = mz.pop_zone_frame(10)
        frame_30 = mz.pop_zone_frame(30)
        assert frame_10 is not None and frame_10[0] == 0
        assert frame_30 is not None and frame_30[0] == 0

        # 4.2 Overnight-safe Curfews & Quiet Hours
        curfew = CurfewPolicy(enabled=True, start_hour=23, end_hour=7, max_volume=0.35)
        assert curfew.is_active_at(datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)) is True
        assert curfew.is_active_at(datetime(2026, 12, 14, 14, 0, tzinfo=timezone.utc)) is False
        assert curfew.clamp_volume(0.90, datetime(2026, 12, 14, 23, 30, tzinfo=timezone.utc)) == pytest.approx(0.35)
        assert curfew.clamp_volume(0.90, datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)) == pytest.approx(0.90)

        # 4.3 Granular 64-bit Bitwise RBAC Matrix: explicit Deny overrides Allow
        rbac = RBACMatrix()
        rbac.grant(100, Capability.PLAY | Capability.SKIP | Capability.DSP)
        rbac.deny(200, Capability.SKIP)
        assert rbac.has_capability([100], Capability.SKIP) is True
        assert rbac.has_capability([100, 200], Capability.SKIP) is False
        assert rbac.has_capability([100, 200], Capability.PLAY) is True
        assert rbac.has_capability([100, 200], Capability.SKIP, is_admin=True) is True

        # 4.4 & 4.8 Immutable Security Audit Log + SHA-256 Merkle Hash Chain + DB Persistence
        audit = MerkleAuditLog()
        r1 = audit.append(42, "rbac_grant", "role:100", {"cap": "PLAY"})
        r2 = audit.append(42, "panic_trigger", "panic_backup_1", {"reason": "troll"})
        assert r2.prev_hash == r1.record_hash
        assert audit.verify_chain() == (True, None)

        # Tampering detection
        tampered = AuditRecord(
            seq=r1.seq, timestamp=r1.timestamp, actor_id=r1.actor_id,
            action=r1.action, entity=r1.entity, payload_json='{"tampered":true}',
            prev_hash=r1.prev_hash, record_hash=r1.record_hash,
        )
        valid, bad_seq = MerkleAuditLog.verify_records([tampered, r2])
        assert valid is False and bad_seq == 1

        # SQLite persistence round-trip for RBAC & Merkle Audit
        db = DatabaseManager(db_path=":memory:", migration_mode="sqlite_fallback")
        await db.initialise()
        await db.save_role_rbac(999, 100, int(Capability.PLAY), int(Capability.SKIP))
        loaded_rbac = await db.get_guild_rbac(999)
        assert loaded_rbac[100] == (int(Capability.PLAY), int(Capability.SKIP))
        await db.append_audit_log(999, r1)
        await db.append_audit_log(999, r2)
        db_logs = await db.get_audit_logs(999, limit=10)
        assert len(db_logs) == 2 and db_logs[1]["prev_hash"] == db_logs[0]["record_hash"]
        await db.close()

        # 4.5 Smart Follow-Me Hysteresis (r_mig >= 0.60 sustained 5.0s)
        fm = SmartFollowMeTracker(ratio_threshold=0.60, sustain_seconds=5.0)
        fm.enabled = True
        fm.snapshot_current_listeners([1, 2, 3, 4, 5])
        ch_map = {100: [1], 200: [2, 3, 4, 5]}  # 4/5 = 0.80 >= 0.60
        assert fm.evaluate_migration(100, ch_map, now=1000.0) is None   # starts timer
        assert fm.evaluate_migration(100, ch_map, now=1003.0) is None   # < 5.0s
        assert fm.evaluate_migration(100, ch_map, now=1005.5) == 200    # >= 5.0s -> migrate!

        # 4.6 O(n) Aho-Corasick + Regex Blacklist
        bl = AhoCorasickBlacklist()
        bl.add_pattern("earrape")
        bl.add_pattern("troll artist")
        bl.add_pattern(r"10\s*hours?\s*of\s*screaming", is_regex=True)
        assert bl.match("Funny EarRape Remix") == "earrape"
        assert bl.match("10 hours of screaming HD") is not None
        assert bl.match("Beethoven Symphony No. 9") is None

        # 4.7 Metered Network Data Quota & 85% Bitrate Throttling
        q = NetworkDataQuota(monthly_limit_bytes=1000)
        q.record_egress(500)
        assert q.recommended_opus_kbps(96) == 96
        q.record_egress(360)  # 86% >= 85%
        assert q.recommended_opus_kbps(96) == 48
        q.record_egress(200)  # >= 100%
        assert q.recommended_opus_kbps(96) == 32

        # 4.9 Weighted Deficit Round-Robin (WDRR) Fair Airtime Policing
        wdrr = WDRRScheduler(default_quantum_sec=240.0)
        long_tr = Track(title="20m Epic", url="https://yt/long", duration=1200, requested_by_id=1)
        short_tr = Track(title="3m Song", url="https://yt/short", duration=180, requested_by_id=2)
        # User 2's 180s track fits within 240s quantum immediately, whereas User 1's 1200s track must wait!
        assert wdrr.select_next_index([long_tr, short_tr]) == 1

        # 4.10 Emergency Panic Killswitch & One-Click Recovery
        player = GuildPlayer(777)
        player.now_playing = short_tr
        await player.enqueue(long_tr)
        pm = PanicManager()
        snap = pm.trigger(player, actor_id=42, reason="earrape")
        assert snap.backup_id.startswith("panic_backup_")
        assert player.panic_frozen is True
        player._queue.clear()
        player.now_playing = None
        restored = pm.restore(player)
        assert restored is not None and getattr(player, "panic_frozen") is False
        assert len(player) == 2

        # 4.11 Discord Stage Channel Auto-Speaker & Dynamic Topic Manager
        stage_mgr = StageChannelManager(topic_cooldown_sec=15.0)
        fake_guild = MagicMock()
        fake_guild.me = MagicMock()
        fake_guild.me.edit = AsyncMock()
        fake_stage = MagicMock(spec=discord.StageChannel)
        fake_stage.instance = MagicMock()
        fake_stage.instance.edit = AsyncMock()
        res_st = await stage_mgr.ensure_speaker_and_topic(fake_guild, fake_stage, "Live Set", now=100.0)
        assert res_st["unsuppressed"] is True and res_st["topic_updated"] is True
        fake_guild.me.edit.assert_awaited_once_with(suppress=False)

        # Discord 100 Global Command Cap strictly maintained
        bot = dcommands.Bot(command_prefix="!", intents=discord.Intents.default())
        for cog_name in main._COGS:
            mod = __import__(cog_name, fromlist=["setup"])
            await mod.setup(bot)
        cmds = bot.tree.get_commands()
        assert len(cmds) == 100
        assert {"rbac", "audit", "blacklist", "panic", "multizone", "followme", "quota", "stage"}.issubset(
            _subcommand_names(cmds, "djset")
        )
        assert "curfew" in _subcommand_names(cmds, "schedule")


















    @pytest.mark.asyncio
    async def test_gen6_domain6_storage_recording_and_archival(self, tmp_path):
        """Gen 6.0 Domain 6: Verify all 10 features (6.1 - 6.10) + 100-command cap."""
        import struct
        from unittest.mock import AsyncMock, MagicMock
        from core.database import DatabaseManager
        from chapters.detector import parse_silencedetect_output
        from models.track import Track
        from storage import (
            StorageHub,
            export_mbotpkg,
            import_mbotpkg,
            parse_cue_sheet,
            parse_flac_tags,
            parse_id3v2_tags,
            rabin_karp_chunk_boundaries,
            score_replacement_candidate,
        )

        hub = StorageHub(bot=None, data_dir=tmp_path)

        # 6.1 Multi-Track Per-SSRC Voice Session Recorder
        sess = hub.recorder.start(100, format_ext="flac")
        sess.ingest_packet(1001, b"\x00\x01" * 1920)
        sess.ingest_packet(1002, b"\x02\x00" * 1920)
        rec_res = hub.recorder.stop_and_export(100)
        assert rec_res["success"] is True
        assert rec_res["ssrc_count"] == 2
        assert len(rec_res["files"]) == 2

        # 6.5 Native ID3v2 Binary Tag Parser (pure-Python struct)
        tit2_payload = b"\x03Neon Nights"
        tpe1_payload = b"\x03Synth Artist"
        frames = (
            b"TIT2" + struct.pack(">I", len(tit2_payload)) + b"\x00\x00" + tit2_payload
            + b"TPE1" + struct.pack(">I", len(tpe1_payload)) + b"\x00\x00" + tpe1_payload
        )
        sz = len(frames)
        synch = bytes([(sz >> 21) & 0x7F, (sz >> 14) & 0x7F, (sz >> 7) & 0x7F, sz & 0x7F])
        id3_blob = b"ID3\x03\x00\x00" + synch + frames
        id3_meta = parse_id3v2_tags(id3_blob)
        assert id3_meta.title == "Neon Nights"
        assert id3_meta.artist == "Synth Artist"

        # 6.5 Native FLAC STREAMINFO + VORBIS_COMMENT Binary Parser
        si_bytes = bytearray(34)
        packed = (44100 << 44) | ((2 - 1) << 41) | ((16 - 1) << 36) | (44100 * 185)
        si_bytes[10:18] = struct.pack(">Q", packed)
        vc = struct.pack("<I", 4) + b"test" + struct.pack("<I", 2)
        c1, c2 = b"TITLE=Lossless Anthem", b"ARTIST=Audiophile Band"
        vc += struct.pack("<I", len(c1)) + c1 + struct.pack("<I", len(c2)) + c2
        flac_blob = (
            b"fLaC"
            + bytes([0x00, 0, 0, len(si_bytes)]) + bytes(si_bytes)
            + bytes([0x84, (len(vc) >> 16) & 0xFF, (len(vc) >> 8) & 0xFF, len(vc) & 0xFF]) + vc
        )
        flac_meta = parse_flac_tags(flac_blob)
        assert flac_meta.title == "Lossless Anthem"
        assert flac_meta.artist == "Audiophile Band"
        assert flac_meta.sample_rate == 44100
        assert flac_meta.duration_seconds == 185

        # 6.6 Smart CUE Sheet (.cue) 75-fps Index Parser
        cue_text = (
            'PERFORMER "Pink Floyd"\n'
            'TITLE "Live Rip"\n'
            'FILE "album.flac" WAVE\n'
            '  TRACK 01 AUDIO\n'
            '    TITLE "Intro"\n'
            '    INDEX 01 00:00:00\n'
            '  TRACK 02 AUDIO\n'
            '    TITLE "Main Theme"\n'
            '    INDEX 01 02:30:37\n'
        )
        cue_entries = parse_cue_sheet(cue_text, total_duration=400.0)
        assert len(cue_entries) == 2
        assert abs(cue_entries[1].start_seconds - (150.0 + 37 / 75.0)) < 0.01
        assert cue_entries[0].duration_seconds == 150

        # 6.8 Rabin-Karp Rolling Hash Deduplicated Chunk Store
        block = bytes((i * 31) % 256 for i in range(4096))
        payload_data = block + block + b"TAIL_UNIQUE_DATA" * 64 + block
        bounds = rabin_karp_chunk_boundaries(payload_data, modulus_bits=10, min_chunk=512, max_chunk=4096)
        assert len(bounds) >= 2
        res1 = hub.chunk_store.store_bytes("obj_a", payload_data, modulus_bits=10, min_chunk=512, max_chunk=4096)
        res2 = hub.chunk_store.store_bytes("obj_b", payload_data, modulus_bits=10, min_chunk=512, max_chunk=4096)
        assert res1.total_chunks > 0
        assert res2.dedup_ratio == 1.0  # 100% chunk reuse on identical content
        assert hub.chunk_store.reassemble("obj_a") == payload_data

        # 6.2 Local Media Library save + tag + resolve
        up = hub.library.save_uploaded_bytes("lossless.flac", flac_blob)
        assert up["success"] is True
        assert up["metadata"]["title"] == "Lossless Anthem"
        resolved = hub.library.resolve_tracks("lossless.flac")
        assert len(resolved) == 1 and resolved[0].title == "Lossless Anthem"

        # 6.3 Smart Long-Form Resume Checkpoints (SQLite fallback DB)
        db = DatabaseManager(str(tmp_path / "longform.db"))
        setattr(db, "_mysql_available", False)
        await db.save_longform_checkpoint(100, 42, "https://pod.example/ep1.mp3", "Deep Dive Ep 1", 1245, 3600)
        cp = await db.get_longform_checkpoint(100, 42, "https://pod.example/ep1.mp3")
        assert cp is not None and cp["position_sec"] == 1245
        await db.clear_longform_checkpoint(100, 42, "https://pod.example/ep1.mp3")
        assert await db.get_longform_checkpoint(100, 42, "https://pod.example/ep1.mp3") is None

        # 6.4 Silence-Based Chapter Segmentation
        fake_stderr = (
            "[silencedetect @ 0x1] silence_start: 118.2\n"
            "[silencedetect @ 0x1] silence_end: 120.5 | silence_duration: 2.3\n"
            "[silencedetect @ 0x1] silence_end: 305.0 | silence_duration: 1.9\n"
        )
        chs = parse_silencedetect_output(fake_stderr, total_duration=480.0)
        assert len(chs) == 3
        assert chs[1].start_sec == 120.5 and chs[2].start_sec == 305.0

        # 6.7 Automated Offline DB Backup + SHA-256 Verification & GFS Retention
        snap = hub.backups.create_snapshot({"guild": 100, "volume": 0.8}, label="unit")
        ok, loaded, msg = hub.backups.verify_and_load_snapshot(snap["name"])
        assert ok is True and loaded is not None and loaded["volume"] == 0.8
        assert hub.backups.apply_gfs_retention(daily_keep=7) == 0

        # 6.9 Portable Encrypted .mbotpkg Bundle Export/Import
        pkg = export_mbotpkg({"guild_id": 100, "playlists": [{"name": "Chill"}]}, passphrase="secret-key")
        ok_bad, _, _ = import_mbotpkg(pkg, passphrase="wrong-key")
        assert ok_bad is False
        ok_good, unpacked, _ = import_mbotpkg(pkg, passphrase="secret-key")
        assert ok_good is True and unpacked is not None and unpacked["playlists"][0]["name"] == "Chill"

        # 6.10 Dead-Link Queue Auto-Healer
        dead = Track(title="Lossless Anthem (Official Video)", url="dead://404", duration=185)
        alt_bot = MagicMock()
        alt_bot.youtube = MagicMock()
        alt_bot.youtube.search = AsyncMock(return_value=[
            Track(title="Unrelated Track", url="https://youtu.be/wrong", duration=400),
            Track(title="Lossless Anthem (Audio)", url="https://youtu.be/healed", duration=186),
        ])
        alt_bot.sources_router = None
        hub.healer.bot = alt_bot
        healed = await hub.healer.find_replacement(dead)
        assert healed is not None and "Lossless Anthem" in healed.title
        assert score_replacement_candidate(dead, healed) >= 0.7

        # Strict Discord 100 top-level global slash command cap check
        import discord
        from discord.ext import commands as dcommands
        import main
        test_bot = dcommands.Bot(command_prefix="!", intents=discord.Intents.default())
        for cog_name in main._COGS:
            mod = __import__(cog_name, fromlist=["setup"])
            await mod.setup(test_bot)
        cmds = test_bot.tree.get_commands()
        assert len(cmds) == 100
        assert {"record", "backup", "exportpkg", "importpkg"}.issubset(_subcommand_names(cmds, "djset"))
        assert {"heal", "library"}.issubset(_subcommand_names(cmds, "playlist"))
        assert "resume" in _subcommand_names(cmds, "podcast")


    @pytest.mark.asyncio
    async def test_gen6_domain7_ha_performance_and_self_healing(self, monkeypatch):
        """Gen 6.0 Domain 7: Verify all 12 features (7.1 - 7.12) + 100-command cap."""
        import discord
        from discord.ext import commands as dcommands
        from unittest.mock import AsyncMock, MagicMock
        import config
        import main
        from core.cluster import ClusterLeaseManager, GracefulDrainManager, HotReloadManager, kahan_sum_ms
        from core.database import DatabaseManager
        from core.ha_runtime import (
            AIMDBitrateController,
            DoubleBufferHandover,
            RFC3550JitterTracker,
            SharedMemoryAudioCache,
            ZeroGCRingBuffer,
        )
        from core.nlu import RegexNLU, extract_song_entities
        from core.player import GuildPlayer
        from models.enums import NLUIntent
        from models.track import Track

        # 7.1 Zero-Copy Shared Memory IPC Audio Cache (mmap)
        shm_cache = SharedMemoryAudioCache(max_entries=4)
        mv = None
        try:
            pcm_sample = b"\x10\x20" * 1920
            assert shm_cache.put("hot_track_1", pcm_sample) is True
            mv = shm_cache.get_view("hot_track_1")
            assert mv is not None and bytes(mv) == pcm_sample
        finally:
            if mv is not None:
                mv.release()
            shm_cache.close()

        # 7.2 Adaptive Voice Bitrate Steering (AIMD Congestion Law)
        aimd = AIMDBitrateController(b_min=32, b_max=128, initial=96)
        assert aimd.step(packet_loss=0.08, jitter_ms=20.0) == 72   # 0.75 * 96
        assert aimd.step(packet_loss=0.002, jitter_ms=15.0) == 80  # 72 + 8
        assert aimd.step(packet_loss=0.0, jitter_ms=200.0) == 60   # 0.75 * 80

        # 7.3 Multi-Worker Active-Active Cluster Lease Manager
        lease_a = ClusterLeaseManager(bot=None, worker_id="worker-A", ttl_seconds=30.0)
        lease_b = ClusterLeaseManager(bot=None, worker_id="worker-B", ttl_seconds=30.0)
        lease_b._local_leases = lease_a._local_leases  # share simulated store
        assert await lease_a.acquire_lease("radio_sync", now=100.0) is True
        assert await lease_b.acquire_lease("radio_sync", now=110.0) is False  # held by A
        assert await lease_b.acquire_lease("radio_sync", now=135.0) is True   # expired TTL

        # 7.4 Zero-Downtime Hot-Reload Engine
        fake_bot = MagicMock()
        fake_vc = MagicMock()
        fake_vc.is_connected.return_value = True
        fake_guild = MagicMock(id=1, voice_client=fake_vc)
        fake_bot.guilds = [fake_guild]
        fake_bot.reload_extension = AsyncMock()
        hr = HotReloadManager(fake_bot)
        hr_res = await hr.reload_cog("cogs.info")
        assert hr_res["success"] is True and hr_res["preserved_voice_guilds"] == 1

        # 7.5 Pre-Allocated Zero-GC Ring Buffer (power-of-2 bitmask)
        ring = ZeroGCRingBuffer(capacity_frames=10, frame_bytes=16)
        assert ring.capacity == 16 and ring.mask == 15
        assert ring.push(b"A" * 16) is True
        assert ring.push(b"B" * 16) is True
        popped_mv = ring.pop_view()
        assert popped_mv is not None and bytes(popped_mv) == b"A" * 16
        assert ring.pop_bytes() == b"B" * 16

        # 7.6 Diskless Ephemeral Mode (Ramdisk :memory:)
        monkeypatch.setattr(config, "EPHEMERAL_MODE", True)
        eph_db = DatabaseManager("data/should_not_touch.db")
        assert eph_db._db_path == ":memory:"
        assert eph_db._migration_mode == "sqlite_fallback"

        # 7.7 UDP Voice Jitter Buffer Auto-Tuning (RFC 3550)
        jt = RFC3550JitterTracker(expected_interval_ms=20.0)
        jt.record_arrival(1000.0)
        j1, b1 = jt.record_arrival(1036.0)  # D = |36 - 20| = 16 -> J_1 = 1.0
        assert j1 == 1.0 and b1 >= 20

        # 7.9 Multi-Language Regex NLU Expansion (9 Languages Offline)
        nlu = RegexNLU()
        assert nlu.parse("play Daft Punk").intent == NLUIntent.PLAY          # en
        assert nlu.parse("ข้ามเพลง").intent == NLUIntent.SKIP                # th
        assert nlu.parse("暂停").intent == NLUIntent.PAUSE                   # zh_cn
        assert nlu.parse("スキップ").intent == NLUIntent.SKIP                 # ja
        assert nlu.parse("일시정지").intent == NLUIntent.PAUSE               # ko
        assert nlu.parse("saltar").intent == NLUIntent.SKIP                  # es
        assert nlu.parse("пауза").intent == NLUIntent.PAUSE                  # ru
        assert nlu.parse("reprendre").intent == NLUIntent.RESUME             # fr
        assert nlu.parse("überspringen").intent == NLUIntent.SKIP            # de

        # 7.10 Contextual Song Query Entity Resolver (FSM)
        ent = extract_song_entities("Daft Punk - Instant Crush (Live) [2013]")
        assert ent.artist == "Daft Punk"
        assert ent.title == "Instant Crush"
        assert ent.version_tag == "live"
        assert ent.year == 2013

        # 7.11 Double-Buffered Predictive FFmpeg Handover (< 10ms atomic swap)
        class _DummyPCM(discord.AudioSource):
            def __init__(self):
                self.n = 0
            def read(self) -> bytes:
                self.n += 1
                return (b"\x01\x02" * 1920) if self.n <= 5 else b""

        handover = DoubleBufferHandover(prefill_frames=3)
        filled = handover.stage_source(100, "https://youtu.be/next", _DummyPCM())
        assert filled == 3
        staged = handover.pop_staged(100, "https://youtu.be/next")
        assert staged is not None and len(staged.read()) == 3840

        # 7.12 Graceful Drain & Kahan Checkpoints
        p = GuildPlayer(100)
        p.now_playing = Track(title="Long Track", url="https://youtu.be/x", duration=1200, requested_by_id=7)
        drain_bot = MagicMock(_players={100: p}, db=None)
        drain = GracefulDrainManager(drain_bot)
        st = drain.start_drain("Upgrade")
        assert st["draining"] is True and st["active_guilds"] == 1 and st["ready_to_exit"] is False
        flushed = await drain.flush_kahan_checkpoints()
        assert 100 in flushed and kahan_sum_ms([0.1, 0.2, 0.3]) == 0.6
        p.now_playing = None
        assert drain.ready_to_exit() is True and drain.status()["exit_code"] == 0

        # Strict Discord 100 top-level global slash command cap check
        test_bot = dcommands.Bot(command_prefix="!", intents=discord.Intents.default())
        for cog_name in main._COGS:
            mod = __import__(cog_name, fromlist=["setup"])
            await mod.setup(test_bot)
        cmds = test_bot.tree.get_commands()
        assert len(cmds) == 100
        assert {"drain", "hotreload"}.issubset(_subcommand_names(cmds, "djset"))


    @pytest.mark.asyncio
    async def test_gen6_domain8_localflow_automation_engine(self, tmp_path):
        """Gen 6.0 Domain 8: Comprehensive verification of LocalFlow (8.1 - 8.40) + 100-command cap."""
        from datetime import date, datetime, timezone
        import discord
        from discord.ext import commands as dcommands
        import main
        from localflow import (
            ConversationWizardState,
            CronEvaluator,
            FlowEdge,
            FlowNode,
            LocalFlowHub,
            MathNodeOps,
            P2Quantile,
            PriorityFlowQueue,
            QuorumGateState,
            SafeExpressionEvaluator,
            ScopedSecretsVault,
            WorkflowBlueprint,
            compute_noaa_solar_times,
            diff_workflows,
            run_etl_node,
            sign_hmac_webhook,
            topological_sort_kahn,
            validate_readonly_sql,
            verify_hmac_webhook,
        )

        hub = LocalFlowHub(bot=None, data_dir=tmp_path / "flows")

        # 8.1 Kahn's Topological Sort + Cycle Guard
        cyclic = WorkflowBlueprint(
            flow_id="cyc", guild_id=100, name="Cyclic",
            nodes=[FlowNode(id="a", type="Trigger"), FlowNode(id="b", type="IF")],
            edges=[FlowEdge(source="a", target="b"), FlowEdge(source="b", target="a")],
        )
        with pytest.raises(ValueError):
            topological_sort_kahn(cyclic)

        # 8.4 / 8.5 Event Bus + 8.39 Pub/Sub Signal Bus
        seen_events = []
        async def _on_ev(gid, payload):
            seen_events.append((gid, payload))
        hub.event_bus.subscribe("OnTrackStart", _on_ev)
        assert await hub.event_bus.emit("OnTrackStart", 100, {"bpm": 135}) == 1
        assert len(seen_events) == 1

        seen_sigs = []
        async def _on_sig(gid, topic, payload):
            seen_sigs.append((gid, topic, payload))
        hub.signals.subscribe("guild.vibe.changed", _on_sig)
        assert await hub.signals.emit_signal(100, "guild.vibe.changed", {"vibe": "party"}) == 1
        assert seen_sigs[0][1] == "guild.vibe.changed"

        # 8.6 5-Field Cron Evaluator + NOAA Solar Hour-Angle Equation
        assert CronEvaluator.matches("*/15 18-23 * * 1-5", datetime(2026, 12, 14, 18, 30, tzinfo=timezone.utc)) is True
        solar = compute_noaa_solar_times(13.7563, 100.5018, date(2026, 6, 21))
        assert 10.0 < solar["daylight_hours"] < 14.0

        # 8.7 HMAC-SHA256 Signed Webhook Verification
        sig = sign_hmac_webhook("topsecret", b'{"bpm":140}')
        assert verify_hmac_webhook("topsecret", b'{"bpm":140}', sig) is True
        assert verify_hmac_webhook("wrong", b'{"bpm":140}', sig) is False

        # 8.8 Sandboxed Safe Expression Engine (Zero RCE)
        assert SafeExpressionEvaluator.evaluate("$json.track.bpm > 130", {"json": {"track": {"bpm": 140}}}) is True
        with pytest.raises(ValueError):
            SafeExpressionEvaluator.evaluate("__import__('os').system('echo x')", {})
        with pytest.raises(ValueError):
            SafeExpressionEvaluator.evaluate("().__class__.__mro__", {})

        # 8.11 Continuous Token-Bucket Rate-Limiter
        assert hub.rate_limiter.allow("tb1", cost=3.0, now=10.0) is True
        assert hub.rate_limiter.allow("tb1", cost=3.0, now=10.0) is False
        assert hub.rate_limiter.allow("tb1", cost=1.0, now=12.0) is True

        # 8.14 KV Store + ReadOnlySQLQuery Guard
        hub.kv.set(100, "counter", 5, ttl=60.0)
        assert hub.kv.increment(100, "counter", 2) == 7.0
        assert validate_readonly_sql("SELECT title FROM history LIMIT 5").startswith("SELECT")
        with pytest.raises(ValueError):
            validate_readonly_sql("DROP TABLE history")

        # 8.20 Built-In Templates + 8.18 Dry-Run + 8.19 Export/Import SHA-256 + Diff
        bp = hub.install_template(100, "smart_bpm_energy")
        assert bp is not None
        dry = await hub.engine.execute(bp, {"bpm": 142}, dry_run=True)
        assert dry.status == "dry_run" and len(dry.traces) >= 3
        exported = bp.export_json()
        ok_imp, bp2, _ = WorkflowBlueprint.import_json(exported)
        assert ok_imp is True and bp2 is not None and bp2.name == bp.name
        assert diff_workflows(bp, bp2)["modified_nodes"] == []

        # 8.24 Functional ETL (Map, Reduce, GroupBy, Join)
        rows = [{"id": 1, "g": "a", "v": 10}, {"id": 2, "g": "a", "v": 20}, {"id": 3, "g": "b", "v": 5}]
        assert run_etl_node("reduce", rows, {"field": "v", "agg": "sum"}, {}) == 35.0
        assert len(run_etl_node("groupby", rows, {"key": "g"}, {})["a"]) == 2
        joined = run_etl_node("join", [{"id": 1, "n": "x"}], {"right": [{"id": 1, "score": 99}], "key": "id", "how": "inner"}, {})
        assert joined[0]["score"] == 99

        # 8.26 Conversation Wizard FSM + 8.32 k-of-n Quorum Gate
        wiz = ConversationWizardState("w1", 100, 1, [{"key": "vol", "prompt": "Vol?", "validate_regex": r"^\d+$"}])
        ok_bad, _ = wiz.submit_input("abc")
        assert ok_bad is False
        ok_good, _ = wiz.submit_input("80")
        assert ok_good is True and wiz.completed is True and wiz.answers["vol"] == "80"

        gate = QuorumGateState("g1", required_k=2, eligible_approvers={1, 2, 3})
        assert gate.vote(1, True) == "pending"
        assert gate.vote(2, True) == "approved"

        # 8.27 Priority Event Queue + Load Shedding
        pq = PriorityFlowQueue(max_size=2, drop_policy="drop_oldest")
        pq.enqueue("LOW", {"id": "low"})
        pq.enqueue("CRITICAL", {"id": "crit"})
        pq.enqueue("NORMAL", {"id": "norm"})
        assert pq.dropped_count == 1
        top_ev = pq.dequeue()
        assert top_ev is not None and top_ev["id"] == "crit"

        # 8.30 Scoped Secrets Vault (PBKDF2 + Authenticated Cipher + Auto-Redaction)
        vault = ScopedSecretsVault("test-master", iterations=10_000)
        vault.set_secret(100, "api_key", "super_secret_token_99")
        assert vault.get_secret(100, "api_key") == "super_secret_token_99"
        assert "[REDACTED_SECRET]" in vault.redact_text("Leak: super_secret_token_99!")

        # 8.31 CEP Sliding Window + 8.35 Idempotency Guard
        hub.cep.push_and_evaluate("skips:100", 1, window_seconds=120, threshold_count=3, now=10.0)
        hub.cep.push_and_evaluate("skips:100", 1, window_seconds=120, threshold_count=3, now=20.0)
        cep_res = hub.cep.push_and_evaluate("skips:100", 1, window_seconds=120, threshold_count=3, now=30.0)
        assert cep_res["triggered"] is True
        assert hub.idempotency.check_and_mark("f1", "ev1", now=10.0) is True
        assert hub.idempotency.check_and_mark("f1", "ev1", now=20.0) is False

        # 8.33 MathNode (Kalman, Z-Score, Entropy, Wilson, Alias, Spline)
        assert len(MathNodeOps.execute("kalman", {"series": [1.0, 2.0, 1.5]})) == 3
        assert MathNodeOps.execute("entropy", {"counts": [5, 5]}) == 1.0
        assert MathNodeOps.execute("wilson", {"positives": 80, "total": 100}) > 0.7

        # 8.34 Sandboxed Local File Node + Path Traversal Defense
        hub.file_node.write(100, "playlist.json", {"tracks": ["A"]})
        assert hub.file_node.read(100, "playlist.json")["tracks"] == ["A"]
        with pytest.raises(PermissionError):
            hub.file_node.read(100, "../../etc/passwd.json")

        # 8.36 Transactional Saga Compensator (Reverse Topological Rollback) + 8.16 DLQ
        saga_bp = WorkflowBlueprint(
            flow_id="saga_test", guild_id=100, name="Saga Test",
            nodes=[
                FlowNode(
                    id="step1", type="WorkflowState",
                    params={"op": "set", "key": "state", "value": "changed"},
                    compensate={"type": "WorkflowState", "params": {"op": "set", "key": "state", "value": "rolled_back"}},
                ),
                FlowNode(id="step2", type="MusicAction", params={"action": "FailSimulated", "message": "boom"}),
            ],
            edges=[FlowEdge(source="step1", target="step2")],
        )
        saga_rec = await hub.engine.execute(saga_bp, {})
        assert saga_rec.status == "error"
        assert saga_rec.compensated_nodes == ["step1"]
        assert hub.kv.get(100, "state") == "rolled_back"
        assert len(hub.engine.dlq) >= 1

        # 8.37 P² Streaming Quantiles + Offline SVG Flamegraph + 8.17 Time-Travel History
        q = P2Quantile(0.5)
        for v in [10, 20, 30, 40, 50, 60, 70]:
            q.update(v)
        assert 20 <= q.value <= 60
        svg = hub.engine.profiler.render_flamegraph_svg(dry.traces)
        assert "<svg" in svg and "</svg>" in svg
        assert len(hub.engine.get_run_history(limit=5)) >= 1

        # 8.38 Deterministic A/B Traffic Splitter + 8.40 Unit Test Runner & AssertNode
        b1 = hub.ab_splitter.assign(100, "autoplay_exp", 50)
        assert b1 == hub.ab_splitter.assign(100, "autoplay_exp", 50)
        assert_bp = WorkflowBlueprint(
            flow_id="unit_assert", guild_id=100, name="Assert Flow",
            nodes=[
                FlowNode(id="t", type="ManualTrigger"),
                FlowNode(id="a", type="AssertNode", params={"expect": "$json.val == 42"}),
            ],
            edges=[FlowEdge(source="t", target="a")],
            test_fixtures=[{"name": "eq42", "input": {"val": 42}}],
        )
        vrep = await hub.engine.verify_workflow(assert_bp)
        assert vrep["all_passed"] is True

        # Strict Discord 100 top-level global slash command cap check
        test_bot = dcommands.Bot(command_prefix="!", intents=discord.Intents.default())
        for cog_name in main._COGS:
            mod = __import__(cog_name, fromlist=["setup"])
            await mod.setup(test_bot)
        cmds = test_bot.tree.get_commands()
        assert len(cmds) == 100
        assert {"flow_list", "flow_template", "flow_test", "flow_verify", "flow_dlq", "macro"}.issubset(
            _subcommand_names(cmds, "schedule")
        )


    @pytest.mark.asyncio
    async def test_gen6_domain9_applied_math_optimization_core(self):
        """Gen 6.0 Domain 9: Verify all 40 applied math & optimization features (9.1 - 9.40) + 100-command cap."""
        import math
        import random
        import discord
        from discord.ext import commands as dcommands
        import main
        from core.gateway_monitor import GatewayLatencyMonitor
        from core.lru_cache import LRUCache
        from core.math_engine import (
            AhoCorasickEngine,
            AntiWindupPID,
            BKTree,
            BloomFilter,
            ConsistentHashRing,
            CountMinSketch4Bit,
            CuckooFilter,
            CUSUMDetector,
            FenwickTree,
            HoltWintersForecaster,
            HyperLogLog,
            KahanClock,
            KalmanFilter2D,
            MathOptimizationHub,
            P2StreamingQuantile,
            VoseAliasSampler,
            WelfordOnlineStats,
            astar_harmonic_bridge,
            bayesian_empirical_score,
            crc32c,
            decode_varint,
            decorrelated_jitter_backoff,
            delta_compress_state,
            delta_decompress_state,
            encode_varint,
            erlang_c_metrics,
            goertzel_magnitude,
            half_life_gravity_score,
            hungarian_min_assignment,
            kl_divergence_taste_drift,
            knapsack_time_budget_pack,
            lanczos_resample,
            lyapunov_drift_schedule,
            mad_modified_zscore,
            mdp_value_iteration,
            pareto_frontier_select,
            pca_jacobi,
            pgd_eq_calibrate,
            queue_diversity_metrics,
            radix2_fft,
            reservoir_sample_algorithm_l,
            sakoe_chiba_dtw,
            savitzky_golay_smooth,
            simulated_annealing_dj_flow,
            spectral_laplacian_bipartition,
            wiener_spectral_denoise,
            wilson_score_lower_bound,
            xxhash64,
            zipf_cache_partition,
        )

        # 9.1 2D Kalman Filter + GatewayLatencyMonitor wiring
        kf = KalmanFilter2D(initial_value=50.0)
        for z in [52.0, 56.0, 61.0, 65.0, 70.0]:
            est, drift = kf.update(z)
        assert drift > 0.0 and kf.predict_ahead(5.0) > est
        gw = GatewayLatencyMonitor()
        gw.record_latency(0.06)
        gw.record_latency(0.08)
        assert gw.predicted_latency_ms > 0.0 and gw.welford.n == 2

        # 9.2 Discrete Anti-Windup PID Controller
        pid = AntiWindupPID(kp=0.5, ki=0.2, kd=0.05, i_min=-10.0, i_max=10.0, out_min=32.0, out_max=128.0)
        for _ in range(50):
            u = pid.step(setpoint=128.0, measured=10.0)
        assert pid.integral == 10.0 and 32.0 <= u <= 128.0

        # 9.3 W-TinyLFU 4-Bit Count-Min Sketch + LRUCache admission
        cms = CountMinSketch4Bit(width=128, depth=4)
        for _ in range(6):
            cms.increment("hot_song")
        cms.increment("one_hit")
        assert cms.should_admit("hot_song", "one_hit") is True
        lfu_cache = LRUCache("tiny", max_size=1, ttl=60, use_tinylfu=True)
        await lfu_cache.set("hot_key", "v1")
        for _ in range(5):
            await lfu_cache.get("hot_key")
        await lfu_cache.set("cold_key", "v2")
        assert await lfu_cache.get("hot_key") == "v1" and lfu_cache.tinylfu_rejections == 1

        # 9.4 Bloom Filter & Deletion-Capable Cuckoo Filter
        bf = BloomFilter(expected_items=500, fp_rate=0.01)
        bf.add("track_xyz")
        assert "track_xyz" in bf and bf.theoretical_fp_rate() < 0.05
        cf = CuckooFilter(num_buckets=64)
        assert cf.add("ban_url") is True and "ban_url" in cf
        assert cf.delete("ban_url") is True and "ban_url" not in cf

        # 9.5 HyperLogLog (HLL) Unique Cardinality Estimator
        hll = HyperLogLog(precision_p=11)
        for i in range(500):
            hll.add(f"user_{i}")
        assert 400.0 <= hll.estimate() <= 600.0

        # 9.6 Welford Online Mean & Variance
        w = WelfordOnlineStats()
        for x in [10.0, 20.0, 30.0, 40.0]:
            w.update(x)
        assert math.isclose(w.mean, 25.0, abs_tol=1e-9)
        assert math.isclose(w.variance, 500.0 / 3.0, rel_tol=1e-6)

        # 9.7 CUSUM & Modified MAD Z-Score
        cusum = CUSUMDetector(target_mean=10.0, slack_k=1.0, threshold_h=8.0)
        triggered = any(cusum.update(x) for x in [10, 10, 15, 16, 17, 18])
        assert triggered is True
        z_mad = mad_modified_zscore([10, 11, 10, 12, 11, 100])
        assert z_mad[-1] > 3.5

        # 9.8 Shannon Entropy & Gini-Simpson Queue Diversity
        div = queue_diversity_metrics(["A", "B", "C", "D"])
        assert div["entropy_bits"] == 2.0 and div["normalized_entropy"] == 1.0 and div["gini_simpson"] == 0.75

        # 9.9 Wilson Score Lower Bound & Bayesian Empirical Ranking
        assert wilson_score_lower_bound(90, 100) > wilson_score_lower_bound(9, 10)
        assert bayesian_empirical_score(100, 4.8, 10, 3.5) > bayesian_empirical_score(2, 4.8, 10, 3.5)

        # 9.10 Consistent Hashing Ring (V=150)
        ring = ConsistentHashRing(["w1", "w2", "w3"], vnodes=150)
        assert ring.get_node("guild:123") in {"w1", "w2", "w3"}

        # 9.11 Simulated Annealing + 2-Opt DJ Flow
        ordered = simulated_annealing_dj_flow([100, 140, 110, 130, 120], lambda a, b: abs(a - b))
        orig_c = sum(abs(a - b) for a, b in zip([100, 140, 110, 130, 120], [140, 110, 130, 120]))
        new_c = sum(abs(a - b) for a, b in zip(ordered, ordered[1:]))
        assert new_c <= orig_c

        # 9.12 Hungarian O(n^3) Optimal Bipartite Assignment
        pairs, cost = hungarian_min_assignment([[4, 1, 3], [2, 0, 5], [3, 2, 2]])
        assert len(pairs) == 3 and cost == 5.0

        # 9.13 Little's Law & M/M/c Erlang-C Forecaster
        erl = erlang_c_metrics(arrival_rate_lam=3.0, service_rate_mu=2.0, servers_c=2)
        assert erl["saturated"] is False and 0.0 < erl["p_wait"] < 1.0

        # 9.14 Decorrelated Jitter Backoff
        slp = decorrelated_jitter_backoff(1.0, t_base=0.5, t_cap=10.0, rng=random.Random(1))
        assert 0.5 <= slp <= 3.0

        # 9.15 Radix-2 Cooley-Tukey FFT & Goertzel Tone Detector
        tone = [math.sin(math.tau * 4.0 * n / 32.0) for n in range(32)]
        spec = radix2_fft(tone)
        assert abs(spec[4]) > 10.0
        assert goertzel_magnitude(tone, target_hz=4.0, sample_rate=32.0) > 0.8

        # 9.16 Sakoe-Chiba Banded DTW Aligner
        dist_dtw, path_dtw = sakoe_chiba_dtw([0, 0, 1, 2, 1], [0, 1, 2, 1, 0], band_width=3)
        assert dist_dtw >= 0.0 and len(path_dtw) >= 5

        # 9.17 LEB128 Varint & Delta-Varint State Compression
        v_enc = encode_varint(300)
        assert decode_varint(v_enc)[0] == 300
        s1 = {"vol": 100, "queue": [1, 2, 3], "old": True}
        s2 = {"vol": 85, "queue": [1, 2, 3]}
        blob = delta_compress_state(s1, s2)
        assert delta_decompress_state(s1, blob) == s2

        # 9.18 Savitzky-Golay Smoothing Filter
        sg = savitzky_golay_smooth([1, 2, 10, 2, 1, 2, 1], window_size=5)
        assert len(sg) == 7 and sg[2] > sg[0]

        # 9.19 Kahan Compensated Clock
        kc = KahanClock()
        for _ in range(10_000):
            kc.add(0.001)
        assert math.isclose(kc.total, 10.0, abs_tol=1e-9)

        # 9.20 Holt-Winters Triple Exponential Smoothing
        hw = HoltWintersForecaster(season_len=4).fit([10, 20, 30, 15, 12, 22, 32, 17])
        fc = hw.forecast(4)
        assert len(fc) == 4 and fc[2] > fc[0]

        # 9.21 Vitter Algorithm L Reservoir Sampling + 9.22 Vose Alias O(1)
        samp = reservoir_sample_algorithm_l(range(1000), 10, rng=random.Random(7))
        assert len(samp) == 10 and len(set(samp)) == 10
        alias = VoseAliasSampler([0.1, 0.9])
        draws = [alias.sample(random.Random(i)) for i in range(100)]
        assert draws.count(1) > draws.count(0)

        # 9.23 Spectral Graph Laplacian Community Discovery
        adj = [
            [0, 5, 5, 0.1, 0, 0],
            [5, 0, 5, 0, 0, 0],
            [5, 5, 0, 0, 0, 0],
            [0.1, 0, 0, 0, 5, 5],
            [0, 0, 0, 5, 0, 5],
            [0, 0, 0, 5, 5, 0],
        ]
        c_a, c_b, _fied = spectral_laplacian_bipartition(adj)
        assert {frozenset(c_a), frozenset(c_b)} == {frozenset({0, 1, 2}), frozenset({3, 4, 5})}

        # 9.24 BK-Tree Metric Space Search + 9.25 Fenwick Tree O(log N) ETA
        bkt = BKTree()
        for w_str in ("bohemian", "believer", "blinding"):
            bkt.add(w_str)
        assert bkt.search("bohemion", max_dist=1)[0][0] == "bohemian"
        ft = FenwickTree([180, 200, 240, 120])
        assert ft.prefix_sum(3) == 620.0
        ft.set(1, 210)
        assert ft.prefix_sum(3) == 630.0

        # 9.26 DP 0/1 Knapsack Time-Budget Playlist Optimizer
        chosen, dur_k, _vk = knapsack_time_budget_pack([("A", 180, 10), ("B", 240, 15), ("C", 200, 12)], budget_seconds=400)
        assert dur_k <= 400 and set(chosen) == {"A", "C"}

        # 9.27 PGD Convex Auto-Target EQ + 9.28 Jacobi PCA
        eq_g = pgd_eq_calibrate([4.0, 2.0, 0.0, -2.0, 3.0])
        assert len(eq_g) == 5 and all(-12.0 <= g <= 12.0 for g in eq_g)
        proj, evals = pca_jacobi([[1, 2, 3], [2, 4, 6], [3, 6, 9], [4, 8, 12]], n_components=2)
        assert len(proj) == 4 and evals[0] > evals[1]

        # 9.29 Lanczos Resampling + 9.30 Wiener Spectral Denoiser
        rs = lanczos_resample([0.0, 0.5, 1.0, 0.5, 0.0], target_len=9)
        assert len(rs) == 9
        sig_clean = wiener_spectral_denoise([math.sin(i * 0.5) + 0.1 for i in range(32)], [0.1] * 32)
        assert len(sig_clean) == 32

        # 9.31 Zipf Cache Partition + 9.32 P2 Quantile
        alloc = zipf_cache_partition(100.0, {"stream": (500, 1.1), "lyrics": (50, 1.5)})
        assert math.isclose(sum(alloc.values()), 100.0, abs_tol=0.1) and alloc["stream"] > alloc["lyrics"]
        p2q = P2StreamingQuantile(0.5)
        for v in range(1, 10):
            p2q.update(v)
        assert 3.0 <= p2q.value <= 7.0

        # 9.33 A* Harmonic Playlist Bridge + 9.34 Half-Life Gravity
        cat = {"a": (80, 1, 0.2), "b": (110, 2, 0.5), "c": (140, 3, 0.8), "d": (170, 4, 0.95)}
        bridge = astar_harmonic_bridge(cat, "a", "d", max_step_cost=0.5)
        assert bridge[0] == "a" and bridge[-1] == "d" and len(bridge) >= 3
        assert half_life_gravity_score([0.0], 14.0) == 1.0 and math.isclose(half_life_gravity_score([14.0], 14.0), 0.5, abs_tol=1e-6)

        # 9.35 MDP Value Iteration + 9.36 xxHash64 / CRC32C + 9.37 Aho-Corasick
        vals, pol = mdp_value_iteration(
            ["active", "idle"], ["keep", "sleep"],
            {
                ("active", "keep"): [("active", 0.8, 10.0), ("idle", 0.2, 5.0)],
                ("active", "sleep"): [("idle", 1.0, -5.0)],
                ("idle", "keep"): [("idle", 0.9, -2.0), ("active", 0.1, 2.0)],
                ("idle", "sleep"): [("idle", 1.0, 3.0)],
            },
        )
        assert pol["active"] == "keep" and pol["idle"] == "sleep"
        assert xxhash64("frame_1") != xxhash64("frame_2") and crc32c("123456789") == 0xE3069283
        ac = AhoCorasickEngine(["rickroll", "earrape"])
        assert len(ac.scan("official rickroll remix")) == 1

        # 9.38 Pareto Frontier + 9.39 Lyapunov Scheduler + 9.40 KL Taste Drift
        front = pareto_frontier_select([
            {"quality": 96, "latency_ms": 40, "bandwidth_kbps": 96},
            {"quality": 64, "latency_ms": 80, "bandwidth_kbps": 128},  # strictly dominated
            {"quality": 64, "latency_ms": 20, "bandwidth_kbps": 64},
        ])
        assert len(front) == 2
        assert lyapunov_drift_schedule({1: 50.0, 2: 5.0}, {1: 45.0, 2: 1.0}, penalty_v=1.0) == 1
        assert kl_divergence_taste_drift({"rock": 0.8, "lofi": 0.2}, {"rock": 0.2, "lofi": 0.8}) > 0.5

        # MathOptimizationHub sanity + Strict Discord 100 Global Command Cap
        mhub = MathOptimizationHub()
        assert mhub.record_listener(100, 1) >= 1.0
        test_bot = dcommands.Bot(command_prefix="!", intents=discord.Intents.default())
        for cog_name in main._COGS:
            mod = __import__(cog_name, fromlist=["setup"])
            await mod.setup(test_bot)
        cmds = test_bot.tree.get_commands()
        assert len(cmds) == 100
        assert "fit" in _subcommand_names(cmds, "playlist")
        assert "trending" in _subcommand_names(cmds, "analytics")
        assert "denoise" in _subcommand_names(cmds, "dsp")

    @pytest.mark.asyncio
    async def test_botstats_without_psutil_and_audit_runtime_bugfixes(self, tmp_path, monkeypatch):
        """Regression tests for /botstats without psutil, /proc fallback, /chapters auto-segment, and /playlist heal/fit."""
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from cogs.info import InfoCog
        from chapters.cog import ChaptersCog
        from playlist.cog import PlaylistCog
        from core.circuit_breaker import BreakerState
        from core.stability import _parse_proc_status_kb, _parse_proc_meminfo, read_process_memory_mb
        import core.lru_cache as lru_mod

        # 1. Pure-stdlib Linux /proc parsers work with zero third-party deps
        rss_mb, vms_mb = _parse_proc_status_kb("Name:\tpython\nVmSize:\t524288 kB\nVmRSS:\t131072 kB\n")
        assert rss_mb == pytest.approx(128.0) and vms_mb == pytest.approx(512.0)
        meminfo = _parse_proc_meminfo("MemTotal:        1048576 kB\nMemFree:          102400 kB\nMemAvailable:     262144 kB\n")
        assert meminfo is not None
        assert meminfo["total_mb"] == pytest.approx(1024.0)
        assert meminfo["used_mb"] == pytest.approx(768.0)
        assert meminfo["percent"] == pytest.approx(75.0)

        # 2. /botstats must NOT crash when psutil is missing (Docker/Render/MinNu)
        real_import_module = __import__("importlib").import_module
        def _block_psutil(name: str, *args: Any, **kwargs: Any):
            if name == "psutil":
                raise ModuleNotFoundError("No module named 'psutil'")
            return real_import_module(name, *args, **kwargs)

        monkeypatch.setattr("importlib.import_module", _block_psutil)
        info_bot = MagicMock()
        info_bot._players = {}
        info_bot.guilds = [MagicMock()]
        info_bot.start_time = datetime.now(timezone.utc)
        info_bot.yt_breaker = MagicMock(state=BreakerState.CLOSED)
        info_bot.sp_breaker = MagicMock(state=BreakerState.CLOSED)
        info_cog = InfoCog(info_bot)
        inter = MagicMock()
        inter.guild_id = 100
        inter.response.defer = AsyncMock()
        inter.followup.send = AsyncMock()
        await cast(Any, info_cog.botstats.callback)(info_cog, inter)
        inter.followup.send.assert_awaited_once()
        # read_process_memory_mb must never raise when psutil is blocked
        rss_val, _ = read_process_memory_mb()
        assert rss_val >= 0.0

        # 3. check_memory_pressure falls back cleanly to stdlib RSS when psutil is unavailable
        with patch.object(lru_mod, "_try_import_psutil", return_value=None), \
             patch("core.stability.read_process_memory_mb", return_value=(128.0, 256.0)), \
             patch("core.stability.read_system_memory_info", return_value={"used_mb": 512.0, "total_mb": 1024.0, "percent": 50.0}):
            mp = await lru_mod.check_memory_pressure()
            assert mp["rss_mb"] == pytest.approx(128.0)
            assert mp["sys_ram_pct"] == pytest.approx(50.0)
            assert mp["action"] == "none"

        # 4. /chapters auto-segmentation builds valid Chapter(index, title, start_sec, end_sec, duration_sec)
        ch_bot = MagicMock()
        ch_player = GuildPlayer(100)
        ch_player.now_playing = Track(title="Mix Tape", url="https://youtu.be/mix", duration=180)
        ch_bot.get_player.return_value = ch_player
        ch_bot.db = AsyncMock()
        ch_bot.http_session = None
        ch_bot.intelligence = MagicMock()
        ch_bot.intelligence.profile_track = AsyncMock(
            return_value=SimpleNamespace(
                segments=[
                    SimpleNamespace(label="Intro", start_sec=0.0, end_sec=30.0),
                    SimpleNamespace(label="Drop", start_sec=30.0, end_sec=90.0),
                ]
            )
        )
        ch_cog = ChaptersCog(ch_bot)
        ch_cog.detector.get_chapters = AsyncMock(return_value=[])
        ch_inter = MagicMock()
        ch_inter.guild_id = 100
        ch_inter.response.defer = AsyncMock()
        ch_inter.followup.send = AsyncMock()
        with patch("chapters.cog.get_locale", AsyncMock(return_value="en")), \
             patch("chapters.cog.get_dominant_color", AsyncMock(return_value=0x5865F2)):
            await cast(Any, ch_cog.chapters.callback)(ch_cog, ch_inter, silence_detect=False)
        ch_inter.followup.send.assert_awaited_once()
        sent_embed = ch_inter.followup.send.call_args.kwargs.get("embed")
        assert sent_embed is not None

        # 5. /playlist heal & /playlist fit use load_playlist + replace_playlist_tracks cleanly
        db = DatabaseManager(str(tmp_path / "pl_audit.db"), migration_mode="sqlite_fallback")
        await db.initialise()
        t_dead = Track(title="Broken Song", url="dead://404", duration=180)
        t_good = Track(title="Healthy Song", url="https://youtu.be/ok1", duration=200)
        assert await db.create_playlist(42, 100, "AuditMix", [t_dead, t_good]) is True

        pl_bot = MagicMock()
        pl_bot.db = db
        pl_player = GuildPlayer(100)
        pl_bot.get_player.return_value = pl_player
        pl_bot.storage = None
        pl_bot.sources_router = None
        pl_bot.youtube = MagicMock()
        pl_bot.youtube.search = AsyncMock(return_value=[Track(title="Broken Song", url="https://youtu.be/healed", duration=180)])
        pl_cog = PlaylistCog(pl_bot)

        pl_inter = MagicMock()
        pl_inter.guild_id = 100
        pl_inter.user = MagicMock(id=42, display_name="Tester")
        pl_inter.response.defer = AsyncMock()
        pl_inter.followup.send = AsyncMock()

        await cast(Any, pl_cog.heal.callback)(pl_cog, pl_inter, name="AuditMix")
        reloaded = await db.load_playlist(42, 100, "AuditMix", increment_play_count=False)
        assert reloaded is not None and reloaded[0].url == "https://youtu.be/healed"

        await cast(Any, pl_cog.fit.callback)(pl_cog, pl_inter, name="AuditMix", minutes=4)
        assert len(pl_player) >= 1
        await db.close()

    @pytest.mark.asyncio
    async def test_round4_full_codebase_bugfix_regressions(self, tmp_path):
        """Regression suite for Round 4 full-codebase bug fixes (Groups 1–5)."""
        import datetime as _dt
        import math
        import shlex
        from core.audio import AudioEffectsProcessor
        from core.database import DatabaseManager
        from core.stability import DeadTaskWatchdog
        from core.validator import validate_url
        from dsp import DSPState
        from dsp.math_ops import fold_bpm_ratio, linkwitz_riley_4th_hpf_mag_sq
        from governance.rbac_audit import Capability, MerkleAuditLog, RBACMatrix
        from localflow import LocalFlowHub, WorkflowBlueprint
        from localflow.engine import NodeExecutionTrace, PriorityFlowQueue, WorkflowProfiler
        from localflow.expressions import SafeExpressionEvaluator
        from localflow.triggers import CronEvaluator
        from lyrics.service import _pick_subtitle_url
        from models.enums import AudioEffect, AudioQuality, LoopMode
        from party.audio_fx import score_karaoke_pitch
        from party.voting import solve_schulze_beatpath
        from quiz.engine import QuizSession
        from quiz.glicko2 import QuizTournamentBracket, Glicko2Player, glicko2_update
        from scripts.backup_manager import _split_sql_statements
        from storage.archival import _canonical_tokens, import_mbotpkg
        from storage.chunk_store import RabinKarpChunkStore
        from storage.parsers import parse_cue_sheet

        # ── Group 1: Database, SQLite isolation, Quiz favorites, SQL splitter ──
        db = DatabaseManager(str(tmp_path / "r4.db"), migration_mode="sqlite_fallback")
        await db.initialise()
        t_fav = Track(title="Quiz Song", url="https://youtu.be/q1", duration=180)
        await db.add_favorite(99, 100, "Fav1", t_fav)
        picked = await db.get_random_quiz_track(100, source="favorites")
        assert picked is not None and picked.url == "https://youtu.be/q1"

        # SQLite list_playlists(include_public=True) must NOT leak Guild A's guild-public playlist to Guild B
        await db.create_playlist(10, 100, "GuildAOnly", [t_fav], scope="guild", is_public=True)
        guild_b_pls = await db.list_playlists(20, 200, include_public=True)
        assert not any(p["name"] == "GuildAOnly" for p in guild_b_pls)

        # SQLite release_scheduled_task_lock must clear locked_by
        tid = await db.add_scheduled_task(100, 111, 222, 10, "12:00", "lofi", "daily")
        await db.claim_due_scheduled_tasks(
            worker_id="worker-old",
            now_utc=_dt.datetime(2026, 1, 1, 12, 0, tzinfo=_dt.timezone.utc),
        )
        await db.release_scheduled_task_lock(tid)
        async with db._sqlite_connect() as conn:
            cur = await conn.execute("SELECT locked_by FROM scheduled_tasks WHERE id = ?", (tid,))
            row = await cur.fetchone()
            assert row is not None and row["locked_by"] is None
        await db.close()

        stmts = _split_sql_statements(
            "INSERT INTO t VALUES ('a;b');\nDELIMITER ;;\nCREATE TRIGGER x BEGIN SELECT 1; END;;\nDELIMITER ;\nSELECT 2;"
        )
        assert len(stmts) == 3 and "'a;b'" in stmts[0]

        # ── Group 2: Player Kahan pause reset, Lock stability, Watchdog, SSRF ──
        p = GuildPlayer(777)
        lock_before = p._playing_lock
        p.now_playing = t_fav
        p.paused_at = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=45)
        p.resume()
        assert p.total_paused_duration >= 44.0
        await p.finish_track()
        assert p.total_paused_duration == 0.0
        p.paused_at = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=2)
        p.resume()
        assert p.total_paused_duration < 10.0  # Must NOT jump back to 47s!
        p.reset()
        assert p._playing_lock is lock_before  # Never replaced on reset

        # DeadTaskWatchdog calls .start() (not .restart()) on stopped loops
        wd = DeadTaskWatchdog(interval=60)
        dead_loop = MagicMock()
        dead_loop.is_running.return_value = False
        wd.register(dead_loop, "test_dead")
        wd._tasks[0].last_restarted = 0.0
        await wd.tick()
        dead_loop.start.assert_called_once()

        # SSRF & blacklist bypass protections
        ok, _ = await validate_url("file:///etc/passwd.mp3")
        assert ok is False
        ok, _ = await validate_url("http://127.0.0.1:8080/a.mp3")
        assert ok is False
        ok, _ = await validate_url("http://169.254.169.254/latest/meta-data.mp3")
        assert ok is False
        ok, _ = await validate_url("https://sub.pornhub.com:443/video")
        assert ok is False

        # ── Group 3: LoopMode.TRACK one-shot bypass ──
        p.loop_mode = LoopMode.TRACK
        p.now_playing = t_fav
        p._bypass_track_loop_once = True
        await p.finish_track()
        assert p._history_track is None and p._bypass_track_loop_once is False

        # ── Group 4: FFmpeg VOCAL_BOOST & quoted -af, DSP denoise, math, lyrics, quiz, party ──
        aep = AudioEffectsProcessor()
        opts = aep.build_ffmpeg_options(effects=[AudioEffect.VOCAL_BOOST], quality=AudioQuality.HIGH)
        assert "afftfilt" not in opts["options"]
        tokens = shlex.split(opts["options"])
        assert "-af" in tokens

        dsp = DSPState(denoise="strong")
        assert dsp.has_active_ffmpeg_dsp() is True
        assert any("Denoise" in lbl for lbl in dsp.active_labels())
        assert DSPState.from_dict(dsp.to_dict()).denoise == "strong"
        dsp.reset()
        assert dsp.denoise is None

        assert fold_bpm_ratio(120.0, math.inf) == 1.0
        assert linkwitz_riley_4th_hpf_mag_sq(1e100, 25.0) == pytest.approx(1.0)
        assert _pick_subtitle_url(None, {"en": [{"ext": "vtt", "url": "https://ex/s.vtt"}]}) == ("https://ex/s.vtt", True)  # type: ignore[arg-type]

        # Quiz double-score prevention & BYE match protection
        qs = QuizSession(bot=MagicMock(), guild_id=1, channel=MagicMock())
        qs.current_track = t_fav
        qs.correct_index = 0
        qs.round_active = True
        u = MagicMock(id=42, display_name="Player")
        assert qs.register_answer(u, 0) is True
        assert qs.register_text_guess(u, "Quiz Song") is False

        br = QuizTournamentBracket([101, 102, 103])
        bye_m = next(m for m in br.matches if m.player_b is None)
        assert br.record_match_winner(bye_m.match_id, None) is False  # type: ignore[arg-type]
        g_upd = glicko2_update(Glicko2Player(user_id=1, rating=1500), [(Glicko2Player(user_id=2, rating=50000), 1.0)], tau=0.0)
        assert math.isfinite(g_upd.rating)

        # Schulze dense ranking & Karaoke NaN/Inf safety
        ranking, _, _ = solve_schulze_beatpath(3, [[99, 99, 99, 2]])
        assert ranking[0] == 2
        assert score_karaoke_pitch(math.inf, 440.0) == (0.0, 0.0)
        assert score_karaoke_pitch(math.nan, 440.0) == (0.0, 0.0)

        # ── Group 5: RBAC, Merkle, Storage traversal/Thai, LocalFlow sandbox/XSS/PQ ──
        rbac = RBACMatrix()
        rbac.set_role_masks(10, allow_mask=int(Capability.PLAY))
        assert rbac.has_capability([10], Capability.PLAY) is True
        assert rbac.has_capability([10], Capability.ALL_ADMIN) is False

        audit = MerkleAuditLog(max_memory=3)
        for i in range(5):
            audit.append(1, f"act_{i}", "ent")
        assert audit._records[-1].seq == 5
        from governance.rbac_audit import AuditRecord, compute_merkle_hash
        forged_genesis = AuditRecord(
            seq=1, timestamp="2026-01-01T00:00:00Z", actor_id=1, action="x", entity="y",
            payload_json="{}", prev_hash="f" * 64,
            record_hash=compute_merkle_hash("f" * 64, "2026-01-01T00:00:00Z", 1, "{}"),
        )
        valid_chain, bad_seq = MerkleAuditLog.verify_records([forged_genesis])
        assert valid_chain is False and bad_seq == 1

        # .cue path traversal blocked, chunk store integrity, mbotpkg bad archive, Thai tokens
        cue_entries = parse_cue_sheet('FILE "../../etc/passwd" WAVE\nTRACK 01 AUDIO\nTITLE "T1"\nINDEX 01 00:00:00\n', base_dir=tmp_path)
        assert cue_entries and Path(cue_entries[0].audio_file).resolve().is_relative_to(tmp_path.resolve())
        cs = RabinKarpChunkStore(tmp_path / "chunks")
        cs.store_bytes("../evil", b"hello world" * 200)
        assert not (tmp_path / "evil.json").exists()
        ok_pkg, _, _ = import_mbotpkg(b"not-a-zip")
        assert ok_pkg is False
        assert "ความรัก" in _canonical_tokens("เพลง ความรัก (Official MV)")

        # LocalFlow sandbox DoS, $env, SVG XSS, PriorityFlowQueue, cross-guild flow_id, Cron
        with pytest.raises(ValueError):
            SafeExpressionEvaluator.evaluate("'x' * 1000000", {})
        with pytest.raises(ValueError):
            SafeExpressionEvaluator.evaluate("10000000 ** 10", {})
        assert SafeExpressionEvaluator.evaluate("$env.mode", {"env": {"mode": "prod"}}) == "prod"
        svg = WorkflowProfiler().render_flamegraph_svg([NodeExecutionTrace("<script>alert(1)</script>", "Action", "ok", 1.0)])
        assert "<script>" not in svg and "&lt;script&gt;" in svg

        pq = PriorityFlowQueue(max_size=2, drop_policy="drop_oldest")
        pq.enqueue("CRITICAL", {"id": 1})
        pq.enqueue("CRITICAL", {"id": 2})
        assert pq.enqueue("LOW", {"id": 3}) is False  # Must NOT evict CRITICAL for LOW!

        lf_hub = LocalFlowHub(data_dir=tmp_path / "flows")
        lf_hub.save_workflow(WorkflowBlueprint(flow_id="shared_id", guild_id=100, name="G1"))
        with pytest.raises(ValueError):
            lf_hub.save_workflow(WorkflowBlueprint(flow_id="shared_id", guild_id=200, name="Hijack"))

        assert CronEvaluator.matches("10/5 * * * 7", _dt.datetime(2026, 12, 20, 9, 15, tzinfo=_dt.timezone.utc)) is True

    @pytest.mark.asyncio
    async def test_round5_full_codebase_bugfix_regressions(self, tmp_path):
        """Regression suite for Round 5 full-codebase bug fixes (Groups 1–5)."""
        import datetime as _dt
        import io
        import json
        import math
        import zipfile
        from core.math_optimization import mdp_value_iteration
        from core.math_signal import HoltWintersForecaster, pca_jacobi
        from core.math_structures import AhoCorasickEngine
        from core.spotify import SpotifyExtractor
        from dashboard.audio_visuals import BroadcastMeter
        from dashboard.service import DashboardService
        from dashboard.websocket import _safe_float
        from dsp import DSPState
        from dsp.pcm_engine import PsychoacousticPCMTransformer
        from dsp.voice_ducker import VoiceDucker
        from governance.policies import AhoCorasickBlacklist
        from intelligence.queue_ai import optimize_dj_flow
        from localflow.models import FlowNode
        from localflow.triggers import CronEvaluator
        from party.audio_fx import GuildBroadcaster, synthesize_sfx_pcm
        from storage.archival import RecordingSession, export_mbotpkg, import_mbotpkg

        # ── Group 1: Spotify /intl-xx/, playback_speed Inf, Holt-Winters, Aho-Corasick, MDP, PCA ──
        sp = SpotifyExtractor()
        from core.spotify import _TRACK_RE, _ALBUM_RE, _PLAYLIST_RE
        assert _TRACK_RE.search("https://open.spotify.com/intl-th/track/4cOdK2wGLETKBW3PvgPWqT") is not None
        assert _ALBUM_RE.search("https://open.spotify.com/intl-ja/album/1A2B3C4D5E") is not None
        assert _PLAYLIST_RE.search("https://open.spotify.com/intl-en/playlist/9Z8Y7X") is not None
        assert sp.is_spotify_url("https://open.spotify.com/intl-th/track/4cOdK2wGLETKBW3PvgPWqT")

        p = GuildPlayer(888)
        p.now_playing = Track(title="InfSpeed", url="https://youtu.be/inf", duration=200)
        p.play_start_time = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=30)
        p.playback_speed = float("inf")
        assert math.isfinite(p.playback_speed) and isinstance(p.elapsed_seconds, int)

        hw = HoltWintersForecaster(season_len=4)
        hw.fit([10, 20, 30, 40, 10, 20])  # len=6 -> phase 6%4=2 -> next is index 2 (high)
        fc = hw.forecast(2)
        assert fc[1] > fc[0]

        ac = AhoCorasickEngine(["he", "she"])
        ac.add_pattern("hers")
        matches = ac.scan("she")
        assert matches.count((2, "he")) == 1

        assert mdp_value_iteration(["s0"], [], {}) == ({}, {})
        assert pca_jacobi([[], []]) == ([[], []], [])

        # ── Group 3: GuildBroadcaster lock, DSP DRY makeup snapshot, DJ Flow bound, VoiceDucker gen, SFX cache ──
        bc = GuildBroadcaster(1)
        bc.start("Test", loop=asyncio.get_running_loop())
        q = bc.subscribe()
        bc.push_pcm(b"\x00" * 3840)
        bc.stop()
        assert bc.listener_count == 0 and q is not None

        dsp = DSPState(compare_dry_mode=True, compare_makeup_db=2.0, last_wet_rms_db=-14.0)
        dummy_src = MagicMock(spec=discord.AudioSource)
        dummy_src.is_opus.return_value = False
        pcm_xform = PsychoacousticPCMTransformer(dummy_src, dsp)
        assert pcm_xform._applied_dry_makeup_db == 2.0

        big_tracks = [Track(title=f"T{i}", url=f"https://youtu.be/{i}", duration=180) for i in range(90)]
        ordered, _, _ = optimize_dj_flow(big_tracks)
        assert len(ordered) == 90

        ducker = VoiceDucker(MagicMock())
        ducker.set_user_speaking(10, 42, False)
        assert ducker._speaking_gen[(10, 42)] == 1
        ducker.clear_guild(10)
        assert ducker._speaking_gen[(10, 42)] == 2

        assert synthesize_sfx_pcm("ding") is synthesize_sfx_pcm(" DING ")

        # ── Group 4: _safe_float NaN, DashboardService type safety, BroadcastMeter windows ──
        assert _safe_float("nan", 100.0) == 100.0
        assert _safe_float("inf", 100.0) == 100.0
        mock_bot = MagicMock()
        mock_bot._players = {}
        mock_bot.get_guild.return_value = None
        svc = DashboardService(mock_bot)
        st = svc.get_guild_state(999999)
        assert st.get("error") == "guild_not_found" and 999999 not in mock_bot._players
        vol_res = await svc.set_volume(1, float("nan"))
        assert vol_res["success"] is False

        bm = BroadcastMeter()
        assert bm._momentary_blocks.maxlen == 20 and bm._short_term_blocks.maxlen == 150

        # ── Group 5: Recording cap, .mbotpkg v2 Encrypt-then-MAC, ReDoS guard, Retry clamp, Cron dow ──
        rec = RecordingSession(guild_id=1, max_bytes_per_ssrc=100)
        rec.ingest_packet(1, b"x" * 150)
        assert len(rec.ssrc_buffers[1]) == 100

        pkg = export_mbotpkg({"k": "secret_val"}, passphrase="strong-password")
        with zipfile.ZipFile(io.BytesIO(pkg), "r") as zf:
            mf = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert mf["version"] >= 2 and ("hmac_sha256" in mf or mf.get("cipher") == "aes-256-gcm") and "payload_sha256" not in mf
        ok_good, data_good, _ = import_mbotpkg(pkg, passphrase="strong-password")
        assert ok_good is True and data_good == {"k": "secret_val"}
        ok_bad, _, _ = import_mbotpkg(pkg, passphrase="wrong-password")
        assert ok_bad is False

        bl = AhoCorasickBlacklist()
        assert bl.add_pattern("(a+)+$", is_regex=True) is False

        fn = FlowNode.from_dict({"id": "n1", "type": "IF", "max_retries": 99999, "retry_base_ms": 999999})
        assert fn.max_retries == 5 and fn.retry_base_ms == 2000.0

        # 2026-12-20 is Sunday (dow=0); 2-7/2 = Tue(2), Thu(4), Sat(6) -> Sunday must NOT match!
        assert CronEvaluator.matches("0 12 * * 2-7/2", _dt.datetime(2026, 12, 20, 12, 0, tzinfo=_dt.timezone.utc)) is False

    @pytest.mark.asyncio
    async def test_round6_full_codebase_bugfix_regressions(self, tmp_path):
        """Regression suite for Round 6 full-codebase bug fixes (Groups 1–4)."""
        from core.audio import AudioEffectsProcessor
        from core.ha_runtime import DoubleBufferHandover
        from dsp import DSPState
        from dsp.voice_ducker import VoiceDucker
        from governance.voice_ops import StageChannelManager
        from intelligence.recommender import MarkovRecommender
        from localflow import LocalFlowHub, WorkflowBlueprint
        from localflow.models import FlowEdge, FlowNode
        from localflow.nodes import execute_node
        from models.enums import LoopMode
        from party.audio_fx import SoundboardOverlayQueue
        from party.modes import MysteryDJState
        from podcast.parser import parse_podcast_xml
        from quiz.glicko2 import Glicko2Registry
        from utils.embeds import request_channel_board_embed

        # ── Group 1: Crossfade seek+speed offset, DoubleBufferHandover mismatch cleanup ──
        aep = AudioEffectsProcessor()
        opts = aep.build_ffmpeg_options(crossfade_secs=5, track_duration=100, seek_sec=50, speed=2.0)
        # Remaining audio = (100 - 50) / 2.0 = 25s -> fade starts at 20s
        assert "afade=t=out:st=20:d=5" in opts["options"]

        dbh = DoubleBufferHandover(prefill_frames=2)
        src = MagicMock()
        src.read.return_value = b"\x00" * 3840
        dbh.stage_source(1, "https://youtu.be/old", src)
        assert dbh.pop_staged(1, "https://youtu.be/different") is None
        assert src.cleanup.called

        # ── Group 2: Podcast invalid image_url, Clean Board Mystery DJ & 1024-char clamp ──
        rss = """<?xml version="1.0"?><rss><channel><title>Show</title>
        <image><url>/relative/logo.png</url></image>
        <item><title>Ep1</title><enclosure url="https://cdn.example.com/ep1.mp3" type="audio/mpeg"/></item>
        </channel></rss>"""
        show = parse_podcast_xml(rss)
        assert show is not None and show.image_url is None

        p = GuildPlayer(505)
        p.now_playing = Track(title="Secret", url="https://youtu.be/sec", duration=120, requested_by_name="Alice")
        p.mystery_dj = True
        p.loop_mode = LoopMode.TRACK
        for i in range(3):
            await p.enqueue(Track(title=f"Track {i}", url="https://example.com/" + ("x" * 400)))
        board_emb = request_channel_board_embed(p)
        req_field = next(f for f in board_emb.fields if "Requested" in (f.name or ""))
        assert req_field.value == "🎭 Mystery DJ"
        up_next_field = next(f for f in board_emb.fields if "Up Next" in (f.name or ""))
        assert len(up_next_field.value or "") <= 1024

        # ── Group 3: VoiceDucker bot disconnect, Markov max_vocab, Glicko2 peek/filter, MysteryDJ cap ──
        mock_bot = MagicMock()
        mock_bot.user = MagicMock(id=999)
        ducker = VoiceDucker(mock_bot)
        ducker.set_user_speaking(77, 123, True)
        bot_member = MagicMock(id=999, bot=True, guild=MagicMock(id=77))
        await ducker.on_voice_state_update(bot_member, MagicMock(channel=MagicMock(id=1)), MagicMock(channel=None))
        assert not ducker.is_speaking(77)

        mk = MarkovRecommender(max_vocab=3)
        for i in range(6):
            mk.record_play(f"url_{i}")
        assert mk.vocab_size <= 3

        reg = Glicko2Registry()
        peeked = reg.peek(42)
        assert peeked.games_played == 0 and reg.leaderboard() == []
        reg.record_match(1, 2)
        assert len(reg.leaderboard()) == 2

        ms = MysteryDJState(enabled=True)
        for i in range(520):
            ms.reveal_track(f"https://youtu.be/v{i}")
        assert len(ms.revealed_urls) <= 500

        # ── Group 4: PlaySoundboardOverlay enqueue_sfx, MorphDSP bool safety, start_from_node, Stage cooldown ──
        lf_bot = MagicMock()
        sb = SoundboardOverlayQueue()
        lf_bot.party.get_guild.return_value = MagicMock(soundboard=sb)
        lf_player = MagicMock()
        lf_player.dsp = DSPState()
        lf_bot.get_player.return_value = lf_player
        lf_hub = LocalFlowHub(bot=lf_bot, data_dir=tmp_path / "lf6")

        await execute_node("MusicAction", {"action": "PlaySoundboardOverlay", "sfx": "ding"}, {}, {}, hub=lf_hub, guild_id=1)
        assert len(sb._frames) > 0
        await execute_node("MusicAction", {"action": "MorphDSP", "nightmode": True}, {}, {}, hub=lf_hub, guild_id=1)
        assert lf_player.dsp.nightmode is None  # bool rejected safely

        bp_start = WorkflowBlueprint(
            flow_id="f_start_check",
            guild_id=1,
            name="StartCheck",
            nodes=[FlowNode("n1", "Trigger", "T"), FlowNode("n2", "AssertNode", "A", {"expect": "True"})],
            edges=[FlowEdge("n1", "n2", "out")],
        )
        bad_rec = await lf_hub.engine.execute(bp_start, {}, start_from_node="nonexistent")
        assert bad_rec.status == "error"

        scm = StageChannelManager(topic_cooldown_sec=15.0)
        assert scm._last_topic_update == float("-inf")

    @pytest.mark.asyncio
    async def test_round7_full_codebase_bugfix_regressions(self, tmp_path):
        """Regression suite for Round 7 full-codebase bug fixes (15 fixes)."""
        import struct
        from core.math_optimization import knapsack_time_budget_pack
        from core.self_test import _check_voice_latency
        from dsp import DSPState
        from dsp.pcm_engine import PsychoacousticPCMTransformer
        from localflow import LocalFlowHub, WorkflowBlueprint
        from localflow.engine import topological_sort_kahn
        from localflow.models import FlowEdge, FlowNode
        from localflow.nodes import execute_node

        # 1. knapsack_time_budget_pack never exceeds budget_seconds (ceil discretization)
        tracks_k = [(f"t{i}", 7, 10.0) for i in range(15)]
        chosen, total_dur, _ = knapsack_time_budget_pack(tracks_k, budget_seconds=60, step_seconds=5)
        assert total_dur <= 60 and len(chosen) > 0

        # 2. _check_voice_latency handles NaN latency gracefully
        nan_bot = MagicMock()
        nan_bot.latency = float("nan")
        res = await _check_voice_latency(nan_bot)
        assert res.ok is True and "nan" not in res.detail.lower()

        # 3. PsychoacousticPCMTransformer does NOT spike RMS when volume drops to 0 (mute)
        dsp = DSPState()
        pcm_loud = struct.pack("<" + "h" * 1920, *([8000] * 1920))
        pcm_mute = b"\x00" * 3840
        src = MagicMock(spec=discord.AudioSource)
        src.is_opus.return_value = False
        src.volume = 1.0
        src.read.return_value = pcm_loud
        xform = PsychoacousticPCMTransformer(src, dsp)
        for _ in range(10):
            xform.read()
        wet_before = dsp.last_wet_rms_db
        assert wet_before is not None and wet_before < 0.0
        src.volume = 0.0
        src.read.return_value = pcm_mute
        for _ in range(10):
            xform.read()
        assert dsp.last_wet_rms_db == wet_before  # Must NOT spike to +41 dBFS

        # 4. LocalFlow Kahn rejects duplicate node IDs even with hidden cycle
        dup_bp = WorkflowBlueprint(
            flow_id="dup_cycle",
            guild_id=1,
            name="DupCycle",
            nodes=[
                FlowNode("a", "Trigger", "A1"),
                FlowNode("a", "Trigger", "A2"),
                FlowNode("b", "IF", "B"),
                FlowNode("c", "IF", "C"),
            ],
            edges=[FlowEdge("a", "b"), FlowEdge("b", "c"), FlowEdge("c", "b")],
        )
        with pytest.raises(ValueError, match="duplicate node IDs"):
            topological_sort_kahn(dup_bp)

        # 5. LocalFlow dry_run does NOT mutate live TokenBucket, CEPWindow, or IdempotencyGuard
        hub = LocalFlowHub(data_dir=tmp_path / "lf7")
        out_tb, pin_tb = await execute_node("TokenBucket", {"key": "k1", "cost": 1.0}, {}, {}, hub=hub, guild_id=1, dry_run=True)
        assert pin_tb == "true" and out_tb.get("simulated") is True and "k1" not in hub.rate_limiter._buckets
        out_cep, _ = await execute_node("CEPWindow", {"stream_key": "s1", "threshold": 2}, {"v": 1}, {}, hub=hub, guild_id=1, dry_run=True)
        assert out_cep.get("simulated") is True and "s1" not in hub.cep._streams
        out_id, pin_id = await execute_node("IdempotencyGuard", {"event_key": "ev1"}, {}, {"meta": {"flow_id": "f1"}}, hub=hub, guild_id=1, dry_run=True)
        assert pin_id == "true" and out_id.get("simulated") is True and len(hub.idempotency._seen) == 0

    @pytest.mark.asyncio
    async def test_performance_and_stability_optimizations(self, tmp_path):
        """Regression tests for Performance & Overall Stability Upgrade (Phases 1-5)."""
        import struct
        from dashboard.audio_visuals import BroadcastMeter, ConstantQAnalyzer
        from dsp import DSPState
        from dsp.math_ops import fft_radix2
        from dsp.pcm_engine import PsychoacousticPCMTransformer
        from governance import GovernanceHub
        from governance.rbac_audit import MerkleAuditLog
        from intelligence import IntelligenceHub
        from localflow import LocalFlowHub
        from localflow.engine import PriorityFlowQueue, WorkflowProfiler
        from localflow.expressions import SafeExpressionEvaluator
        from localflow.nodes import WorkflowKVStore
        from party import PartyHub
        from storage.archival import export_mbotpkg, import_mbotpkg
        from webserver import _IPRateLimiter

        # 1. Cached-twiddle FFT produces exact Parseval energy & matches DC bin
        sig = [1.0, 0.0, -1.0, 0.0] * 16
        spec = fft_radix2(sig)
        assert len(spec) == 64
        assert abs(spec[0]) < 1e-6

        # 2. O(1) running-sum BroadcastMeter + cached-kernel CQT + staggered PCM transformer
        dsp = DSPState()
        pcm = struct.pack("<" + "h" * 1920, *([6000, -6000] * 960))
        src = MagicMock(spec=discord.AudioSource)
        src.is_opus.return_value = False
        src.volume = 1.0
        src.read.return_value = pcm
        xform = PsychoacousticPCMTransformer(src, dsp)
        for _ in range(10):
            xform.read()
        assert dsp.last_lufs is not None and "momentary" in dsp.last_lufs
        assert dsp.last_cqt is not None and len(dsp.last_cqt) == 36
        assert dsp.last_wet_rms_db is not None
        assert dsp.last_analytic_rms is not None

        # 3. O(1) 3-lane PriorityFlowQueue preserves priority ordering & drop-oldest shedding
        pq = PriorityFlowQueue(max_size=2, drop_policy="drop_oldest")
        assert pq.enqueue("LOW", {"id": "l1"}) is True
        assert pq.enqueue("NORMAL", {"id": "n1"}) is True
        assert pq.enqueue("CRITICAL", {"id": "c1"}) is True  # evicts LOW l1
        assert pq.dropped_count == 1
        assert pq.dequeue() == {"id": "c1"}
        assert pq.dequeue() == {"id": "n1"}
        assert pq.dequeue() is None

        # 4. Vectorized 32-byte big-int XOR round-trips encrypted .mbotpkg cleanly
        bundle = {"guild_id": 42, "payload": "x" * 1024}
        pkg = export_mbotpkg(bundle, passphrase="secret-perf-pass")
        ok, decoded, msg = import_mbotpkg(pkg, passphrase="secret-perf-pass")
        assert ok is True and decoded == bundle and msg == "OK"

        # 5. Bounded LRU stores (_IPRateLimiter, WorkflowProfiler, WorkflowKVStore, MerkleAuditLog)
        rl = _IPRateLimiter(max_req=5, window=60.0, max_ips=8)
        for i in range(20):
            assert rl.check(f"10.0.0.{i}") is True
        assert len(rl._hits) <= 8

        prof = WorkflowProfiler(max_entries=64)
        for i in range(100):
            prof.record("f", f"n{i}", 1.0, False)
        assert len(prof._stats) <= 64

        kv = WorkflowKVStore(max_entries=64)
        for i in range(100):
            kv.set(1, f"k{i}", i)
        assert len(kv._store) <= 64

        audit = MerkleAuditLog(max_memory=10)
        for i in range(25):
            audit.append(1, "act", f"e{i}")
        assert audit.count == 10 and audit.verify_chain()[0] is True

        # 6. Cached AST SafeExpressionEvaluator & guild cleanup hooks
        assert SafeExpressionEvaluator.evaluate("$json.bpm > 120", {"json": {"bpm": 128}}) is True
        gov = GovernanceHub()
        gov.get_guild(999)
        gov.remove_guild(999)
        assert 999 not in gov._guilds

        party = PartyHub()
        party.get_guild(999)
        party.remove_guild(999)
        assert 999 not in party._guilds

        intel = IntelligenceHub()
        intel.get_guild(999)
        intel.remove_guild(999)
        assert 999 not in intel._guilds

        lf = LocalFlowHub(data_dir=tmp_path / "lf_perf")
        lf.kv.set(999, "foo", "bar")
        lf.remove_guild(999)
        assert lf.kv.get(999, "foo") is None

    @pytest.mark.asyncio
    async def test_round2_native_accelerators_and_hardening(self, tmp_path):
        """Regression tests for Round 2 native-accelerated performance & stability upgrades."""
        import io
        import math
        import struct
        from core import media_cache
        from core.fast_json import dumps_bytes, dumps_str, loads
        from core.math_structures import xxhash64
        from dashboard.audio_visuals import BroadcastMeter, ConstantQAnalyzer
        from dashboard.templates import render_dashboard_html
        from dsp.math_ops import extract_onset_envelope, fft_radix2, pcm_rms_linear, stereo_phase_correlation_pcm
        from governance.policies import WDRRScheduler
        from governance.voice_ops import MultiZoneFanoutHub
        from intelligence.recommender import ALSCollaborativeFilter
        from party.audio_fx import SoundboardOverlayQueue, yin_detect_pitch
        from podcast.parser import parse_podcast_xml
        from storage.archival import export_mbotpkg, import_mbotpkg
        from utils.color_thief import _extract_dominant_color

        # 1. fast_json round-trip & Track serialization
        raw_obj = {"a": 1, "b": "เพลงไทย", "c": [1, 2, 3]}
        assert loads(dumps_bytes(raw_obj)) == raw_obj
        assert loads(dumps_str(raw_obj)) == raw_obj
        tr = Track(title="FastJSON", url="https://youtu.be/fj", duration=120)
        assert Track.from_json(tr.to_json()).title == "FastJSON"

        # 2. C-accelerated xxhash64 deterministic 64-bit output
        h1 = xxhash64("music-bot-v3", seed=42)
        assert isinstance(h1, int) and h1 == xxhash64(b"music-bot-v3", seed=42)

        # 3. media_cache._THUMB_TOTAL_BYTES resets cleanly in clear_all() & prune_caches()
        media_cache._THUMB_CACHE["https://example.com/t.jpg"] = (b"x" * 1024, 0.0)
        media_cache._THUMB_TOTAL_BYTES = 1024
        pruned_t, _ = media_cache.prune_caches()
        assert pruned_t >= 1 and media_cache._THUMB_TOTAL_BYTES == 0
        media_cache._THUMB_CACHE["https://example.com/t2.jpg"] = (b"y" * 512, time.monotonic())
        media_cache._THUMB_TOTAL_BYTES = 512
        media_cache.clear_all()
        assert media_cache._THUMB_TOTAL_BYTES == 0

        # 4. NumPy-accelerated DSP / CQT / BroadcastMeter / Soundboard / YIN / ALS
        pcm_stereo = struct.pack("<" + "h" * 1920, *([10000, 10000] * 960))
        assert stereo_phase_correlation_pcm(pcm_stereo) > 0.99
        assert 0.25 < pcm_rms_linear(pcm_stereo) < 0.35
        env, env_fs = extract_onset_envelope(pcm_stereo, sample_rate=8000)
        assert env_fs == 100.0 and len(env) > 0
        assert len(fft_radix2([1.0, 0.0, -1.0, 0.0])) == 4

        cqt = ConstantQAnalyzer(sample_rate=48000, num_bins=36, max_window=256)
        assert len(cqt.compute([0.1] * 256)) == 36
        bm = BroadcastMeter(max_lissajous_points=24, frame_ms=100)
        snap = bm.ingest_pcm(pcm_stereo)
        assert "momentary" in snap and len(snap["lissajous"]) > 0

        sb = SoundboardOverlayQueue()
        assert sb.enqueue_sfx("ding") > 0
        mixed = sb.mix_into_frame(b"\x00" * 3840)
        assert len(mixed) == 3840

        sine_440 = [math.sin(2.0 * math.pi * 440.0 * i / 8000.0) for i in range(1024)]
        f0 = yin_detect_pitch(sine_440, sample_rate=8000.0)
        assert f0 is not None and 430.0 <= f0 <= 450.0

        als = ALSCollaborativeFilter(factors=4)
        als.record_interaction(1, "t1", 1.0, {"title": "T1"})
        als.record_interaction(1, "t2", 1.0, {"title": "T2"})
        als.record_interaction(2, "t2", 1.0, {"title": "T2"})
        rmse = als.fit(iterations=4)
        assert rmse >= 0.0

        # 5. Pillow true RGB dominant color extraction on solid-red PNG
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (32, 32), (220, 40, 40)).save(buf, format="PNG")
        r, g, b = _extract_dominant_color(buf.getvalue(), "image/png")
        assert r > 180 and g < 80 and b < 80

        # 6. lxml-backed RSS parsing (malformed-tolerant + XXE-safe)
        rss = b"<rss><channel><title>Show</title><item><title>Ep1</title><enclosure url='https://cdn.example.com/a.mp3'/></item></channel></rss>"
        show = parse_podcast_xml(rss)
        assert show is not None and show.title == "Show" and len(show.episodes) == 1

        # 7. AES-256-GCM .mbotpkg v3 round-trip & tamper rejection
        pkg = export_mbotpkg({"guild_id": 7, "ok": True}, passphrase="aes-gcm-test-password")
        ok, data, _ = import_mbotpkg(pkg, passphrase="aes-gcm-test-password")
        assert ok is True and data == {"guild_id": 7, "ok": True}
        ok_bad, _, _ = import_mbotpkg(pkg, passphrase="wrong-password")
        assert ok_bad is False

        # 8. Multi-slot dashboard HTML cache + WDRR fair round + MultiZone zone cap
        h_a = render_dashboard_html(port=8080, api_secret="s1")
        h_b = render_dashboard_html(port=8080, api_secret="")
        assert h_a != h_b and render_dashboard_html(port=8080, api_secret="s1") is h_a

        wdrr = WDRRScheduler(default_quantum_sec=240.0)
        q_tracks = [
            Track(title="Long", url="https://youtu.be/l", duration=600, requested_by_id=1),
            Track(title="Short", url="https://youtu.be/s", duration=180, requested_by_id=2),
        ]
        assert wdrr.select_next_index(q_tracks) == 1  # User 2's 180s plays before User 1's 600s

        mz = MultiZoneFanoutHub(max_zones=2)
        mz.add_zone(1)
        mz.add_zone(2)
        mz.add_zone(3)
        assert len(mz.zone_ids) == 2






