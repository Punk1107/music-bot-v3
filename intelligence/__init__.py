# -*- coding: utf-8 -*-
"""
intelligence/__init__.py — Gen 6.0 Domain 2: Algorithmic Music Intelligence & Local ML Hub.

Coordinates all 14 local intelligence features (2.1 – 2.14) per guild with zero cloud APIs.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from dsp.math_ops import estimate_bpm_autocorr, extract_onset_envelope
from intelligence.queue_ai import (
    LocalFuzzySearchIndex,
    canonicalize_title,
    deduplicate_queue,
    is_cross_version_duplicate,
    optimize_dj_flow,
    sort_queue_by_mood,
)
from intelligence.recommender import (
    ALSCollaborativeFilter,
    BanditAutoplayExplorer,
    MarkovRecommender,
    OnlineSGDSkipPredictor,
)
from intelligence.spectral import (
    ChordSegment,
    TrackSegment,
    camelot_distance,
    classify_mood,
    compute_acoustic_vector,
    compute_dr_score,
    decode_pcm_mono_async,
    detect_camelot_key,
    detect_chords_viterbi,
    detect_spectral_flux_onsets,
    extract_constellation_fingerprint,
    find_drop_timestamp,
    format_chord_progression,
    segment_track_structure,
    snap_to_nearest_onset,
)

logger = logging.getLogger(__name__)


@dataclass
class TrackAudioProfile:
    """Cached local spectral & acoustic intelligence profile for a single Track."""

    fingerprint: set[int] = field(default_factory=set)
    acoustic_vector: tuple[float, float, float] = (1200.0, 0.08, 0.05)
    mood: str = "focus"
    camelot_key: str = "8A"
    key_name: str = "A Minor"
    key_confidence: float = 0.0
    bpm: Optional[float] = None
    dr_score: int = 0
    dr_label: str = "Unknown"
    dr_db: float = 0.0
    chords: list[ChordSegment] = field(default_factory=list)
    segments: list[TrackSegment] = field(default_factory=list)
    onsets: list[float] = field(default_factory=list)
    drop_timestamp: Optional[float] = None

    def chord_at(self, elapsed_sec: float) -> Optional[str]:
        """Return the active chord label at `elapsed_sec` (modulo analyzed snippet length)."""
        if not self.chords:
            return None
        total = self.chords[-1].end_sec
        t_pos = (elapsed_sec % total) if total > 0 else elapsed_sec
        for seg in self.chords:
            if seg.start_sec <= t_pos <= seg.end_sec:
                return seg.chord
        return self.chords[-1].chord


def analyze_pcm_profile(
    pcm_mono_s16: bytes,
    sample_rate: int = 8000,
) -> TrackAudioProfile:
    """
    Run the complete local spectral intelligence suite on a decoded mono s16le PCM buffer:
      2.1 Fingerprint, 2.2 Mood, 2.4 Camelot Key, 2.5 Viterbi Chords,
      2.6 DR Score, 2.7 Foote Segmentation, 2.12 Spectral Flux Onsets & Drop.
    """
    if not pcm_mono_s16:
        return TrackAudioProfile()

    fp = extract_constellation_fingerprint(pcm_mono_s16, sample_rate=sample_rate)
    vec = compute_acoustic_vector(pcm_mono_s16, sample_rate=sample_rate)
    mood, _ = classify_mood(vec)
    cam_code, key_name, key_conf = detect_camelot_key(pcm_mono_s16, sample_rate=sample_rate)
    env, env_fs = extract_onset_envelope(pcm_mono_s16, sample_rate=sample_rate, hop_ms=10.0)
    bpm = estimate_bpm_autocorr(env, env_fs=env_fs)
    dr_int, dr_lbl, dr_db = compute_dr_score(pcm_mono_s16, sample_rate=sample_rate)
    chords = detect_chords_viterbi(pcm_mono_s16, sample_rate=sample_rate, frame_sec=0.5)
    segments = segment_track_structure(pcm_mono_s16, sample_rate=sample_rate, frame_sec=1.0)
    onsets = detect_spectral_flux_onsets(pcm_mono_s16, sample_rate=sample_rate)
    drop_ts = find_drop_timestamp(segments, onsets)

    return TrackAudioProfile(
        fingerprint=fp,
        acoustic_vector=vec,
        mood=mood,
        camelot_key=cam_code,
        key_name=key_name,
        key_confidence=key_conf,
        bpm=bpm,
        dr_score=dr_int,
        dr_label=dr_lbl,
        dr_db=dr_db,
        chords=chords,
        segments=segments,
        onsets=onsets,
        drop_timestamp=drop_ts,
    )


class GuildIntelligenceState:
    """Per-guild container holding all local ML models (Markov, ALS, Bandit, SGD, Fuzzy)."""

    def __init__(self, guild_id: int) -> None:
        self.guild_id = guild_id
        self.markov = MarkovRecommender()
        self.als = ALSCollaborativeFilter()
        self.bandit = BanditAutoplayExplorer()
        self.sgd_skip = OnlineSGDSkipPredictor()
        self.fuzzy = LocalFuzzySearchIndex()
        # Per-track historical play/skip counters for SGD hist_skip_rate
        self._track_plays: dict[str, int] = {}
        self._track_skips: dict[str, int] = {}
        self._last_energy: float = 0.5
        self._last_track_key: Optional[str] = None
        self._prev_track_key: Optional[str] = None

    def track_skip_rate(self, track_key: str) -> float:
        plays = self._track_plays.get(track_key, 0)
        if plays <= 0:
            return 0.2
        return self._track_skips.get(track_key, 0) / float(plays)


class IntelligenceHub:
    """Bot-wide coordinator for Domain 2 Algorithmic Music Intelligence & Local ML."""

    def __init__(self, bot: Optional[Any] = None) -> None:
        self.bot = bot
        self._guilds: dict[int, GuildIntelligenceState] = {}
        # Bounded audio profile cache keyed by track URL (max 256 entries)
        self._profile_cache: dict[str, TrackAudioProfile] = {}
        self._profile_sem: Optional[asyncio.Semaphore] = None
        self._inflight_profiles: dict[str, asyncio.Future[Optional[TrackAudioProfile]]] = {}

    def _get_profile_sem(self) -> asyncio.Semaphore:
        if self._profile_sem is None:
            self._profile_sem = asyncio.Semaphore(2)
        return self._profile_sem

    def remove_guild(self, guild_id: int) -> None:
        """Drop per-guild ML models when the bot leaves a server."""
        self._guilds.pop(guild_id, None)

    def get_guild(self, guild_id: int) -> GuildIntelligenceState:
        if guild_id not in self._guilds:
            self._guilds[guild_id] = GuildIntelligenceState(guild_id)
        return self._guilds[guild_id]

    async def profile_track(
        self,
        track: Any,
        stream_url: Optional[str] = None,
        *,
        duration_sec: int = 30,
        timeout: float = 8.0,
    ) -> Optional[TrackAudioProfile]:
        """Extract (or return cached) TrackAudioProfile via local FFmpeg mono PCM decoding."""
        if track is None:
            return None
        existing = getattr(track, "audio_profile", None)
        if isinstance(existing, TrackAudioProfile) and existing.fingerprint:
            return existing
        url = getattr(track, "url", "")
        if url and url in self._profile_cache:
            prof = self._profile_cache[url]
            track.audio_profile = prof
            if prof.bpm and not getattr(track, "detected_bpm", None):
                track.detected_bpm = prof.bpm
            return prof

        src = stream_url or getattr(track, "stream_url_cache", None)
        if not src:
            return None

        cache_key = url or src
        inflight = self._inflight_profiles.get(cache_key)
        if inflight is not None and not inflight.done():
            try:
                prof_shared = await asyncio.shield(inflight)
                if prof_shared is not None:
                    track.audio_profile = prof_shared
                    if prof_shared.bpm and not getattr(track, "detected_bpm", None):
                        track.detected_bpm = prof_shared.bpm
                return prof_shared
            except Exception:
                return None

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Optional[TrackAudioProfile]] = loop.create_future()
        self._inflight_profiles[cache_key] = fut

        try:
            async with self._get_profile_sem():
                pcm = await decode_pcm_mono_async(
                    src,
                    duration_sec=duration_sec,
                    sample_rate=8000,
                    timeout=timeout,
                    http_headers=getattr(track, "http_headers", None),
                )
                if not pcm:
                    if not fut.done():
                        fut.set_result(None)
                    return None

                prof = await loop.run_in_executor(None, analyze_pcm_profile, pcm, 8000)
            track.audio_profile = prof
            if prof.bpm and not getattr(track, "detected_bpm", None):
                track.detected_bpm = prof.bpm
            if url:
                if len(self._profile_cache) >= 256:
                    self._profile_cache.pop(next(iter(self._profile_cache)), None)
                self._profile_cache[url] = prof
            if not fut.done():
                fut.set_result(prof)
            return prof
        except Exception:
            if not fut.done():
                fut.set_result(None)
            return None
        finally:
            if self._inflight_profiles.get(cache_key) is fut:
                self._inflight_profiles.pop(cache_key, None)

    def record_track_outcome(
        self,
        guild_id: int,
        track: Any,
        *,
        user_id: Optional[int] = None,
        completed: bool = True,
        skipped: bool = False,
    ) -> None:
        """
        Feed a finished/skipped track into all online guild ML models:
          - 2.3 Markov transition graph
          - 2.9 Local Fuzzy Search corpus
          - 2.10 ALS User × Track implicit feedback
          - 2.11 Bandit arm reward
          - 2.14 Online SGD skip-risk logistic regression
        """
        if not track or not getattr(track, "url", None):
            return
        st = self.get_guild(guild_id)
        key = track.url
        meta = {
            "id": key,
            "title": getattr(track, "title", "Unknown"),
            "url": key,
            "duration": int(getattr(track, "duration", 0) or 0),
            "uploader": getattr(track, "uploader", "Unknown"),
        }

        # 2.3 Markov
        st.markov.record_play(key, meta=meta)
        st._prev_track_key = st._last_track_key
        st._last_track_key = key

        # 2.9 Fuzzy index
        st.fuzzy.add_document(key, meta["title"])

        # 2.10 ALS implicit feedback
        uid = user_id or getattr(track, "requested_by_id", None) or 0
        if uid:
            st.als.record_interaction(uid, key, weight=(1.0 if completed else 0.15), meta=meta)

        # 2.11 Bandit arm update (keyed by uploader/genre bucket + track)
        st.bandit.record_outcome(key, completed=(completed and not skipped))
        uploader_arm = (meta["uploader"] or "unknown").strip().lower()
        st.bandit.record_outcome(f"artist:{uploader_arm}", completed=(completed and not skipped))

        # 2.14 Online SGD skip-risk update
        prof = getattr(track, "audio_profile", None)
        cur_energy = min(1.0, prof.acoustic_vector[2] / 0.25) if prof else 0.5
        energy_delta = cur_energy - st._last_energy
        st._last_energy = cur_energy

        hour = datetime.now(timezone.utc).hour
        feats = st.sgd_skip.build_features(
            hour=hour,
            duration_sec=float(meta["duration"] or 210),
            energy_delta=energy_delta,
            hist_skip_rate=st.track_skip_rate(key),
        )
        st.sgd_skip.update(feats, skipped=skipped)

        if key not in st._track_plays and len(st._track_plays) >= 2000:
            oldest_k = next(iter(st._track_plays))
            st._track_plays.pop(oldest_k, None)
            st._track_skips.pop(oldest_k, None)
        st._track_plays[key] = st._track_plays.get(key, 0) + 1
        if skipped:
            st._track_skips[key] = st._track_skips.get(key, 0) + 1

    def predict_skip_risk(self, guild_id: int, track: Any) -> float:
        """Estimate skip probability p̂_skip ∈ (0, 1) for a candidate track."""
        st = self.get_guild(guild_id)
        key = getattr(track, "url", "")
        prof = getattr(track, "audio_profile", None)
        cur_energy = min(1.0, prof.acoustic_vector[2] / 0.25) if prof else 0.5
        feats = st.sgd_skip.build_features(
            hour=datetime.now(timezone.utc).hour,
            duration_sec=float(getattr(track, "duration", 210) or 210),
            energy_delta=cur_energy - st._last_energy,
            hist_skip_rate=st.track_skip_rate(key),
        )
        return round(st.sgd_skip.predict_skip_prob(feats), 4)

    def should_filter_candidate(self, guild_id: int, track: Any) -> bool:
        """Return True if Online SGD Skip-Risk Predictor rejects candidate (p̂_skip > 0.65)."""
        st = self.get_guild(guild_id)
        key = getattr(track, "url", "")
        prof = getattr(track, "audio_profile", None)
        cur_energy = min(1.0, prof.acoustic_vector[2] / 0.25) if prof else 0.5
        feats = st.sgd_skip.build_features(
            hour=datetime.now(timezone.utc).hour,
            duration_sec=float(getattr(track, "duration", 210) or 210),
            energy_delta=cur_energy - st._last_energy,
            hist_skip_rate=st.track_skip_rate(key),
        )
        return st.sgd_skip.should_filter(feats)

    def autocorrect_query(self, guild_id: int, raw_query: str) -> Optional[tuple[str, str, float]]:
        """
        Feature 2.9: Sub-ms local offline typo autocorrection against guild corpus.
        Returns (matched_url, canonical_title, score) if high-confidence match found, else None.
        """
        if not raw_query or raw_query.strip().startswith(("http://", "https://")):
            return None
        st = self.get_guild(guild_id)
        matches = st.fuzzy.query(raw_query, top_k=1, min_score=0.68)
        return matches[0] if matches else None


__all__ = [
    "GuildIntelligenceState",
    "IntelligenceHub",
    "TrackAudioProfile",
    "analyze_pcm_profile",
    "camelot_distance",
    "canonicalize_title",
    "deduplicate_queue",
    "format_chord_progression",
    "is_cross_version_duplicate",
    "optimize_dj_flow",
    "snap_to_nearest_onset",
    "sort_queue_by_mood",
]
