# -*- coding: utf-8 -*-
"""
core/player.py — Per-guild music player state for Music Bot V3.

V3 Changes:
  - auto_playlist_mode: flag for auto-fill from history when queue empties
  - favorites_cache: lightweight set of user_id → set of track URLs for quick lookup
  - text_channel stored as Optional[discord.TextChannel] for messages
  - idle_since tracked for auto-disconnect logic

Tier-S additions:
  - skip_votes: in-memory set of user_ids that voted to skip (Feature 1)
  - jump_to: skip directly to a queue position (Feature 8)
  - eta_seconds: ETA before a track at a given position plays (Feature 9)

Tier A/A+/B additions:
  - sleep_timer_task / sleep_timer_end: F16 Sleep Timer
  - alone_since / alone_leave_task: F17 Auto Leave
  - auto_paused: F18 Auto Pause
  - undo_stack: F19 Queue Undo
  - _transaction: F20 Queue Transaction
  - playback_speed / pitch_semitones / crossfade_seconds: F21/F22/F23
  - silence_trim / replay_gain: F24/F25
  - embed_theme: F27 Theme System
"""

from __future__ import annotations

import asyncio
import random
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from models.enums import AudioEffect, LoopMode
from models.track import Track
from dsp import DSPState


# ── Undo Entry (F19) ────────────────────────────────────────────────────

@dataclass
class UndoEntry:
    operation: str           # 'remove', 'clear', 'shuffle', 'move'
    snapshot:  list[Track]   # deep-copy of queue before the op
    extra:     Any = None    # optional extra info (e.g. removed track, position)


class GuildPlayer:
    """
    Mutable state container for a single guild's music session.

    All queue-mutating methods acquire self.queue_lock — safe for concurrent
    Discord interaction events fired on the asyncio event loop.
    """

    def __init__(self, guild_id: int) -> None:
        self.guild_id: int = guild_id

        # ── Queue ──────────────────────────────────────────────────────────────
        self._queue: deque[Track] = deque()
        self.queue_lock: asyncio.Lock = asyncio.Lock()
        self._queue_dirty: bool = False

        # ── Playback concurrency guard (Bug 1 + 3) ────────────────────────────
        # Prevents two coroutines from entering _play_next simultaneously.
        # A new Lock is created on reset() so it is never in a locked state
        # after a full stop.
        self._playing_lock: asyncio.Lock = asyncio.Lock()
        # Serializes voice connect / move / disconnect / reconnect across MusicCog, Watchdog, Scheduler
        self._voice_lock: asyncio.Lock = asyncio.Lock()
        # Serializes CleanBoardControlView edits per guild
        self._board_lock: asyncio.Lock = asyncio.Lock()

        # ── Pending-play flag ─────────────────────────────────────────────────
        # Set to True when after_play fires while _playing_lock is already held
        # (e.g. yt-dlp is resolving the next URL).  The lock holder checks this
        # after releasing the lock and re-triggers _play_next if set, so no
        # "play next" signal is ever silently dropped.
        self._pending_play: bool = False

        # ── Playback sequence counter (Bug 3) ─────────────────────────────────
        # Incremented on finish_track() and reset(). The after_play FFmpeg
        # callback captures the seq at creation time; if it has changed by the
        # time the callback fires, the callback is stale (skip/stop raced) and
        # must not trigger _play_next.
        self._play_seq: int = 0

        # ── Now-playing ───────────────────────────────────────────────────────
        self.now_playing:        Optional[Track]    = None
        self.play_start_time:    Optional[datetime] = None
        self.now_playing_msg:    Optional[object]   = None  # discord.Message
        self.now_playing_msg_id: Optional[int]      = None  # fallback ID

        # ── Controls ──────────────────────────────────────────────────────────
        self.loop_mode:  LoopMode          = LoopMode.OFF
        self.effects:    list[AudioEffect] = []
        self.volume:     float             = 1.0     # 0.0 – 2.0
        self.custom_embed_theme: Optional[dict[str, Any]] = None

        # ── Self-healing ──────────────────────────────────────────────────────
        self.last_channel_id: Optional[int]          = None
        self.text_channel:    Optional[Any]          = None  # discord.TextChannel

        # ── Idle tracking ─────────────────────────────────────────────────────
        self.idle_since: Optional[datetime] = None

        # ── Intentional disconnect flag ───────────────────────────────────────
        # Set to True before calling vc.disconnect() from /stop or /leave so
        # that _try_reconnect knows NOT to attempt a reconnect.
        self.intentional_disconnect: bool = False
        self._was_skipped: bool = False

        # ── V3: Auto-playlist ─────────────────────────────────────────────────
        self.auto_playlist_mode: bool = False

        # ── Feature 1.4: Smart Autoplay ───────────────────────────────────────
        # Persists for the session; toggled via /autoplay on|off.
        self.smart_autoplay: bool = False

        # ── V3: Prefetch task reference ───────────────────────────────────────
        self._prefetch_task: Optional[asyncio.Task] = None

        # ── History (last played, for loop:track) ─────────────────────────────
        self._history_track: Optional[Track] = None

        # ── Tier-S: Vote Skip (Feature 1) & Voice Voting (Feature 3.3) ──
        # Sets of user_ids that have voted for skip, clear, or shuffle.
        self.skip_votes:    set[int] = set()
        self.clear_votes:   set[int] = set()
        self.shuffle_votes: set[int] = set()

        # ── Tier A: Sleep Timer (F16) ───────────────────────────────────
        self.sleep_timer_task: Optional[asyncio.Task] = None
        self.sleep_timer_end:  Optional[datetime]     = None

        # ── Tier A: Auto Leave Alone (F17) ──────────────────────────────
        self.alone_since:      Optional[datetime]     = None
        self.alone_leave_task: Optional[asyncio.Task] = None

        # ── Tier A: Auto Pause (F18) ──────────────────────────────────
        self.auto_paused: bool = False  # True when bot paused due to empty channel
        self.paused_at: Optional[datetime] = None  # Timestamp when playback was paused
        # One-shot bypass flag so /jump, /radio play, and replace-loads skip LoopMode.TRACK once
        self._bypass_track_loop_once: bool = False

        # ── Tier A: Queue Undo Stack (F19) ────────────────────────────
        self.undo_stack: deque[UndoEntry] = deque(maxlen=5)

        # ── Tier A: Queue Transaction (F20) ───────────────────────────
        self._transaction: Optional[list[Track]] = None  # snapshot for rollback

        # ── Tier A+: Playback Controls (F21–F25) ───────────────────────
        self._playback_speed:   float = 1.0   # F21: 0.5–2.0
        self.pitch_semitones:   int   = 0     # F22: -6 to +6
        self.crossfade_seconds: int   = 0     # F23: 0 (off), 3, 5, 8
        self.silence_trim:      bool  = False # F24
        self.replay_gain:       bool  = False # F25

        # ── Filtergraph Round 2: Features 2.5–2.8 ─────────────────────────────
        self.equalizer_bands:   dict[str, float]          = {}     # F2.5: {"sub_bass": 0, "bass": 0, "mid": 0, "treble": 0}
        self.equalizer_preset:  Optional[str]             = None   # F2.5: preset name
        self.loudnorm:          bool                      = False  # F2.6: EBU R128 Loudnorm
        self.loop_ab_range:     Optional[tuple[int, int]] = None   # F2.7: (start_sec, end_sec)
        self.loop_ab_task:      Optional[asyncio.Task]    = None   # F2.7: timer task
        self.pan_balance:       float                     = 0.0    # F2.8: -1.0 to 1.0 (0.0 = center)
        self.stereo_width:      float                     = 1.0    # F2.8: 1.0 = normal

        # ── Studio DSP & Audio Engine (Gen 5.0) ──────────────────────────────
        self.vocal_mode:        Optional[str]             = None   # 'remove', 'isolate', or None
        self.vocal_suppression: int                       = 100    # 1 to 100 percent
        self.spatial_preset:    Optional[str]             = None   # 'binaural', 'hall', 'studio', 'club', or None
        self.gapless:           bool                      = False  # Gapless transition
        self.remaster:          bool                      = False  # Sub-harmonic & clarity remaster
        self.clarity_level:     int                       = 2      # 1 to 5
        self.loudnorm_profile:  str                       = 'broadcast'  # broadcast, podcast, background, party
        self.chimes_enabled:    bool                      = False  # Fileless synthetic chimes

        # ── Gen 6.0 Domain 1: Next-Gen Psychoacoustics & Local DSP ───────────
        self.dsp:               DSPState                  = DSPState()
        # ── Gen 6.0 Domain 3: Anonymous Mystery DJ Blind Queue Mode ──────────
        self.mystery_dj:        bool                      = False
        # ── Gen 6.0 Domain 4: Governance Panic Safe-Mode & WDRR Scheduler ────
        self.panic_frozen:      bool                      = False
        self._wdrr_scheduler:   Optional[Any]             = None
        # ── Gen 6.0 Domain 9: 9.19 Kahan Zero-Drift Pause Clock ──────────────
        from core.math_structures import KahanClock
        self._pause_kahan:      KahanClock                = KahanClock(0.0)

        # ── Community & Fairness (GEN 5.0) ───────────────────────────────────
        self.queue_mode:         str                       = "fifo" # "fifo" or "fair"
        self.per_user_limit:     int                       = 0      # 0 = unlimited, otherwise max tracks per user
        self._last_requested_by: Optional[int]             = None   # Track last user in round-robin cycle
        self.is_radio_mode:      bool                      = False  # 24/7 web radio continuous streaming mode

        # ── Tier B: Embed Theme (F27) ─────────────────────────────────
        self.embed_theme: str = "classic"  # matches EmbedTheme values

        # ── Perf-1: Cached embed color (set on track start, cleared on reset) ──
        # Avoids re-fetching the thumbnail URL on every 7-second np_refresh tick.
        self._cached_base_color: Optional[int] = None
        # Last quantised progress-bar step; used to skip redundant msg.edit() calls.
        self._np_last_bar_step:  int           = -1

    # ── Queue helpers ─────────────────────────────────────────────────────────

    def __bool__(self) -> bool:
        """GuildPlayer instances are always truthy regardless of queue length."""
        return True

    def __len__(self) -> int:
        return len(self._queue)

    @property
    def queue(self) -> list[Track]:
        """Snapshot of the queue as a list (safe read without lock)."""
        return list(self._queue)

    async def enqueue(self, track: Track) -> int:
        """Add one track and return new queue length."""
        async with self.queue_lock:
            self._queue.append(track)
            self._queue_dirty = True
            return len(self._queue)

    async def extend(self, tracks: list[Track]) -> int:
        """Bulk-add tracks. Returns new queue length."""
        async with self.queue_lock:
            self._queue.extend(tracks)
            self._queue_dirty = True
            return len(self._queue)

    async def enqueue_next(self, track: Track) -> int:
        """Insert one track at the head of the queue (plays next) using deque.appendleft.
        Returns new queue length."""
        async with self.queue_lock:
            self._queue.appendleft(track)
            self._queue_dirty = True
            return len(self._queue)

    async def extend_next(self, tracks: list[Track]) -> int:
        """Insert multiple tracks at the head of the queue (plays next) preserving original order.
        Returns new queue length."""
        async with self.queue_lock:
            for track in reversed(tracks):
                self._queue.appendleft(track)
            self._queue_dirty = True
            return len(self._queue)

    def user_track_count(self, user_id: int) -> int:
        """Count active tracks queued by a specific user."""
        return sum(1 for t in self._queue if t.requested_by_id == user_id)

    async def reorder_fair_share(self) -> None:
        """Atomically reorder all tracks currently in queue using Round-Robin by requested_by_id."""
        from collections import defaultdict
        async with self.queue_lock:
            if len(self._queue) <= 1:
                return
            user_buckets: dict[int, deque[Track]] = defaultdict(deque)
            for t in self._queue:
                uid = t.requested_by_id or 0
                user_buckets[uid].append(t)
            active_users: deque[int] = deque(user_buckets.keys())
            ordered: list[Track] = []
            while active_users:
                uid = active_users.popleft()
                bucket = user_buckets[uid]
                if bucket:
                    ordered.append(bucket.popleft())
                    if bucket:
                        active_users.append(uid)
            self._queue = deque(ordered)
            self._queue_dirty = True

    async def dequeue(self) -> Optional[Track]:
        """
        Pop the next track respecting loop mode and queue mode (FIFO vs Fair-Share Round-Robin).

        - OFF / QUEUE: pop next in line or next user in round-robin cycle
        - TRACK: return the current track again (no pop)
        - QUEUE with empty deque: no-op → returns None
        """
        async with self.queue_lock:
            if self.loop_mode == LoopMode.TRACK and self._history_track:
                return self._history_track

            if not self._queue:
                return None

            track: Optional[Track] = None

            if self.queue_mode == "wdrr" and len(self._queue) > 1:
                if self._wdrr_scheduler is None:
                    from governance.policies import WDRRScheduler
                    self._wdrr_scheduler = WDRRScheduler()
                lst = list(self._queue)
                sel_idx = self._wdrr_scheduler.select_next_index(lst)
                if sel_idx is not None and 0 <= sel_idx < len(lst):
                    track = lst.pop(sel_idx)
                    self._queue = deque(lst)
                else:
                    track = self._queue.popleft()
            elif self.queue_mode == "fair" and len(self._queue) > 1:
                # Find the next track by a user different from the last played user
                target_idx = None
                for idx, t in enumerate(self._queue):
                    if t.requested_by_id and t.requested_by_id != self._last_requested_by:
                        target_idx = idx
                        break
                if target_idx is not None:
                    lst = list(self._queue)
                    track = lst.pop(target_idx)
                    self._queue = deque(lst)
                else:
                    track = self._queue.popleft()
            else:
                track = self._queue.popleft()

            if track and track.requested_by_id:
                self._last_requested_by = track.requested_by_id

            if self.loop_mode == LoopMode.QUEUE and track:
                self._queue.append(track)
            self._queue_dirty = True

            return track

    async def remove(self, index: int) -> Optional[Track]:
        """Remove track at 0-based index. Returns removed track or None."""
        async with self.queue_lock:
            lst = list(self._queue)
            if not 0 <= index < len(lst):
                return None
            removed = lst.pop(index)
            self._queue = deque(lst)
            self._queue_dirty = True
            return removed

    async def move(self, from_idx: int, to_idx: int) -> bool:
        """Atomically move a track from one position to another. Returns success."""
        async with self.queue_lock:
            lst = list(self._queue)
            n = len(lst)
            if not (0 <= from_idx < n and 0 <= to_idx < n):
                return False
            track = lst.pop(from_idx)
            lst.insert(to_idx, track)
            self._queue = deque(lst)
            self._queue_dirty = True
            return True

    async def shuffle(self) -> None:
        async with self.queue_lock:
            lst = list(self._queue)
            random.shuffle(lst)
            self._queue = deque(lst)
            self._queue_dirty = True

    async def clear(self) -> int:
        """Clear queue and return how many tracks were removed."""
        async with self.queue_lock:
            count = len(self._queue)
            self._queue.clear()
            self._queue_dirty = True
            return count

    def cancel_loop_ab(self) -> None:
        """Cancel running Loop A-B timer task (Feature 2.7)."""
        if self.loop_ab_task and not self.loop_ab_task.done():
            self.loop_ab_task.cancel()
        self.loop_ab_task = None
        self.loop_ab_range = None

    async def finish_track(self) -> None:
        """Mark current track finished (stores to history for LOOP:TRACK)."""
        self.cancel_loop_ab()
        if self._bypass_track_loop_once:
            self._bypass_track_loop_once = False
            self._history_track = None
        elif self.now_playing:
            self._history_track = self.now_playing
        self.now_playing        = None
        self.play_start_time    = None
        self.paused_at          = None
        self.total_paused_duration = 0.0
        # Advance sequence so stale after_play callbacks are rejected (Bug 3)
        self._play_seq += 1
        # Reset democratic voting state for the next track
        self.skip_votes.clear()
        self.clear_votes.clear()
        self.shuffle_votes.clear()
        # Perf-1: clear embed color cache so the next track re-resolves its color
        self._cached_base_color = None
        self._np_last_bar_step  = -1
        self.now_playing_msg    = None
        self.now_playing_msg_id = None

    # ── Tier A: Undo (F19) ─────────────────────────────────────────

    def undo_push(self, operation: str, extra: Any = None) -> None:
        """Snapshot the current queue and push to the undo stack."""
        self.undo_stack.append(
            UndoEntry(operation=operation, snapshot=list(self._queue), extra=extra)
        )

    def undo_pop(self) -> Optional[UndoEntry]:
        """Pop the most recent undo entry (or None if stack is empty)."""
        return self.undo_stack.pop() if self.undo_stack else None

    async def apply_undo(self, entry: UndoEntry) -> None:
        """Restore the queue from an UndoEntry snapshot."""
        async with self.queue_lock:
            self._queue = deque(entry.snapshot)
            self._queue_dirty = True

    # ── Tier A: Transaction (F20) ─────────────────────────────────────

    def begin_transaction(self) -> bool:
        """Snapshot queue to transaction buffer. Returns False if already open."""
        if self._transaction is not None:
            return False
        self._transaction = list(self._queue)
        return True

    def commit_transaction(self) -> bool:
        """Finalise transaction (discard snapshot). Returns False if none open."""
        if self._transaction is None:
            return False
        self._transaction = None
        return True

    async def rollback_transaction(self) -> bool:
        """Restore queue from transaction snapshot. Returns False if none open."""
        if self._transaction is None:
            return False
        async with self.queue_lock:
            self._queue = deque(self._transaction)
            self._queue_dirty = True
        self._transaction = None
        return True

    # ── Tier A: Sleep Timer helpers (F16) ──────────────────────────────

    def cancel_sleep_timer(self) -> bool:
        """Cancel any running sleep timer. Returns True if one was cancelled."""
        had_timer = False
        if self.sleep_timer_task and not self.sleep_timer_task.done():
            try:
                curr = asyncio.current_task()
            except RuntimeError:
                curr = None
            if curr != self.sleep_timer_task:
                self.sleep_timer_task.cancel()
            had_timer = True
        self.sleep_timer_task = None
        self.sleep_timer_end  = None
        return had_timer

    def sleep_remaining_seconds(self) -> int:
        """Seconds remaining until sleep timer fires (0 if not active)."""
        if not self.sleep_timer_end:
            return 0
        from datetime import datetime, timezone
        delta = (self.sleep_timer_end - datetime.now(timezone.utc)).total_seconds()
        return max(0, int(delta))

    # ── Progress & Playback State ─────────────────────────────────────────────

    @property
    def is_paused(self) -> bool:
        """Return True if playback is currently marked as paused."""
        return self.paused_at is not None

    @property
    def playback_speed(self) -> float:
        return getattr(self, "_playback_speed", 1.0)

    @playback_speed.setter
    def playback_speed(self, value: float) -> None:
        import math
        if isinstance(value, (int, float)) and math.isfinite(value) and value > 0.001:
            new_speed = min(10.0, float(value))
        else:
            new_speed = 1.0
        old_speed = getattr(self, "_playback_speed", 1.0)
        if (
            abs(new_speed - old_speed) > 0.001
            and getattr(self, "play_start_time", None) is not None
            and getattr(self, "now_playing", None) is not None
        ):
            curr_audio_sec = self.elapsed_seconds
            curr_time = self.paused_at or datetime.now(timezone.utc)
            wall_offset = curr_audio_sec / new_speed if abs(new_speed - 1.0) > 0.001 else float(curr_audio_sec)
            self.play_start_time = curr_time - timedelta(seconds=wall_offset)
            self.total_paused_duration = 0.0
        self._playback_speed = new_speed

    @property
    def total_paused_duration(self) -> float:
        """Accumulated paused seconds backed directly by 9.19 Kahan compensated clock."""
        return self._pause_kahan.total

    @total_paused_duration.setter
    def total_paused_duration(self, value: float) -> None:
        self._pause_kahan.reset(max(0.0, float(value)))

    def pause(self) -> None:
        """Mark playback as paused and freeze elapsed timer."""
        if not self.paused_at:
            self.paused_at = datetime.now(timezone.utc)

    def resume(self) -> None:
        """Resume playback and accumulate paused duration via 9.19 Kahan compensated sum."""
        if self.paused_at:
            delta = (datetime.now(timezone.utc) - self.paused_at).total_seconds()
            self._pause_kahan.add(max(0.0, delta))
            self.paused_at = None

    @property
    def elapsed_seconds(self) -> int:
        if not self.play_start_time or not self.now_playing:
            return 0
        curr = self.paused_at or datetime.now(timezone.utc)
        delta_sec = max(0.0, (curr - self.play_start_time).total_seconds() - self.total_paused_duration)
        speed = getattr(self, "playback_speed", 1.0)
        if abs(speed - 1.0) > 0.001:
            delta_sec *= speed
        elapsed = max(0, int(delta_sec))
        if self.now_playing.duration and self.now_playing.duration > 0:
            return min(elapsed, self.now_playing.duration)
        return elapsed

    @property
    def remaining_seconds(self) -> int:
        if not self.now_playing:
            return 0
        return max(0, self.now_playing.duration - self.elapsed_seconds)

    def progress_fraction(self) -> float:
        """0.0 – 1.0 progress through the current track."""
        if not self.now_playing or not self.now_playing.duration:
            return 0.0
        return min(1.0, self.elapsed_seconds / self.now_playing.duration)

    @property
    def has_tracks(self) -> bool:
        """Return True if currently playing or has tracks in queue."""
        return self.now_playing is not None or len(self._queue) > 0

    @property
    def is_active_session(self) -> bool:
        """Return True if active audio session (playing, paused, radio, or has queued tracks)."""
        return self.has_tracks or getattr(self, "is_radio_mode", False)

    # ── Tier-S: ETA (Feature 9) ───────────────────────────────────────────────

    def eta_seconds(self, position: int) -> int:
        """
        Calculate estimated seconds until the track at `position` (1-based)
        in the queue starts playing.

        position=1  → next up after current track finishes
        position=N  → after (N-1) tracks before it complete
        """
        if position <= 0:
            return 0
        speed = getattr(self, "playback_speed", 1.0)
        speed = float(speed) if isinstance(speed, (int, float)) and speed > 0.001 else 1.0

        eta = self.remaining_seconds
        if abs(speed - 1.0) > 0.001:
            eta = int(eta / speed)

        queue = self.queue
        if not queue or position <= 1:
            return max(0, eta)
        import itertools
        raw_sum = sum((t.duration or 0) for t in itertools.islice(queue, position - 1))
        if abs(speed - 1.0) > 0.001:
            eta += int(raw_sum / speed)
        else:
            eta += int(raw_sum)
        return max(0, eta)

    def vote_threshold(self, voice_member_count: int) -> int:
        """Minimum votes needed for a democratic action (ceil of 50% of voice members)."""
        import math
        return max(1, math.ceil(voice_member_count * 0.5))

    def skip_vote_threshold(self, voice_member_count: int) -> int:
        """Minimum votes needed to skip (ceil of 50% of voice members)."""
        return self.vote_threshold(voice_member_count)

    # ── Tier-S: Queue Jump (Feature 8) ───────────────────────────────────────

    async def jump_to(self, index: int) -> Optional[Track]:
        """
        Remove all tracks before `index` (0-based) so the track at that
        index becomes the next to play. Returns the target Track or None
        if out of range.

        Caller is responsible for stopping the current playback to trigger
        _play_next(), which will dequeue the now-first track.
        """
        async with self.queue_lock:
            lst = list(self._queue)
            if not 0 <= index < len(lst):
                return None
            target = lst[index]
            # Drop everything before the target
            self._queue = deque(lst[index:])
            self._history_track = None  # Ensure dequeue() yields the target track even under LoopMode.TRACK
            self._queue_dirty = True
            return target

    # ── Prefetch ──────────────────────────────────────────────────────────────

    def cancel_prefetch(self) -> None:
        if self._prefetch_task and not self._prefetch_task.done():
            self._prefetch_task.cancel()
            self._prefetch_task = None

    def adaptive_prefetch_limit(self) -> int:
        """
        F33: Adaptive Prefetch — return how many upcoming tracks to pre-warm.

        Strategy:
          Queue ≥ 20 tracks  → 8  (long queue: get far ahead)
          Queue ≥ 10 tracks  → 6
          Queue ≥  5 tracks  → 4
          Queue ≥  2 tracks  → 3
          Queue  < 2 tracks  → 2  (minimum: always pre-warm at least next track)
        """
        q = len(self._queue)
        if q >= 20:
            return 8
        if q >= 10:
            return 6
        if q >= 5:
            return 4
        if q >= 2:
            return 3
        return 2

    # ── Reset ─────────────────────────────────────────────────────────────────

    def reset(self) -> None:
        """Full reset — called on stop or total disconnect."""
        self.cancel_prefetch()
        self.cancel_sleep_timer()

        # Cancel auto-leave task
        if self.alone_leave_task and not self.alone_leave_task.done():
            self.alone_leave_task.cancel()
        self.alone_leave_task = None
        self.alone_since       = None

        self._queue.clear()
        self._queue_dirty          = True
        self.now_playing           = None
        self.play_start_time       = None
        self.now_playing_msg       = None
        self.now_playing_msg_id    = None
        for _view_attr in ("_np_view", "_board_view"):
            _v = getattr(self, _view_attr, None)
            if _v is not None and hasattr(_v, "stop"):
                try:
                    _v.stop()
                except Exception:
                    pass
                setattr(self, _view_attr, None)
        self._history_track        = None
        self.loop_mode             = LoopMode.OFF
        self.effects               = []
        self.volume                = 1.0
        self.idle_since            = datetime.now(timezone.utc)
        self.auto_playlist_mode    = False
        self.skip_votes.clear()
        self.clear_votes.clear()
        self.shuffle_votes.clear()
        self.auto_paused           = False
        self.paused_at             = None
        self.total_paused_duration = 0.0
        self.undo_stack.clear()
        self._transaction          = None
        # A+: reset audio controls to defaults
        self.playback_speed        = 1.0
        self.pitch_semitones       = 0
        self.crossfade_seconds     = 0
        self.silence_trim          = False
        self.replay_gain           = False
        # Filtergraph Round 2: reset EQ, loudnorm, pan, stereo, loop_ab
        self.cancel_loop_ab()
        self.equalizer_bands       = {}
        self.equalizer_preset      = None
        self.loudnorm              = False
        self.pan_balance           = 0.0
        self.stereo_width          = 1.0
        # Studio DSP & Audio Engine reset
        self.vocal_mode            = None
        self.vocal_suppression     = 100
        self.spatial_preset        = None
        self.gapless               = False
        self.remaster              = False
        self.clarity_level         = 2
        self.loudnorm_profile      = 'broadcast'
        self.chimes_enabled        = False
        # Gen 6.0 Domain 1 & Domain 3 & Domain 4 reset
        self.dsp.reset()
        self.mystery_dj            = False
        if self._wdrr_scheduler is not None:
            self._wdrr_scheduler.reset()
        # Community & Fairness reset
        self.queue_mode            = "fifo"
        self.per_user_limit        = 0
        self._last_requested_by    = None
        self.is_radio_mode         = False
        # Bug 1+3: advance play_seq so stale after_play callbacks no-op.
        # Keep the existing _playing_lock instance so in-flight callers never lose mutual exclusion.
        self._play_seq     += 1
        self._bypass_track_loop_once = False
        self._pending_play  = False
        # Perf-1: clear cached embed-color and progress step on full reset
        self._cached_base_color = None
        self._np_last_bar_step  = -1
        # Note: intentional_disconnect is NOT reset here on purpose.
        # It is set True after reset() in /stop and /leave, then cleared
        # in _ensure_voice() when a new voice connection is established.

    def destroy(self) -> None:
        """Explicitly cleanup and cancel all player tasks and release resources."""
        self.reset()
        if self.alone_leave_task and not self.alone_leave_task.done():
            self.alone_leave_task.cancel()
            self.alone_leave_task = None
        if self.sleep_timer_task and not self.sleep_timer_task.done():
            self.sleep_timer_task.cancel()
            self.sleep_timer_task = None
        if self.loop_ab_task and not self.loop_ab_task.done():
            self.loop_ab_task.cancel()
            self.loop_ab_task = None
        if self._prefetch_task and not self._prefetch_task.done():
            self._prefetch_task.cancel()
            self._prefetch_task = None
        self.voice_client = None
