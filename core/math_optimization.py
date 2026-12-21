# -*- coding: utf-8 -*-
"""
core/math_optimization.py — Information Theory, Combinatorial Optimizers,
Queueing Theory, Graph Algorithms & Control Optimization for Gen 6.0 Domain 9.

Implements 14 Features (100% Pure Python stdlib):
  - 9.8  Shannon Entropy & Gini-Simpson Queue Diversity Index
  - 9.9  Wilson Score Lower Bound & Bayesian Empirical Ranking Engine
  - 9.11 Simulated Annealing & 2-Opt Combinatorial Optimizer (Multi-Objective DJ Flow)
  - 9.12 Hungarian Algorithm (O(n^3) Optimal Bipartite Assignment)
  - 9.13 Little's Law & M/M/c Erlang-C Queueing Theory Capacity Forecaster
  - 9.23 Spectral Graph Clustering & Laplacian Community Discovery (Fiedler Vector)
  - 9.26 Dynamic Programming 0/1 Knapsack Time-Budget Playlist Optimizer
  - 9.31 Zipf Power-Law Cache Partitioning & Optimal TTL Auto-Tuner
  - 9.33 A* Heuristic Graph Search for Smooth Multi-Hop Harmonic Playlist Bridging
  - 9.34 Continuous Exponential Half-Life Popularity Gravity Scoring
  - 9.35 Markov Decision Process (MDP) Value Iteration (Bellman Optimality)
  - 9.38 Pareto Frontier Multi-Objective Optimizer
  - 9.39 Lyapunov Drift-Plus-Penalty Fair Multi-Guild Task Scheduler
  - 9.40 Kullback-Leibler (KL) Divergence Guild Taste-Drift Monitor
"""

from __future__ import annotations

import heapq
import math
import random
from collections import Counter
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

# ── 9.8 Shannon Entropy & Gini-Simpson Queue Diversity Index ─────────────────

def queue_diversity_metrics(labels: Sequence[str]) -> dict:
    """
    Feature 9.8: Information-theoretic queue diversity over artists/genres/requesters:
      H(Q) = -sum p_i log2(p_i),  H_norm = H(Q) / log2(K),  D_Gini = 1 - sum p_i^2
    """
    cleaned = [str(x or "Unknown").strip().lower() for x in labels if x is not None]
    n = len(cleaned)
    if n == 0:
        return {"count": 0, "unique": 0, "entropy_bits": 0.0, "normalized_entropy": 0.0, "gini_simpson": 0.0}
    counts = Counter(cleaned)
    k = len(counts)
    probs = [c / float(n) for c in counts.values()]
    h = -sum(p * math.log2(p) for p in probs if p > 0)
    h_norm = (h / math.log2(k)) if k > 1 else 0.0
    gini = 1.0 - sum(p * p for p in probs)
    return {
        "count": n,
        "unique": k,
        "entropy_bits": round(h, 4),
        "normalized_entropy": round(h_norm, 4),
        "gini_simpson": round(gini, 4),
    }


# ── 9.9 Wilson Score Lower Bound & Bayesian Empirical Ranking ────────────────

def wilson_score_lower_bound(positives: int, total: int, z: float = 1.96) -> float:
    """Feature 9.9: 95% confidence Wilson Score lower bound."""
    if total <= 0:
        return 0.0
    p = max(0.0, min(1.0, positives / float(total)))
    z2 = z * z
    denom = 1.0 + z2 / float(total)
    center = p + z2 / (2.0 * total)
    margin = z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / float(total))
    return round(max(0.0, (center - margin) / denom), 6)


def bayesian_empirical_score(votes_v: float, rating_r: float, prior_m: float, global_mean_c: float) -> float:
    """Feature 9.9: Score_Bayes = (v / (v + m)) * R + (m / (v + m)) * C."""
    denom = float(votes_v) + float(prior_m)
    if denom <= 0:
        return float(global_mean_c)
    return round((float(votes_v) / denom) * float(rating_r) + (float(prior_m) / denom) * float(global_mean_c), 6)


# ── 9.11 Simulated Annealing & 2-Opt Combinatorial Optimizer ─────────────────

def simulated_annealing_dj_flow(
    items: Sequence[Any],
    cost_fn: Callable[[Any, Any], float],
    *,
    t_init: float = 10.0,
    cooling_gamma: float = 0.95,
    steps: int = 120,
    rng: Optional[random.Random] = None,
) -> List[Any]:
    """
    Feature 9.11: Simulated Annealing with 2-Opt segment reversals and Metropolis
    acceptance P(dE, T) = exp(-dE / T), T_{k+1} = gamma * T_k.
    """
    arr = list(items)
    n = len(arr)
    if n <= 2:
        return arr
    r = rng or random.Random(42)

    def _tour_cost(seq: List[Any]) -> float:
        return sum(cost_fn(seq[i], seq[i + 1]) for i in range(len(seq) - 1))

    cur = list(arr)
    cur_cost = _tour_cost(cur)
    best = list(cur)
    best_cost = cur_cost
    temp = max(1e-4, float(t_init))

    for _ in range(steps):
        i = r.randrange(0, n - 1)
        j = r.randrange(i + 1, n)
        cand = cur[:i] + list(reversed(cur[i : j + 1])) + cur[j + 1 :]
        cand_cost = _tour_cost(cand)
        de = cand_cost - cur_cost
        if de < 0 or r.random() < math.exp(-de / max(1e-9, temp)):
            cur = cand
            cur_cost = cand_cost
            if cur_cost < best_cost:
                best = list(cur)
                best_cost = cur_cost
        temp *= cooling_gamma
    return best


# ── 9.12 Hungarian Algorithm (O(n^3) Optimal Bipartite Assignment) ───────────

def hungarian_min_assignment(cost_matrix: Sequence[Sequence[float]]) -> Tuple[List[Tuple[int, int]], float]:
    """
    Feature 9.12: Exact O(n^3) Jonker-Volgenant / Kuhn-Munkres Hungarian algorithm
    solving min sum c_{ij} x_{ij} for square or rectangular cost matrices.
    Returns `(list_of_(row, col)_pairs, total_min_cost)`.
    """
    if not cost_matrix or not cost_matrix[0]:
        return ([], 0.0)
    n_rows = len(cost_matrix)
    n_cols = len(cost_matrix[0])
    transposed = n_rows > n_cols
    if transposed:
        mat = [[float(cost_matrix[r][c]) for r in range(n_rows)] for c in range(n_cols)]
        n, m = n_cols, n_rows
    else:
        mat = [[float(cost_matrix[r][c]) for c in range(n_cols)] for r in range(n_rows)]
        n, m = n_rows, n_cols

    u = [0.0] * (n + 1)
    v = [0.0] * (m + 1)
    p = [0] * (m + 1)
    way = [0] * (m + 1)

    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [float("inf")] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = float("inf")
            j1 = 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = mat[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    pairs: List[Tuple[int, int]] = []
    total = 0.0
    for j in range(1, m + 1):
        if p[j] > 0:
            r, c = (j - 1, p[j] - 1) if transposed else (p[j] - 1, j - 1)
            pairs.append((r, c))
            total += float(cost_matrix[r][c])
    pairs.sort()
    return (pairs, round(total, 6))


# ── 9.13 Little's Law & M/M/c Erlang-C Queueing Theory Capacity Forecaster ───

def erlang_c_metrics(arrival_rate_lam: float, service_rate_mu: float, servers_c: int) -> dict:
    """
    Feature 9.13: M/M/c Erlang-C wait probability P_W, expected queue wait E[W_q],
    and Little's Law expected queue length L_q = lam * E[W_q].
    """
    lam = max(0.0, float(arrival_rate_lam))
    mu = max(1e-9, float(service_rate_mu))
    c = max(1, int(servers_c))
    rho = lam / (c * mu)
    if rho >= 1.0:
        return {"rho": round(rho, 4), "saturated": True, "p_wait": 1.0, "expected_wait_sec": float("inf"), "littles_l_q": float("inf")}

    a = c * rho
    sum_terms = sum((a ** k) / math.factorial(k) for k in range(c))
    erlang_num = (a ** c) / (math.factorial(c) * (1.0 - rho))
    p_wait = erlang_num / (sum_terms + erlang_num)
    e_wq = p_wait / (c * mu * (1.0 - rho))
    l_q = lam * e_wq  # Little's Law
    return {
        "rho": round(rho, 4),
        "saturated": False,
        "p_wait": round(p_wait, 6),
        "expected_wait_sec": round(e_wq, 6),
        "littles_l_q": round(l_q, 6),
    }


# ── 9.23 Spectral Graph Clustering & Laplacian Community Discovery ───────────

def spectral_laplacian_bipartition(adj_matrix: Sequence[Sequence[float]]) -> Tuple[List[int], List[int], List[float]]:
    """
    Feature 9.23: Constructs normalized Laplacian L_sym = I - D^(-1/2) A D^(-1/2),
    extracts the Fiedler vector (2nd smallest eigenvector via Jacobi eigensolver),
    and partitions vertices by Fiedler sign into 2 cohesive clusters.
    """
    n = len(adj_matrix)
    if n <= 1:
        return (list(range(n)), [], [0.0] * n)

    deg = [sum(float(adj_matrix[i][j]) for j in range(n)) for i in range(n)]
    inv_sqrt_d = [(1.0 / math.sqrt(d)) if d > 1e-12 else 0.0 for d in deg]

    lap = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            norm_a = float(adj_matrix[i][j]) * inv_sqrt_d[i] * inv_sqrt_d[j]
            lap[i][j] = (1.0 if i == j else 0.0) - norm_a

    # Jacobi eigensolver on symmetric L_sym
    v_mat = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for _ in range(40):
        max_off = 0.0
        for p in range(n):
            for q in range(p + 1, n):
                apq = lap[p][q]
                if abs(apq) > max_off:
                    max_off = abs(apq)
                if abs(apq) < 1e-12:
                    continue
                tau = (lap[q][q] - lap[p][p]) / (2.0 * apq)
                t = (1.0 / (tau + math.sqrt(1.0 + tau * tau))) if tau >= 0 else (-1.0 / (-tau + math.sqrt(1.0 + tau * tau)))
                c = 1.0 / math.sqrt(1.0 + t * t)
                s = t * c
                app, aqq = lap[p][p], lap[q][q]
                lap[p][p] = app - t * apq
                lap[q][q] = aqq + t * apq
                lap[p][q] = lap[q][p] = 0.0
                for r in range(n):
                    if r != p and r != q:
                        arp, arq = lap[r][p], lap[r][q]
                        lap[r][p] = lap[p][r] = c * arp - s * arq
                        lap[r][q] = lap[q][r] = s * arp + c * arq
                for r in range(n):
                    vrp, vrq = v_mat[r][p], v_mat[r][q]
                    v_mat[r][p] = c * vrp - s * vrq
                    v_mat[r][q] = s * vrp + c * vrq
        if max_off < 1e-10:
            break

    eigs = sorted([(lap[i][i], [v_mat[r][i] for r in range(n)]) for i in range(n)], key=lambda x: x[0])
    fiedler = [round(x, 6) for x in eigs[1][1]]
    cluster_a = [i for i, val in enumerate(fiedler) if val >= 0.0]
    cluster_b = [i for i, val in enumerate(fiedler) if val < 0.0]
    return (cluster_a, cluster_b, fiedler)


# ── 9.26 Dynamic Programming 0/1 Knapsack Time-Budget Playlist Optimizer ─────

def knapsack_time_budget_pack(
    tracks: Sequence[Tuple[Any, int, float]],
    budget_seconds: int,
    step_seconds: int = 5,
) -> Tuple[List[Any], int, float]:
    """
    Feature 9.26: Exact 0/1 DP Knapsack packing tracks `(track_obj, duration_sec, value)`
    to maximize total preference value subject to sum(duration) <= budget_seconds:
      dp[i][w] = max(dp[i-1][w], dp[i-1][w - d_i] + v_i)
    Returns `(selected_tracks, total_duration_sec, total_value)`.
    """
    step = max(1, int(step_seconds))
    cap = max(0, int(budget_seconds) // step)
    items = [(obj, max(1, int(math.ceil(dur / step))), int(dur), float(val)) for obj, dur, val in tracks if dur > 0 and dur <= budget_seconds]
    n = len(items)
    if n == 0 or cap == 0:
        return ([], 0, 0.0)

    dp = [[0.0] * (cap + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        _, w_i, _, v_i = items[i - 1]
        for w in range(cap + 1):
            dp[i][w] = dp[i - 1][w]
            if w_i <= w:
                cand = dp[i - 1][w - w_i] + v_i
                if cand > dp[i][w]:
                    dp[i][w] = cand

    # Reconstruct selected items
    chosen: List[Any] = []
    total_dur = 0
    w = cap
    for i in range(n, 0, -1):
        if dp[i][w] != dp[i - 1][w]:
            obj, w_i, raw_dur, _ = items[i - 1]
            chosen.append(obj)
            total_dur += raw_dur
            w -= w_i
    chosen.reverse()
    return (chosen, total_dur, round(dp[n][cap], 4))


# ── 9.31 Zipf Power-Law Cache Partitioning & Optimal TTL Auto-Tuner ──────────

def zipf_cache_partition(
    total_ram_mb: float,
    cache_stats: Dict[str, Tuple[float, float]],
) -> Dict[str, float]:
    """
    Feature 9.31: Lagrange-multiplier optimal RAM allocation across caches given
    `(request_rate_lambda, zipf_alpha)` per cache, maximizing aggregate hit ratio.
    Weight proportional to lambda_i^(1 / alpha_i) (higher rate & flatter tail get more RAM).
    """
    if not cache_stats or total_ram_mb <= 0:
        return {}
    weights: Dict[str, float] = {}
    for name, (req_rate, alpha) in cache_stats.items():
        a = max(0.5, min(3.0, float(alpha)))
        r = max(1e-6, float(req_rate))
        weights[name] = (r ** (1.0 / a))
    w_sum = sum(weights.values()) or 1.0
    return {name: round(float(total_ram_mb) * (w / w_sum), 3) for name, w in weights.items()}


# ── 9.33 A* Heuristic Graph Search for Harmonic Playlist Bridging ────────────

def astar_harmonic_bridge(
    catalog: Mapping[str, Tuple[float, int, float]],  # id -> (bpm, camelot_1_12, energy_0_1)
    start_id: str,
    goal_id: str,
    max_step_cost: float = 0.65,
) -> List[str]:
    """
    Feature 9.33: A* heuristic search minimizing f(u) = g(u) + h(u) to build a
    smooth multi-hop harmonic bridge between two distant tracks.
    """
    if start_id not in catalog or goal_id not in catalog:
        return []
    if start_id == goal_id:
        return [start_id]

    def _dist(a_id: str, b_id: str) -> float:
        b1, c1, e1 = catalog[a_id]
        b2, c2, e2 = catalog[b_id]
        bpm_d = abs(b1 - b2) / max(1.0, max(b1, b2))
        cam_raw = abs(c1 - c2) % 12
        cam_d = min(cam_raw, 12 - cam_raw) / 6.0
        eng_d = abs(e1 - e2)
        return 0.45 * bpm_d + 0.35 * cam_d + 0.20 * eng_d

    open_heap: List[Tuple[float, float, str]] = [(_dist(start_id, goal_id), 0.0, start_id)]
    g_score: Dict[str, float] = {start_id: 0.0}
    came_from: Dict[str, str] = {}

    while open_heap:
        _, g_u, u = heapq.heappop(open_heap)
        if u == goal_id:
            path = [u]
            while u in came_from:
                u = came_from[u]
                path.append(u)
            path.reverse()
            return path
        if g_u > g_score.get(u, float("inf")):
            continue
        for v in catalog:
            if v == u:
                continue
            step = _dist(u, v)
            if step > max_step_cost:
                continue
            tentative_g = g_u + step
            if tentative_g < g_score.get(v, float("inf")):
                came_from[v] = u
                g_score[v] = tentative_g
                f_v = tentative_g + _dist(v, goal_id)
                heapq.heappush(open_heap, (f_v, tentative_g, v))
    return []


# ── 9.34 Continuous Exponential Half-Life Popularity Gravity Scoring ─────────

def half_life_gravity_score(
    play_ages_days: Sequence[float],
    half_life_days: float = 14.0,
) -> float:
    """Feature 9.34: Radioactive-decay popularity weight sum(2^(-dt / t_half))."""
    hl = max(0.1, float(half_life_days))
    return round(sum(2.0 ** (-max(0.0, float(age)) / hl) for age in play_ages_days), 6)


# ── 9.35 Markov Decision Process (MDP) Value Iteration ───────────────────────

def mdp_value_iteration(
    states: Sequence[str],
    actions: Sequence[str],
    transitions: Dict[Tuple[str, str], List[Tuple[str, float, float]]],  # (s, a) -> [(s_next, prob, reward)]
    *,
    gamma: float = 0.9,
    epsilon: float = 1e-5,
    max_iters: int = 200,
) -> Tuple[Dict[str, float], Dict[str, str]]:
    """
    Feature 9.35: Bellman optimality value iteration:
      V*(s) = max_a [ sum_{s'} P(s'|s,a) * (R(s,a,s') + gamma * V*(s')) ]
    Returns `(optimal_values, optimal_policy)`.
    """
    if not states or not actions:
        return ({}, {})
    v: Dict[str, float] = {s: 0.0 for s in states}
    policy: Dict[str, str] = {s: actions[0] for s in states}

    for _ in range(max_iters):
        delta = 0.0
        for s in states:
            best_val = -float("inf")
            best_act = actions[0]
            for a in actions:
                trans = transitions.get((s, a), [])
                q_sa = sum(prob * (rew + gamma * v.get(sn, 0.0)) for sn, prob, rew in trans)
                if q_sa > best_val:
                    best_val = q_sa
                    best_act = a
            if best_val > -float("inf"):
                delta = max(delta, abs(best_val - v[s]))
                v[s] = best_val
                policy[s] = best_act
        if delta < epsilon:
            break
    return ({s: round(val, 5) for s, val in v.items()}, policy)


# ── 9.38 Pareto Frontier Multi-Objective Optimizer ───────────────────────────

def pareto_frontier_select(
    candidates: Sequence[Dict[str, float]],
    maximize_keys: Sequence[str] = ("quality",),
    minimize_keys: Sequence[str] = ("latency_ms", "bandwidth_kbps"),
) -> List[Dict[str, float]]:
    """
    Feature 9.38: Filter operating points `(bitrate, buffer_ms, dsp_precision)`
    to the exact non-dominated Pareto frontier.
    """
    def _dominates(a: Dict[str, float], b: Dict[str, float]) -> bool:
        better_in_one = False
        for k in maximize_keys:
            if a.get(k, 0.0) < b.get(k, 0.0):
                return False
            if a.get(k, 0.0) > b.get(k, 0.0):
                better_in_one = True
        for k in minimize_keys:
            if a.get(k, 0.0) > b.get(k, 0.0):
                return False
            if a.get(k, 0.0) < b.get(k, 0.0):
                better_in_one = True
        return better_in_one

    frontier: List[Dict[str, float]] = []
    for i, c in enumerate(candidates):
        if not any(_dominates(other, c) for j, other in enumerate(candidates) if i != j):
            frontier.append(dict(c))
    return frontier


# ── 9.39 Lyapunov Drift-Plus-Penalty Fair Multi-Guild Task Scheduler ─────────

def lyapunov_drift_schedule(
    guild_backlogs: Dict[int, float],
    guild_task_costs: Dict[int, float],
    *,
    penalty_v: float = 1.0,
) -> Optional[int]:
    """
    Feature 9.39: Selects the guild maximizing `Q_g(t) - V * Cost_g` (minimizing
    Lyapunov Drift-Plus-Penalty bound) so massive imports in Guild A never starve
    latency-sensitive playback in Guild B.
    """
    if not guild_backlogs:
        return None
    best_gid = max(
        guild_backlogs.keys(),
        key=lambda gid: float(guild_backlogs[gid]) - float(penalty_v) * float(guild_task_costs.get(gid, 0.0)),
    )
    return best_gid


# ── 9.40 Kullback-Leibler (KL) Divergence Guild Taste-Drift Monitor ──────────

def kl_divergence_taste_drift(
    recent_p: Dict[str, float],
    baseline_q: Dict[str, float],
    *,
    smoothing_eps: float = 1e-6,
) -> float:
    """
    Feature 9.40: Exact smoothed KL Divergence in bits:
      D_KL(P || Q) = sum_i P(i) * log2(P(i) / Q(i))
    """
    keys = set(recent_p.keys()) | set(baseline_q.keys())
    if not keys:
        return 0.0
    p_raw = {k: max(0.0, float(recent_p.get(k, 0.0))) + smoothing_eps for k in keys}
    q_raw = {k: max(0.0, float(baseline_q.get(k, 0.0))) + smoothing_eps for k in keys}
    p_sum = sum(p_raw.values())
    q_sum = sum(q_raw.values())
    kl = 0.0
    for k in keys:
        pi = p_raw[k] / p_sum
        qi = q_raw[k] / q_sum
        kl += pi * math.log2(pi / qi)
    return round(max(0.0, kl), 6)
