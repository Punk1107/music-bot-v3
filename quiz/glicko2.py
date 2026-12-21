# -*- coding: utf-8 -*-
"""
quiz/glicko2.py — Glicko-2 Skill Rating Engine (3.9) & Blind Music Quiz 2.0 Tournament Engine (3.2).

Pure Python stdlib — exact Mark Glickman Glicko-2 equations + single-elimination bracket
with Byes = 2^⌈log₂ P⌉ − P, Steal Mode (3s secondary buzzer), and Trick Audio Filters.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Optional, Sequence

# ── 3.9 Glicko-2 Skill Rating Engine ──────────────────────────────────────────

GLICKO2_SCALE: float = 173.7178


@dataclass
class Glicko2Player:
    """Glicko-2 rating profile on standard display scale (r=1500, RD=350, σ=0.06)."""

    user_id: int
    rating: float = 1500.0
    rd: float = 350.0
    volatility: float = 0.06
    games_played: int = 0
    wins: int = 0

    @property
    def mu(self) -> float:
        return (self.rating - 1500.0) / GLICKO2_SCALE

    @property
    def phi(self) -> float:
        return self.rd / GLICKO2_SCALE


def _g(phi: float) -> float:
    return 1.0 / math.sqrt(1.0 + (3.0 * phi * phi) / (math.pi * math.pi))


def _expected(mu: float, mu_j: float, phi_j: float) -> float:
    exponent = max(-60.0, min(60.0, -_g(phi_j) * (mu - mu_j)))
    return 1.0 / (1.0 + math.exp(exponent))


def glicko2_update(
    player: Glicko2Player,
    matches: Sequence[tuple[Glicko2Player, float]],
    *,
    tau: float = 0.5,
    epsilon: float = 1e-6,
) -> Glicko2Player:
    """
    Mark Glickman's Glicko-2 Bayesian rating update:
        φ' = 1 / √(1 / φ*² + 1 / v)
        μ' = μ + φ'² · Σ_j g(φ_j) · (s_j - E(μ, μ_j, φ_j))

    `matches` is a sequence of (opponent_player, score) where score ∈ {1.0 win, 0.5 draw, 0.0 loss}.
    Returns a new updated Glicko2Player.
    """
    mu = player.mu
    phi = player.phi
    sigma = max(1e-4, player.volatility)
    tau = max(1e-6, float(tau))

    if not matches:
        # Step 6 only: rating deviation increases slightly during inactivity
        phi_star = math.sqrt(phi * phi + sigma * sigma)
        return Glicko2Player(
            user_id=player.user_id,
            rating=player.rating,
            rd=round(min(350.0, phi_star * GLICKO2_SCALE), 2),
            volatility=sigma,
            games_played=player.games_played,
            wins=player.wins,
        )

    # Step 3: Estimated variance v and Step 4: delta
    v_inv = 0.0
    delta_sum = 0.0
    for opp, s_j in matches:
        g_j = _g(opp.phi)
        e_j = _expected(mu, opp.mu, opp.phi)
        v_inv += (g_j * g_j) * e_j * (1.0 - e_j)
        delta_sum += g_j * (s_j - e_j)

    v = 1.0 / max(1e-12, v_inv)
    delta = v * delta_sum

    # Step 5: Illinois algorithm for new volatility σ'
    a = math.log(sigma * sigma)
    phi2 = phi * phi

    def _f(x: float) -> float:
        ex = math.exp(x)
        num = ex * (delta * delta - phi2 - v - ex)
        den = 2.0 * ((phi2 + v + ex) ** 2)
        return (num / den) - ((x - a) / (tau * tau))

    A = a
    if delta * delta > phi2 + v:
        B = math.log(delta * delta - phi2 - v)
    else:
        k = 1
        while _f(a - k * tau) < 0 and k < 50:
            k += 1
        B = a - k * tau

    fA = _f(A)
    fB = _f(B)
    for _ in range(60):
        if abs(B - A) <= epsilon:
            break
        C = A + (A - B) * fA / (fB - fA) if abs(fB - fA) > 1e-15 else 0.5 * (A + B)
        fC = _f(C)
        if fC * fB <= 0:
            A = B
            fA = fB
        else:
            fA *= 0.5
        B = C
        fB = fC

    sigma_prime = max(1e-4, min(0.5, math.exp(A / 2.0)))

    # Step 6 & 7: Updated φ' and μ'
    phi_star = math.sqrt(phi2 + sigma_prime * sigma_prime)
    phi_prime = 1.0 / math.sqrt((1.0 / (phi_star * phi_star)) + (1.0 / v))
    mu_prime = mu + (phi_prime * phi_prime) * delta_sum

    new_wins = player.wins + sum(1 for _, s in matches if s >= 0.99)
    return Glicko2Player(
        user_id=player.user_id,
        rating=round(1500.0 + GLICKO2_SCALE * mu_prime, 2),
        rd=round(max(30.0, min(350.0, phi_prime * GLICKO2_SCALE)), 2),
        volatility=round(sigma_prime, 6),
        games_played=player.games_played + len(matches),
        wins=new_wins,
    )


class Glicko2Registry:
    """Per-guild Glicko-2 rating store for Blind Music Quiz (bounded to max_players)."""

    def __init__(self, max_players: int = 1000) -> None:
        self._max_players = max(32, int(max_players))
        self._players: dict[int, Glicko2Player] = {}

    def peek(self, user_id: int) -> Glicko2Player:
        """Read-only lookup without inserting a 0-game phantom player into the registry."""
        return self._players.get(user_id) or Glicko2Player(user_id=user_id)

    def get(self, user_id: int) -> Glicko2Player:
        if user_id not in self._players:
            if len(self._players) >= self._max_players:
                self._players.pop(next(iter(self._players)), None)
            self._players[user_id] = Glicko2Player(user_id=user_id)
        return self._players[user_id]

    def record_match(self, winner_id: int, loser_id: int, *, draw: bool = False) -> tuple[Glicko2Player, Glicko2Player]:
        p_w = self.get(winner_id)
        p_l = self.get(loser_id)
        s_w, s_l = (0.5, 0.5) if draw else (1.0, 0.0)
        new_w = glicko2_update(p_w, [(p_l, s_w)])
        new_l = glicko2_update(p_l, [(p_w, s_l)])
        self._players[winner_id] = new_w
        self._players[loser_id] = new_l
        return new_w, new_l

    def leaderboard(self, limit: int = 10) -> list[Glicko2Player]:
        rated = [p for p in self._players.values() if p.games_played > 0]
        return sorted(rated, key=lambda p: p.rating, reverse=True)[:limit]


# ── 3.2 Blind Music Quiz 2.0 Tournament Engine, Steal Mode & Trick Filters ───

TRICK_AUDIO_FILTERS: dict[str, str] = {
    "normal":      "",
    "reverse":     "areverse",
    "nightcore15": "asetrate=48000*1.5,aresample=48000",
    "bandpass":    "bandpass=f=1200:width_type=h:width=900",
}


def compute_tournament_byes(num_players: int) -> int:
    """Single-elimination bye count: Byes = 2^⌈log2 P⌉ − P."""
    if num_players <= 1:
        return 0
    bracket_size = 1 << math.ceil(math.log2(num_players))
    return bracket_size - num_players


@dataclass
class TournamentMatch:
    match_id: int
    round_num: int
    player_a: int
    player_b: Optional[int]   # None = BYE (auto-advance player_a)
    winner: Optional[int] = None
    trick_filter: str = "normal"


class QuizTournamentBracket:
    """Single-elimination Blind Music Quiz 2.0 bracket with Steal Mode & Trick Filters."""

    def __init__(self, player_ids: Sequence[int], *, trick_mode: str = "normal") -> None:
        unique = list(dict.fromkeys(int(pid) for pid in player_ids if pid))
        self.players: list[int] = unique
        self.trick_mode: str = trick_mode if trick_mode in TRICK_AUDIO_FILTERS else "normal"
        self.byes: int = compute_tournament_byes(len(unique))
        self.round_num: int = 1
        self.matches: list[TournamentMatch] = []
        self.champion: Optional[int] = None
        # Steal Mode (3-second secondary buzzer window after a wrong primary buzz)
        self._steal_deadline: float = 0.0
        self._steal_excluded_uid: Optional[int] = None
        self._build_initial_round()

    def _build_initial_round(self) -> None:
        if len(self.players) == 1:
            self.champion = self.players[0]
            return
        if not self.players:
            return
        # Top `self.byes` seeds receive a first-round bye; remaining players pair off
        bye_players = self.players[: self.byes]
        playing = self.players[self.byes :]
        mid = 1
        for bp in bye_players:
            self.matches.append(
                TournamentMatch(mid, 1, bp, None, winner=bp, trick_filter=self.trick_mode)
            )
            mid += 1
        for i in range(0, len(playing), 2):
            p_a = playing[i]
            p_b = playing[i + 1] if i + 1 < len(playing) else None
            self.matches.append(
                TournamentMatch(
                    mid, 1, p_a, p_b,
                    winner=(p_a if p_b is None else None),
                    trick_filter=self.trick_mode,
                )
            )
            mid += 1

    def open_steal_window(self, wrong_user_id: int, duration_sec: float = 3.0, now: Optional[float] = None) -> None:
        """Open 3-second Steal Mode buzzer window for opponents after a wrong guess."""
        t_now = time.monotonic() if now is None else now
        self._steal_excluded_uid = int(wrong_user_id)
        self._steal_deadline = t_now + duration_sec

    def can_steal(self, user_id: int, now: Optional[float] = None) -> bool:
        """Return True if `user_id` is eligible to buzz during the 3-second Steal Mode window."""
        t_now = time.monotonic() if now is None else now
        return t_now <= self._steal_deadline and int(user_id) != self._steal_excluded_uid

    def record_match_winner(self, match_id: int, winner_id: int) -> bool:
        if winner_id is None or self.champion is not None:
            return False
        match = next((m for m in self.matches if m.match_id == match_id and m.round_num == self.round_num), None)
        if not match or match.winner is not None or winner_id not in (match.player_a, match.player_b):
            return False
        match.winner = winner_id
        # Advance bracket if all matches in current round are complete
        cur_matches = [m for m in self.matches if m.round_num == self.round_num]
        if all(m.winner is not None for m in cur_matches):
            winners = [m.winner for m in cur_matches if m.winner is not None]
            if len(winners) == 1:
                self.champion = winners[0]
            else:
                self.round_num += 1
                next_mid = max(m.match_id for m in self.matches) + 1
                for i in range(0, len(winners), 2):
                    pa = winners[i]
                    pb = winners[i + 1] if i + 1 < len(winners) else None
                    self.matches.append(
                        TournamentMatch(
                            next_mid, self.round_num, pa, pb,
                            winner=(pa if pb is None else None),
                            trick_filter=self.trick_mode,
                        )
                    )
                    next_mid += 1
        return True


__all__ = [
    "GLICKO2_SCALE",
    "Glicko2Player",
    "Glicko2Registry",
    "QuizTournamentBracket",
    "TRICK_AUDIO_FILTERS",
    "TournamentMatch",
    "compute_tournament_byes",
    "glicko2_update",
]
