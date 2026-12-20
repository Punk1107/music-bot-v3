# -*- coding: utf-8 -*-
"""
core/math_signal.py — Control Theory, Signal Processing, DSP & Time-Series
Forecasting for Gen 6.0 Domain 9 (100% Pure Python stdlib).

Implements 11 Features:
  - 9.1  1D/2D Kalman Filter for Predictive Gateway Latency & Audio Drift Tracking
  - 9.2  Discrete Anti-Windup PID Controller (Bitrate, Concurrency & Gain Steering)
  - 9.14 Full Decorrelated Jitter Exponential Backoff Engine
  - 9.15 Pure-Python Fast Radix-2 Cooley-Tukey FFT & Goertzel Tone Detector
  - 9.16 Sakoe-Chiba Banded Dynamic Time Warping (DTW) Aligner
  - 9.18 Savitzky-Golay Polynomial Signal Smoothing Filter
  - 9.20 Holt-Winters Triple Exponential Smoothing (Traffic & Load Forecaster)
  - 9.27 Projected Gradient Descent Convex Optimizer for Auto-Target EQ Calibration
  - 9.28 Pure-Python PCA (Jacobi Eigen-Decomposition) for Mood Map & 3D Projection
  - 9.29 Windowed-Sinc & Lanczos Resampling Kernel Mathematics
  - 9.30 Minimum-MSE Wiener Spectral Subtraction Denoiser
"""

from __future__ import annotations

import cmath
import math
import random
from typing import Dict, List, Optional, Sequence, Tuple

# ── 9.1 2D Kalman Filter for Predictive Latency & Drift Tracking ─────────────

class KalmanFilter2D:
    """
    Feature 9.1: Optimal minimum-variance 2D state estimator for
    x_k = [latency_k, drift_rate_k]^T:
      F = [[1, dt], [0, 1]],  H = [1, 0]
      x_{k|k-1} = F x_{k-1|k-1},  P_{k|k-1} = F P F^T + Q
      K_k = P_{k|k-1} H^T (H P_{k|k-1} H^T + R)^{-1}
      x_{k|k} = x_{k|k-1} + K_k (z_k - H x_{k|k-1})
    """

    def __init__(
        self,
        initial_value: float = 0.0,
        process_var_q: float = 0.25,
        meas_var_r: float = 4.0,
        dt: float = 1.0,
    ) -> None:
        self.x0: float = float(initial_value)  # latency estimate
        self.x1: float = 0.0                   # drift rate (ms/step)
        self.p00: float = 10.0
        self.p01: float = 0.0
        self.p10: float = 0.0
        self.p11: float = 1.0
        self.q: float = float(process_var_q)
        self.r: float = float(meas_var_r)
        self.dt: float = float(dt)
        self._initialized: bool = False

    def update(self, measurement: float, dt: Optional[float] = None) -> Tuple[float, float]:
        """Ingest scalar measurement z_k; return `(filtered_value, drift_rate)`."""
        z = float(measurement)
        if not self._initialized:
            self.x0 = z
            self.x1 = 0.0
            self._initialized = True
            return (round(self.x0, 4), 0.0)

        h = self.dt if dt is None else float(dt)
        # Predict: x = F * x
        pred_x0 = self.x0 + h * self.x1
        pred_x1 = self.x1

        # Predict covariance: P = F P F^T + Q
        pp00 = self.p00 + h * (self.p10 + self.p01) + (h * h) * self.p11 + self.q
        pp01 = self.p01 + h * self.p11
        pp10 = self.p10 + h * self.p11
        pp11 = self.p11 + self.q * 0.25

        # Innovation & Kalman gain K = P H^T / (H P H^T + R)
        s = pp00 + self.r
        k0 = pp00 / s
        k1 = pp10 / s
        innov = z - pred_x0

        # State update
        self.x0 = pred_x0 + k0 * innov
        self.x1 = pred_x1 + k1 * innov

        # Covariance update: P = (I - K H) P
        self.p00 = (1.0 - k0) * pp00
        self.p01 = (1.0 - k0) * pp01
        self.p10 = pp10 - k1 * pp00
        self.p11 = pp11 - k1 * pp01

        return (round(self.x0, 4), round(self.x1, 4))

    def predict_ahead(self, horizon_steps: float = 5.0) -> float:
        """Predict latency `horizon_steps` into the future using estimated drift rate."""
        return round(self.x0 + float(horizon_steps) * self.x1, 4)


# ── 9.2 Discrete Anti-Windup PID Controller ──────────────────────────────────

class AntiWindupPID:
    """
    Feature 9.2: Closed-loop PID controller with clamped integral anti-windup:
      u(t) = K_p e(t) + K_i * clamp(sum e*dt, I_min, I_max) + K_d (e(t) - e(t-1)) / dt
    """

    def __init__(
        self,
        kp: float = 0.5,
        ki: float = 0.1,
        kd: float = 0.05,
        i_min: float = -50.0,
        i_max: float = 50.0,
        out_min: float = 32.0,
        out_max: float = 128.0,
    ) -> None:
        self.kp = float(kp)
        self.ki = float(ki)
        self.kd = float(kd)
        self.i_min = float(i_min)
        self.i_max = float(i_max)
        self.out_min = float(out_min)
        self.out_max = float(out_max)
        self.integral: float = 0.0
        self._prev_error: Optional[float] = None

    def step(self, setpoint: float, measured: float, dt: float = 1.0) -> float:
        dt = max(1e-6, float(dt))
        err = float(setpoint) - float(measured)
        self.integral = max(self.i_min, min(self.i_max, self.integral + err * dt))
        deriv = 0.0 if self._prev_error is None else ((err - self._prev_error) / dt)
        self._prev_error = err
        raw = self.kp * err + self.ki * self.integral + self.kd * deriv
        return max(self.out_min, min(self.out_max, raw))


# ── 9.14 Full Decorrelated Jitter Exponential Backoff ────────────────────────

def decorrelated_jitter_backoff(
    prev_sleep: float,
    t_base: float = 0.5,
    t_cap: float = 30.0,
    rng: Optional[random.Random] = None,
) -> float:
    """Feature 9.14: sleep_k = min(T_cap, Uniform(T_base, 3 * sleep_{k-1}))."""
    r = rng or random
    hi = max(float(t_base), 3.0 * max(float(t_base), float(prev_sleep)))
    return min(float(t_cap), r.uniform(float(t_base), hi))


# ── 9.15 Pure-Python Radix-2 Cooley-Tukey FFT & Goertzel Tone Detector ───────

def radix2_fft(samples: Sequence[float | complex]) -> List[complex]:
    """Feature 9.15: Iterative bit-reversed O(N log N) Radix-2 Cooley-Tukey FFT."""
    n_raw = len(samples)
    if n_raw == 0:
        return []
    n = 1
    while n < n_raw:
        n <<= 1
    a: List[complex] = [complex(x) for x in samples] + [0j] * (n - n_raw)

    # Bit-reversal permutation
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            a[i], a[j] = a[j], a[i]

    length = 2
    while length <= n:
        ang = -math.tau / float(length)
        w_len = complex(math.cos(ang), math.sin(ang))
        half = length >> 1
        for i in range(0, n, length):
            w = 1 + 0j
            for k in range(half):
                u = a[i + k]
                v = a[i + k + half] * w
                a[i + k] = u + v
                a[i + k + half] = u - v
                w *= w_len
        length <<= 1
    return a


def radix2_ifft(spectrum: Sequence[complex]) -> List[complex]:
    """Inverse Radix-2 FFT via conjugate symmetry."""
    n = len(spectrum)
    if n == 0:
        return []
    conj_in = [z.conjugate() for z in spectrum]
    y = radix2_fft(conj_in)
    return [z.conjugate() / float(n) for z in y]


def goertzel_magnitude(samples: Sequence[float], target_hz: float, sample_rate: float) -> float:
    """
    Feature 9.15: O(N) single-frequency Goertzel recurrence:
      s[n] = x[n] + 2*cos(omega0)*s[n-1] - s[n-2]
    """
    n = len(samples)
    if n == 0 or sample_rate <= 0:
        return 0.0
    omega = math.tau * float(target_hz) / float(sample_rate)
    coeff = 2.0 * math.cos(omega)
    s_prev = 0.0
    s_prev2 = 0.0
    for x in samples:
        s = float(x) + coeff * s_prev - s_prev2
        s_prev2 = s_prev
        s_prev = s
    power = s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2
    return (2.0 / float(n)) * math.sqrt(max(0.0, power))


# ── 9.16 Sakoe-Chiba Banded Dynamic Time Warping (DTW) Aligner ───────────────

def sakoe_chiba_dtw(
    seq_a: Sequence[float],
    seq_b: Sequence[float],
    band_width: int = 8,
) -> Tuple[float, List[Tuple[int, int]]]:
    """
    Feature 9.16: Sakoe-Chiba banded DTW aligning lyric timestamps against vocal
    energy envelopes:
      D(i, j) = |a_i - b_j| + min(D(i-1, j), D(i, j-1), D(i-1, j-1))
    Returns `(min_distance, alignment_path)`.
    """
    n, m = len(seq_a), len(seq_b)
    if n == 0 or m == 0:
        return (0.0, [])
    w = max(abs(n - m), int(band_width))
    inf = float("inf")
    dp = [[inf] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = 0.0

    for i in range(1, n + 1):
        j_lo = max(1, i - w)
        j_hi = min(m, i + w)
        for j in range(j_lo, j_hi + 1):
            cost = abs(float(seq_a[i - 1]) - float(seq_b[j - 1]))
            dp[i][j] = cost + min(dp[i - 1][j], dp[i][j - 1], dp[i - 1][j - 1])

    # Backtrack optimal warping path
    path: List[Tuple[int, int]] = []
    i, j = n, m
    while i > 0 and j > 0:
        path.append((i - 1, j - 1))
        choices = [
            (dp[i - 1][j - 1], i - 1, j - 1),
            (dp[i - 1][j], i - 1, j),
            (dp[i][j - 1], i, j - 1),
        ]
        _, i, j = min(choices, key=lambda c: c[0])
    path.reverse()
    return (round(dp[n][m], 6), path)


# ── 9.18 Savitzky-Golay Polynomial Signal Smoothing Filter ───────────────────

def savitzky_golay_smooth(signal: Sequence[float], window_size: int = 5) -> List[float]:
    """
    Feature 9.18: Exact quadratic/cubic Savitzky-Golay least-squares convolution
    preserving sharp transient peaks (supports window 5 or 7).
    """
    n = len(signal)
    if n < 5:
        return [float(x) for x in signal]
    coeffs: Tuple[float, ...]
    if window_size >= 7 and n >= 7:
        coeffs = (-2.0, 3.0, 6.0, 7.0, 6.0, 3.0, -2.0)
        norm = 21.0
        half = 3
    else:
        coeffs = (-3.0, 12.0, 17.0, 12.0, -3.0)
        norm = 35.0
        half = 2

    out: List[float] = []
    for i in range(n):
        acc = 0.0
        for k, c in enumerate(coeffs):
            idx = max(0, min(n - 1, i + k - half))
            acc += c * float(signal[idx])
        out.append(round(acc / norm, 6))
    return out


# ── 9.20 Holt-Winters Triple Exponential Smoothing (Load Forecaster) ─────────

class HoltWintersForecaster:
    """
    Feature 9.20: Additive Holt-Winters Triple Exponential Smoothing with
    level l_t, trend b_t, and seasonal period m (default m=24 hours):
      l_t = alpha*(y_t - s_{t-m}) + (1-alpha)*(l_{t-1} + b_{t-1})
      y_hat_{t+h} = l_t + h*b_t + s_{t+h-m}
    """

    def __init__(self, season_len: int = 24, alpha: float = 0.3, beta: float = 0.1, gamma: float = 0.2) -> None:
        self.m = max(2, int(season_len))
        self.alpha = float(alpha)
        self.beta = float(beta)
        self.gamma = float(gamma)
        self.level: float = 0.0
        self.trend: float = 0.0
        self.seasonals: List[float] = [0.0] * self.m
        self._fitted: bool = False
        self._n_obs: int = 0

    def fit(self, series: Sequence[float]) -> "HoltWintersForecaster":
        y = [float(v) for v in series]
        self._n_obs = len(y)
        if len(y) < self.m:
            self.level = sum(y) / max(1, len(y))
            self.trend = 0.0
            self.seasonals = [0.0] * self.m
            self._fitted = True
            return self

        first_mean = sum(y[: self.m]) / float(self.m)
        self.level = first_mean
        if len(y) >= 2 * self.m:
            second_mean = sum(y[self.m : 2 * self.m]) / float(self.m)
            self.trend = (second_mean - first_mean) / float(self.m)
        else:
            self.trend = 0.0
        self.seasonals = [y[i] - first_mean for i in range(self.m)]

        for t in range(self.m, len(y)):
            s_idx = t % self.m
            prev_l = self.level
            prev_s = self.seasonals[s_idx]
            self.level = self.alpha * (y[t] - prev_s) + (1.0 - self.alpha) * (self.level + self.trend)
            self.trend = self.beta * (self.level - prev_l) + (1.0 - self.beta) * self.trend
            self.seasonals[s_idx] = self.gamma * (y[t] - self.level) + (1.0 - self.gamma) * prev_s
        self._fitted = True
        return self

    def forecast(self, steps: int = 1) -> List[float]:
        out: List[float] = []
        for h in range(1, max(1, int(steps)) + 1):
            s = self.seasonals[(self._n_obs + h - 1) % self.m]
            out.append(round(self.level + h * self.trend + s, 4))
        return out


# ── 9.27 Projected Gradient Descent Convex Optimizer for Auto-Target EQ ──────

def pgd_eq_calibrate(
    target_db: Sequence[float],
    measured_db: Optional[Sequence[float]] = None,
    *,
    lr: float = 0.25,
    reg_lambda: float = 0.05,
    iterations: int = 80,
    bounds: Tuple[float, float] = (-12.0, 12.0),
) -> List[float]:
    """
    Feature 9.27: Projected Gradient Descent fitting 10-band EQ gains g in [-12, 12]^10:
      g^(t+1) = Pi_{[-12, 12]}(g^(t) - eta * (A^T(A g^(t) - y_delta) + lambda * g^(t)))
    Uses a smooth tridiagonal band-coupling matrix A modeling adjacent biquad overlap.
    """
    k = len(target_db)
    if k == 0:
        return []
    meas = list(measured_db) if measured_db is not None else [0.0] * k
    y_delta = [float(target_db[i]) - float(meas[i]) for i in range(k)]

    # Adjacent biquad spillover coupling matrix A (1.0 diagonal, 0.15 neighbors)
    def _matvec(v: List[float]) -> List[float]:
        res = [0.0] * k
        for i in range(k):
            acc = v[i]
            if i > 0:
                acc += 0.15 * v[i - 1]
            if i + 1 < k:
                acc += 0.15 * v[i + 1]
            res[i] = acc
        return res

    g = [0.0] * k
    lo, hi = bounds
    for _ in range(iterations):
        ag = _matvec(g)
        resid = [ag[i] - y_delta[i] for i in range(k)]
        grad = _matvec(resid)  # A is symmetric
        for i in range(k):
            step = g[i] - lr * (grad[i] + reg_lambda * g[i])
            g[i] = max(lo, min(hi, step))
    return [round(v, 3) for v in g]


# ── 9.28 Pure-Python PCA via Cyclic Jacobi Eigen-Decomposition ───────────────

def pca_jacobi(
    vectors: Sequence[Sequence[float]],
    n_components: int = 2,
    max_sweeps: int = 40,
) -> Tuple[List[List[float]], List[float]]:
    """
    Feature 9.28: Pure-Python PCA computing covariance Sigma = (1/(N-1)) X_c^T X_c
    and solving top eigenvectors via cyclic Jacobi rotations.
    Returns `(projected_points, top_eigenvalues)`.
    """
    n = len(vectors)
    if n == 0:
        return ([], [])
    d = len(vectors[0])
    if d == 0:
        return ([[] for _ in vectors], [])
    k = max(1, min(d, int(n_components)))
    means = [sum(float(row[j]) for row in vectors) / float(n) for j in range(d)]
    xc = [[float(row[j]) - means[j] for j in range(d)] for row in vectors]

    denom = float(max(1, n - 1))
    cov = [[0.0] * d for _ in range(d)]
    for i in range(d):
        for j in range(i, d):
            s = sum(xc[r][i] * xc[r][j] for r in range(n)) / denom
            cov[i][j] = s
            cov[j][i] = s

    # Cyclic Jacobi eigensolver on symmetric matrix `cov`
    v_mat = [[1.0 if i == j else 0.0 for j in range(d)] for i in range(d)]
    for _ in range(max_sweeps):
        max_off = 0.0
        for p in range(d):
            for q in range(p + 1, d):
                apq = cov[p][q]
                if abs(apq) > max_off:
                    max_off = abs(apq)
                if abs(apq) < 1e-12:
                    continue
                tau = (cov[q][q] - cov[p][p]) / (2.0 * apq)
                t = (1.0 / (tau + math.sqrt(1.0 + tau * tau))) if tau >= 0 else (-1.0 / (-tau + math.sqrt(1.0 + tau * tau)))
                c = 1.0 / math.sqrt(1.0 + t * t)
                s = t * c
                app, aqq = cov[p][p], cov[q][q]
                cov[p][p] = app - t * apq
                cov[q][q] = aqq + t * apq
                cov[p][q] = cov[q][p] = 0.0
                for r in range(d):
                    if r != p and r != q:
                        arp, arq = cov[r][p], cov[r][q]
                        cov[r][p] = cov[p][r] = c * arp - s * arq
                        cov[r][q] = cov[q][r] = s * arp + c * arq
                for r in range(d):
                    vrp, vrq = v_mat[r][p], v_mat[r][q]
                    v_mat[r][p] = c * vrp - s * vrq
                    v_mat[r][q] = s * vrp + c * vrq
        if max_off < 1e-10:
            break

    eig_pairs = sorted([(cov[i][i], [v_mat[r][i] for r in range(d)]) for i in range(d)], key=lambda x: x[0], reverse=True)
    top_vals = [round(ep[0], 6) for ep in eig_pairs[:k]]
    top_vecs = [ep[1] for ep in eig_pairs[:k]]

    projected = [
        [round(sum(xc[r][j] * top_vecs[c_idx][j] for j in range(d)), 5) for c_idx in range(k)]
        for r in range(n)
    ]
    return (projected, top_vals)


# ── 9.29 Windowed-Sinc & Lanczos Resampling Kernel Mathematics ───────────────

def _sinc(x: float) -> float:
    if abs(x) < 1e-12:
        return 1.0
    px = math.pi * x
    return math.sin(px) / px


def lanczos_kernel(x: float, a: int = 3) -> float:
    """Feature 9.29: L_a(x) = sinc(x) * sinc(x / a) for |x| < a, else 0."""
    if abs(x) >= a:
        return 0.0
    return _sinc(x) * _sinc(x / float(a))


def lanczos_resample(samples: Sequence[float], target_len: int, a: int = 3) -> List[float]:
    """Alias-free band-limited Lanczos resampling from len(samples) -> target_len."""
    n = len(samples)
    if n == 0 or target_len <= 0:
        return []
    if n == target_len:
        return [float(x) for x in samples]
    ratio = (n - 1) / float(max(1, target_len - 1))
    out: List[float] = []
    for i in range(target_len):
        center = i * ratio
        lo = max(0, int(math.floor(center)) - a + 1)
        hi = min(n - 1, int(math.floor(center)) + a)
        num = 0.0
        den = 0.0
        for k in range(lo, hi + 1):
            w = lanczos_kernel(center - k, a=a)
            num += float(samples[k]) * w
            den += w
        out.append(round(num / den if abs(den) > 1e-12 else 0.0, 6))
    return out


# ── 9.30 Minimum-MSE Wiener Spectral Subtraction Denoiser ────────────────────

def wiener_spectral_denoise(
    signal: Sequence[float],
    noise_profile: Sequence[float],
    *,
    beta: float = 1.5,
    g_min: float = 0.08,
) -> List[float]:
    """
    Feature 9.30: Optimal Wiener frequency-domain spectral subtraction:
      G_W(f) = max(G_min, max(|X(f)|^2 - beta * |N_hat(f)|^2, 0) / |X(f)|^2)
    """
    n_orig = len(signal)
    if n_orig == 0:
        return []
    spec_x = radix2_fft(signal)
    n_fft = len(spec_x)
    noise_padded = list(noise_profile[:n_fft]) + [0.0] * max(0, n_fft - len(noise_profile))
    spec_n = radix2_fft(noise_padded)

    cleaned_spec: List[complex] = []
    for xk, nk in zip(spec_x, spec_n):
        px = (xk.real * xk.real) + (xk.imag * xk.imag)
        pn = (nk.real * nk.real) + (nk.imag * nk.imag)
        if px <= 1e-12:
            g = g_min
        else:
            g = max(g_min, max(px - beta * pn, 0.0) / px)
        cleaned_spec.append(xk * g)

    time_out = radix2_ifft(cleaned_spec)
    return [round(z.real, 6) for z in time_out[:n_orig]]
