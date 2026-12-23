# -*- coding: utf-8 -*-
"""
main.py — Music Bot V3 entry point (Gen 5.0 MySQL 8.0+ Architecture).

MusicBot class:
  - Initialises all core services (MySQL 8.0+ Pool, YouTube, Spotify, audio, NLU, webserver)
  - Loads all cogs (music, queue, effects, info, favorites, admin, etc.)
  - Manages per-guild GuildPlayer registry
  - Background tasks:
      • idle_check          (every 30s)   — auto-disconnect idle guilds
      • queue_save          (every 5min)  — persist all queues to DB
      • np_refresh          (every 7s)    — update now-playing progress bar
      • cache_prune         (every 30min) — evict expired yt-dlp cache entries
      • analytics_prune     (daily)       — prune old analytics (>90d) & maintain history partitions
      • scheduled_playback  (every 30s)   — Gen 5.0 scheduled playback task runner (distributed lock)
  - Event handlers:
      • on_ready           — log and sync commands
      • on_guild_join/remove
      • on_voice_state_update — idle detection
      • on_message         — request channel handler with NLU
  - Error handling: global on_command_error + on_interaction_error
"""

from __future__ import annotations

import asyncio
import logging
import traceback
from datetime import datetime, timezone
from typing import Any, Optional, cast

import discord
from discord.ext import commands, tasks
import aiohttp

import config
from config import setup_logging
from core.database       import DatabaseManager
from core.youtube        import YouTubeExtractor
from core.spotify        import SpotifyExtractor
from core.audio          import AudioEffectsProcessor
from core.audio_backend  import create_backend
from core.circuit_breaker import CircuitBreaker
from core.nlu            import NLUPipeline
from core.player         import GuildPlayer
from core.ffmpeg_pool    import FFmpegWarmPool       # Tier-S+ F13
from core.media_cache    import prune_caches as prune_media_caches  # Tier-S+ F14 F15
from core.i18n import get_locale, get_locale_sync, t
from core.lru_cache      import check_memory_pressure, combined_stats  # F31 F32
from core.self_test      import run_self_test, SelfTestReport                        # F34
from core.stability      import (                    # Stability suite
    ExceptionKind, log_with_kind,
    DeadTaskWatchdog, MemoryLeakDetector,
)
from core import metrics as metrics_module           # Runtime metrics snapshots
from core.startup_validator import validate_pre_login
from core.gateway_monitor import GatewayLatencyMonitor  # Pre-login validation
from webserver           import WebServer
from autoplay.service    import AutoplayService      # Feature 1.4: Smart Autoplay
from seek.service        import SeekService          # Features 2.1-2.4: Seek & Hot-Reload
from loop_ab.service     import LoopABService        # Feature 2.7: Loop A-B Segment Repeat
from dsp.voice_ducker    import VoiceDucker          # Gen 6.0 Feature 1.2: Smart Voice Ducking
from intelligence        import IntelligenceHub      # Gen 6.0 Domain 2: Algorithmic Music Intelligence
from party               import PartyHub             # Gen 6.0 Domain 3: Gamification & Party Modes
from governance          import GovernanceHub        # Gen 6.0 Domain 4: Governance, Multi-Zone & RBAC


setup_logging()
logger = logging.getLogger(__name__)


def _get_voice_client(guild: Optional[discord.Guild]) -> Optional[discord.VoiceClient]:
    """Return a guild's active voice client narrowed from VoiceProtocol."""
    if guild is None or guild.voice_client is None:
        return None
    return cast(discord.VoiceClient, guild.voice_client)


def _get_voice_channel(
    vc: Optional[discord.VoiceClient],
) -> Optional[discord.VoiceChannel | discord.StageChannel]:
    """Return a voice client's channel narrowed from Connectable."""
    if vc is None or vc.channel is None:
        return None
    ch: Any = vc.channel
    return ch


def _get_music_cog(bot: Any) -> Optional[Any]:
    """Return the loaded Music cog for internal playback dispatch."""
    return bot.cogs.get("Music")

# ── Cogs to load ─────────────────────────────────────────────────────────────

_COGS = [
    # ── Core (original) ──────────────────────────────────────────────────────
    "cogs.music",
    "cogs.queue_cog",
    "cogs.effects",
    "cogs.info",
    "cogs.favorites",
    "cogs.admin",
    "cogs.bookmark_cog",     # Tier-S  Feature 5 / Gen 5.0: Queue Bookmarks & Multi-Playlists
    "cogs.sleep_timer_cog",  # Tier A  Feature 16: Sleep Timer
    "cogs.playback_cog",     # Tier A+ Features 21-25: Speed/Pitch/Crossfade/Trim/Gain
    "cogs.presets_cog",      # Tier B  Feature 26: Guild Presets
    "cogs.theme_cog",        # Tier B  Feature 27: Theme System
    "cogs.language_cog",     # Perf    Feature 30: Localization (/language)
    "cogs.health_cog",       # Perf    Feature 35: Health Report (/health)
    "cogs.analytics_cog",    # Tier    Analytics Dashboard (/analytics)
    # ── New Features (isolated folders) ──────────────────────────────────────
    "sources.cog",           # Feature 1.3: SoundCloud & Bandcamp native (load before music)
    "lyrics.cog",            # Feature 1.1: Synced lyrics from YouTube subtitles (/lyrics)
    "chapters.cog",          # Feature 1.2: Chapter detection & seamless jump (/chapters /chapter_jump /cjump)
    "autoplay.cog",          # Feature 1.4: Smart Autoplay from YouTube Related Videos (/autoplay)
    "seek.cog",              # Features 2.1-2.4: Seek, Fast-Forward, Rewind, Replay (/seek /forward /rewind /replay)
    "equalizer.cog",         # Feature 2.5: Frequency Equalizer (/equalizer /eq)
    "loudnorm.cog",          # Feature 2.6: EBU R128 Smart Loudness Normalization (/loudnorm)
    "loop_ab.cog",           # Feature 2.7: Loop A-B Segment Repeat (/loopab)
    "pan.cog",               # Feature 2.8: Audio Pan & Stereo Widening (/pan /stereowide)
    "dashboard.cog",         # Feature 4: Local Web Dashboard (/dashboard)
    "vocal.cog",             # Gen 5.0: Mid-Side Vocal Remover & Acapella Isolator (/vocal)
    "spatial.cog",           # Gen 5.0: Spatial 3D & Binaural Virtualizer (/spatial)
    "remaster.cog",          # Gen 5.0: Audio Clarity & Sub-Harmonic Remaster (/remaster /clarity)
    "quiz.cog",              # Gen 5.0: Blind Music Quiz & Leaderboard (/quiz)
    "playlist.cog",          # Gen 5.0: Multi-Playlist Personal Manager (/playlist)
    "radio.cog",             # Gen 5.0: 24/7 Curated Web Radio & Livestream Directory (/radio)
    "podcast.cog",           # Gen 5.0: Native Podcast & Audio RSS XML Parser (/podcast)
    "scheduler.cog",         # Gen 5.0 Phase 5: Server Music Scheduler & Alarm Clock (/schedule)
    "dsp.cog",               # Gen 6.0 Domain 1: Next-Gen Psychoacoustics & Advanced Local FFmpeg DSP (/dsp)
]


class MusicBot(commands.Bot):
    """
    Main bot class for Music Bot V3 (Gen 5.0 MySQL).

    Services are initialised in setup_hook() so they run on the event loop.
    """

    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.voice_states    = True
        intents.guilds          = True

        if config.APP_ID is not None:
            super().__init__(
                command_prefix  = commands.when_mentioned,
                intents         = intents,
                help_command    = None,
                application_id  = config.APP_ID,
            )
        else:
            super().__init__(
                command_prefix  = commands.when_mentioned,
                intents         = intents,
                help_command    = None,
            )

        # ── Service singletons ────────────────────────────────────────────────
        self.db:             DatabaseManager     = DatabaseManager()
        self.youtube:        YouTubeExtractor    = YouTubeExtractor()
        self.spotify:        SpotifyExtractor    = SpotifyExtractor()
        self.audio_processor: AudioEffectsProcessor = AudioEffectsProcessor()
        self.audio_backend                       = create_backend()
        self.nlu:            NLUPipeline         = NLUPipeline()
        self.webserver:      WebServer           = WebServer(self)
        self.dashboard                           = self.webserver.dashboard_service  # Feature 4
        self.ffmpeg_pool:    FFmpegWarmPool      = FFmpegWarmPool()  # Tier-S+ F13
        self._queues_restored: bool              = False
        self.intelligence:   IntelligenceHub     = IntelligenceHub(self)  # Gen 6.0 Domain 2
        self.party:          PartyHub            = PartyHub(self)         # Gen 6.0 Domain 3
        self.governance:     GovernanceHub       = GovernanceHub(self)    # Gen 6.0 Domain 4
        self.autoplay:       AutoplayService     = AutoplayService(self.youtube, intelligence_hub=self.intelligence)  # Feature 1.4 + Gen 6.0 ML
        self.autoplay_service: AutoplayService   = self.autoplay
        self.seek:           SeekService         = SeekService(self)              # Features 2.1-2.4
        self.loop_ab:        LoopABService       = LoopABService(self)            # Feature 2.7

        # ── Circuit breakers ──────────────────────────────────────────────────
        self.yt_breaker = CircuitBreaker(
            "youtube",
            failure_threshold = config.CIRCUIT_BREAKER_THRESHOLD,
            recovery_window   = config.CIRCUIT_BREAKER_WINDOW,
        )
        self.sp_breaker = CircuitBreaker(
            "spotify",
            failure_threshold = config.CIRCUIT_BREAKER_THRESHOLD,
            recovery_window   = config.CIRCUIT_BREAKER_WINDOW,
        )

        # ── Per-guild player registry ─────────────────────────────────────────
        self._players:   dict[int, GuildPlayer] = {}

        # ── Shared HTTP session (created in setup_hook) ───────────────────────
        self.http_session: Optional[aiohttp.ClientSession] = None

        # ── Timing ────────────────────────────────────────────────────────────
        self.start_time: datetime = datetime.now(timezone.utc)

        # ── Tier Performance: Self-test report (F34) ──────────────────────────
        self.self_test_report: Optional[SelfTestReport] = None

        # ── Stability subsystems (populated in setup_hook) ────────────────────
        self.task_watchdog:     Optional[DeadTaskWatchdog]             = None
        self.mem_leak_detector: Optional[MemoryLeakDetector]           = None
        self.metrics:           Optional[metrics_module.MetricsCollector] = None

        # ── Gateway Latency & Resilience Monitor ─────────────────────────────
        self.gateway_monitor: GatewayLatencyMonitor = GatewayLatencyMonitor()

        # ── Gen 6.0 Feature 1.2: Smart Voice Ducking Coordinator ─────────────
        self.voice_ducker: VoiceDucker = VoiceDucker(self)
        self.radio_watchdog: Optional[Any] = None
        self.sources_router: Optional[Any] = None

        # ── Gen 6.0 Domain 6: Local Media Storage, Recorder & Archival Hub ───
        from storage import StorageHub
        self.storage: StorageHub = StorageHub(self)
        self._np_tick_count: int = 0

        # ── Gen 6.0 Domain 7: High-Availability, Zero-GC & Cluster Hub ───────
        from core.cluster import HARuntimeHub
        self.ha: HARuntimeHub = HARuntimeHub(self)

        # ── Gen 6.0 Domain 8: LocalFlow Visual Automation Engine ─────────────
        from localflow import LocalFlowHub
        self.localflow: LocalFlowHub = LocalFlowHub(self)

        # ── Gen 6.0 Domain 9: Applied Mathematical Optimization Core ─────────
        from core.math_engine import MathOptimizationHub
        self.math_core: MathOptimizationHub = MathOptimizationHub(self)

        # ── Background task tracker ───────────────────────────────────────────
        self._background_tasks: set[asyncio.Task] = set()

    # ── Player registry ───────────────────────────────────────────────────────

    def track_task(self, coro_or_task: Any, name: Optional[str] = None) -> asyncio.Task:
        """Create and track a background task to prevent premature GC and log errors."""
        if asyncio.iscoroutine(coro_or_task):
            task = asyncio.create_task(coro_or_task, name=name)
        else:
            task = coro_or_task
        self._background_tasks.add(task)

        def _on_done(done_task: asyncio.Task) -> None:
            self._background_tasks.discard(done_task)
            if not done_task.cancelled():
                exc = done_task.exception()
                if exc:
                    logger.error(
                        "Background task '%s' raised an unhandled error: %s",
                        done_task.get_name(),
                        exc,
                        exc_info=exc,
                    )

        task.add_done_callback(_on_done)
        return task

    def get_player(self, guild_id: int) -> GuildPlayer:
        """Return (or create) the GuildPlayer for a guild."""
        if not isinstance(guild_id, int):
            raise ValueError(f"Invalid guild_id: {guild_id!r} (must be an int)")
        if guild_id not in self._players:
            self._players[guild_id] = GuildPlayer(guild_id)
        return self._players[guild_id]

    async def update_clean_board(self, guild_id: int) -> None:
        """Update pinned clean board message if configured for this guild."""
        try:
            cfg = await self.db.get_server_config(guild_id)
            if not cfg.clean_mode or not cfg.board_message_id or not cfg.request_channel_id:
                return
            channel = self.get_channel(cfg.request_channel_id)
            if channel is None or not hasattr(channel, "fetch_message"):
                return
            try:
                board_msg = await cast(Any, channel).fetch_message(cfg.board_message_id)
            except (discord.NotFound, discord.Forbidden):
                return
            from utils.embeds import request_channel_board_embed
            from utils.views import CleanBoardControlView
            player = self.get_player(guild_id)
            locale = await get_locale(guild_id, self.db)
            embed = request_channel_board_embed(player, locale=locale)
            view = CleanBoardControlView(self, guild_id)
            await asyncio.wait_for(board_msg.edit(embed=embed, view=view), timeout=5.0)
        except Exception as exc:
            logger.debug("update_clean_board error for guild %d: %s", guild_id, exc)

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def setup_hook(self) -> None:
        """Called once before the bot connects — ideal for async init."""
        logger.info("🚀 Music Bot V3 initialising…")

        # Bind global slash-command error handler on discord.py 2.x CommandTree
        self.tree.on_error = self.on_application_command_error  # type: ignore[method-assign]

        # Initialise stability subsystems
        self.metrics           = metrics_module.MetricsCollector(self)
        self.mem_leak_detector = MemoryLeakDetector()
        self.task_watchdog     = DeadTaskWatchdog(interval=60.0)
        metrics_module.set_collector(self.metrics)

        # Ensure Opus audio codec is loaded (with explicit Linux shared-lib fallbacks for Docker/Render)
        if not discord.opus.is_loaded():
            try:
                discord.opus._load_default()
            except Exception as exc:
                logger.warning("Could not auto-load default Opus audio codec: %s", exc)
        if not discord.opus.is_loaded():
            import ctypes.util
            opus_candidates = [
                ctypes.util.find_library("opus"),
                "libopus.so.0",
                "libopus.so",
                "libopus.dylib",
            ]
            for lib_name in opus_candidates:
                if not lib_name:
                    continue
                try:
                    discord.opus.load_opus(lib_name)
                    if discord.opus.is_loaded():
                        logger.info("✅ Opus audio codec loaded via fallback '%s'", lib_name)
                        break
                except Exception:
                    continue
        if discord.opus.is_loaded():
            logger.info("✅ Opus audio codec ready (is_loaded=True)")
        else:
            logger.error("❌ Opus audio codec failed to load! Voice playback will not work.")

        # Log Discord Voice E2EE (DAVE) library readiness
        try:
            import importlib
            davey = importlib.import_module("davey")
            logger.info("✅ Discord Voice DAVE E2EE library loaded (davey=%s)", getattr(davey, "__version__", "installed"))
        except ImportError:
            logger.warning("⚠️ 'davey' package is NOT installed — Discord voice connections may fail with code 4017!")

        # Shared aiohttp session (tuned connector + orjson serializer)
        from core.fast_json import dumps_str as _fast_dumps
        self.http_session = aiohttp.ClientSession(
            connector      = aiohttp.TCPConnector(
                limit=50,
                limit_per_host=15,
                ttl_dns_cache=300,
                keepalive_timeout=30,
                enable_cleanup_closed=True,
            ),
            timeout        = aiohttp.ClientTimeout(total=30),
            json_serialize = _fast_dumps,
        )

        # Database (MySQL 8.0+ Pool & Schema Init)
        await self.db.initialise()

        # Webserver
        await self.webserver.start()

        # Load cogs
        for cog in _COGS:
            try:
                await self.load_extension(cog)
                logger.info("✅ Loaded cog: %s", cog)
            except Exception as exc:
                logger.error("❌ Failed to load cog %s: %s", cog, exc)
                traceback.print_exc()

        # Register persistent views (Clean Player Channel Board)
        try:
            from utils.views import CleanBoardControlView
            self.add_view(CleanBoardControlView(self))
            logger.info("✅ Registered persistent CleanBoardControlView")
        except Exception as exc:
            logger.warning("Could not register persistent CleanBoardControlView: %s", exc)

        # Sync commands if requested
        if config.SYNC_COMMANDS:
            logger.info("Syncing application commands globally…")
            try:
                synced = await self.tree.sync()
                logger.info("✅ Synced %d command(s)", len(synced))
            except Exception as exc:
                logger.error("Command sync failed: %s", exc)

        # Register all loops with the dead task watchdog
        if self.task_watchdog:
            for _loop_task, _loop_name in [
                (self._idle_check,         "idle_check"),
                (self._queue_save,         "queue_save"),
                (self._np_refresh,         "np_refresh"),
                (self._cache_prune,        "cache_prune"),
                (self._analytics_prune,    "analytics_prune"),
                (self._daily_backup,        "daily_backup"),
                (self._session_heartbeat,  "session_heartbeat"),
                (self._scheduled_playback, "scheduled_playback"),
                (self._memory_pressure,    "memory_pressure"),
                (self._metrics_snapshot,   "metrics_snapshot"),
                (self._memory_leak_detect, "memory_leak_detect"),
            ]:
                self.task_watchdog.register(_loop_task, _loop_name)

        # Start background tasks
        self._idle_check.start()
        self._queue_save.start()
        self._np_refresh.start()
        self._cache_prune.start()
        self._analytics_prune.start()
        self._daily_backup.start()
        self._session_heartbeat.start()   # Tier-S+ F11: session state heartbeat
        self._scheduled_playback.start()  # Gen 5.0: scheduled playback runner
        self._memory_pressure.start()     # Tier Performance F32: memory pressure handler
        self._metrics_snapshot.start()    # Stability: runtime metrics every 5 min
        self._memory_leak_detect.start()  # Stability: memory leak detection every 30 min
        self._dead_task_watchdog.start()  # Stability: dead task detector every 60 s

        # Tier-S+ F13: Warm FFmpeg pool
        asyncio.create_task(self.ffmpeg_pool.initialise())

        # Tier Performance F34: Startup self-test (runs concurrently, non-blocking)
        asyncio.create_task(self._run_startup_self_test())

        logger.info("✅ Setup complete. Bot is starting…")

    async def close(self) -> None:
        """Graceful shutdown: save queues, stop services, close connections."""
        logger.info("Shutting down Music Bot V3…")

        if self.task_watchdog:
            self.task_watchdog.stop()

        _task_loops = [
            loop_obj for loop_obj in [
                self._idle_check, self._queue_save, self._np_refresh,
                self._cache_prune, self._analytics_prune, self._daily_backup,
                self._session_heartbeat, self._scheduled_playback,
                self._memory_pressure, self._metrics_snapshot,
                self._memory_leak_detect, self._dead_task_watchdog,
            ]
            if loop_obj is not None
        ]
        for loop_obj in _task_loops:
            loop_obj.cancel()
        pending_loop_tasks = [
            tk for loop_obj in _task_loops
            if (tk := loop_obj.get_task()) is not None
        ]
        if pending_loop_tasks:
            await asyncio.gather(*pending_loop_tasks, return_exceptions=True)

        # Cancel only bot-owned background tasks first so discord.py gateway/voice
        # and aiohttp webserver tasks stay alive for graceful session flush & disconnect.
        bg_tasks = [t_item for t_item in list(self._background_tasks) if not t_item.done()]
        if bg_tasks:
            logger.info("Cancelling %d background task(s)…", len(bg_tasks))
            for bt in bg_tasks:
                bt.cancel()
            await asyncio.gather(*bg_tasks, return_exceptions=True)

        # Tier-S+ F11: Persist FULL session state concurrently across active guilds
        async def _save_one_session(gid: int, p: Any) -> None:
            guild = self.get_guild(gid)
            vc = _get_voice_client(guild)
            vc_ch = _get_voice_channel(vc)
            channel_id = vc_ch.id if vc_ch else (p.last_channel_id or 0)
            text_channel_id = p.text_channel.id if p.text_channel else 0
            try:
                await self.db.save_session_state(
                    guild_id=gid,
                    channel_id=channel_id,
                    text_channel_id=text_channel_id,
                    now_playing=p.now_playing,
                    elapsed_secs=p.elapsed_seconds,
                    queue=p.queue,
                    loop_mode=p.loop_mode.value,
                    volume=p.volume,
                    effects=[e.value for e in p.effects],
                )
            except Exception as exc:
                logger.warning("Session state save on shutdown guild %d: %s", gid, exc)

        save_coros = [
            _save_one_session(gid, p)
            for gid, p in list(self._players.items())
            if p.now_playing or p.queue
        ]
        if save_coros:
            await asyncio.gather(*save_coros, return_exceptions=True)

        # Disconnect all voice clients concurrently with per-guild timeout
        async def _disc_vc(vc_obj: Any) -> None:
            try:
                await asyncio.wait_for(vc_obj.disconnect(force=True), timeout=5.0)
            except Exception:
                pass

        disc_coros = [
            _disc_vc(_get_voice_client(g))
            for g in self.guilds
            if (_get_voice_client(g) is not None and _get_voice_client(g).is_connected())  # type: ignore[union-attr]
        ]
        if disc_coros:
            await asyncio.gather(*disc_coros, return_exceptions=True)

        # Tier-S+ F13: Close FFmpeg warm pool
        await self.ffmpeg_pool.close()

        # Gen 6.0 Domain 7: Close SharedMemory IPC audio cache cleanly
        try:
            if getattr(self, "ha", None) is not None:
                self.ha.close()
        except Exception as exc:
            logger.warning("HA runtime close error on shutdown: %s", exc)

        # Stop webserver (closes WebSocket connections gracefully)
        try:
            await asyncio.wait_for(self.webserver.stop(), timeout=10.0)
        except Exception as exc:
            logger.warning("Webserver stop error: %s", exc)

        # Close DB Pool(s)
        try:
            await asyncio.wait_for(self.db.close(), timeout=10.0)
        except Exception as exc:
            logger.warning("DB close error on shutdown: %s", exc)

        # Close HTTP session
        if self.http_session:
            try:
                await asyncio.wait_for(self.http_session.close(), timeout=5.0)
            except Exception:
                pass

        await super().close()
        logger.info("✅ Shutdown complete.")

    async def _run_startup_self_test(self) -> None:
        """Run self-test after bot is ready (F34)."""
        try:
            await self.wait_until_ready()
            self.self_test_report = await run_self_test(self)
        except Exception as exc:
            logger.error("Self-test runner error: %s", exc)

    # ── Events ────────────────────────────────────────────────────────────────

    async def on_connect(self) -> None:
        self.gateway_monitor.on_connect()

    async def on_disconnect(self) -> None:
        self.gateway_monitor.on_disconnect()

    async def on_resumed(self) -> None:
        self.gateway_monitor.on_resumed()

    async def on_ready(self) -> None:
        self.gateway_monitor.record_latency(self.latency)
        user_id = self.user.id if self.user else 0
        logger.info(
            "✅ Logged in as %s (ID: %d) | %d guilds",
            self.user, user_id, len(self.guilds)
        )
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.listening,
                name="music 🎵 | V3"
            )
        )

        # Auto-resume: restore queues saved from previous session (once per process)
        if config.AUTO_RESUME and not self._queues_restored:
            self._queues_restored = True
            await self._restore_queues()

    async def _restore_queues(self) -> None:
        """
        Tier-S+ Feature 11: Full session state restore on bot start.
        Restores: queue, loop mode, volume, effects, and the now-playing track.
        """
        from models.enums import LoopMode, AudioEffect
        for guild in self.guilds:
            try:
                state = await self.db.load_session_state(guild.id)
                if state:
                    player = self.get_player(guild.id)
                    player.loop_mode = LoopMode(state["loop_mode"])
                    player.volume    = state["volume"]
                    player.effects   = [
                        AudioEffect(e) for e in state["effects"]
                        if e in [ae.value for ae in AudioEffect]
                    ]

                    if state["text_channel_id"]:
                        tc = guild.get_channel(state["text_channel_id"])
                        if tc:
                            player.text_channel = tc

                    restored_tracks = []
                    if state["now_playing"]:
                        restored_np = state["now_playing"]
                        restored_np._resume_offset = state["elapsed_secs"]
                        restored_tracks.append(restored_np)
                    restored_tracks.extend(state["queue"])

                    if restored_tracks:
                        await player.extend(restored_tracks)
                        logger.info(
                            "Full session restored for guild %d: %d tracks, loop=%s, vol=%.0f%%, effects=%s",
                            guild.id, len(restored_tracks),
                            player.loop_mode.value, player.volume * 100,
                            [e.value for e in player.effects],
                        )

                    # Auto-Resume 2.0: If enabled and channel_id is saved, reconnect voice & resume
                    try:
                        cfg = await self.db.get_server_config(guild.id)
                        if getattr(cfg, "auto_resume", True) and state.get("channel_id"):
                            vc_ch = guild.get_channel(state["channel_id"])
                            if vc_ch and hasattr(vc_ch, "connect"):
                                vc = _get_voice_client(guild)
                                if not vc or not vc.is_connected():
                                    vc = cast(discord.VoiceClient, await cast(Any, vc_ch).connect(timeout=10.0))
                                    player.last_channel_id = vc_ch.id
                                    player.intentional_disconnect = False
                                music_cog = _get_music_cog(self)
                                if music_cog and (not vc or (not vc.is_playing() and not vc.is_paused())):
                                    await music_cog._play_next(guild.id)
                                    logger.info(
                                        "Auto-Resume 2.0: Reconnected to %s and resumed playback for guild %d (offset: %ss)",
                                        getattr(vc_ch, "name", vc_ch.id), guild.id, state.get("elapsed_secs", 0),
                                    )
                    except Exception as ar_exc:
                        logger.warning("Auto-Resume 2.0 error for guild %d: %s", guild.id, ar_exc)

                    await self.db.clear_session_state(guild.id)
                    continue

                # Fallback: legacy queue-only restore
                tracks = await self.db.load_queue(guild.id)
                if tracks:
                    player = self.get_player(guild.id)
                    await player.extend(tracks)
                    logger.info("Legacy queue restored for guild %d: %d tracks", guild.id, len(tracks))

            except Exception as exc:
                logger.warning("Session restore error for guild %d: %s", guild.id, exc)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        logger.info("Joined guild: %s (ID: %d)", guild.name, guild.id)

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        """Gen 6.0 Feature 3.11: Feed positive emoji reactions into Live Crowd Hype Meter."""
        if not payload.guild_id or (self.user and payload.user_id == self.user.id):
            return
        party_hub = getattr(self, "party", None)
        if party_hub is None:
            return
        player = self._players.get(payload.guild_id)
        if not player or not player.now_playing:
            return
        party_hub.get_guild(payload.guild_id).hype.record_event(
            "reaction",
            track_title=player.now_playing.title,
        )

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        logger.info("Left guild: %s (ID: %d)", guild.name, guild.id)
        gid = guild.id
        player = self._players.pop(gid, None)
        if player:
            player.destroy()
        for attr, method in (
            ("db", "remove_guild_cache"),
            ("intelligence", "remove_guild"),
            ("governance", "remove_guild"),
            ("party", "remove_guild"),
            ("localflow", "remove_guild"),
            ("voice_ducker", "clear_guild"),
            ("radio_watchdog", "unregister"),
        ):
            svc = getattr(self, attr, None)
            fn = getattr(svc, method, None) if svc is not None else None
            if callable(fn):
                try:
                    fn(gid)
                except Exception:
                    pass
        ws = getattr(self, "webserver", None)
        ds = getattr(ws, "dashboard_service", None) if ws is not None else None
        if ds is not None and hasattr(ds, "remove_guild"):
            try:
                ds.remove_guild(gid)
            except Exception:
                pass

    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after:  discord.VoiceState,
    ) -> None:
        """Track idle state and handle bot's own voice disconnects (Feature 12)."""
        guild  = member.guild
        player = self.get_player(guild.id)
        vc     = _get_voice_client(guild)

        if self.user is not None and member.id == self.user.id:
            was_connected = before.channel is not None
            now_connected = after.channel  is not None

            if before.channel and after.channel and before.channel != after.channel:
                player.last_channel_id = after.channel.id
                logger.debug(
                    "guild %d: Bot moved %s → %s — updated last_channel_id",
                    guild.id, before.channel.name, after.channel.name,
                )

            if was_connected and not now_connected:
                if getattr(self, "voice_ducker", None):
                    self.voice_ducker.clear_guild(guild.id)
                has_active_session = player.now_playing is not None or len(player) > 0
                if not player.intentional_disconnect and has_active_session:
                    logger.info(
                        "guild %d: Bot voice disconnected unexpectedly — scheduling reconnect",
                        guild.id,
                    )
                    # Voice Persistence: preserve currently playing track & elapsed offset at head of queue
                    if player.now_playing is not None:
                        curr = player.now_playing
                        curr._resume_offset = max(0, player.elapsed_seconds)
                        player._history_track = None
                        player._bypass_track_loop_once = True
                        await player.enqueue_next(curr)
                        player.now_playing = None
                    music_cog = _get_music_cog(self)
                    if music_cog:
                        async def _delayed_resume(gid: int) -> None:
                            await asyncio.sleep(2)
                            await music_cog._play_next(gid)
                        self.track_task(_delayed_resume(guild.id), name=f"delayed_resume_{guild.id}")
            return

        if member.bot:
            return

        vc_ch = _get_voice_channel(vc)
        if not vc or not vc_ch:
            return

        # Gen 6.0 Feature 1.2: Smart Voice Ducking & DJ Auto-Talkover
        if getattr(self, "voice_ducker", None):
            try:
                await self.voice_ducker.on_voice_state_update(member, before, after)
            except Exception as duck_exc:
                logger.debug("voice_ducker update error: %s", duck_exc)

        # Gen 6.0 Feature 4.5: Auto-Dynamic Voice Channel Migration (Smart Follow-Me)
        gov = getattr(self, "governance", None)
        if gov is not None and vc and vc_ch:
            try:
                fm = gov.get_guild(guild.id).follow_me
                if fm.enabled:
                    ch_map = {
                        ch.id: [m.id for m in ch.members if not m.bot]
                        for ch in guild.voice_channels
                    }
                    dest_id = fm.evaluate_migration(vc_ch.id, ch_map)
                    if dest_id is not None:
                        dest_ch = guild.get_channel(dest_id)
                        if dest_ch and hasattr(vc, "move_to"):
                            await vc.move_to(cast(Any, dest_ch))
                            player.last_channel_id = dest_ch.id
                            logger.info("Smart Follow-Me: migrated guild %d to %s", guild.id, dest_ch.name)
                    elif getattr(fm, "_candidate_channel_id", None) is not None:
                        # Schedule a delayed hysteresis re-check so migration completes
                        # after hold_seconds even if no further voice state event arrives.
                        async def _delayed_follow_me(
                            _guild_id: int = guild.id,
                            _hold: float = float(getattr(fm, "hold_seconds", 5.0)) + 0.25,
                        ) -> None:
                            await asyncio.sleep(_hold)
                            g_now = self.get_guild(_guild_id)
                            if not g_now:
                                return
                            vc_now = _get_voice_client(g_now)
                            vc_ch_now = _get_voice_channel(vc_now)
                            if not vc_now or not vc_ch_now:
                                return
                            fm_now = gov.get_guild(_guild_id).follow_me
                            if not fm_now.enabled:
                                return
                            cmap_now = {
                                ch.id: [m.id for m in ch.members if not m.bot]
                                for ch in g_now.voice_channels
                            }
                            d_id = fm_now.evaluate_migration(vc_ch_now.id, cmap_now)
                            if d_id is not None:
                                d_ch = g_now.get_channel(d_id)
                                if d_ch and hasattr(vc_now, "move_to"):
                                    await vc_now.move_to(cast(Any, d_ch))
                                    self.get_player(_guild_id).last_channel_id = d_ch.id
                                    logger.info("Smart Follow-Me (delayed): migrated guild %d to %s", _guild_id, d_ch.name)

                        prev_fm = getattr(player, "_follow_me_task", None)
                        if prev_fm is not None and not prev_fm.done():
                            prev_fm.cancel()
                        player._follow_me_task = self.track_task(_delayed_follow_me(), name=f"follow_me_{guild.id}")
            except Exception as fm_exc:
                logger.debug("Smart Follow-Me check skipped: %s", fm_exc)

        non_bot_members = [m for m in vc_ch.members if not m.bot]
        human_count = len(non_bot_members)

        # ── F18: Auto Pause / Resume ──────────────────────────────────────────
        try:
            cfg = await self.db.get_server_config(guild.id)
        except Exception:
            cfg = None

        if cfg and cfg.auto_pause_empty:
            if human_count == 0 and vc.is_playing():
                vc.pause()
                player.pause()
                player.auto_paused = True
                logger.debug("guild %d: Auto-paused (channel empty)", guild.id)
            elif human_count > 0 and player.auto_paused and vc.is_paused():
                vc.resume()
                player.resume()
                player.auto_paused = False
                logger.debug("guild %d: Auto-resumed (member rejoined)", guild.id)

        # ── F17: Auto Leave When Alone ────────────────────────────────────────
        if cfg and cfg.auto_leave_alone:
            if human_count == 0:
                if player.alone_since is None:
                    player.alone_since = datetime.now(timezone.utc)

                    async def _leave_if_still_alone(gid: int, _vc: discord.VoiceClient) -> None:
                        await asyncio.sleep(90)
                        _player = self.get_player(gid)
                        _guild  = self.get_guild(gid)
                        if not _guild:
                            return
                        _vc2 = _get_voice_client(_guild)
                        _vc2_ch = _get_voice_channel(_vc2)
                        if not _vc2 or not _vc2.is_connected() or not _vc2_ch:
                            return
                        still_alone = all(m.bot for m in _vc2_ch.members)
                        if still_alone:
                            logger.info("guild %d: Auto-leaving — alone for 90s", gid)
                            if _player.text_channel:
                                try:
                                    loc = await get_locale(gid, self.db)
                                    await _player.text_channel.send(
                                        t("leave.alone", loc),
                                        delete_after=20,
                                    )
                                except Exception:
                                    pass
                            _player.cancel_prefetch()
                            if getattr(_player, "is_radio_mode", False):
                                _player.is_radio_mode = False
                                rw = getattr(self, "radio_watchdog", None)
                                if rw:
                                    rw.unregister(gid)
                            _player.reset()
                            _player.intentional_disconnect = True
                            if _vc2.is_playing() or _vc2.is_paused():
                                _vc2.stop()
                            if hasattr(self, "db"):
                                await self.db.clear_session_state(gid)
                                await self.db.clear_queue(gid)
                            if hasattr(self, "update_clean_board"):
                                self.track_task(self.update_clean_board(gid))
                            try:
                                await _vc2.disconnect(force=True)
                            except Exception:
                                pass
                        _player.alone_since     = None
                        _player.alone_leave_task = None

                    player.alone_leave_task = self.track_task(
                        _leave_if_still_alone(guild.id, vc),
                        name=f"auto_leave_{guild.id}",
                    )
            else:
                player.alone_since = None
                if player.alone_leave_task and not player.alone_leave_task.done():
                    player.alone_leave_task.cancel()
                    player.alone_leave_task = None
            return

        if human_count == 0:
            if player.idle_since is None:
                player.idle_since = datetime.now(timezone.utc)
        else:
            player.idle_since = None

    async def on_message(self, message: discord.Message) -> None:
        """Request channel handler (V3 NEW)."""
        if message.author.bot or not message.guild:
            await self.process_commands(message)
            return

        try:
            cfg = await self.db.get_server_config(message.guild.id)
        except Exception:
            await self.process_commands(message)
            return

        if cfg.request_channel_id and message.channel.id == cfg.request_channel_id:
            await self._handle_request_channel(message)
            return

        await self.process_commands(message)

    async def _handle_request_channel(self, message: discord.Message) -> None:
        """Process a message in the request channel."""
        from models.enums import NLUIntent

        guild = message.guild
        if guild is None:
            return

        content = message.content.strip()
        if not content:
            return

        try:
            await message.delete()
        except Exception:
            pass

        try:
            cfg = await self.db.get_server_config(guild.id)
        except Exception:
            cfg = None

        locale = get_locale_sync(guild.id)

        async def _update_clean_board_if_needed() -> None:
            board_msg_id = getattr(cfg, "board_message_id", None) if cfg else None
            if not cfg or not getattr(cfg, "clean_mode", False) or not board_msg_id:
                return
            try:
                from utils.embeds import request_channel_board_embed
                from utils.views import CleanBoardControlView
                board_msg = None
                try:
                    board_msg = await message.channel.fetch_message(board_msg_id)
                except Exception:
                    pass
                player = self.get_player(guild.id)
                embed = request_channel_board_embed(player, locale=locale)
                view = CleanBoardControlView(self, guild.id)
                if board_msg:
                    await board_msg.edit(embed=embed, view=view)
                else:
                    new_msg = await message.channel.send(embed=embed, view=view)
                    cfg.board_message_id = new_msg.id
                    await self.db.save_server_config(cfg)
            except Exception as e:
                logger.warning("Clean board update failed: %s", e)

        result = self.nlu.parse(content)
        query: Optional[str] = None

        vc_current = _get_voice_client(guild)
        vc_current_ch = _get_voice_channel(vc_current)
        author_voice: Optional[discord.VoiceState] = getattr(message.author, "voice", None)
        if result.intent in (
            NLUIntent.SKIP,
            NLUIntent.PAUSE,
            NLUIntent.RESUME,
            NLUIntent.VOLUME,
            NLUIntent.STOP,
            NLUIntent.LOOP,
            NLUIntent.SHUFFLE,
        ):
            if not author_voice or not author_voice.channel:
                try:
                    await message.channel.send(f"❌ {t('error.not_in_voice', locale)}", delete_after=5)
                except Exception:
                    pass
                return
            if vc_current_ch and author_voice.channel != vc_current_ch:
                try:
                    await message.channel.send(
                        f"❌ {t('error.wrong_channel', locale, channel=vc_current_ch.name)}",
                        delete_after=5,
                    )
                except Exception:
                    pass
                return
            player_ctrl = self.get_player(guild.id)
            if getattr(player_ctrl, "panic_frozen", False) is True:
                try:
                    await message.channel.send("🚨 Playback & queue are frozen by `/djset panic`.", delete_after=5)
                except Exception:
                    pass
                return
            if isinstance(message.author, discord.Member) and not message.author.guild_permissions.administrator:
                if cfg and getattr(cfg, "dj_role_id", None):
                    if not any(r.id == cfg.dj_role_id for r in message.author.roles):
                        try:
                            await message.channel.send(f"❌ {t('error.dj_required', locale)}", delete_after=5)
                        except Exception:
                            pass
                        return

        if result.intent == NLUIntent.PLAY and result.query:
            query = result.query
        elif result.intent == NLUIntent.SKIP:
            vc = _get_voice_client(guild)
            player = self.get_player(guild.id)
            player.cancel_prefetch()
            if getattr(player, "is_radio_mode", False) and len(player) == 0:
                player.is_radio_mode = False
                rw = getattr(self, "radio_watchdog", None)
                if rw:
                    rw.unregister(guild.id)
            if vc and (vc.is_playing() or vc.is_paused()):
                player._was_skipped = True
                player._bypass_track_loop_once = True
                vc.stop()
            if cfg and cfg.clean_mode:
                await _update_clean_board_if_needed()
            else:
                try:
                    await message.channel.send(t("skip.done", locale), delete_after=5)
                except Exception:
                    pass
            return
        elif result.intent == NLUIntent.PAUSE:
            player = self.get_player(guild.id)
            vc = _get_voice_client(guild)
            if vc and vc.is_playing():
                vc.pause()
                player.pause()
            if cfg and cfg.clean_mode:
                await _update_clean_board_if_needed()
            else:
                try:
                    await message.channel.send(t("now_playing.paused", locale), delete_after=5)
                except Exception:
                    pass
            return
        elif result.intent == NLUIntent.RESUME:
            player = self.get_player(guild.id)
            vc = _get_voice_client(guild)
            if vc and vc.is_paused():
                vc.resume()
                player.resume()
            if cfg and cfg.clean_mode:
                await _update_clean_board_if_needed()
            else:
                try:
                    await message.channel.send(t("now_playing.playing", locale), delete_after=5)
                except Exception:
                    pass
            return
        elif result.intent == NLUIntent.VOLUME and (result.volume is not None or result.volume_dir is not None):
            player = self.get_player(guild.id)
            if result.volume is not None:
                clamped_vol = max(0, min(200, result.volume))
            elif result.volume_dir == "up":
                clamped_vol = max(0, min(200, round(player.volume * 100) + 10))
            else:
                clamped_vol = max(0, min(200, round(player.volume * 100) - 10))
            player.volume = clamped_vol / 100.0
            gov_rc = getattr(self, "governance", None)
            if gov_rc is not None and hasattr(gov_rc, "get_guild"):
                player.volume = gov_rc.get_guild(guild.id).curfew.clamp_volume(player.volume)
                clamped_vol = round(player.volume * 100)
            vc = _get_voice_client(guild)
            if vc and vc.source and hasattr(vc.source, "volume"):
                setattr(vc.source, "volume", player.volume)
            if cfg and cfg.clean_mode:
                await _update_clean_board_if_needed()
            else:
                try:
                    await message.channel.send(t("volume.set", locale, vol=clamped_vol), delete_after=5)
                except Exception:
                    pass
            return
        elif result.intent == NLUIntent.STOP:
            player = self.get_player(guild.id)
            player.cancel_prefetch()
            if getattr(player, "is_radio_mode", False):
                player.is_radio_mode = False
                rw = getattr(self, "radio_watchdog", None)
                if rw:
                    rw.unregister(guild.id)
            player.reset()
            vc = _get_voice_client(guild)
            if vc and (vc.is_playing() or vc.is_paused()):
                vc.stop()
            if hasattr(self, "db") and self.db:
                if hasattr(self.db, "clear_queue"):
                    self.track_task(self.db.clear_queue(guild.id))
                if hasattr(self.db, "clear_session_state"):
                    self.track_task(self.db.clear_session_state(guild.id))
            if cfg and cfg.clean_mode:
                await _update_clean_board_if_needed()
            else:
                try:
                    await message.channel.send(t("leave.manual", locale), delete_after=5)
                except Exception:
                    pass
            return
        elif result.intent == NLUIntent.LOOP:
            from models.enums import LoopMode
            player = self.get_player(guild.id)
            modes = [LoopMode.OFF, LoopMode.TRACK, LoopMode.QUEUE]
            idx = (modes.index(player.loop_mode) + 1) % len(modes)
            player.loop_mode = modes[idx]
            if cfg and cfg.clean_mode:
                await _update_clean_board_if_needed()
            else:
                try:
                    await message.channel.send(
                        t(f"btn.loop_{player.loop_mode.value}", locale),
                        delete_after=5,
                    )
                except Exception:
                    pass
            return
        elif result.intent == NLUIntent.SHUFFLE:
            player = self.get_player(guild.id)
            player.undo_push("shuffle")
            player.cancel_prefetch()
            await player.shuffle()
            vc = _get_voice_client(guild)
            vc_ch = _get_voice_channel(vc)
            if vc and vc_ch and hasattr(self, "db") and hasattr(self.db, "save_queue"):
                self.track_task(self.db.save_queue(guild.id, vc_ch.id, player.queue))
            if cfg and cfg.clean_mode:
                await _update_clean_board_if_needed()
            else:
                try:
                    await message.channel.send(
                        t("queue.shuffled", locale, count=len(player)),
                        delete_after=5,
                    )
                except Exception:
                    pass
            return
        elif result.intent == NLUIntent.UNKNOWN and self.nlu.is_music_query(content):
            query = content
        else:
            return

        if not query:
            return

        music_cog = _get_music_cog(self)
        if not music_cog:
            return

        if not author_voice or not author_voice.channel:
            try:
                await message.channel.send(
                    f"❌ {t('error.not_in_voice', locale)}", delete_after=8
                )
            except Exception:
                pass
            return

        author_vc_ch = author_voice.channel
        vc = _get_voice_client(guild)
        vc_ch = _get_voice_channel(vc)
        if vc and vc.is_connected() and vc_ch and author_vc_ch != vc_ch:
            try:
                await message.channel.send(
                    f"❌ {t('error.wrong_channel', locale, channel=vc_ch.name)}",
                    delete_after=8,
                )
            except Exception:
                pass
            return

        player = self.get_player(guild.id)
        if getattr(player, "panic_frozen", False) is True:
            try:
                await message.channel.send("🚨 Playback & queue are frozen by `/djset panic`.", delete_after=8)
            except Exception:
                pass
            return
        from core.cluster import HARuntimeHub
        ha_hub = getattr(self, "ha", None)
        if isinstance(ha_hub, HARuntimeHub) and ha_hub.drain.is_draining:
            try:
                await message.channel.send("🛠️ Bot is draining for maintenance — new requests are paused.", delete_after=8)
            except Exception:
                pass
            return
        if cfg and isinstance(message.author, discord.Member) and not message.author.guild_permissions.administrator:
            if getattr(cfg, "queue_locked", False):
                is_dj_user = bool(cfg.dj_role_id and any(r.id == cfg.dj_role_id for r in message.author.roles))
                if not is_dj_user:
                    try:
                        await message.channel.send(f"🔒 {t('queue.lock_locked', locale)}", delete_after=8)
                    except Exception:
                        pass
                    return
            qperm = getattr(cfg, "queue_add_permission", "everyone")
            if qperm == "admin":
                try:
                    await message.channel.send(f"❌ {t('error.dj_required', locale)}", delete_after=8)
                except Exception:
                    pass
                return
            if qperm == "dj":
                is_dj_user = bool(cfg.dj_role_id and any(r.id == cfg.dj_role_id for r in message.author.roles))
                if not is_dj_user:
                    try:
                        await message.channel.send(f"❌ {t('error.dj_required', locale)}", delete_after=8)
                    except Exception:
                        pass
                    return
            if qperm == "verified":
                has_role = any(r.id != guild.id for r in message.author.roles)
                if not has_role:
                    try:
                        await message.channel.send(f"❌ {t('error.dj_required', locale)}", delete_after=8)
                    except Exception:
                        pass
                    return
        if len(player) >= config.MAX_QUEUE_SIZE:
            try:
                await message.channel.send(
                    f"❌ Queue is full (`{config.MAX_QUEUE_SIZE}` tracks max).", delete_after=8
                )
            except Exception:
                pass
            return
        if player.per_user_limit > 0 and player.user_track_count(message.author.id) >= player.per_user_limit:
            try:
                await message.channel.send(
                    f"❌ {t('queue.user_limit_exceeded', locale, limit=player.per_user_limit)}",
                    delete_after=8,
                )
            except Exception:
                pass
            return

        if not vc or not vc.is_connected():
            try:
                vc = await author_vc_ch.connect(timeout=10.0)
                player.last_channel_id = author_vc_ch.id
                player.text_channel    = message.channel
                player.intentional_disconnect = False
            except Exception as exc:
                logger.warning("RC join failed: %s", exc)
                return

        from core.validator import validate_search_query
        from core.circuit_breaker import CircuitBreakerOpen

        is_safe, _ = validate_search_query(query)
        if not is_safe:
            return

        try:
            if self.youtube.is_youtube_url(query):
                track = await self.yt_breaker.call(self.youtube.get_track, query)
            else:
                results = await self.yt_breaker.call(self.youtube.search, query, 1)
                track   = results[0] if results else None
        except CircuitBreakerOpen:
            return
        except Exception as exc:
            logger.warning("RC play error: %s", exc)
            return

        if not track:
            try:
                await message.channel.send(f"❌ No results for `{query[:50]}`", delete_after=8)
            except Exception:
                pass
            return

        track.requested_by_id   = message.author.id
        track.requested_by_name = message.author.display_name
        pos = await player.enqueue(track)
        if player.queue_mode == "fair":
            await player.reorder_fair_share()

        active_vc_ch = _get_voice_channel(vc) or author_vc_ch
        self.track_task(
            self.db.save_queue(guild.id, active_vc_ch.id, player.queue)
        )

        if cfg and cfg.clean_mode:
            await _update_clean_board_if_needed()
        else:
            from utils.embeds import track_added_embed
            from utils.color_thief import get_dominant_color
            color = await get_dominant_color(track.thumbnail, self.http_session)
            try:
                await message.channel.send(
                    embed=track_added_embed(track, pos, color, message.author),
                    delete_after=15,
                )
            except Exception:
                pass

        if not vc.is_playing() and not vc.is_paused():
            await music_cog._play_next(guild.id)
            if cfg and cfg.clean_mode:
                await _update_clean_board_if_needed()

    # ── Background Tasks ──────────────────────────────────────────────────────

    @tasks.loop(seconds=30)
    async def _idle_check(self) -> None:
        """Disconnect guilds idle longer than their configured timeout."""
        now = datetime.now(timezone.utc)
        stale_guilds: list[int] = []

        for guild_id, player in list(self._players.items()):
            guild = self.get_guild(guild_id)

            if not guild:
                stale_guilds.append(guild_id)
                continue

            vc = _get_voice_client(guild)

            if (
                not player.now_playing
                and not player.queue
                and (not vc or not vc.is_connected())
            ):
                stale_guilds.append(guild_id)
                continue

            if player.now_playing or not player.idle_since:
                continue
            if getattr(player, "is_radio_mode", False):
                continue
            if not vc or not vc.is_connected():
                player.idle_since = None
                continue

            try:
                cfg = await self.db.get_server_config(guild_id)
                timeout = cfg.idle_timeout
            except Exception:
                timeout = config.IDLE_TIMEOUT

            elapsed = (now - player.idle_since).total_seconds()
            if elapsed >= timeout:
                logger.info("Auto-disconnecting guild %d (idle for %.0fs)", guild_id, elapsed)
                if player.text_channel:
                    try:
                        loc = await get_locale(guild_id, self.db)
                        await player.text_channel.send(
                            t("leave.idle", loc),
                            delete_after=30,
                        )
                    except Exception:
                        pass
                player.cancel_prefetch()
                player.reset()
                player.intentional_disconnect = True
                if hasattr(self, "db"):
                    await self.db.clear_session_state(guild_id)
                    await self.db.clear_queue(guild_id)
                if hasattr(self, "update_clean_board"):
                    self.track_task(self.update_clean_board(guild_id))
                try:
                    await vc.disconnect(force=True)
                except Exception:
                    pass
                stale_guilds.append(guild_id)

        self.gateway_monitor.record_latency(self.latency)
        for gid in stale_guilds:
            p = self._players.pop(gid, None)
            if p:
                p.destroy()
        if stale_guilds:
            logger.debug(
                "Pruned %d stale GuildPlayer entries from _players registry",
                len(stale_guilds),
            )

    @_idle_check.before_loop
    async def _before_idle_check(self) -> None:
        await self.wait_until_ready()

    @tasks.loop(seconds=config.QUEUE_SAVE_INTERVAL)
    async def _queue_save(self) -> None:
        """Periodic queue persistence (skips unmodified queues to save DB IOPS)."""
        for guild_id, player in list(self._players.items()):
            if not getattr(player, "_queue_dirty", False):
                continue
            q = player.queue
            if not q:
                continue
            guild = self.get_guild(guild_id)
            vc    = _get_voice_client(guild)
            vc_ch = _get_voice_channel(vc)
            if not vc or not vc_ch:
                continue
            try:
                await self.db.save_queue(guild_id, vc_ch.id, q)
                player._queue_dirty = False
            except Exception as exc:
                logger.debug("Periodic queue save error guild %d: %s", guild_id, exc)

    @_queue_save.before_loop
    async def _before_queue_save(self) -> None:
        await self.wait_until_ready()

    @tasks.loop(seconds=7)
    async def _np_refresh(self) -> None:
        """Refresh now-playing embed progress bar every 7 seconds."""
        self._np_tick_count = getattr(self, "_np_tick_count", 0) + 1
        do_longform_cp = self._np_tick_count % 2 == 0  # ~14-15s cadence for Feature 6.3
        for guild_id, player in list(self._players.items()):
            # Gen 6.0 Feature 6.3: 15-second checkpointing for tracks > 15 min (900s)
            if (
                do_longform_cp
                and player.now_playing
                and (player.now_playing.duration or 0) > 900
                and player.elapsed_seconds > 10
                and player.now_playing.requested_by_id
                and hasattr(self.db, "save_longform_checkpoint")
            ):
                self.track_task(
                    self.db.save_longform_checkpoint(
                        guild_id,
                        player.now_playing.requested_by_id,
                        player.now_playing.url,
                        player.now_playing.title,
                        player.elapsed_seconds,
                        player.now_playing.duration,
                    )
                )
            if not player.now_playing or not player.now_playing_msg:
                continue
            try:
                from utils.embeds import now_playing_embed
                from utils.color_thief import animated_embed_color

                base_color = getattr(player, "_cached_base_color", None)
                if base_color is None:
                    from utils.color_thief import get_dominant_color
                    base_color = await get_dominant_color(
                        player.now_playing.thumbnail, self.http_session
                    )
                    player._cached_base_color = base_color

                guild = self.get_guild(guild_id)
                guild_vc = _get_voice_client(guild)
                is_paused = bool(guild_vc and guild_vc.is_paused())

                if is_paused:
                    continue

                loc = get_locale_sync(guild_id)
                color = animated_embed_color(base_color, player.elapsed_seconds)
                embed = now_playing_embed(player, color, self.user, paused=is_paused, theme=getattr(player, "embed_theme", "classic"), locale=loc)
                msg   = player.now_playing_msg
                if hasattr(msg, "edit"):
                    await msg.edit(embed=embed)
            except discord.NotFound:
                player.now_playing_msg    = None
                player.now_playing_msg_id = None
            except discord.Forbidden:
                player.now_playing_msg    = None
                player.now_playing_msg_id = None
            except discord.HTTPException as http_exc:
                logger.debug("Transient HTTP error in NP refresh: %s", http_exc)
            except Exception as exc:
                logger.debug("Unexpected error in NP refresh: %s", exc)

    @_np_refresh.before_loop
    async def _before_np_refresh(self) -> None:
        await self.wait_until_ready()

    @tasks.loop(minutes=30)
    async def _cache_prune(self) -> None:
        """Prune expired yt-dlp cache entries and media cache every 30 minutes."""
        try:
            raw_n, search_n = await self.youtube.prune_cache()
            thumb_n, meta_n = prune_media_caches()
            if hasattr(self, "rate_limiter"):
                self.rate_limiter.cleanup()
            if raw_n or search_n or thumb_n or meta_n:
                logger.debug(
                    "Cache prune: yt-dlp raw=%d search=%d  media thumb=%d meta=%d",
                    raw_n, search_n, thumb_n, meta_n,
                )
        except Exception as exc:
            logger.warning(
                "🔧 Cache prune raised %s (%s) — clearing all caches for auto-recovery.",
                type(exc).__name__, exc,
            )
            try:
                async with self.youtube._cache_lock:
                    self.youtube._cache.clear()
                async with self.youtube._search_cache_lock:
                    self.youtube._search_cache.clear()
                prune_media_caches()
            except Exception as clear_exc:
                logger.error("Cache auto-recovery failed: %s", clear_exc)

        try:
            from utils.color_thief import color_cache_stats
            lru = await combined_stats()
            color = color_cache_stats()
            cfg   = self.db.config_cache_stats()
            logger.debug(
                "Cache metrics — color: hits=%d misses=%d evictions=%d hit_rate=%.1f%% | "
                "config: hits=%d misses=%d hit_rate=%.1f%% size=%d | "
                "lru metadata: hits=%d misses=%d evictions=%d | "
                "lru thumbnail: hits=%d misses=%d evictions=%d | "
                "lru search: hits=%d misses=%d evictions=%d",
                color["hits"], color["misses"], color["evictions"], color["hit_rate"] * 100,
                cfg["hits"], cfg["misses"], cfg["hit_rate"] * 100, cfg["size"],
                lru["metadata"]["hits"], lru["metadata"]["misses"], lru["metadata"]["evictions"],
                lru["thumbnail"]["hits"], lru["thumbnail"]["misses"], lru["thumbnail"]["evictions"],
                lru["search"]["hits"],    lru["search"]["misses"],    lru["search"]["evictions"],
            )
        except Exception as exc:
            logger.warning("Cache metrics logging error: %s", exc)

    @_cache_prune.before_loop
    async def _before_cache_prune(self) -> None:
        await self.wait_until_ready()

    @tasks.loop(hours=24)
    async def _analytics_prune(self) -> None:
        """
        Automated Retention Policy: Prune analytics older than ANALYTICS_RETENTION_DAYS (90 days)
        and maintain yearly range partitions on the `history` table.
        """
        try:
            pruned = await self.db.prune_analytics(days=config.ANALYTICS_RETENTION_DAYS)
            logger.debug("Analytics prune (>%dd): %d rows removed.", config.ANALYTICS_RETENTION_DAYS, pruned)
            await self.db.ensure_history_partitions()
        except Exception as exc:
            logger.warning("Analytics prune / partition maintenance error: %s", exc)

    @_analytics_prune.before_loop
    async def _before_analytics_prune(self) -> None:
        await self.wait_until_ready()

    @tasks.loop(hours=24)
    async def _daily_backup(self) -> None:
        """
        Phase 3 Automated Backup Task: Run daily backup if DB_BACKUP_ENABLED is set,
        and prune backup files older than DB_BACKUP_RETENTION_DAYS.
        """
        if not getattr(config, "DB_BACKUP_ENABLED", False):
            return

        try:
            backup_path = await asyncio.to_thread(self.db.create_backup)
            logger.info("📦 Daily automated database backup created: %s", backup_path)
            pruned = await asyncio.to_thread(
                self.db.prune_backups,
                retention_days=getattr(config, "DB_BACKUP_RETENTION_DAYS", 7),
            )
            if pruned > 0:
                logger.info("🧹 Pruned %d expired database backup(s)", pruned)
        except Exception as exc:
            logger.error("Daily database backup failed: %s", exc)

    @_daily_backup.before_loop
    async def _before_daily_backup(self) -> None:
        await self.wait_until_ready()

    # Gen 5.0 Feature: Scheduled Playback Tasks Runner ────────────────────────

    @tasks.loop(seconds=30)
    async def _scheduled_playback(self) -> None:
        """
        Poll `scheduled_tasks` table every 30s using distributed worker locking (`locked_by`).
        Also enforces active Curfew / Quiet Hours volume caps across active guilds.
        """
        # Gen 6.0 Feature 4.2: Enforce active Curfew / Quiet Hours volume caps across guilds
        try:
            gov = getattr(self, "governance", None)
            if gov is not None and hasattr(gov, "_guilds"):
                now_utc = datetime.now(timezone.utc)
                for gid, gst in list(gov._guilds.items()):
                    if gst.curfew.is_active_at(now_utc):
                        p = self._players.get(gid)
                        if p is not None and p.volume > gst.curfew.max_volume:
                            p.volume = gst.curfew.max_volume
                            g = self.get_guild(gid)
                            g_vc = _get_voice_client(g)
                            if g_vc and g_vc.source and hasattr(g_vc.source, "volume"):
                                setattr(g_vc.source, "volume", p.volume)
        except Exception as curfew_exc:
            logger.debug("Curfew enforcement tick error: %s", curfew_exc)

        try:
            due_tasks = await self.db.claim_due_scheduled_tasks(config.WORKER_ID)
        except Exception as exc:
            logger.debug("Scheduled playback poll error: %s", exc)
            return

        if not due_tasks:
            return

        music_cog = _get_music_cog(self)
        for task_row in due_tasks:
            task_id = int(task_row["id"])
            guild_id = int(task_row["guild_id"])
            vc_id = int(task_row["voice_channel_id"])
            tc_id = int(task_row["text_channel_id"])
            query = str(task_row["query"])
            user_id = int(task_row["user_id"])
            had_error = False
            should_deactivate_once = False

            try:
                guild = self.get_guild(guild_id)
                if not guild:
                    should_deactivate_once = True
                    continue
                if not music_cog:
                    continue
                voice_ch = guild.get_channel(vc_id)
                text_ch = guild.get_channel(tc_id)
                if not isinstance(voice_ch, (discord.VoiceChannel, discord.StageChannel)):
                    should_deactivate_once = True
                    continue

                vc = _get_voice_client(guild)
                vc_ch = _get_voice_channel(vc)
                player = self.get_player(guild_id)
                if not vc or not vc.is_connected():
                    vc = await voice_ch.connect(timeout=10.0)
                    player.last_channel_id = voice_ch.id
                    player.intentional_disconnect = False
                elif vc_ch and vc_ch.id != voice_ch.id:
                    try:
                        await vc.move_to(voice_ch)
                        player.last_channel_id = voice_ch.id
                        player.intentional_disconnect = False
                    except Exception as move_exc:
                        logger.warning("Scheduled playback move voice error: %s", move_exc)
                if isinstance(text_ch, discord.TextChannel):
                    player.text_channel = text_ch

                sources_router = getattr(self, "sources_router", None)
                spotify = getattr(self, "spotify", None)
                if spotify and getattr(spotify, "available", False) and spotify.is_spotify_url(query):
                    sp_breaker = getattr(self, "sp_breaker", None)
                    if sp_breaker:
                        sp_tracks = await sp_breaker.call(
                            spotify.resolve,
                            query,
                            self.http_session,
                            self.youtube,
                            50,
                        )
                    else:
                        sp_tracks = await spotify.resolve(
                            query,
                            self.http_session,
                            self.youtube,
                            50,
                        )
                    track = sp_tracks[0] if sp_tracks else None
                elif sources_router and sources_router.is_supported(query):
                    sr_tracks = await sources_router.resolve(query)
                    if isinstance(sr_tracks, tuple):
                        sr_tracks = sr_tracks[0]
                    track = sr_tracks[0] if sr_tracks else None
                elif hasattr(self, "youtube") and self.youtube.is_youtube_url(query):
                    track = await self.yt_breaker.call(self.youtube.get_track, query)
                elif query.startswith(("http://", "https://")):
                    from core.validator import validate_url
                    is_safe_url, _ = await validate_url(query, getattr(self, "http_session", None))
                    if is_safe_url:
                        from models.track import Track
                        track = Track(
                            title=query[:60],
                            url=query,
                            duration=0,
                            uploader="Scheduled Task",
                            stream_url_cache=query,
                        )
                    else:
                        track = None
                elif hasattr(self, "youtube"):
                    results = await self.yt_breaker.call(self.youtube.search, query, 1)
                    track = results[0] if results else None
                else:
                    track = None

                if track:
                    should_deactivate_once = True
                    track.requested_by_id = user_id
                    track.requested_by_name = "Scheduled Task ⏰"
                    await player.enqueue(track)
                    await self.db.save_queue(guild_id, voice_ch.id, player.queue)
                    if hasattr(self, "update_clean_board"):
                        self.track_task(self.update_clean_board(guild_id))
                    if not vc.is_playing() and not vc.is_paused():
                        await music_cog._play_next(guild_id)
            except Exception as exc:
                had_error = True
                logger.warning("Scheduled playback execution error (task %d, guild %d): %s", task_id, guild_id, exc)
            finally:
                try:
                    dow = str(task_row.get("days_of_week") or "").lower()
                    if (
                        should_deactivate_once
                        and not had_error
                        and dow == "once"
                        and hasattr(self.db, "deactivate_scheduled_task")
                    ):
                        await self.db.deactivate_scheduled_task(task_id)
                    await self.db.release_scheduled_task_lock(task_id)
                except Exception:
                    pass

    @_scheduled_playback.before_loop
    async def _before_scheduled_playback(self) -> None:
        await self.wait_until_ready()

    # Tier-S+ Feature 11: Session State Heartbeat ─────────────────────────────

    @tasks.loop(seconds=60)
    async def _session_heartbeat(self) -> None:
        """
        Save full playback state every 60 seconds for each active guild.
        This means a crash loses at most 60s of position data.
        """
        for guild_id, player in list(self._players.items()):
            if not player.now_playing and len(player) == 0:
                if getattr(player, "_session_persisted", True):
                    try:
                        await self.db.clear_session_state(guild_id)
                        player._session_persisted = False
                    except Exception:
                        pass
                continue
            if not player.now_playing:
                continue
            guild = self.get_guild(guild_id)
            vc    = _get_voice_client(guild)
            vc_ch = _get_voice_channel(vc)
            if not vc or not vc_ch:
                continue
            try:
                await self.db.save_session_state(
                    guild_id        = guild_id,
                    channel_id      = vc_ch.id,
                    text_channel_id = player.text_channel.id if player.text_channel else 0,
                    now_playing     = player.now_playing,
                    elapsed_secs    = player.elapsed_seconds,
                    queue           = player.queue,
                    loop_mode       = player.loop_mode.value,
                    volume          = player.volume,
                    effects         = [e.value for e in player.effects],
                )
                player._session_persisted = True
            except Exception as exc:
                logger.debug("Session heartbeat error guild %d: %s", guild_id, exc)

    @_session_heartbeat.before_loop
    async def _before_session_heartbeat(self) -> None:
        await self.wait_until_ready()

    @tasks.loop(seconds=60)
    async def _memory_pressure(self) -> None:
        """Check bot process RSS and evict caches if pressure thresholds exceeded (F32)."""
        try:
            self.gateway_monitor.record_latency(self.latency)
            self._background_tasks = {
                task_item for task_item in self._background_tasks if not task_item.done()
            }
            result = await check_memory_pressure()
            if result["level"] >= 2:
                logger.warning(
                    "Memory pressure action: %s | bot RSS=%.0fMiB | system RAM=%.1f%% | freed %d entries",
                    result["action"], result["rss_mb"], result["sys_ram_pct"], result["freed"],
                )
        except Exception as exc:
            logger.debug("Memory pressure check error: %s", exc)

    @_memory_pressure.before_loop
    async def _before_memory_pressure(self) -> None:
        await self.wait_until_ready()

    # ── Stability: Background tasks ───────────────────────────────────────────

    @tasks.loop(minutes=5)
    async def _metrics_snapshot(self) -> None:
        """Collect and log a runtime metrics snapshot every 5 minutes."""
        if self.metrics:
            try:
                await self.metrics.collect()
            except Exception as exc:
                logger.debug("Metrics snapshot error: %s", exc)

    @_metrics_snapshot.before_loop
    async def _before_metrics_snapshot(self) -> None:
        await self.wait_until_ready()

    @tasks.loop(minutes=30)
    async def _memory_leak_detect(self) -> None:
        """Take a memory snapshot every 30 minutes and warn on anomalous growth."""
        if self.mem_leak_detector:
            try:
                extra: dict = {
                    "guilds":  len(self.guilds),
                    "players": len(self._players),
                    "queued":  sum(len(p) for p in self._players.values()),
                }
                try:
                    lru = await combined_stats()
                    extra["lru_entries"] = sum(s.get("size", 0) for s in lru.values())
                except Exception:
                    pass
                await self.mem_leak_detector.tick(extra_stats=extra)
            except Exception as exc:
                logger.debug("Memory leak detector error: %s", exc)

    @_memory_leak_detect.before_loop
    async def _before_memory_leak_detect(self) -> None:
        await self.wait_until_ready()

    @tasks.loop(seconds=60)
    async def _dead_task_watchdog(self) -> None:
        """Check all registered background task loops and restart any that have died."""
        if self.task_watchdog:
            try:
                await self.task_watchdog.tick()
            except Exception as exc:
                logger.debug("Dead task watchdog error: %s", exc)

    @_dead_task_watchdog.before_loop
    async def _before_dead_task_watchdog(self) -> None:
        await self.wait_until_ready()

    # ── Error handlers ────────────────────────────────────────────────────────

    async def on_application_command_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
    ) -> None:
        import secrets
        from utils.embeds import error_embed
        kind = log_with_kind(error, logger, context="app_command", include_traceback=True)
        locale = get_locale_sync(interaction.guild_id)

        if kind == ExceptionKind.EXPECTED:
            embed = error_embed(t("error.unexpected", locale), str(error)[:200])
        else:
            incident_id = secrets.token_hex(4).upper()
            logger.error("Command error [Incident %s]: %s", incident_id, error)
            embed = error_embed(
                t("error.unexpected", locale),
                t("error.internal_incident", locale, incident_id=incident_id),
            )

        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
        except Exception:
            pass

        if kind != ExceptionKind.EXPECTED:
            from utils.error_handler import forward_to_dev_channel
            await forward_to_dev_channel(self, error, interaction)

    async def on_error(self, event: str, *args, **kwargs) -> None:
        import sys
        exc = sys.exc_info()[1]
        if exc is not None:
            log_with_kind(exc, logger, context=f"event:{event}")
        else:
            logger.error("Unhandled error in event '%s':", event, exc_info=True)


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    import sys
    # Install uvloop on Linux/macOS for 2-4x faster asyncio I/O & scheduling
    if sys.platform != "win32":
        try:
            import importlib
            _uvloop = importlib.import_module("uvloop")
            _uvloop.install()
        except Exception:
            pass

    report = validate_pre_login(print_report=True)
    if report.has_fatal:
        sys.exit(1)

    bot = MusicBot()
    bot.run(config.TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
