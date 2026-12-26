#!/usr/bin/env python3
"""gm/Id lookup-table (LUT) sizing and Pelgrom mismatch calculator.

Supports:
  - Loading pre-characterized MOSFET gm/Id tables from CSV (multiple lengths L)
  - Piecewise-linear / bilinear interpolation to size W from target gm/Id and Id or gm
  - Pelgrom differential-pair offset area (W*L) sizing and current-mirror mismatch check
  - Emitting a canonical ngspice DC-sweep characterization deck template

Usage:
  python3 tools/gmid_lut.py size nmos_lut.csv --l-um 0.18 --gm-id 12.5 --id-ua 65
  python3 tools/gmid_lut.py pelgrom-diffpair --a-vt 5.0 --a-beta 2.0 --gm-id 10 --max-offset-mv 3.0
  python3 tools/gmid_lut.py pelgrom-mirror --a-vt 5.0 --a-beta 2.0 --gm-id 10 --w-um 10 --l-um 2.5
  python3 tools/gmid_lut.py emit-deck --model nfet_01v8 --vdd 1.8
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path
from typing import Sequence


def load_lut_csv(path: Path) -> dict[float, list[dict[str, float]]]:
    """Load a gm/Id LUT CSV grouped by channel length L_um and sorted by gm_id."""
    by_l: dict[float, list[dict[str, float]]] = {}
    with Path(path).open(newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            l_um = float(row["L_um"])
            entry = {
                "gm_id": float(row["gm_id"]),
                "id_w_uA_um": float(row["id_w_uA_um"]),
                "gm_gds": float(row["gm_gds"]),
                "ft_ghz": float(row["ft_ghz"]),
                "vdsat_mv": float(row.get("vdsat_mv", 0.0) or 0.0),
            }
            by_l.setdefault(l_um, []).append(entry)

    if not by_l:
        raise ValueError(f"empty gm/Id LUT: {path}")

    for l_um in by_l:
        by_l[l_um].sort(key=lambda r: r["gm_id"])
    return by_l


def _interp_1d(rows: Sequence[dict[str, float]], target_gm_id: float) -> dict[str, float]:
    xs = [r["gm_id"] for r in rows]
    if target_gm_id < xs[0] - 1e-9 or target_gm_id > xs[-1] + 1e-9:
        raise ValueError(
            f"target gm/Id={target_gm_id} outside tabulated range [{xs[0]}, {xs[-1]}]"
        )
    x = max(xs[0], min(xs[-1], target_gm_id))
    for i in range(len(rows) - 1):
        if rows[i]["gm_id"] <= x <= rows[i + 1]["gm_id"]:
            x0, x1 = rows[i]["gm_id"], rows[i + 1]["gm_id"]
            t = 0.0 if abs(x1 - x0) < 1e-30 else (x - x0) / (x1 - x0)
            return {
                k: rows[i][k] + t * (rows[i + 1][k] - rows[i][k])
                for k in ("id_w_uA_um", "gm_gds", "ft_ghz", "vdsat_mv")
            }
    return {k: rows[-1][k] for k in ("id_w_uA_um", "gm_gds", "ft_ghz", "vdsat_mv")}


def size_device(
    lut: dict[float, list[dict[str, float]]],
    *,
    l_um: float,
    target_gm_id: float,
    target_id_ua: float | None = None,
    target_gm_ms: float | None = None,
) -> dict:
    """Interpolate LUT at (l_um, target_gm_id) and compute W_um from target Id or gm."""
    if (target_id_ua is None) == (target_gm_ms is None):
        raise ValueError("specify exactly one of target_id_ua or target_gm_ms")
    if target_gm_id <= 0:
        raise ValueError("target_gm_id must be > 0")

    lengths = sorted(lut.keys())
    if l_um < lengths[0] - 1e-9 or l_um > lengths[-1] + 1e-9:
        raise ValueError(f"L_um={l_um} outside tabulated lengths [{lengths[0]}, {lengths[-1]}]")

    # Exact match or bilinear interpolation across neighboring lengths
    exact = next((lv for lv in lengths if abs(lv - l_um) < 1e-9), None)
    if exact is not None:
        props = _interp_1d(lut[exact], target_gm_id)
    else:
        lo_l = max(lv for lv in lengths if lv < l_um)
        hi_l = min(lv for lv in lengths if lv > l_um)
        p_lo = _interp_1d(lut[lo_l], target_gm_id)
        p_hi = _interp_1d(lut[hi_l], target_gm_id)
        t = (l_um - lo_l) / (hi_l - lo_l)
        props = {k: p_lo[k] + t * (p_hi[k] - p_lo[k]) for k in p_lo}

    if target_id_ua is not None:
        id_ua = float(target_id_ua)
        if id_ua <= 0:
            raise ValueError("target_id_ua must be > 0")
        gm_ms = (target_gm_id * id_ua) / 1000.0
    else:
        gm_ms = float(target_gm_ms)
        if gm_ms <= 0:
            raise ValueError("target_gm_ms must be > 0")
        id_ua = (gm_ms * 1000.0) / target_gm_id

    id_w = props["id_w_uA_um"]
    if id_w <= 0:
        raise ValueError("interpolated id/W is non-positive")
    w_um = id_ua / id_w

    return {
        "l_um": l_um,
        "gm_id": target_gm_id,
        "id_ua": round(id_ua, 6),
        "gm_ms": round(gm_ms, 6),
        "id_w_ua_per_um": round(id_w, 6),
        "w_um": round(w_um, 6),
        "gm_gds": round(props["gm_gds"], 4),
        "ft_ghz": round(props["ft_ghz"], 4),
        "vdsat_mv": round(props["vdsat_mv"], 4),
    }


def pelgrom_diffpair_area(
    *,
    a_vt_mv_um: float,
    a_beta_pct_um: float,
    gm_id: float,
    max_offset_mv: float,
    k_sigma: float = 3.0,
) -> dict:
    """Minimum gate area W*L (um^2) for a matched differential pair to meet offset spec.

    sigma_Vos = sqrt(A_VT^2 + ((1000 / (gm/Id)) * (A_beta% / 100))^2) / sqrt(W * L)
    """
    if gm_id <= 0 or max_offset_mv <= 0 or k_sigma <= 0:
        raise ValueError("gm_id, max_offset_mv, and k_sigma must be > 0")
    sigma_target = max_offset_mv / k_sigma
    beta_term_mv_um = (1000.0 / gm_id) * (a_beta_pct_um / 100.0)
    num = (a_vt_mv_um ** 2) + (beta_term_mv_um ** 2)
    min_wl = num / (sigma_target ** 2)
    return {
        "sigma_vos_target_mv": round(sigma_target, 6),
        "vt_contrib_mv_um": round(a_vt_mv_um, 6),
        "beta_contrib_mv_um": round(beta_term_mv_um, 6),
        "min_wl_um2": round(min_wl, 6),
        "k_sigma": k_sigma,
    }


def pelgrom_mirror_mismatch(
    *,
    a_vt_mv_um: float,
    a_beta_pct_um: float,
    gm_id: float,
    w_um: float,
    l_um: float,
) -> dict:
    """1-sigma relative current mismatch sigma(dI/I) for a matched current mirror."""
    if gm_id <= 0 or w_um <= 0 or l_um <= 0:
        raise ValueError("gm_id, w_um, and l_um must be > 0")
    wl = w_um * l_um
    vt_frac_um = gm_id * (a_vt_mv_um / 1000.0)
    beta_frac_um = a_beta_pct_um / 100.0
    sigma_frac = math.sqrt(vt_frac_um ** 2 + beta_frac_um ** 2) / math.sqrt(wl)
    return {
        "wl_um2": round(wl, 6),
        "sigma_di_over_i_pct": round(100.0 * sigma_frac, 6),
        "three_sigma_di_over_i_pct": round(300.0 * sigma_frac, 6),
    }


def emit_char_deck(model: str, vdd: float, w_um: float = 10.0, l_um: float = 0.18) -> str:
    return f"""\
* Canonical ngspice gm/Id DC-sweep characterization deck
* Replace .lib with your PDK corner file before running.
* Note: for subcircuit-wrapped PDK models (e.g. sky130_fd_pr__nfet_01v8),
* change M1 -> XM1 and adjust @m.xm1.msky130... parameter paths per PDK docs.
* .lib "/path/to/pdk.lib" tt
Vds d 0 dc {vdd / 2.0:.3f}
Vgs g 0 dc 0
M1 d g 0 0 {model} W={w_um}u L={l_um}u
.control
  set wr_singlescale
  set wr_vecnames
  save @m1[id] @m1[gm] @m1[gds] @m1[cgg] @m1[vdsat]
  dc Vgs 0.1 {vdd:.3f} 0.02
  let id_abs = abs(@m1[id])
  let gm_id = @m1[gm] / id_abs
  let id_w_uA_um = (id_abs * 1e6) / {w_um}
  let gm_gds = @m1[gm] / @m1[gds]
  let ft_ghz = @m1[gm] / (2 * pi * abs(@m1[cgg]) * 1e9)
  let vdsat_mv = abs(@m1[vdsat]) * 1e3
  wrdata gmid_sweep.txt gm_id id_w_uA_um gm_gds ft_ghz vdsat_mv
.endc
.end
"""


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="gm/Id LUT sizing and Pelgrom mismatch calculator")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_sz = sub.add_parser("size", help="Size W from a gm/Id LUT CSV")
    p_sz.add_argument("lut_csv", type=Path)
    p_sz.add_argument("--l-um", type=float, required=True)
    p_sz.add_argument("--gm-id", type=float, required=True)
    grp = p_sz.add_mutually_exclusive_group(required=True)
    grp.add_argument("--id-ua", type=float)
    grp.add_argument("--gm-ms", type=float)

    p_dp = sub.add_parser("pelgrom-diffpair", help="Minimum W*L for differential-pair offset spec")
    p_dp.add_argument("--a-vt", type=float, required=True, help="A_VT in mV*um")
    p_dp.add_argument("--a-beta", type=float, required=True, help="A_beta in %*um")
    p_dp.add_argument("--gm-id", type=float, required=True, help="gm/Id in V^-1")
    p_dp.add_argument("--max-offset-mv", type=float, required=True)
    p_dp.add_argument("--k-sigma", type=float, default=3.0)

    p_cm = sub.add_parser("pelgrom-mirror", help="Relative current-mirror mismatch sigma(dI/I)")
    p_cm.add_argument("--a-vt", type=float, required=True, help="A_VT in mV*um")
    p_cm.add_argument("--a-beta", type=float, required=True, help="A_beta in %*um")
    p_cm.add_argument("--gm-id", type=float, required=True)
    p_cm.add_argument("--w-um", type=float, required=True)
    p_cm.add_argument("--l-um", type=float, required=True)

    p_dk = sub.add_parser("emit-deck", help="Print canonical ngspice gm/Id characterization deck")
    p_dk.add_argument("--model", required=True)
    p_dk.add_argument("--vdd", type=float, default=1.8)
    p_dk.add_argument("--w-um", type=float, default=10.0)
    p_dk.add_argument("--l-um", type=float, default=0.18)

    args = ap.parse_args(argv)
    if args.cmd == "emit-deck":
        sys.stdout.write(emit_char_deck(args.model, args.vdd, args.w_um, args.l_um))
        return 0
    if args.cmd == "size":
        lut = load_lut_csv(args.lut_csv)
        out = size_device(
            lut,
            l_um=args.l_um,
            target_gm_id=args.gm_id,
            target_id_ua=args.id_ua,
            target_gm_ms=args.gm_ms,
        )
    elif args.cmd == "pelgrom-diffpair":
        out = pelgrom_diffpair_area(
            a_vt_mv_um=args.a_vt,
            a_beta_pct_um=args.a_beta,
            gm_id=args.gm_id,
            max_offset_mv=args.max_offset_mv,
            k_sigma=args.k_sigma,
        )
    else:
        out = pelgrom_mirror_mismatch(
            a_vt_mv_um=args.a_vt,
            a_beta_pct_um=args.a_beta,
            gm_id=args.gm_id,
            w_um=args.w_um,
            l_um=args.l_um,
        )
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
