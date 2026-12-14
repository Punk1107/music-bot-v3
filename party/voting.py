# -*- coding: utf-8 -*-
"""
party/voting.py — Social Choice & Consensus Voting Engines (Gen 6.0 Domain 3).

Covers:
  - 3.4 Democratic Song Choice Voting (Quadratic Voting: Σ v_i² ≤ B)
  - 3.10 Schulze (Beatpath) Condorcet Ranked-Choice Consensus (Modified Floyd-Warshall O(m³))
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence


# ── 3.4 Quadratic Voting ──────────────────────────────────────────────────────

class QuadraticVotingPoll:
    """
    Quadratic Voting session where each listener has a vote credit budget B
    and allocating v_i votes to option i costs v_i² credits:
        Σ_{i=1}^k v_i² ≤ B
    """

    def __init__(self, options: Sequence[str], budget: int = 16) -> None:
        self.options: list[str] = [str(o) for o in options]
        self.budget: int = max(1, int(budget))
        # user_id -> {option_idx: signed_or_positive_votes}
        self._allocations: dict[int, dict[int, int]] = {}

    def spent_credits(self, user_id: int) -> int:
        alloc = self._allocations.get(user_id, {})
        return sum(v * v for v in alloc.values())

    def remaining_credits(self, user_id: int) -> int:
        return max(0, self.budget - self.spent_credits(user_id))

    def cast_vote(self, user_id: int, option_idx: int, votes: int) -> tuple[bool, str]:
        """
        Set a user's vote count on `option_idx` subject to Σ v_i² ≤ B.
        Returns (accepted, message).
        """
        if not (0 <= option_idx < len(self.options)):
            return False, "Invalid option index."
        if votes < 0:
            return False, "Votes must be non-negative."

        user_alloc = dict(self._allocations.get(user_id, {}))
        user_alloc[option_idx] = int(votes)
        new_cost = sum(v * v for v in user_alloc.values())
        if new_cost > self.budget:
            return (
                False,
                f"Exceeds quadratic budget (`{new_cost}` > `{self.budget}` credits). "
                f"Remaining: `{self.remaining_credits(user_id)}` credits.",
            )
        if votes == 0:
            user_alloc.pop(option_idx, None)
        self._allocations[user_id] = user_alloc
        return True, f"Allocated `{votes}` vote(s) (cost `{votes * votes}` credits; `{self.budget - new_cost}` left)."

    def tally(self) -> list[tuple[int, str, int]]:
        """Return options sorted by total quadratic votes descending: [(idx, label, votes)]."""
        totals = [0] * len(self.options)
        for alloc in self._allocations.values():
            for idx, v in alloc.items():
                if 0 <= idx < len(totals):
                    totals[idx] += v
        ranked = [(i, self.options[i], totals[i]) for i in range(len(self.options))]
        ranked.sort(key=lambda x: x[2], reverse=True)
        return ranked


# ── 3.10 Schulze (Beatpath) Condorcet Ranked-Choice Solver ────────────────────

def solve_schulze_beatpath(
    n_candidates: int,
    ballots: Sequence[Sequence[int]],
) -> tuple[list[int], list[list[int]], list[list[int]]]:
    """
    Solve Schulze Condorcet ranked-choice consensus via modified Floyd-Warshall O(m³):
        p[i, j] = max(p[i, j], min(p[i, k], p[k, j]))

    Each ballot is a sequence of candidate indices ordered from most preferred to least preferred.
    Candidates omitted from a ballot are treated as tied in last place.

    Returns (ranked_candidate_indices, pairwise_d, strongest_p).
    """
    m = max(0, int(n_candidates))
    if m == 0:
        return [], [], []

    # 1. Pairwise preference matrix d[i][j] = voters preferring i over j
    d = [[0] * m for _ in range(m)]
    for ballot in ballots:
        rank_pos: dict[int, int] = {}
        for pos, cand in enumerate(ballot):
            if 0 <= cand < m and cand not in rank_pos:
                rank_pos[cand] = pos
        default_rank = len(rank_pos) + 1
        for i in range(m):
            ri = rank_pos.get(i, default_rank)
            for j in range(m):
                if i == j:
                    continue
                rj = rank_pos.get(j, default_rank)
                if ri < rj:
                    d[i][j] += 1

    # 2. Initialize strongest beatpath matrix p[i][j]
    p = [[0] * m for _ in range(m)]
    for i in range(m):
        for j in range(m):
            if i != j and d[i][j] > d[j][i]:
                p[i][j] = d[i][j]

    # 3. Modified Floyd-Warshall O(m³)
    for k in range(m):
        for i in range(m):
            if i == k:
                continue
            pik = p[i][k]
            if pik == 0:
                continue
            for j in range(m):
                if j == i or j == k:
                    continue
                via_k = pik if pik < p[k][j] else p[k][j]
                if via_k > p[i][j]:
                    p[i][j] = via_k

    # 4. Sort candidates by pairwise beatpath wins (tie-break by total beatpath margin)
    wins = [
        sum(1 for j in range(m) if j != i and p[i][j] > p[j][i])
        for i in range(m)
    ]
    margin = [
        sum(p[i][j] - p[j][i] for j in range(m) if j != i)
        for i in range(m)
    ]
    ranking = sorted(range(m), key=lambda i: (wins[i], margin[i]), reverse=True)
    return ranking, d, p


class SchulzePoll:
    """Per-guild Schulze (Beatpath) Condorcet Ranked-Choice Playlist Consensus poll."""

    def __init__(self, options: Sequence[str]) -> None:
        self.options: list[str] = [str(o) for o in options]
        self._ballots: dict[int, list[int]] = {}

    def submit_ballot(self, user_id: int, ranked_indices: Sequence[int]) -> tuple[bool, str]:
        cleaned: list[int] = []
        for idx in ranked_indices:
            if 0 <= idx < len(self.options) and idx not in cleaned:
                cleaned.append(int(idx))
        if not cleaned:
            return False, "Ballot must contain at least one valid option index."
        self._ballots[user_id] = cleaned
        order_str = " > ".join(self.options[i] for i in cleaned)
        return True, f"Recorded ranked ballot: `{order_str}`"

    def results(self) -> list[tuple[int, str, int]]:
        """Return consensus ranking: [(option_idx, label, beatpath_wins)]."""
        ranking, _, p = solve_schulze_beatpath(len(self.options), list(self._ballots.values()))
        m = len(self.options)
        return [
            (
                idx,
                self.options[idx],
                sum(1 for j in range(m) if j != idx and p[idx][j] > p[j][idx]),
            )
            for idx in ranking
        ]


__all__ = [
    "QuadraticVotingPoll",
    "SchulzePoll",
    "solve_schulze_beatpath",
]
