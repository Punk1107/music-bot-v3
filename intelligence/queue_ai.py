# -*- coding: utf-8 -*-
"""
intelligence/queue_ai.py — Queue Optimization, Local Fuzzy Search & Cross-Version Deduplication
(Gen 6.0 Domain 2: Features 2.2, 2.8, 2.9, 2.13).

Pure Python stdlib — < 5 ms DJ Flow 2-Opt solver, < 1 ms local typo autocorrection.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import Any, Optional, Sequence

from intelligence.spectral import (
    MOOD_CENTROIDS,
    camelot_distance,
    is_audio_fingerprint_duplicate,
    mahalanobis_distance,
)

# ── 2.8 Smart "DJ Flow" Queue Auto-Sort (Minimum Hamiltonian Path + 2-Opt) ───

def _track_bpm(track: Any) -> float:
    bpm = getattr(track, "detected_bpm", None)
    if bpm:
        return float(bpm)
    prof = getattr(track, "audio_profile", None)
    if prof and getattr(prof, "bpm", None):
        return float(prof.bpm)
    return 120.0


def _track_camelot(track: Any) -> Optional[str]:
    prof = getattr(track, "audio_profile", None)
    return getattr(prof, "camelot_key", None) if prof else None


def _track_energy(track: Any) -> float:
    prof = getattr(track, "audio_profile", None)
    if prof and getattr(prof, "acoustic_vector", None):
        # Energy component σ_RMS scaled into [0, 1]
        return min(1.0, float(prof.acoustic_vector[2]) / 0.25)
    # Lightweight title heuristic fallback when audio profile is not yet computed
    title = (getattr(track, "title", "") or "").lower()
    if any(k in title for k in ("acoustic", "lofi", "lo-fi", "chill", "piano", "sleep", "ambient")):
        return 0.22
    if any(k in title for k in ("hardstyle", "dubstep", "metal", "phonk", "rave", "edm", "remix")):
        return 0.85
    return 0.50


def dj_transition_cost(
    track_i: Any,
    track_j: Any,
    *,
    w1: float = 0.40,
    w2: float = 0.35,
    w3: float = 0.25,
) -> float:
    """
    Composite DJ transition cost:
        C(i, j) = w1 · |(BPM_i - BPM_j) / BPM_i| + w2 · d_Cam(i, j) + w3 · |E_i - E_j|
    """
    bpm_i = max(40.0, _track_bpm(track_i))
    bpm_j = max(40.0, _track_bpm(track_j))
    bpm_term = abs(bpm_i - bpm_j) / bpm_i
    cam_term = camelot_distance(_track_camelot(track_i), _track_camelot(track_j)) / 6.0
    energy_term = abs(_track_energy(track_i) - _track_energy(track_j))
    return w1 * bpm_term + w2 * cam_term + w3 * energy_term


def optimize_dj_flow(
    tracks: Sequence[Any],
    *,
    anchor_track: Optional[Any] = None,
    max_2opt_passes: int = 20,
) -> tuple[list[Any], float, float]:
    """
    Solve Minimum Hamiltonian Path for DJ Flow via Nearest-Neighbor + 2-Opt swaps (< 5 ms).
    Returns (ordered_tracks, cost_before, cost_after).
    """
    n = len(tracks)
    if n <= 1:
        return list(tracks), 0.0, 0.0

    items = list(tracks)
    # Precompute n×n cost matrix
    cost_mat = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            if i != j:
                cost_mat[i][j] = dj_transition_cost(items[i], items[j])

    def _path_cost(order: list[int]) -> float:
        total = dj_transition_cost(anchor_track, items[order[0]]) if anchor_track else 0.0
        for k in range(len(order) - 1):
            total += cost_mat[order[k]][order[k + 1]]
        return total

    orig_cost = _path_cost(list(range(n)))

    # Step 1: Nearest-Neighbor starting from track closest to anchor_track (or index 0)
    if anchor_track is not None:
        start_idx = min(range(n), key=lambda i: dj_transition_cost(anchor_track, items[i]))
    else:
        start_idx = 0

    unvisited = set(range(n))
    unvisited.remove(start_idx)
    tour = [start_idx]
    while unvisited:
        cur = tour[-1]
        nxt = min(unvisited, key=lambda j: cost_mat[cur][j])
        tour.append(nxt)
        unvisited.remove(nxt)

    # Step 2: 2-Opt local search improvement (bounded window for large queues to prevent O(n³) stalls)
    best_cost = _path_cost(tour)
    effective_passes = max_2opt_passes if n <= 80 else min(max_2opt_passes, 3)
    window = n if n <= 80 else 25
    for _ in range(effective_passes):
        improved = False
        for i in range(0, n - 1):
            j_end = min(n, i + window)
            for j in range(i + 2, j_end):
                candidate = tour[: i + 1] + list(reversed(tour[i + 1 : j + 1])) + tour[j + 1 :]
                cand_cost = _path_cost(candidate)
                if cand_cost + 1e-9 < best_cost:
                    tour = candidate
                    best_cost = cand_cost
                    improved = True
        if not improved:
            break

    return [items[idx] for idx in tour], round(orig_cost, 4), round(best_cost, 4)


# ── 2.2 Mood Queue Sorting (Mahalanobis Distance to Mood Centroid) ────────────

def sort_queue_by_mood(tracks: Sequence[Any], target_mood: str) -> list[Any]:
    """Sort queue tracks by ascending Mahalanobis distance to `target_mood` centroid."""
    key = target_mood.lower().strip()
    if key == "energy":
        key = "high_energy"
    if key not in MOOD_CENTROIDS:
        return list(tracks)
    mu, inv_diag = MOOD_CENTROIDS[key]

    def _dist(track: Any) -> float:
        prof = getattr(track, "audio_profile", None)
        if prof and getattr(prof, "acoustic_vector", None):
            return mahalanobis_distance(prof.acoustic_vector, mu, inv_diag)
        # Heuristic fallback vector from track title/energy
        e = _track_energy(track)
        est_vec = (900.0 + e * 1800.0, 0.04 + e * 0.16, 0.03 + e * 0.15)
        return mahalanobis_distance(est_vec, mu, inv_diag)

    return sorted(tracks, key=_dist)


# ── 2.9 Local Offline Typo Autocorrection & Fuzzy Entity Extractor ────────────

def damerau_levenshtein(a: str, b: str) -> int:
    """Optimal String Alignment / Damerau-Levenshtein edit distance (supports transpositions)."""
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    dp = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        dp[i][0] = i
    for j in range(lb + 1):
        dp[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            val = min(
                dp[i - 1][j] + 1,       # deletion
                dp[i][j - 1] + 1,       # insertion
                dp[i - 1][j - 1] + cost # substitution
            )
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                val = min(val, dp[i - 2][j - 2] + 1)  # adjacent transposition
            dp[i][j] = val
    return dp[la][lb]


def _trigrams(text: str) -> list[str]:
    norm = f"  {re.sub(r'[^a-z0-9ก-๛ ]+', ' ', text.lower()).strip()}  "
    if len(norm) < 3:
        return [norm]
    return [norm[i : i + 3] for i in range(len(norm) - 2)]


class LocalFuzzySearchIndex:
    """
    3-gram inverted index + TF-IDF Cosine Similarity + Damerau-Levenshtein distance:
        Score(q, d) = 0.6 · ((t_q · t_d) / (||t_q||·||t_d||)) + 0.4 · (1 - d_DL(q, d) / max(|q|, |d|))
    Resolves misspelled local queries in < 1 ms.
    """

    def __init__(self, max_docs: int = 2000) -> None:
        self.max_docs = max_docs
        self._docs: dict[str, str] = {}                     # doc_id -> original title
        self._doc_norm: dict[str, str] = {}                 # doc_id -> normalized title
        self._doc_tf: dict[str, Counter[str]] = {}          # doc_id -> trigram counts
        self._inverted: dict[str, set[str]] = defaultdict(set)  # trigram -> set[doc_id]

    @property
    def size(self) -> int:
        return len(self._docs)

    def add_document(self, doc_id: str, title: str) -> None:
        if not doc_id or not title or not title.strip():
            return
        if doc_id not in self._docs and len(self._docs) >= self.max_docs:
            oldest = next(iter(self._docs))
            self._remove_document(oldest)
        if doc_id in self._docs:
            self._remove_document(doc_id)

        norm = re.sub(r"\s+", " ", title.strip().lower())
        tris = _trigrams(norm)
        tf = Counter(tris)
        self._docs[doc_id] = title.strip()
        self._doc_norm[doc_id] = norm
        self._doc_tf[doc_id] = tf
        for g in tf:
            self._inverted[g].add(doc_id)

    def _remove_document(self, doc_id: str) -> None:
        tf = self._doc_tf.pop(doc_id, None)
        if tf:
            for g in tf:
                bucket = self._inverted.get(g)
                if bucket:
                    bucket.discard(doc_id)
                    if not bucket:
                        del self._inverted[g]
        self._docs.pop(doc_id, None)
        self._doc_norm.pop(doc_id, None)

    def query(
        self,
        raw_query: str,
        *,
        top_k: int = 3,
        min_score: float = 0.55,
    ) -> list[tuple[str, str, float]]:
        """
        Search local corpus and return top matches [(doc_id, original_title, score)].
        """
        if not raw_query or not self._docs:
            return []
        q_norm = re.sub(r"\s+", " ", raw_query.strip().lower())
        q_tris = _trigrams(q_norm)
        q_tf = Counter(q_tris)

        # Retrieve candidate documents sharing at least one trigram
        candidates: set[str] = set()
        for g in q_tf:
            if g in self._inverted:
                candidates.update(self._inverted[g])
        if not candidates:
            return []

        n_docs = len(self._docs)
        # Query TF-IDF vector
        q_vec: dict[str, float] = {}
        for g, cnt in q_tf.items():
            df = len(self._inverted.get(g, ()))
            idf = math.log((n_docs + 1.0) / (df + 1.0)) + 1.0
            q_vec[g] = cnt * idf
        q_norm_l2 = math.sqrt(sum(v * v for v in q_vec.values()))

        scored: list[tuple[str, str, float]] = []
        for doc_id in candidates:
            d_tf = self._doc_tf[doc_id]
            dot = 0.0
            d_sq = 0.0
            for g, cnt in d_tf.items():
                df = len(self._inverted.get(g, ()))
                idf = math.log((n_docs + 1.0) / (df + 1.0)) + 1.0
                w = cnt * idf
                d_sq += w * w
                if g in q_vec:
                    dot += q_vec[g] * w
            d_norm_l2 = math.sqrt(d_sq)
            cos_sim = dot / (q_norm_l2 * d_norm_l2) if (q_norm_l2 > 1e-9 and d_norm_l2 > 1e-9) else 0.0

            # Mathematical upper bound: even if dl_sim == 1.0, score cannot exceed 0.6*cos_sim + 0.4
            if 0.6 * cos_sim + 0.4 < min_score:
                continue

            d_text = self._doc_norm[doc_id]
            max_len = max(len(q_norm), len(d_text), 1)
            dl_sim = 1.0 - (damerau_levenshtein(q_norm, d_text) / max_len)

            score = 0.6 * cos_sim + 0.4 * max(0.0, dl_sim)
            if score >= min_score:
                scored.append((doc_id, self._docs[doc_id], round(score, 4)))

        scored.sort(key=lambda x: x[2], reverse=True)
        return scored[:top_k]


# ── 2.13 Smart Cross-Version Deduplicator (Remix / Live / Lyric / Sped-Up) ───

_NOISE_BRACKET_RE = re.compile(
    r"[\(\[\{][^)\]\}]*?"
    r"(?:official|video|music|audio|lyric|lyrics|live|hd|4k|mv|m/v|visualizer|remaster|remastered|"
    r"slowed|reverb|sped\s*up|speed\s*up|nightcore|acoustic|karaoke|instrumental|explicit|clean|"
    r"radio\s*edit|extended|full\s*song|ver\.?|version|cover|remix)"
    r"[^)\]\}]*?[\)\]\}]",
    re.IGNORECASE,
)
_FEAT_RE = re.compile(r"\b(?:feat\.?|ft\.?|featuring)\b.*$", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9ก-๛]+", re.IGNORECASE)


def canonicalize_title(title: str) -> str:
    """Strip edition/version noise tags from a song title for cross-version matching."""
    if not title:
        return ""
    s = _NOISE_BRACKET_RE.sub(" ", title)
    s = _FEAT_RE.sub(" ", s)
    tokens = _TOKEN_RE.findall(s.lower())
    # Strip trailing standalone noise tokens
    stop = {"official", "video", "audio", "lyrics", "lyric", "mv", "hd", "4k", "live"}
    filtered = [tok for tok in tokens if tok not in stop]
    return " ".join(filtered or tokens)


def token_jaccard(title_a: str, title_b: str) -> float:
    ta = set(canonicalize_title(title_a).split())
    tb = set(canonicalize_title(title_b).split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def is_cross_version_duplicate(
    track_a: Any,
    track_b: Any,
    *,
    title_threshold: float = 0.72,
    duration_tolerance: float = 0.15,
    fp_threshold: float = 0.35,
) -> bool:
    """
    Detect whether two tracks represent the same song across different uploads/versions:
      1. Exact URL match
      2. Perceptual audio fingerprint Jaccard >= 0.35 (Feature 2.1)
      3. Canonicalized token Jaccard >= 0.72 AND duration ratio |Δd|/max(d1,d2) <= 0.15
         (or exact canonical string match even when slowed/sped-up shifts duration slightly)
    """
    url_a = getattr(track_a, "url", "")
    url_b = getattr(track_b, "url", "")
    if url_a and url_b and url_a == url_b:
        return True

    # 2.1 Perceptual fingerprint match (overrides title differences completely)
    prof_a = getattr(track_a, "audio_profile", None)
    prof_b = getattr(track_b, "audio_profile", None)
    if prof_a and prof_b and prof_a.fingerprint and prof_b.fingerprint:
        if is_audio_fingerprint_duplicate(prof_a.fingerprint, prof_b.fingerprint, threshold=fp_threshold):
            return True

    title_a = getattr(track_a, "title", "") or ""
    title_b = getattr(track_b, "title", "") or ""
    canon_a = canonicalize_title(title_a)
    canon_b = canonicalize_title(title_b)
    if not canon_a or not canon_b:
        return False

    dur_a = int(getattr(track_a, "duration", 0) or 0)
    dur_b = int(getattr(track_b, "duration", 0) or 0)
    dur_ok = True
    if dur_a > 0 and dur_b > 0:
        dur_ratio = abs(dur_a - dur_b) / float(max(dur_a, dur_b))
        # Allow slightly wider tolerance for slowed/sped-up exact canonical title match
        is_tempo_edit = any(
            kw in (title_a + " " + title_b).lower()
            for kw in ("slowed", "sped up", "speed up", "nightcore")
        )
        tol = 0.35 if is_tempo_edit else duration_tolerance
        dur_ok = dur_ratio <= tol

    if canon_a == canon_b and dur_ok:
        return True

    return dur_ok and token_jaccard(title_a, title_b) >= title_threshold


def deduplicate_queue(
    tracks: Sequence[Any],
    *,
    now_playing: Optional[Any] = None,
) -> tuple[list[Any], list[Any]]:
    """
    Remove cross-version and audio-fingerprint duplicates from a queue while preserving order.
    Returns (kept_tracks, removed_tracks).
    """
    kept: list[Any] = []
    removed: list[Any] = []
    reference: list[Any] = [now_playing] if now_playing is not None else []

    for tr in tracks:
        if any(is_cross_version_duplicate(tr, ref) for ref in reference):
            removed.append(tr)
        else:
            kept.append(tr)
            reference.append(tr)
    return kept, removed


__all__ = [
    "LocalFuzzySearchIndex",
    "canonicalize_title",
    "damerau_levenshtein",
    "deduplicate_queue",
    "dj_transition_cost",
    "is_cross_version_duplicate",
    "optimize_dj_flow",
    "sort_queue_by_mood",
    "token_jaccard",
]
