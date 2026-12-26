#!/usr/bin/env python3
"""IEEE 1241 / IEEE 1658 ADC/DAC analyzer and Monte Carlo yield calculator.

Pure-stdlib implementation providing:
  - ``plan-coherent``: Coherent sampling M/N frequency planner (odd coprime M)
  - ``fft``: Coherent & 4-term Blackman-Harris windowed FFT for SNR, SNDR,
    ENOB, SFDR, and THD (harmonics 2..H with exact Nyquist aliasing)
  - ``inl-dnl``: Endpoint & best-fit INL/DNL, missing codes, and monotonicity
    for DAC code sweeps and ADC ramp/sine histograms
  - ``yield-bounds``: Parametric Gaussian Cpk + empirical quantiles + exact
    Clopper-Pearson binomial lower yield bound & skewness/kurtosis flagging

Usage:
  python3 tools/ams_converter.py plan-coherent --fs 100e6 --n 1024 --fin-target 10e6
  python3 tools/ams_converter.py fft samples.json --fs 100e6 --window bh4
  python3 tools/ams_converter.py inl-dnl dac_codes.json --mode dac
  python3 tools/ams_converter.py yield-bounds mc.json --min 0.5 --max 1.5
"""

from __future__ import annotations

import argparse
import cmath
import json
import math
from pathlib import Path
from typing import Sequence


# ---------------------------------------------------------------------------
# Coherent sampling planner
# ---------------------------------------------------------------------------

def _is_prime(n: int) -> bool:
    if n < 2:
        return False
    if n in (2, 3):
        return True
    if n % 2 == 0 or n % 3 == 0:
        return False
    i = 5
    while i * i <= n:
        if n % i == 0 or n % (i + 2) == 0:
            return False
        i += 6
    return True


def plan_coherent(
    fs: float,
    n: int,
    fin_target: float,
    *,
    prefer_prime: bool = True,
) -> dict:
    """Select an odd coprime integer M in [1, N/2) closest to fin_target * N / fs."""
    if fs <= 0 or n < 8:
        raise ValueError("fs must be > 0 and n >= 8")
    if not (0.0 < fin_target < 0.5 * fs):
        raise ValueError("fin_target must lie strictly in (0, fs/2)")

    m_ideal = fin_target * n / fs
    candidates = [
        m for m in range(1, n // 2)
        if (m % 2 == 1) and math.gcd(m, n) == 1
    ]
    if not candidates:
        raise ValueError(f"no odd coprime M found for N={n}")

    best_any = min(candidates, key=lambda m: abs(m - m_ideal))
    m_chosen = best_any
    if prefer_prime:
        primes = [m for m in candidates if _is_prime(m)]
        if primes:
            best_prime = min(primes, key=lambda m: abs(m - m_ideal))
            # Pick nearest prime if within 5% of target or 4 bins of best_any
            if abs(best_prime - m_ideal) <= max(4.0, 0.05 * m_ideal):
                m_chosen = best_prime

    fin_exact = (m_chosen / n) * fs
    return {
        "fs_hz": fs,
        "n": n,
        "m": m_chosen,
        "fin_exact": fin_exact,
        "f_bin_hz": fs / n,
        "t_stop_s": n / fs,
        "is_prime": _is_prime(m_chosen),
    }


# ---------------------------------------------------------------------------
# FFT & IEEE 1241 dynamic metrics
# ---------------------------------------------------------------------------

def _fft_radix2(x: Sequence[complex]) -> list[complex]:
    n = len(x)
    if n == 1:
        return [complex(x[0])]
    if n & (n - 1) != 0:
        # Fallback DFT for non-power-of-2 lengths
        out = []
        two_pi_n = -2.0 * math.pi / n
        for k in range(n):
            acc = 0j
            for t, val in enumerate(x):
                ang = two_pi_n * k * t
                acc += val * complex(math.cos(ang), math.sin(ang))
            out.append(acc)
        return out

    # Iterative Cooley-Tukey radix-2 FFT
    a = [complex(v) for v in x]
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
        half = length >> 1
        ang = -2.0 * math.pi / length
        wlen = complex(math.cos(ang), math.sin(ang))
        for start in range(0, n, length):
            w = 1.0 + 0.0j
            for k in range(half):
                u = a[start + k]
                v = a[start + k + half] * w
                a[start + k] = u + v
                a[start + k + half] = u - v
                w *= wlen
        length <<= 1
    return a


def _window_weights(n: int, window: str) -> tuple[list[float], int]:
    if window == "rect":
        return [1.0] * n, 0
    if window == "hann":
        w = [0.5 - 0.5 * math.cos(2.0 * math.pi * i / n) for i in range(n)]
        return w, 2
    if window == "bh4":
        # Exact 4-term Blackman-Harris (-92 dB sidelobe); +/-5 bins spans full main lobe at +/-0.5 bin offset
        a0, a1, a2, a3 = 0.35875, 0.48829, 0.14128, 0.01168
        w = [
            a0
            - a1 * math.cos(2.0 * math.pi * i / n)
            + a2 * math.cos(4.0 * math.pi * i / n)
            - a3 * math.cos(6.0 * math.pi * i / n)
            for i in range(n)
        ]
        return w, 5
    raise ValueError(f"unsupported window '{window}' (use rect, hann, or bh4)")


def _fold_bin(raw_bin: int, n: int) -> int:
    b = raw_bin % n
    return b if b <= n // 2 else n - b


def analyze_fft(
    samples: Sequence[float],
    *,
    fs: float,
    full_scale_vpp: float | None = None,
    window: str = "rect",
    harmonics: int = 10,
    signal_bin: int | None = None,
) -> dict:
    """Compute IEEE 1241 dynamic metrics (SNR, SNDR, ENOB, SFDR, THD) via FFT."""
    n = len(samples)
    if n < 16:
        raise ValueError("need at least 16 samples for FFT analysis")
    if fs <= 0:
        raise ValueError("fs must be > 0")

    mean_dc = sum(samples) / n
    w, lobe = _window_weights(n, window)
    w_pow_sum = sum(v * v for v in w)
    xw = [(samples[i] - mean_dc) * w[i] for i in range(n)]
    spec = _fft_radix2(xw)

    half = n // 2
    # One-sided power spectrum: interior bins have conjugate pair (weight 1 each half),
    # Nyquist bin for even N has no conjugate mirror -> half weight relative to interior bins.
    psd = [abs(spec[k]) ** 2 for k in range(half + 1)]
    if n % 2 == 0:
        psd[half] *= 0.5

    dc_bins = set(range(0, min(lobe + 1, half + 1)))

    if signal_bin is None:
        search_bins = [k for k in range(1, half) if k not in dc_bins]
        k_sig = max(search_bins, key=lambda k: psd[k])
    else:
        k_sig = int(signal_bin)
        if not (1 <= k_sig < half) or k_sig in dc_bins:
            raise ValueError(f"signal_bin={k_sig} must lie in [1, {half - 1}] outside DC bins")

    sig_bins = {k for k in range(max(1, k_sig - lobe), min(half, k_sig + lobe) + 1) if k not in dc_bins}
    p_sig = sum(psd[k] for k in sig_bins)
    if p_sig <= 0.0:
        raise ValueError("signal power is zero")

    # Identify folded harmonic bins 2..harmonics (refine center within +/-1 bin only for non-coherent windows)
    harm_bins: set[int] = set()
    harmonic_detail = []
    if window != "rect" and 1 < k_sig < half - 1:
        num = sum(k * psd[k] for k in sig_bins)
        k_sig_est = num / p_sig
    else:
        k_sig_est = float(k_sig)

    for h in range(2, harmonics + 1):
        kh_est = _fold_bin(int(round(h * k_sig_est)), n)
        if kh_est in dc_bins or kh_est in sig_bins:
            continue
        if window == "rect":
            kh = kh_est
        else:
            lo_s = max(1, kh_est - 1)
            hi_s = min(half, kh_est + 1)
            cand = [k for k in range(lo_s, hi_s + 1) if k not in dc_bins and k not in sig_bins]
            if not cand:
                continue
            kh = max(cand, key=lambda k: psd[k])
        span = {
            k for k in range(max(1, kh - lobe), min(half, kh + lobe) + 1)
            if k not in dc_bins and k not in sig_bins
        }
        new_bins = span - harm_bins
        p_h = sum(psd[k] for k in span)
        harm_bins |= new_bins
        harmonic_detail.append({
            "order": h,
            "bin": kh,
            "freq_hz": kh * fs / n,
            "dbc": round(10.0 * math.log10(max(p_h, 1e-30) / p_sig), 3),
        })

    p_harm = sum(psd[k] for k in harm_bins)
    excluded = dc_bins | sig_bins | harm_bins
    noise_bins = [k for k in range(1, half + 1) if k not in excluded]
    p_noise = sum(psd[k] for k in noise_bins)
    p_nd = p_noise + p_harm

    # SFDR: find highest non-DC, non-signal spur peak and integrate its lobe
    spur_candidates = [k for k in range(1, half + 1) if k not in dc_bins and k not in sig_bins]
    if spur_candidates:
        k_spur = max(spur_candidates, key=lambda k: psd[k])
        spur_span = [
            k for k in range(max(1, k_spur - lobe), min(half, k_spur + lobe) + 1)
            if k not in dc_bins and k not in sig_bins
        ]
        p_spur = sum(psd[k] for k in spur_span)
    else:
        k_spur = None
        p_spur = 0.0

    snr_db = 10.0 * math.log10(p_sig / max(p_noise, 1e-30))
    sndr_db = 10.0 * math.log10(p_sig / max(p_nd, 1e-30))
    enob = (sndr_db - 1.76091259) / 6.02059991
    thd_db = 10.0 * math.log10(p_harm / p_sig) if p_harm > 1e-30 else None
    sfdr_db = 10.0 * math.log10(p_sig / max(p_spur, 1e-30)) if p_spur > 0 else float("inf")

    # RMS amplitude via Parseval: one-sided power P_sig = (A_rms^2 / 2) * N * sum(w^2)
    v_rms = math.sqrt(2.0 * p_sig / (n * w_pow_sum))
    fund_dbfs = None
    enob_fs = None
    if full_scale_vpp is not None and full_scale_vpp > 0:
        fs_rms = full_scale_vpp / (2.0 * math.sqrt(2.0))
        fund_dbfs = round(20.0 * math.log10(max(v_rms, 1e-30) / fs_rms), 4)
        # IEEE 1241 full-scale corrected ENOB
        enob_fs = round(enob - fund_dbfs / 6.02059991, 4)

    return {
        "n": n,
        "fs_hz": fs,
        "window": window,
        "fundamental_bin": k_sig,
        "fundamental_hz": k_sig_est * fs / n,
        "fundamental_vrms": v_rms,
        "fundamental_dbfs": fund_dbfs,
        "snr_db": round(snr_db, 4),
        "sndr_db": round(sndr_db, 4),
        "enob": round(enob, 4),
        "enob_fs": enob_fs,
        "thd_db": round(thd_db, 4) if thd_db is not None else None,
        "sfdr_db": None if math.isinf(sfdr_db) else round(sfdr_db, 4),
        "max_spur_bin": k_spur,
        "harmonics": harmonic_detail,
    }


# ---------------------------------------------------------------------------
# Static linearity (DAC code sweep & ADC ramp/sine histogram)
# ---------------------------------------------------------------------------

def _ols_line(xs: Sequence[float], ys: Sequence[float]) -> tuple[float, float]:
    """Exact ordinary least-squares slope and intercept for y ~ slope*x + intercept."""
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx if sxx > 0 else 0.0
    intercept = my - slope * mx
    return slope, intercept


def analyze_dac_linearity(values: Sequence[float]) -> dict:
    """Compute endpoint & best-fit INL/DNL and monotonicity for a DAC transfer curve."""
    n = len(values)
    if n < 4:
        raise ValueError("DAC transfer curve needs at least 4 codes")

    ys = [float(v) for v in values]
    lsb_ep = (ys[-1] - ys[0]) / (n - 1)
    if abs(lsb_ep) < 1e-30:
        raise ValueError("DAC full-scale span is zero")

    sign = 1.0 if lsb_ep > 0 else -1.0
    monotonic = all((ys[k + 1] - ys[k]) * sign >= -1e-15 for k in range(n - 1))

    dnl = [((ys[k + 1] - ys[k]) / lsb_ep) - 1.0 for k in range(n - 1)]
    inl_ep = [(ys[k] - (ys[0] + k * lsb_ep)) / lsb_ep for k in range(n)]

    ks = [float(k) for k in range(n)]
    slope_bf, intercept_bf = _ols_line(ks, ys)
    if abs(slope_bf) < 1e-30:
        raise ValueError("DAC best-fit slope is zero")
    inl_bf = [(ys[k] - (intercept_bf + k * slope_bf)) / slope_bf for k in range(n)]

    return {
        "n_codes": n,
        "lsb_endpoint": lsb_ep,
        "monotonic": monotonic,
        "min_dnl_lsb": round(min(dnl), 6),
        "max_dnl_lsb": round(max(dnl), 6),
        "max_abs_dnl_lsb": round(max(abs(x) for x in dnl), 6),
        "max_abs_inl_endpoint_lsb": round(max(abs(x) for x in inl_ep), 6),
        "max_abs_inl_best_fit_lsb": round(max(abs(x) for x in inl_bf), 6),
    }


def analyze_adc_histogram(counts: Sequence[int], *, stimulus: str = "ramp") -> dict:
    """Compute ADC INL/DNL and missing codes from a ramp or sine histogram."""
    n = len(counts)
    if n < 4:
        raise ValueError("ADC histogram needs at least 4 codes")
    h = [int(c) for c in counts]
    if any(c < 0 for c in h):
        raise ValueError("histogram counts must be non-negative")

    interior = h[1:-1]
    missing_codes = sum(1 for c in interior if c == 0)

    if stimulus == "ramp":
        avg = sum(interior) / len(interior)
        if avg <= 0:
            raise ValueError("interior histogram counts sum to zero")
        # Build all n - 1 transition boundaries T[0]=0 .. T[n-2]=n-2 in normalized LSBs
        transitions = [0.0]
        for c in interior:
            transitions.append(transitions[-1] + (c / avg))
    elif stimulus == "sine":
        total = sum(h)
        if total <= 0:
            raise ValueError("histogram total count is zero")
        # IEEE 1241 cumulative sine histogram -> normalized transition levels T[k] = -cos(pi * C[k] / N)
        cum = 0
        transitions = []
        for k in range(n - 1):
            cum += h[k]
            transitions.append(-math.cos(math.pi * cum / total))
    else:
        raise ValueError(f"unsupported stimulus '{stimulus}' (use ramp or sine)")

    # Code widths W[k] = T[k] - T[k-1] for interior codes k = 1..n-2
    widths = [transitions[k] - transitions[k - 1] for k in range(1, n - 1)]
    lsb_ep = (transitions[-1] - transitions[0]) / (n - 2)
    if lsb_ep <= 0:
        raise ValueError(f"degenerate {stimulus} histogram span")
    dnl = [(w / lsb_ep) - 1.0 for w in widths]
    inl_ep = [
        (transitions[k] - (transitions[0] + k * lsb_ep)) / lsb_ep
        for k in range(len(transitions))
    ]
    ks = [float(k) for k in range(len(transitions))]
    slope_bf, intercept_bf = _ols_line(ks, transitions)
    if abs(slope_bf) < 1e-30:
        raise ValueError(f"degenerate {stimulus} histogram best-fit slope")
    inl_bf = [
        (transitions[k] - (intercept_bf + k * slope_bf)) / slope_bf
        for k in range(len(transitions))
    ]

    return {
        "n_codes": n,
        "stimulus": stimulus,
        "missing_codes": missing_codes,
        "min_dnl_lsb": round(min(dnl), 6),
        "max_dnl_lsb": round(max(dnl), 6),
        "max_abs_dnl_lsb": round(max(abs(x) for x in dnl), 6),
        "max_abs_inl_endpoint_lsb": round(max(abs(x) for x in inl_ep), 6),
        "max_abs_inl_best_fit_lsb": round(max(abs(x) for x in inl_bf), 6),
    }


# ---------------------------------------------------------------------------
# Monte Carlo yield bounds (Gaussian Cpk + exact Clopper-Pearson binomial)
# ---------------------------------------------------------------------------

def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for regularized incomplete beta (Lentz's method)."""
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _reg_inc_beta(x: float, a: float, b: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
        + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _clopper_pearson_lower(k: int, n: int, confidence: float) -> float:
    """One-sided lower Clopper-Pearson binomial confidence bound for pass probability."""
    alpha = 1.0 - confidence
    if k <= 0:
        return 0.0
    if k >= n:
        return alpha ** (1.0 / n)
    # Solve I_p(k, n - k + 1) = alpha for p in (0, 1)
    lo, hi = 0.0, 1.0
    for _ in range(70):
        mid = 0.5 * (lo + hi)
        if _reg_inc_beta(mid, float(k), float(n - k + 1)) < alpha:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _norm_ppf(p: float) -> float:
    """Acklam's rational approximation to the inverse standard normal CDF."""
    if p <= 0.0:
        return float("-inf")
    if p >= 1.0:
        return float("inf")
    a = (
        -3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
        1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
        6.680131188771972e01, -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
        -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00,
        3.754408661907416e00,
    )
    p_low = 0.02425
    p_high = 1.0 - p_low
    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q) + 1.0
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
            (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r) + 1.0
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q) + 1.0
    )


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def analyze_yield_bounds(
    samples: Sequence[float],
    *,
    spec_min: float | None = None,
    spec_max: float | None = None,
    confidence: float = 0.95,
    target_sigma: float = 3.0,
) -> dict:
    """Evaluate Monte Carlo samples with Gaussian Cpk, quantiles, and Clopper-Pearson lower bound."""
    vals = [float(x) for x in samples]
    n = len(vals)
    if n < 2:
        raise ValueError("need at least 2 Monte Carlo samples")
    if not (0.0 < confidence < 1.0):
        raise ValueError(f"confidence must lie strictly in (0, 1), got {confidence}")

    mean = sum(vals) / n
    var = sum((x - mean) ** 2 for x in vals) / (n - 1)
    std = math.sqrt(var)

    if std > 1e-30:
        m3 = sum(((x - mean) / std) ** 3 for x in vals) / n
        m4 = sum(((x - mean) / std) ** 4 for x in vals) / n
        skew = m3
        excess_kurtosis = m4 - 3.0
    else:
        skew = 0.0
        excess_kurtosis = 0.0

    non_gaussian = bool(abs(skew) > 0.75 or abs(excess_kurtosis) > 1.5)

    def _passes(x: float) -> bool:
        if spec_min is not None and x < spec_min:
            return False
        if spec_max is not None and x > spec_max:
            return False
        return True

    n_pass = sum(1 for x in vals if _passes(x))
    n_fail = n - n_pass
    pass_rate = n_pass / n
    cp_low = _clopper_pearson_lower(n_pass, n, confidence)
    eq_sigma_low = _norm_ppf(cp_low) if 0.0 < cp_low < 1.0 else (float("-inf") if cp_low <= 0 else float("inf"))

    cpk_terms = []
    if std > 1e-30:
        if spec_min is not None:
            cpk_terms.append((mean - spec_min) / (3.0 * std))
        if spec_max is not None:
            cpk_terms.append((spec_max - mean) / (3.0 * std))
    cpk = min(cpk_terms) if cpk_terms else None

    svals = sorted(vals)
    return {
        "n": n,
        "n_pass": n_pass,
        "n_fail": n_fail,
        "pass_rate": round(pass_rate, 6),
        "confidence": confidence,
        "clopper_pearson_lower": round(cp_low, 6),
        "equivalent_sigma_lower": None if math.isinf(eq_sigma_low) else round(eq_sigma_low, 4),
        "mean": round(mean, 6),
        "std": round(std, 6),
        "skewness": round(skew, 4),
        "excess_kurtosis": round(excess_kurtosis, 4),
        "non_gaussian_warning": non_gaussian,
        "gaussian_cpk": round(cpk, 4) if cpk is not None else None,
        "gaussian_minus_ksigma": round(mean - target_sigma * std, 6),
        "gaussian_plus_ksigma": round(mean + target_sigma * std, 6),
        "quantiles": {
            "min": svals[0],
            "p01": round(_quantile(svals, 0.01), 6),
            "p05": round(_quantile(svals, 0.05), 6),
            "p50": round(_quantile(svals, 0.50), 6),
            "p95": round(_quantile(svals, 0.95), 6),
            "p99": round(_quantile(svals, 0.99), 6),
            "max": svals[-1],
        },
    }


def _load_numbers(path: Path) -> list[float]:
    text = path.read_text().strip()
    if text.startswith("["):
        return [float(x) for x in json.loads(text)]
    vals = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        vals.append(float(s.split(",")[0].split()[0]))
    return vals


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="IEEE 1241/1658 ADC/DAC & MC yield analyzer")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_plan = sub.add_parser("plan-coherent", help="Plan odd coprime M for coherent FFT")
    p_plan.add_argument("--fs", type=float, required=True)
    p_plan.add_argument("--n", type=int, required=True)
    p_plan.add_argument("--fin-target", type=float, required=True)
    p_plan.add_argument("--no-prefer-prime", action="store_true")

    p_fft = sub.add_parser("fft", help="Compute SNR/SNDR/ENOB/SFDR/THD")
    p_fft.add_argument("samples", type=Path)
    p_fft.add_argument("--fs", type=float, required=True)
    p_fft.add_argument("--full-scale-vpp", type=float, default=None)
    p_fft.add_argument("--window", choices=("rect", "hann", "bh4"), default="rect")
    p_fft.add_argument("--harmonics", type=int, default=10)
    p_fft.add_argument("--signal-bin", type=int, default=None)

    p_lin = sub.add_parser("inl-dnl", help="Compute DAC or ADC histogram INL/DNL")
    p_lin.add_argument("data", type=Path)
    p_lin.add_argument("--mode", choices=("dac", "adc-ramp", "adc-sine"), required=True)

    p_mc = sub.add_parser("yield-bounds", help="Compute Gaussian Cpk & Clopper-Pearson yield bounds")
    p_mc.add_argument("samples", type=Path)
    p_mc.add_argument("--min", dest="spec_min", type=float, default=None)
    p_mc.add_argument("--max", dest="spec_max", type=float, default=None)
    p_mc.add_argument("--confidence", type=float, default=0.95)
    p_mc.add_argument("--target-sigma", type=float, default=3.0)

    args = ap.parse_args(argv)
    if args.cmd == "plan-coherent":
        out = plan_coherent(args.fs, args.n, args.fin_target, prefer_prime=not args.no_prefer_prime)
    elif args.cmd == "fft":
        out = analyze_fft(
            _load_numbers(args.samples),
            fs=args.fs,
            full_scale_vpp=args.full_scale_vpp,
            window=args.window,
            harmonics=args.harmonics,
            signal_bin=args.signal_bin,
        )
    elif args.cmd == "inl-dnl":
        nums = _load_numbers(args.data)
        if args.mode == "dac":
            out = analyze_dac_linearity(nums)
        else:
            stim = "ramp" if args.mode == "adc-ramp" else "sine"
            out = analyze_adc_histogram([int(round(x)) for x in nums], stimulus=stim)
    else:
        out = analyze_yield_bounds(
            _load_numbers(args.samples),
            spec_min=args.spec_min,
            spec_max=args.spec_max,
            confidence=args.confidence,
            target_sigma=args.target_sigma,
        )

    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
