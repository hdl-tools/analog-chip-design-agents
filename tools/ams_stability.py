#!/usr/bin/env python3
"""Bidirectional loop-gain (Tian's method) & stability metric extractor.

Implements Tian, Visvanathan, Hantgan, and Kundert (IEEE Circuits & Devices,
Jan 2001):

    T(s) = 1 / (vy1 + iy2 - 2 * (vy1 * iy2 - vy2 * iy1)) - 1

where the bidirectional probe breaks a feedback loop between nodes ``x`` and
``y`` with ``v(y) - v(x) = Vi`` and ``i_into(y) - i_outof(x) = Ii``:
  - Run 1 (voltage injection, Vi=1, Ii=0): ``vy1 = v(y)``, ``iy1 = i_into(y)``
  - Run 2 (current injection, Vi=0, Ii=1): ``vy2 = v(y)``, ``iy2 = i_into(y)``

This formula is exact for bidirectional feedback loops (including Miller
capacitance and resistive feedback) and invariant to probe orientation.

Usage:
  python3 tools/ams_stability.py emit-subckt
  python3 tools/ams_stability.py analyze tian_trace.json
  python3 tools/ams_stability.py analyze --v-wrdata tian_v.txt --i-wrdata tian_i.txt
"""

from __future__ import annotations

import argparse
import cmath
import json
import math
import sys
from pathlib import Path
from typing import Iterable, Sequence

TIAN_SUBCKT = """\
* Bidirectional Tian loop-gain probe (Tian et al., IEEE C&D 2001)
* Insert in series inside the feedback loop (e.g., Xprobe amp_out fb_in tian_probe).
* At DC, Vi=0V, Vy=0V, Ii=0A so the closed-loop operating point is undisturbed.
* Run 1 (voltage injection): alter @v.xprobe.vi[acmag] = 1, @i.xprobe.ii[acmag] = 0
* Run 2 (current injection): alter @v.xprobe.vi[acmag] = 0, @i.xprobe.ii[acmag] = 1
* Record v(y) and i(v.xprobe.vy) for both AC sweeps.
.param tian_v=1 tian_i=0
.subckt tian_probe x y
Vi y_int x dc 0 ac {tian_v}
Vy y_int y dc 0
Ii 0 y_int dc 0 ac {tian_i}
.ends tian_probe
"""


def tian_loop_gain(vy1: complex, iy1: complex, vy2: complex, iy2: complex) -> complex:
    """Compute exact bidirectional return ratio T from two Tian AC injections."""
    det = vy1 * iy2 - vy2 * iy1
    denom = vy1 + iy2 - 2.0 * det
    if abs(denom) < 1e-30:
        return complex(float("inf"), 0.0)
    return (1.0 / denom) - 1.0


def _unwrap_deg(phases_rad: Sequence[float]) -> list[float]:
    if not phases_rad:
        return []
    out = [phases_rad[0]]
    for phi in phases_rad[1:]:
        prev = out[-1]
        delta = phi - prev
        while delta > math.pi:
            delta -= 2.0 * math.pi
        while delta < -math.pi:
            delta += 2.0 * math.pi
        out.append(prev + delta)
    return [math.degrees(x) for x in out]


def _interp_log_f(f0: float, f1: float, y0: float, y1: float, target: float) -> tuple[float, float]:
    """Interpolate crossing frequency (log-f) and fraction t in [0, 1]."""
    dy = y1 - y0
    t = 0.0 if abs(dy) < 1e-30 else (target - y0) / dy
    t = max(0.0, min(1.0, t))
    if f0 > 0 and f1 > 0:
        f_cross = 10.0 ** (math.log10(f0) + t * (math.log10(f1) - math.log10(f0)))
    else:
        f_cross = f0 + t * (f1 - f0)
    return f_cross, t


def extract_stability_metrics(
    freqs_hz: Sequence[float],
    loop_gain: Sequence[complex],
    *,
    sign: str = "positive",
) -> dict:
    """Extract DC gain, UGF, phase margin, gain margin, and stability flags.

    Args:
        freqs_hz: Monotonically increasing frequency vector in Hz.
        loop_gain: Complex loop gain T(jw) where closed-loop denominator is 1 + T
            (when sign="positive", matching Tian's formula) or 1 - L (sign="negative").
        sign: "positive" for T (DC phase ~ 0 deg for negative feedback) or
            "negative" for L = -T (negated internally before analysis).
    """
    if len(freqs_hz) != len(loop_gain) or len(freqs_hz) < 2:
        raise ValueError("freqs_hz and loop_gain must have the same length >= 2")

    t_vec = [(-z if sign == "negative" else z) for z in loop_gain]
    mag_db = [20.0 * math.log10(max(abs(z), 1e-30)) for z in t_vec]
    phase_deg = _unwrap_deg([cmath.phase(z) for z in t_vec])

    dc_gain_db = mag_db[0]
    dc_phase_deg = phase_deg[0]
    # Negative feedback has Re(T(0)) > 0 (|angle| < 90 deg) when |T(0)| > 1
    positive_feedback_at_dc = bool(dc_gain_db > 0.0 and abs(dc_phase_deg) > 90.0)

    # Find all unity-gain crossings (0 dB)
    ugf_crossings = []
    for i in range(len(freqs_hz) - 1):
        m0, m1 = mag_db[i], mag_db[i + 1]
        if (m0 >= 0.0 and m1 < 0.0) or (m0 < 0.0 and m1 >= 0.0):
            f_c, t = _interp_log_f(freqs_hz[i], freqs_hz[i + 1], m0, m1, 0.0)
            p_c = phase_deg[i] + t * (phase_deg[i + 1] - phase_deg[i])
            # Distance to +/-180 deg instability boundary (negative if unwrapped phase exceeds +/-180 deg)
            pm_c = 180.0 - abs(p_c)
            ugf_crossings.append({
                "freq_hz": f_c,
                "phase_deg": p_c,
                "pm_deg": pm_c,
                "direction": "falling" if m0 >= 0.0 else "rising",
            })

    # Find phase crossings at any odd multiple of 180 deg: (2*k + 1) * 180
    gm_crossings = []
    for i in range(len(freqs_hz) - 1):
        p0, p1 = phase_deg[i], phase_deg[i + 1]
        lo_p, hi_p = (p0, p1) if p0 <= p1 else (p1, p0)
        k_start = math.ceil((lo_p / 180.0 - 1.0) / 2.0)
        k_end = math.floor((hi_p / 180.0 - 1.0) / 2.0)
        for k in range(k_start, k_end + 1):
            target = (2 * k + 1) * 180.0
            if (p0 >= target and p1 < target) or (p0 <= target and p1 > target):
                f_c, t = _interp_log_f(freqs_hz[i], freqs_hz[i + 1], p0, p1, target)
                g_c = mag_db[i] + t * (mag_db[i + 1] - mag_db[i])
                gm_crossings.append({
                    "freq_hz": f_c,
                    "phase_deg": target,
                    "gm_db": -g_c,
                })

    if ugf_crossings:
        # Worst-case PM across all unity-gain crossings; primary UGF is the highest falling crossing
        worst_pm_entry = min(ugf_crossings, key=lambda c: c["pm_deg"])
        falling = [c for c in ugf_crossings if c["direction"] == "falling"]
        primary_ugf = falling[-1]["freq_hz"] if falling else ugf_crossings[-1]["freq_hz"]
        pm_deg = worst_pm_entry["pm_deg"]
    else:
        primary_ugf = None
        pm_deg = None

    if gm_crossings:
        worst_gm_entry = min(gm_crossings, key=lambda c: c["gm_db"])
        gm_db = worst_gm_entry["gm_db"]
        gm_freq_hz = worst_gm_entry["freq_hz"]
    else:
        gm_db = None
        gm_freq_hz = None

    # A sweep that stays >= 0 dB across the entire band never reached UGF and cannot prove stability
    sweep_reached_ugf = bool(ugf_crossings or max(mag_db) < 0.0)
    stable = (
        sweep_reached_ugf
        and not positive_feedback_at_dc
        and (pm_deg is None or pm_deg > 0.0)
        and (gm_db is None or gm_db > 0.0)
    )

    return {
        "dc_gain_db": round(dc_gain_db, 4),
        "dc_phase_deg": round(dc_phase_deg, 4),
        "ugf_hz": primary_ugf,
        "pm_deg": round(pm_deg, 4) if pm_deg is not None else None,
        "gm_db": round(gm_db, 4) if gm_db is not None else None,
        "gm_freq_hz": gm_freq_hz,
        "positive_feedback_at_dc": positive_feedback_at_dc,
        "sweep_reached_ugf": sweep_reached_ugf,
        "stable": stable,
        "ugf_crossings": ugf_crossings,
        "gm_crossings": gm_crossings,
    }


def _to_complex(val) -> complex:
    if isinstance(val, (list, tuple)) and len(val) == 2:
        return complex(float(val[0]), float(val[1]))
    if isinstance(val, dict):
        return complex(float(val["re"]), float(val["im"]))
    return complex(val)


def parse_ngspice_tian_wrdata(v_path: Path, i_path: Path) -> tuple[list[float], list[complex]]:
    """Parse two ngspice ``wrdata`` files (voltage-injection and current-injection).

    Expected ngspice command for each injection:
        wrdata tian_v.txt v(fb_in) i(v.xprobe.vy)
    ngspice writes 6 columns per row for 2 complex vectors:
        freq  re(vy)  im(vy)  freq  re(iy)  im(iy)
    Also accepts compact 5-column rows: ``freq re(vy) im(vy) re(iy) im(iy)``.
    """
    def _read(path: Path) -> list[tuple[float, complex, complex]]:
        rows: list[tuple[float, complex, complex]] = []
        for raw in path.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith(("*", "#", ";")):
                continue
            parts = line.split()
            try:
                nums = [float(x) for x in parts]
            except ValueError:
                continue
            if len(nums) >= 6:
                rows.append((nums[0], complex(nums[1], nums[2]), complex(nums[4], nums[5])))
            elif len(nums) == 5:
                rows.append((nums[0], complex(nums[1], nums[2]), complex(nums[3], nums[4])))
        return rows

    v_rows = _read(v_path)
    i_rows = _read(i_path)
    if not v_rows or len(v_rows) != len(i_rows):
        raise ValueError(
            f"mismatched or empty wrdata files: v_rows={len(v_rows)}, i_rows={len(i_rows)}"
        )

    freqs: list[float] = []
    loop_t: list[complex] = []
    for (fv, vy1, iy1), (fi, vy2, iy2) in zip(v_rows, i_rows):
        if abs(fv - fi) > max(1e-6, 1e-4 * max(abs(fv), abs(fi))):
            raise ValueError(f"frequency grid mismatch between wrdata files: {fv} vs {fi}")
        freqs.append(fv)
        loop_t.append(tian_loop_gain(vy1, iy1, vy2, iy2))
    return freqs, loop_t


def _load_json_trace(path: Path) -> tuple[list[float], list[complex]]:
    data = json.loads(path.read_text())
    if not isinstance(data, list) or len(data) < 2:
        raise ValueError("JSON trace must be a list of >= 2 frequency records")
    freqs: list[float] = []
    loop_t: list[complex] = []
    for row in data:
        freqs.append(float(row["freq_hz"]))
        if "t" in row:
            loop_t.append(_to_complex(row["t"]))
        else:
            loop_t.append(
                tian_loop_gain(
                    _to_complex(row["vy1"]),
                    _to_complex(row["iy1"]),
                    _to_complex(row["vy2"]),
                    _to_complex(row["iy2"]),
                )
            )
    return freqs, loop_t


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Tian bidirectional loop-gain stability analyzer")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("emit-subckt", help="Print ngspice .subckt tian_probe template")

    an = sub.add_parser("analyze", help="Extract DC gain, UGF, PM, GM from Tian trace")
    an.add_argument("trace_json", nargs="?", help="JSON list of {freq_hz, vy1, iy1, vy2, iy2} or {freq_hz, t}")
    an.add_argument("--v-wrdata", type=Path, help="ngspice wrdata file for voltage injection (Vi=1, Ii=0)")
    an.add_argument("--i-wrdata", type=Path, help="ngspice wrdata file for current injection (Vi=0, Ii=1)")
    an.add_argument("--sign", choices=("positive", "negative"), default="positive")

    args = ap.parse_args(argv)
    if args.cmd == "emit-subckt":
        sys.stdout.write(TIAN_SUBCKT)
        return 0

    if args.v_wrdata and args.i_wrdata:
        freqs, loop_t = parse_ngspice_tian_wrdata(args.v_wrdata, args.i_wrdata)
    elif args.trace_json:
        freqs, loop_t = _load_json_trace(Path(args.trace_json))
    else:
        ap.error("provide either trace_json or both --v-wrdata and --i-wrdata")

    metrics = extract_stability_metrics(freqs, loop_t, sign=args.sign)
    print(json.dumps(metrics, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
