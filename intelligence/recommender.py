# -*- coding: utf-8 -*-
"""
intelligence/recommender.py — Local Offline ML & Probabilistic Recommendation Engines
(Gen 6.0 Domain 2: Features 2.3, 2.10, 2.11, 2.14).

Zero cloud AI APIs, zero third-party packages — pure Python linear algebra & probability.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional, Sequence


# ── 2.3 Guild Co-Occurrence Markov Chain + Personalized PageRank ──────────────

class MarkovRecommender:
    """
    First- and second-order Laplace-smoothed discrete Markov transition matrix
    with Personalized PageRank damping (γ = 0.85):
        P(S_{t+1} = j | S_t = i) = (C_{ij} + α) / (Σ_k C_{ik} + α·|V|)
    """

    def __init__(self, alpha: float = 0.5, damping: float = 0.85, max_vocab: int = 1000) -> None:
        self.alpha = float(alpha)
        self.damping = max(0.1, min(0.99, float(damping)))
        self.max_vocab = max_vocab
        # First-order counts: src -> {dst: count}
        self._trans1: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        # Second-order counts: (prev, src) -> {dst: count}
        self._trans2: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
        # Vocabulary metadata: item_id -> display dict (title, url, duration, uploader)
        self._meta: dict[str, dict] = {}
        self._last_two: list[str] = []

    @property
    def vocab_size(self) -> int:
        return len(self._meta)

    def record_play(self, item_id: str, meta: Optional[dict] = None) -> None:
        """Record a sequential track transition in this guild."""
        if not item_id:
            return
        if meta:
            self._meta[item_id] = dict(meta)
        elif item_id not in self._meta:
            self._meta[item_id] = {"id": item_id}

        if len(self._last_two) >= 1:
            prev1 = self._last_two[-1]
            if prev1 != item_id:
                self._trans1[prev1][item_id] += 1
        if len(self._last_two) >= 2:
            prev2, prev1 = self._last_two[-2], self._last_two[-1]
            if prev1 != item_id:
                k2 = (prev2, prev1)
                if k2 not in self._trans2 and len(self._trans2) >= 2000:
                    self._trans2.pop(next(iter(self._trans2)), None)
                self._trans2[k2][item_id] += 1

        self._last_two.append(item_id)
        if len(self._last_two) > 2:
            self._last_two = self._last_two[-2:]

        # Enforce max_vocab FIFO eviction so memory & PageRank stay bounded
        if self.max_vocab > 0 and len(self._meta) > self.max_vocab:
            evict_id = next(iter(self._meta))
            if evict_id != item_id:
                self._meta.pop(evict_id, None)
                self._trans1.pop(evict_id, None)
                for dsts in self._trans1.values():
                    dsts.pop(evict_id, None)
                for k2 in [k for k in self._trans2 if evict_id in k]:
                    self._trans2.pop(k2, None)
                for dsts2 in self._trans2.values():
                    dsts2.pop(evict_id, None)

    def transition_prob(
        self,
        src: str,
        dst: str,
        prev_src: Optional[str] = None,
    ) -> float:
        """Laplace-smoothed 1st/2nd-order transition probability P(dst | src[, prev_src])."""
        v = max(1, len(self._meta))
        row1 = self._trans1.get(src, {})
        total1 = sum(row1.values())
        p1 = (row1.get(dst, 0) + self.alpha) / (total1 + self.alpha * v)

        if prev_src and (prev_src, src) in self._trans2:
            row2 = self._trans2[(prev_src, src)]
            total2 = sum(row2.values())
            p2 = (row2.get(dst, 0) + self.alpha) / (total2 + self.alpha * v)
            return 0.65 * p2 + 0.35 * p1
        return p1

    def personalized_pagerank(
        self,
        seed_id: str,
        iterations: int = 12,
    ) -> dict[str, float]:
        """Run Personalized PageRank (γ = 0.85) over the guild co-occurrence graph."""
        nodes = list(self._meta.keys())
        if not nodes or seed_id not in self._meta:
            return {}
        n = len(nodes)
        scores = {u: (1.0 if u == seed_id else 0.0) for u in nodes}
        gamma = self.damping

        for _ in range(iterations):
            next_scores = {u: (1.0 - gamma) if u == seed_id else 0.0 for u in nodes}
            dangling_mass = 0.0
            for u in nodes:
                out_edges = self._trans1.get(u)
                s_u = scores[u]
                if not out_edges:
                    dangling_mass += s_u
                    continue
                total_w = float(sum(out_edges.values()))
                for v, w in out_edges.items():
                    if v in next_scores:
                        next_scores[v] += gamma * s_u * (w / total_w)
            if dangling_mass > 0.0:
                next_scores[seed_id] += gamma * dangling_mass
            scores = next_scores
        return scores

    def predict_next(
        self,
        current_id: str,
        *,
        prev_id: Optional[str] = None,
        exclude: Optional[set[str]] = None,
        top_k: int = 5,
    ) -> list[tuple[str, float, dict]]:
        """Rank candidate next tracks by combined Markov probability + Personalized PageRank."""
        if current_id not in self._meta:
            return []
        excluded = set(exclude or set())
        excluded.add(current_id)
        ppr = self.personalized_pagerank(current_id)

        scored: list[tuple[str, float, dict]] = []
        for cand in self._meta:
            if cand in excluded:
                continue
            p_markov = self.transition_prob(current_id, cand, prev_src=prev_id)
            score = 0.65 * p_markov + 0.35 * ppr.get(cand, 0.0)
            scored.append((cand, round(score, 6), self._meta[cand]))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]


# ── 2.10 Local Collaborative Filtering via Regularized ALS / Truncated SVD ────

def _solve_linear_system(a_mat: list[list[float]], b_vec: list[float]) -> list[float]:
    """Pure-Python Gaussian elimination with partial pivoting for small k×k SPD systems."""
    k = len(b_vec)
    m = [row[:] + [b_vec[i]] for i, row in enumerate(a_mat)]
    for col in range(k):
        # Partial pivot
        pivot = max(range(col, k), key=lambda r: abs(m[r][col]))
        m[col], m[pivot] = m[pivot], m[col]
        diag = m[col][col]
        if abs(diag) < 1e-12:
            continue
        inv_d = 1.0 / diag
        for j in range(col, k + 1):
            m[col][j] *= inv_d
        for r in range(k):
            if r == col:
                continue
            factor = m[r][col]
            if factor == 0.0:
                continue
            for j in range(col, k + 1):
                m[r][j] -= factor * m[col][j]
    return [m[i][k] for i in range(k)]


class ALSCollaborativeFilter:
    """
    Regularized Alternating Least Squares (ALS) matrix factorization on Guild User × Track
    implicit feedback:
        min_{P,Q} Σ_{(u,i) ∈ Ω} c_{ui}(p_{ui} - p_uᵀ q_i)² + λ(||P||_F² + ||Q||_F²)
    """

    def __init__(self, factors: int = 6, reg: float = 0.15, alpha_conf: float = 10.0) -> None:
        self.factors = max(2, min(16, int(factors)))
        self.reg = float(reg)
        self.alpha_conf = float(alpha_conf)
        # user_id -> {item_id: interaction_weight}
        self._interactions: dict[int, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        self._item_meta: dict[str, dict] = {}
        self._user_vecs: dict[int, list[float]] = {}
        self._item_vecs: dict[str, list[float]] = {}
        self._dirty: bool = False

    def record_interaction(
        self,
        user_id: int,
        item_id: str,
        weight: float = 1.0,
        meta: Optional[dict] = None,
    ) -> None:
        """Record implicit feedback (completion=+1.0, favorite=+2.0, skip=+0.1)."""
        if not user_id or not item_id:
            return
        self._interactions[user_id][item_id] = max(0.05, self._interactions[user_id][item_id] + float(weight))
        if meta:
            self._item_meta[item_id] = dict(meta)
        elif item_id not in self._item_meta:
            self._item_meta[item_id] = {"id": item_id}
        # Cap ALS tables so long-running guilds stay bounded in RAM & fit latency
        if len(self._item_meta) > 1000:
            old_item = next(iter(self._item_meta))
            if old_item != item_id:
                self._item_meta.pop(old_item, None)
                self._item_vecs.pop(old_item, None)
                for u_items in self._interactions.values():
                    u_items.pop(old_item, None)
        if len(self._interactions) > 500:
            old_user = next(iter(self._interactions))
            if old_user != user_id:
                self._interactions.pop(old_user, None)
                self._user_vecs.pop(old_user, None)
        self._dirty = True

    def fit(self, iterations: int = 8, seed: int = 42) -> float:
        """
        Run Regularized ALS for `iterations` alternating sweeps.
        Returns final weighted RMSE over observed interactions.
        """
        users = list(self._interactions.keys())
        items = list(self._item_meta.keys())
        if not users or not items:
            self._dirty = False
            return 0.0

        rng = random.Random(seed)
        k = self.factors
        for u in users:
            if u not in self._user_vecs:
                self._user_vecs[u] = [rng.uniform(-0.2, 0.2) for _ in range(k)]
        for it in items:
            if it not in self._item_vecs:
                self._item_vecs[it] = [rng.uniform(-0.2, 0.2) for _ in range(k)]

        # Build inverse index: item -> {user: weight}
        item_users: dict[str, dict[int, float]] = defaultdict(dict)
        for u, row in self._interactions.items():
            for it, w in row.items():
                item_users[it][u] = w

        lam = self.reg
        try:
            import numpy as _np  # type: ignore[import-not-found]
        except ImportError:
            _np = None  # type: ignore[assignment]

        if _np is not None:
            reg_eye = lam * _np.eye(k, dtype=_np.float64)
            u_vecs = {u: _np.asarray(self._user_vecs[u], dtype=_np.float64) for u in users}
            i_vecs = {it: _np.asarray(self._item_vecs[it], dtype=_np.float64) for it in items}
            for _ in range(iterations):
                for u in users:
                    row = self._interactions[u]
                    if not row:
                        continue
                    q_mat = _np.array([i_vecs[it] for it in row], dtype=_np.float64)
                    r_arr = _np.fromiter(row.values(), dtype=_np.float64, count=len(row))
                    c_arr = 1.0 + self.alpha_conf * r_arr
                    p_arr = (r_arr > 0.0).astype(_np.float64)
                    a_np = reg_eye + q_mat.T @ (c_arr[:, None] * q_mat)
                    b_np = q_mat.T @ (c_arr * p_arr)
                    u_vecs[u] = _np.linalg.solve(a_np, b_np)
                for it in items:
                    col = item_users.get(it)
                    if not col:
                        continue
                    p_mat = _np.array([u_vecs[u] for u in col], dtype=_np.float64)
                    r_arr = _np.fromiter(col.values(), dtype=_np.float64, count=len(col))
                    c_arr = 1.0 + self.alpha_conf * r_arr
                    p_arr = (r_arr > 0.0).astype(_np.float64)
                    a_np = reg_eye + p_mat.T @ (c_arr[:, None] * p_mat)
                    b_np = p_mat.T @ (c_arr * p_arr)
                    i_vecs[it] = _np.linalg.solve(a_np, b_np)
            for u, v in u_vecs.items():
                self._user_vecs[u] = v.tolist()
            for it, v in i_vecs.items():
                self._item_vecs[it] = v.tolist()
        else:
            for _ in range(iterations):
                # Update user factors P holding Q fixed
                for u in users:
                    a_mat = [[lam if r == c else 0.0 for c in range(k)] for r in range(k)]
                    b_vec = [0.0] * k
                    for it, r_ui in self._interactions[u].items():
                        q_i = self._item_vecs[it]
                        c_ui = 1.0 + self.alpha_conf * r_ui
                        p_ui = 1.0 if r_ui > 0.0 else 0.0
                        for r in range(k):
                            b_vec[r] += c_ui * p_ui * q_i[r]
                            for c in range(k):
                                a_mat[r][c] += c_ui * q_i[r] * q_i[c]
                    self._user_vecs[u] = _solve_linear_system(a_mat, b_vec)

                # Update item factors Q holding P fixed
                for it in items:
                    a_mat = [[lam if r == c else 0.0 for c in range(k)] for r in range(k)]
                    b_vec = [0.0] * k
                    for u, r_ui in item_users.get(it, {}).items():
                        p_u = self._user_vecs[u]
                        c_ui = 1.0 + self.alpha_conf * r_ui
                        p_ui = 1.0 if r_ui > 0.0 else 0.0
                        for r in range(k):
                            b_vec[r] += c_ui * p_ui * p_u[r]
                            for c in range(k):
                                a_mat[r][c] += c_ui * p_u[r] * p_u[c]
                    self._item_vecs[it] = _solve_linear_system(a_mat, b_vec)

        self._dirty = False
        # Compute reconstruction RMSE
        sq_err = 0.0
        count = 0
        for u, row in self._interactions.items():
            p_u = self._user_vecs[u]
            for it, r_ui in row.items():
                q_i = self._item_vecs[it]
                pred = sum(a * b for a, b in zip(p_u, q_i))
                target = 1.0 if r_ui > 0.0 else 0.0
                sq_err += (target - pred) ** 2
                count += 1
        return math.sqrt(sq_err / count) if count > 0 else 0.0

    def recommend_for_vc_group(
        self,
        user_ids: Sequence[int],
        *,
        exclude: Optional[set[str]] = None,
        top_k: int = 5,
    ) -> list[tuple[str, float, dict]]:
        """
        Generate group-consensus recommendations matching the average latent taste
        vector p̄_vc of everyone currently in the voice channel.
        """
        if self._dirty:
            self.fit()
        active_vecs = [self._user_vecs[u] for u in user_ids if u in self._user_vecs]
        if not active_vecs:
            # Cold-start fallback: popularity across guild
            pop: dict[str, float] = defaultdict(float)
            for row in self._interactions.values():
                for it, w in row.items():
                    pop[it] += w
            excl = exclude or set()
            ranked = sorted(
                ((it, sc, self._item_meta.get(it, {"id": it})) for it, sc in pop.items() if it not in excl),
                key=lambda x: x[1],
                reverse=True,
            )
            return ranked[:top_k]

        k = self.factors
        mean_vec = [sum(v[j] for v in active_vecs) / len(active_vecs) for j in range(k)]
        excl = exclude or set()
        scored: list[tuple[str, float, dict]] = []
        for it, q_i in self._item_vecs.items():
            if it in excl:
                continue
            score = sum(a * b for a, b in zip(mean_vec, q_i))
            scored.append((it, round(score, 4), self._item_meta.get(it, {"id": it})))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]


# ── 2.11 Multi-Armed Bandit Autoplay Explorer (Thompson Sampling & UCB1) ──────

@dataclass
class BanditArm:
    successes: float = 0.0   # Completions S_a
    failures: float = 0.0    # Early skips F_a
    alpha0: float = 1.0      # Uniform Beta prior α_a
    beta0: float = 1.0       # Uniform Beta prior β_a

    @property
    def pulls(self) -> float:
        return self.successes + self.failures

    @property
    def mean_reward(self) -> float:
        return self.successes / self.pulls if self.pulls > 0 else 0.5


class BanditAutoplayExplorer:
    """
    Beta-Bernoulli Thompson Sampling per track/genre arm:
        θ_a ~ Beta(α_a + S_a, β_a + F_a)
    with deterministic UCB1 fallback:
        UCB1_a = x̄_a + √(2·ln(N) / n_a)
    """

    def __init__(self, max_arms: int = 2000) -> None:
        self._max_arms = max(64, int(max_arms))
        self._arms: dict[str, BanditArm] = {}
        self._total_pulls: int = 0

    @property
    def arm_count(self) -> int:
        return len(self._arms)

    def get_arm(self, arm_id: str) -> BanditArm:
        if arm_id not in self._arms:
            if len(self._arms) >= self._max_arms:
                self._arms.pop(next(iter(self._arms)), None)
            self._arms[arm_id] = BanditArm()
        return self._arms[arm_id]

    def record_outcome(self, arm_id: str, completed: bool) -> None:
        """Update arm posterior from track completion (S_a) or early skip (F_a)."""
        if not arm_id:
            return
        arm = self.get_arm(arm_id)
        if completed:
            arm.successes += 1.0
        else:
            arm.failures += 1.0
        self._total_pulls += 1

    def ucb1_score(self, arm_id: str) -> float:
        arm = self.get_arm(arm_id)
        if arm.pulls <= 0:
            return 1.5  # Optimism in the face of uncertainty for unexplored arms
        n_tot = max(2, self._total_pulls)
        return arm.mean_reward + math.sqrt(2.0 * math.log(n_tot) / arm.pulls)

    def thompson_sample(self, arm_id: str, rng: Optional[random.Random] = None) -> float:
        arm = self.get_arm(arm_id)
        r = rng or random
        return r.betavariate(arm.alpha0 + arm.successes, arm.beta0 + arm.failures)

    def rank_candidates(
        self,
        arm_ids: Sequence[str],
        *,
        use_ucb1: bool = False,
        rng: Optional[random.Random] = None,
    ) -> list[tuple[str, float]]:
        """Rank candidate track/genre arms using Thompson Sampling (or UCB1 fallback)."""
        if use_ucb1:
            scored = [(aid, round(self.ucb1_score(aid), 4)) for aid in arm_ids]
        else:
            scored = [(aid, round(self.thompson_sample(aid, rng=rng), 4)) for aid in arm_ids]
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored


# ── 2.14 Local Online SGD Skip-Risk Predictor (Logistic Regression) ───────────

class OnlineSGDSkipPredictor:
    """
    Lightweight pure-Python Online SGD Logistic Regression per guild:
        x = [hour_sin, hour_cos, duration_norm, energy_delta, hist_skip_rate]ᵀ
        p̂_skip = σ(wᵀ·x + b) = 1 / (1 + exp(-(wᵀ·x + b)))
        w ← w - η((p̂_skip - y)·x + λ·w)
    """

    def __init__(
        self,
        learning_rate: float = 0.08,
        l2_reg: float = 0.01,
        skip_threshold: float = 0.65,
        min_samples: int = 6,
    ) -> None:
        self.eta = float(learning_rate)
        self.l2_reg = float(l2_reg)
        self.skip_threshold = float(skip_threshold)
        self.min_samples = int(min_samples)
        self.weights: list[float] = [0.0, 0.0, 0.0, 0.0, 0.5]
        self.bias: float = -0.3
        self.samples_seen: int = 0

    @staticmethod
    def build_features(
        *,
        hour: int = 12,
        duration_sec: float = 210.0,
        energy_delta: float = 0.0,
        hist_skip_rate: float = 0.2,
    ) -> list[float]:
        angle = 2.0 * math.pi * (hour % 24) / 24.0
        dur_norm = max(0.0, min(2.0, duration_sec / 300.0))
        e_delta = max(-1.0, min(1.0, float(energy_delta)))
        s_rate = max(0.0, min(1.0, float(hist_skip_rate)))
        return [math.sin(angle), math.cos(angle), dur_norm, e_delta, s_rate]

    @staticmethod
    def _sigmoid(z: float) -> float:
        z_c = max(-30.0, min(30.0, z))
        return 1.0 / (1.0 + math.exp(-z_c))

    def predict_skip_prob(self, features: Sequence[float]) -> float:
        """Compute p̂_skip = σ(wᵀ·x + b) ∈ (0, 1)."""
        z = self.bias + sum(w * x for w, x in zip(self.weights, features))
        return self._sigmoid(z)

    def update(self, features: Sequence[float], skipped: bool) -> float:
        """Single online SGD step with L2 regularization. Returns pre-update p̂_skip."""
        y = 1.0 if skipped else 0.0
        p_hat = self.predict_skip_prob(features)
        err = p_hat - y
        for i in range(min(len(self.weights), len(features))):
            grad = err * features[i] + self.l2_reg * self.weights[i]
            self.weights[i] -= self.eta * grad
        self.bias -= self.eta * err
        self.samples_seen += 1
        return p_hat

    def should_filter(self, features: Sequence[float]) -> bool:
        """Return True if model is warmed up and predicts p̂_skip > 0.65."""
        if self.samples_seen < self.min_samples:
            return False
        return self.predict_skip_prob(features) > self.skip_threshold


__all__ = [
    "ALSCollaborativeFilter",
    "BanditArm",
    "BanditAutoplayExplorer",
    "MarkovRecommender",
    "OnlineSGDSkipPredictor",
]
