#!/usr/bin/env python3
"""Touchstone .s2p RF S-parameter analyzer.

Checks across every frequency point in a 2-port Touchstone file:
  - Rollett stability factor K and |Delta|
  - Edwards-Sinsky geometric stability factors mu and mu' (single-parameter
    necessary & sufficient unconditional stability test: mu > 1)
  - Passivity via exact minimum eigenvalue of the Hermitian matrix (I - S^H S)
  - Reciprocity error max(|S12 - S21|)
  - Optional spiral-inductor differential/single-ended L, Q(f), peak Q, and SRF

Usage:
  python3 tools/rf_sparam.py path/to/network.s2p [--inductor] [--passivity-tol 1e-6] [--stability-tol 1e-6]
"""

from __future__ import annotations

import argparse
import cmath
import json
import math
from pathlib import Path
from typing import Sequence

_FREQ_MULT = {
    "HZ": 1.0,
    "KHZ": 1e3,
    "MHZ": 1e6,
    "GHZ": 1e9,
}


def _to_complex_pair(a: float, b: float, fmt: str) -> complex:
    if fmt == "RI":
        return complex(a, b)
    if fmt == "MA":
        return cmath.rect(a, math.radians(b))
    if fmt == "DB":
        return cmath.rect(10.0 ** (a / 20.0), math.radians(b))
    raise ValueError(f"unsupported Touchstone format: {fmt}")


def parse_touchstone_s2p(path: Path) -> dict:
    """Parse a Touchstone v1 .s2p S-parameter file (RI/MA/DB, HZ/KHZ/MHZ/GHZ)."""
    freq_mult = 1e9
    param_type = "S"
    fmt = "MA"
    z0 = 50.0
    tokens: list[str] = []

    for raw in Path(path).read_text().splitlines():
        line = raw.split("!", 1)[0].strip()
        if not line:
            continue
        if line.startswith("#"):
            parts = line[1:].upper().split()
            i = 0
            while i < len(parts):
                tok = parts[i]
                if tok in _FREQ_MULT:
                    freq_mult = _FREQ_MULT[tok]
                elif tok in ("S", "Y", "Z", "G", "H"):
                    param_type = tok
                elif tok in ("RI", "MA", "DB"):
                    fmt = tok
                elif tok == "R" and i + 1 < len(parts):
                    z0 = float(parts[i + 1])
                    i += 1
                i += 1
            continue
        tokens.extend(line.split())

    if param_type != "S":
        raise ValueError(f"Touchstone file parameter type '{param_type}' is not S-parameters ('S')")

    if len(tokens) < 9 or len(tokens) % 9 != 0:
        raise ValueError(f"expected multiples of 9 numeric tokens in .s2p, got {len(tokens)}")

    points = []
    for i in range(0, len(tokens), 9):
        vals = [float(x) for x in tokens[i : i + 9]]
        f_hz = vals[0] * freq_mult
        s11 = _to_complex_pair(vals[1], vals[2], fmt)
        s21 = _to_complex_pair(vals[3], vals[4], fmt)
        s12 = _to_complex_pair(vals[5], vals[6], fmt)
        s22 = _to_complex_pair(vals[7], vals[8], fmt)
        points.append((f_hz, s11, s21, s12, s22))

    return {"z0": z0, "format": fmt, "points": points}


def _min_eig_passivity(s11: complex, s21: complex, s12: complex, s22: complex) -> float:
    """Exact minimum eigenvalue of 2x2 Hermitian matrix P = I - S^H S."""
    # (S^H S)_ij = sum_k conj(S_ki) * S_kj
    a11 = abs(s11) ** 2 + abs(s21) ** 2
    a22 = abs(s12) ** 2 + abs(s22) ** 2
    a12 = s11.conjugate() * s12 + s21.conjugate() * s22

    p11 = 1.0 - a11
    p22 = 1.0 - a22
    p12_abs2 = abs(a12) ** 2
    tr = p11 + p22
    disc = max(0.0, (p11 - p22) ** 2 + 4.0 * p12_abs2)
    return 0.5 * (tr - math.sqrt(disc))


def _s_to_y(s11: complex, s21: complex, s12: complex, s22: complex, z0: float) -> tuple[complex, complex, complex, complex]:
    """Convert 2-port S-parameters to Y-parameters: Y = (1/Z0) (I - S)(I + S)^-1."""
    # M = I + S
    m11, m12 = 1.0 + s11, s12
    m21, m22 = s21, 1.0 + s22
    det = m11 * m22 - m12 * m21
    if abs(det) < 1e-30:
        raise ZeroDivisionError("singular (I + S) matrix in S->Y conversion")
    # (I + S)^-1
    inv11, inv12 = m22 / det, -m12 / det
    inv21, inv22 = -m21 / det, m11 / det
    # N = I - S
    n11, n12 = 1.0 - s11, -s12
    n21, n22 = -s21, 1.0 - s22
    y11 = (n11 * inv11 + n12 * inv21) / z0
    y12 = (n11 * inv12 + n12 * inv22) / z0
    y21 = (n21 * inv11 + n22 * inv21) / z0
    y22 = (n21 * inv12 + n22 * inv22) / z0
    return y11, y12, y21, y22


def _signed_div_or_inf(num: float, denom: float) -> float:
    if denom > 1e-30:
        return num / denom
    if num > 1e-12:
        return float("inf")
    if num < -1e-12:
        return float("-inf")
    return 0.0


def analyze_s2p(
    parsed: dict,
    *,
    passivity_tol: float = 1e-6,
    stability_tol: float = 1e-6,
    extract_inductor: bool = False,
) -> dict:
    """Compute stability (K, |Delta|, mu, mu'), passivity, reciprocity, and optional inductor Q/SRF."""
    z0 = float(parsed["z0"])
    points = parsed["points"]
    if not points:
        raise ValueError("empty S-parameter dataset")

    min_k = float("inf")
    min_mu = float("inf")
    min_mu_prime = float("inf")
    max_abs_delta = 0.0
    worst_stab_freq = points[0][0]
    worst_stab_val = float("inf")
    min_pass_eig = float("inf")
    worst_pass_freq = points[0][0]
    max_recip_err = 0.0
    uncond_all = True

    ind_rows = []
    for f_hz, s11, s21, s12, s22 in points:
        delta = s11 * s22 - s12 * s21
        abs_delta = abs(delta)
        s12s21 = abs(s12 * s21)
        num_k = 1.0 - abs(s11) ** 2 - abs(s22) ** 2 + abs_delta ** 2
        k = _signed_div_or_inf(num_k, 2.0 * s12s21)

        num_mu = 1.0 - abs(s11) ** 2
        denom_mu = abs(s22 - delta * s11.conjugate()) + s12s21
        mu = _signed_div_or_inf(num_mu, denom_mu)

        num_mup = 1.0 - abs(s22) ** 2
        denom_mup = abs(s11 - delta * s22.conjugate()) + s12s21
        mu_p = _signed_div_or_inf(num_mup, denom_mup)

        stab_here = min(mu, mu_p)
        if stab_here < worst_stab_val:
            worst_stab_val = stab_here
            worst_stab_freq = f_hz
        min_k = min(min_k, k)
        min_mu = min(min_mu, mu)
        min_mu_prime = min(min_mu_prime, mu_p)
        max_abs_delta = max(max_abs_delta, abs_delta)

        # Necessary & sufficient unconditional stability (including unilateral |S11|,|S22|<=1):
        # K >= 1, |Delta| <= 1, mu >= 1, mu' >= 1, |S11| <= 1, |S22| <= 1 (with Touchstone rounding slack).
        if not (
            k >= 1.0 - stability_tol
            and abs_delta <= 1.0 + stability_tol
            and mu >= 1.0 - stability_tol
            and mu_p >= 1.0 - stability_tol
            and abs(s11) <= 1.0 + stability_tol
            and abs(s22) <= 1.0 + stability_tol
        ):
            uncond_all = False

        eig = _min_eig_passivity(s11, s21, s12, s22)
        if eig < min_pass_eig:
            min_pass_eig = eig
            worst_pass_freq = f_hz

        max_recip_err = max(max_recip_err, abs(s12 - s21))

        if extract_inductor and f_hz > 0.0:
            y11, y12, y21, y22 = _s_to_y(s11, s21, s12, s22, z0)
            # Differential admittance between port 1 and port 2:
            # Z_diff = 1/Y_diff = (Y11 + Y22 + Y12 + Y21) / (Y11*Y22 - Y12*Y21).
            # Guard against 0/0 numerical cancellation on series-dominated 2-ports where
            # Y11 ~ Y22 ~ -Y12 ~ -Y21 and .s2p rounding leaves tiny residual sum_y / det_y.
            det_y = y11 * y22 - y12 * y21
            sum_y = y11 + y22 + y12 + y21
            y_scale = abs(y11) + abs(y22) + abs(y12) + abs(y21)
            if y_scale > 0 and abs(sum_y) > 1e-6 * y_scale and abs(det_y) > 1e-12 * (y_scale ** 2):
                y_diff = det_y / sum_y
            else:
                y_diff = -0.5 * (y12 + y21)
            q_diff = -y_diff.imag / y_diff.real if abs(y_diff.real) > 1e-30 else 0.0
            z_diff = 1.0 / y_diff if abs(y_diff) > 1e-30 else 0j
            l_nh = (z_diff.imag / (2.0 * math.pi * f_hz)) * 1e9
            ind_rows.append((f_hz, y_diff.imag, q_diff, l_nh))

    inductor_summary = None
    if extract_inductor and ind_rows:
        # SRF: first crossing of Im(Y_diff) from negative (inductive) to >= 0 (capacitive)
        srf_ghz = None
        srf_stop_idx = len(ind_rows)
        for i in range(len(ind_rows) - 1):
            f0, im0, _, _ = ind_rows[i]
            f1, im1, _, _ = ind_rows[i + 1]
            if im0 < 0.0 and im1 >= 0.0:
                frac = (-im0) / (im1 - im0) if (im1 - im0) != 0 else 0.0
                srf_ghz = (f0 + frac * (f1 - f0)) / 1e9
                srf_stop_idx = i + 1
                break
        # Peak Q strictly below the first SRF (where inductive, Im(Y_diff) < 0)
        inductive = [r for r in ind_rows[:srf_stop_idx] if r[1] < 0.0]
        if inductive:
            peak_row = max(inductive, key=lambda r: r[2])
            peak_q = peak_row[2]
            peak_q_ghz = peak_row[0] / 1e9
            l_low_nh = inductive[0][3]
        else:
            peak_q = 0.0
            peak_q_ghz = None
            l_low_nh = ind_rows[0][3]
        inductor_summary = {
            "l_low_freq_nh": round(l_low_nh, 4),
            "peak_q": round(peak_q, 4),
            "peak_q_freq_ghz": round(peak_q_ghz, 4) if peak_q_ghz is not None else None,
            "srf_ghz": round(srf_ghz, 4) if srf_ghz is not None else None,
        }

    return {
        "z0_ohm": z0,
        "num_points": len(points),
        "freq_min_hz": points[0][0],
        "freq_max_hz": points[-1][0],
        "min_k": None if math.isinf(min_k) else round(min_k, 6),
        "max_abs_delta": round(max_abs_delta, 6),
        "min_mu": None if math.isinf(min_mu) else round(min_mu, 6),
        "min_mu_prime": None if math.isinf(min_mu_prime) else round(min_mu_prime, 6),
        "worst_stability_freq_hz": worst_stab_freq,
        "unconditionally_stable": uncond_all,
        "min_passivity_eig": round(min_pass_eig, 9),
        "worst_passivity_freq_hz": worst_pass_freq,
        "passive": bool(min_pass_eig >= -passivity_tol),
        "max_reciprocity_err": round(max_recip_err, 9),
        "reciprocal": bool(max_recip_err <= 1e-4),
        "inductor": inductor_summary,
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Touchstone .s2p stability, passivity, and inductor analyzer")
    ap.add_argument("s2p_file", type=Path)
    ap.add_argument("--inductor", action="store_true", help="Also extract differential inductor L, peak Q, and SRF")
    ap.add_argument("--passivity-tol", type=float, default=1e-6)
    ap.add_argument("--stability-tol", type=float, default=1e-6)
    args = ap.parse_args(argv)

    parsed = parse_touchstone_s2p(args.s2p_file)
    report = analyze_s2p(
        parsed,
        passivity_tol=args.passivity_tol,
        stability_tol=args.stability_tol,
        extract_inductor=args.inductor,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
