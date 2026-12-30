#!/usr/bin/env python3
"""stage-done.py — record one completed stage: history entry, artifact hashes, memory record.

usage: stage-done --agent A --stage S --decision proceed|escalate|abandoned|await_approval
                  --confidence high|medium|low [--failure-class C] [--retry R] [--next N]
                  [--reason TEXT] [--constraint-ref KEY] [--domain D] [--metrics JSON|@FILE]
                  [--produced FILE ...] [--used FILE ...] [--evidence FILE ...] [--memory-root DIR]
       stage-done --verify FILE ...   (exit 3 if a file differs from its recorded hash)

Call it once as each stage completes (never batch at session end). It appends one history[]
entry to design_state.json (found like wrap-tool: $DESIGN_STATE, else cwd and its parents),
records sha256 of --produced files under artifacts{}, and checks every --used file against
artifacts{}: a file edited after it was recorded (or missing) fails with exit 3 and nothing is
written, so a stage never consumes or signs off a netlist other than the one it budgeted/verified.
The read-modify-write of design_state.json is done under a lock file, so parallel calls are safe.
A design_state.json that exists but does not parse is never replaced: exit 3, repair it first.

retry_strategy is derived from --failure-class (the schema's failure_class -> retry_strategy
map); a conflicting --retry is refused. --confidence has no default: state it.

Evidence: every `*_signoff --decision proceed` except architecture_signoff needs --evidence with
one or more wrap-tool JSON summaries (`summary_json` in wrap-tool's output). Each one's raw log is
re-parsed with its tool profile here; a FAIL, a non-zero exit, a job that never ran, or a missing
log is refused (exit 3). A --metrics value that the evidence also measured must agree with it.

`architecture_signoff --decision proceed` on a closed-loop design also needs loop_budget.contract,
requires_simulation and numeric t_slew_s < closed_loop.lock_time_max_s (exit 3 otherwise). Ordering:
a re-budget needs a new architecture_signoff before topology_selection, which in turn must follow
the latest sign-off before device_sizing; sim_signoff needs every requires_simulation figure
non-null (and not `<k>_source: analytic`) in each sim.closed_loop row, and tapeout_signoff the same
in each post_layout.closed_loop row. device_sizing and design_review
proceed need --metrics reporting every loop_budget.contract key inside its range.
pipeline_complete proceed is refused while any fix_request is open/claimed/fixed and
pending_approval is null (service it, or escalate). Any other proceed is refused while
pending_approval is unresolved (status not approved/rejected). A later architecture_signoff that
widens a contract range or cuts a loop_budget *derate*/*margin* frozen at the previous one needs a
user-approved pending_approval. design_review proceed needs the lvs_device_map JSON to carry
verified=true and verified_by. sim_signoff and tapeout_signoff refuse a closed-loop row with
pass=false; tapeout_signoff also needs netlist_reduction in each row, and
post_layout.full_netlist_check.agree=true when any row is reduced. pv_signoff needs
density_disposition pass (with measured density_pct inside min/max_rule_pct) or waived_to_chip_fill.
Tape-out gate: tapeout_signoff proceed needs every stage in pipeline_config.required_signoffs
(default DEFAULT_REQUIRED_SIGNOFFS when the key is absent) signed off: the latest history entry for
that stage is a proceed, with evidence where the stage needs it. pipeline_complete applies the
same check, including tapeout_signoff itself, when required_signoffs is set.
Converters: when constraints.converter is set, sim_signoff (sim.converter) and tapeout_signoff
(post_layout.converter) need numeric static inl_lsb / dnl_lsb, at least one dynamic row, every
row pass: true, and every reported value inside the constraints.converter limits.
Power-up: sim_signoff needs sim.power_up rows when constraints.power_up is set, and
tapeout_signoff needs post_layout.power_up rows when sim.power_up has any; every row must have
started: true, pass: true, no back_power, and start-up time / inrush within constraints.power_up.
Chip PV: integration_signoff needs ams_integration.chip_pv with chip_drc_violations,
chip_erc_violations and chip_antenna_violations = 0 and chip_density_pass true, and
ams_integration.power_up_pass true when constraints.power_up is set.
It also upserts this run's line in <MEM>/<domain>/experiences.jsonl and <MEM>/<domain>/run_state.md.
Exit codes: 0 recorded; 2 usage error; 3 refused (stale file, unmet gate, bad input or state).
"""
import argparse, contextlib, datetime, hashlib, importlib.util, json, math, os, sys, tempfile, time, uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent

DECISIONS = ("proceed", "escalate", "abandoned", "await_approval")
CONFIDENCE = ("high", "medium", "low")
# The schema's historyEntry failure_class -> retry_strategy map (design_state.schema.json).
RETRY = {"none": "none", "functional": "refine", "spec_violation": "refine", "matching": "refine",
         "yield": "refine", "connectivity": "refine", "reliability": "refine",
         "convergence": "regenerate", "drc_lvs": "regenerate", "tool_error": "regenerate",
         "spec_gap": "escalate", "resource_limit": "escalate"}
# The meta pipeline's exit stage. `pipeline_signoff` is the old name: gated identically so an
# agent using it cannot skip the open-fix_request check.
PIPELINE_EXIT = ("pipeline_complete", "pipeline_signoff")
# Final stages of a domain run (memory signoff_achieved); *_signoff stages are final too.
FINAL = ("design_review", "layout_check", "environment_validation") + PIPELINE_EXIT
# Sign-off stages whose closed-loop rows must hold simulated (not analytic) figures.
CLOSED_LOOP_ROWS = {"sim_signoff": "sim.closed_loop", "tapeout_signoff": "post_layout.closed_loop"}
NO_EVIDENCE = ("architecture_signoff",)  # budget sign-off: analytic by design
# ADC/DAC results each sign-off reads when constraints.converter is set.
CONVERTER_BLOCKS = {"sim_signoff": "sim.converter", "tapeout_signoff": "post_layout.converter"}
# constraints.converter limit -> (result field, "max" | "min"); static fields are |worst| in LSB.
CONVERTER_STATIC = {"inl_lsb_max": ("inl_lsb", "max"), "dnl_lsb_max": ("dnl_lsb", "max")}
CONVERTER_DYNAMIC = {"enob_min": ("enob", "min"), "sndr_db_min": ("sndr_db", "min"),
                     "snr_db_min": ("snr_db", "min"), "sfdr_dbc_min": ("sfdr_dbc", "min"),
                     "thd_db_max": ("thd_db", "max")}
# The tape-out gate's list when pipeline_config.required_signoffs is absent: the full analog
# flow. A run that skips a domain says so by setting the list; tape-out is never ungated.
DEFAULT_REQUIRED_SIGNOFFS = ("architecture_signoff", "design_review", "sim_signoff", "layout_check",
                             "pv_signoff", "pex_signoff", "reliability_signoff", "tapeout_signoff")
TAPEOUT = "tapeout_signoff"
# Metric direction tables for spec freeze, worst-case evidence aggregation, and spec gating.
HIGHER_IS_BETTER = frozenset({
    "dc_gain_db", "gbw_hz", "phase_margin_deg", "pm_deg", "worst_pm_deg", "worst_gain_db",
    "gain_margin_db", "gm_db", "psrr_db", "cmrr_db", "iip3_dbm", "gain_db", "p1db_dbm",
    "pae_pct", "k_factor", "mu", "target_sigma", "mc_yield_sigma", "mc_samples", "enob",
    "snr_db", "sndr_db", "sfdr_dbc", "q_factor", "srf_ghz", "em_margin_pct",
    "functional_coverage_pct", "rnm_coverage_pct", "sim_speedup_x",
})
LOWER_IS_BETTER = frozenset({
    "input_noise_nv_rthz", "offset_mv", "offset_mv_max", "power_mw", "power_w", "settling_ns",
    "thd_db", "nf_db", "s11_db", "s11_db_max", "phase_noise_dbc_hz", "evm_pct", "area_um2",
    "lock_time_s", "lock_window_ppm", "ripple_v", "inl_lsb", "dnl_lsb", "startup_time_s",
    "inrush_peak_a", "ir_drop_pct", "spec_degradation_pct", "fit_error_pct",
    "char_error_pct", "model_error_pct",
})
ANALOG_SPECS = {
    "dc_gain_db": (("worst_gain_db", "dc_gain_db"), "min"),
    "gbw_hz": (("worst_gbw_hz", "gbw_hz"), "min"),
    "phase_margin_deg": (("worst_pm_deg", "phase_margin_deg", "pm_deg"), "min"),
    "gain_margin_db": (("worst_gm_db", "gain_margin_db", "gm_db"), "min"),
    "psrr_db": (("worst_psrr_db", "psrr_db"), "min"),
    "cmrr_db": (("worst_cmrr_db", "cmrr_db"), "min"),
    "iip3_dbm": (("worst_iip3_dbm", "iip3_dbm"), "min"),
    "input_noise_nv_rthz": (("worst_input_noise_nv_rthz", "input_noise_nv_rthz"), "max"),
    "offset_mv_max": (("worst_offset_mv", "offset_mv", "offset_mv_max"), "max"),
    "power_mw": (("worst_power_mw", "power_mw"), "max"),
    "settling_ns": (("worst_settling_ns", "settling_ns"), "max"),
    "thd_db": (("worst_thd_db", "thd_db"), "max"),
}
RF_SPECS = {
    "nf_db": (("worst_nf_db", "nf_db"), "max"),
    "gain_db": (("worst_gain_db", "gain_db"), "min"),
    "s11_db_max": (("worst_s11_db", "s11_db", "s11_db_max"), "max"),
    "iip3_dbm": (("worst_iip3_dbm", "iip3_dbm"), "min"),
    "p1db_dbm": (("worst_p1db_dbm", "p1db_dbm"), "min"),
    "phase_noise_dbc_hz": (("worst_phase_noise_dbc_hz", "phase_noise_dbc_hz"), "max"),
    "pae_pct": (("worst_pae_pct", "pae_pct"), "min"),
    "evm_pct": (("worst_evm_pct", "evm_pct"), "max"),
}
# Upstream stage -> downstream sign-offs invalidated whenever the upstream stage re-runs.
INVALIDATES = {
    "architecture_signoff": ("design_review", "sim_signoff", "layout_check", "pv_signoff",
                             "pex_signoff", "tapeout_signoff", "reliability_signoff", "char_signoff"),
    "design_review": ("sim_signoff", "layout_check", "pv_signoff", "pex_signoff",
                      "tapeout_signoff", "reliability_signoff", "char_signoff"),
    "layout_check": ("pv_signoff", "pex_signoff", "tapeout_signoff", "reliability_signoff", "char_signoff"),
    "pv_signoff": ("pex_signoff", "tapeout_signoff", "reliability_signoff", "char_signoff"),
    "pex_signoff": ("tapeout_signoff", "reliability_signoff", "char_signoff"),
}
DRC_PROFILES = frozenset({"calibre", "klayout", "magic", "icv", "pegasus"})
LVS_PROFILES = frozenset({"calibre-lvs", "netgen", "icv-lvs", "pegasus-lvs"})
MAGNITUDE_METRICS = frozenset({"inl_lsb", "dnl_lsb", "offset_mv", "offset_mv_max"})
BOOL_STRICT_TRUE = frozenset({"no_missing_codes", "monotonic"})


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wrap = _load("wrap_tool", HERE / "wrap-tool.py")


class Refused(Exception):
    """Input or state problem: print as JSON and exit 3."""


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def key(p, root):
    p = Path(p).resolve()
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return p.as_posix()


def stale(state, files, root):
    """Files that are missing, never recorded, or whose hash differs from the recorded one."""
    arts = state.get("artifacts") or {}
    bad = []
    for f in files:
        if not Path(f).is_file():
            bad.append((f, "missing"))
        elif key(f, root) not in arts:
            bad.append((f, "not recorded"))
        elif (arts.get(key(f, root)) or {}).get("sha256") != sha(f):
            bad.append((f, "changed since recorded"))
    return bad


def get(d, path):
    for k in path.split("."):
        d = d.get(k) if isinstance(d, dict) else None
    return d


def num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


BUDGET = ("signal_chain_budgeting", "topology_partitioning")


def last(hist, stages):
    """Index of the latest proceed entry for any of stages, else -1."""
    return max((i for i, h in enumerate(hist) if isinstance(h, dict) and h.get("stage") in stages
                and h.get("decision") == "proceed"), default=-1)


def out_of_contract(contract, metrics):
    """Contract keys not reported in metrics, or reported (scalar or [lo, hi]) outside [min, max]."""
    if contract is None:
        return []
    if not isinstance(contract, dict):
        return ["architecture.loop_budget.contract must map each key to [min, max]"]
    bad = []
    for k, rng in contract.items():
        if not (isinstance(rng, list) and len(rng) == 2 and all(num(x) for x in rng)):
            bad.append(f"contract {k}: {rng!r} is not a numeric [min, max]: fix the architecture budget")
            continue
        lo, hi = rng
        v = metrics.get(k)
        vals = v if isinstance(v, list) else [v]
        if v is None or not vals or not all(num(x) for x in vals):
            bad.append(f"--metrics {k} not reported as numbers: measure it at every lock point")
        elif min(vals) < lo or max(vals) > hi:
            bad.append(f"{k} {vals} outside contract [{lo:g}, {hi:g}]: re-size, or escalate for a re-budget")
    return bad


def required_signoffs(state, stage):
    """Tape-out gate: the stages in pipeline_config.required_signoffs not yet signed off,
    or invalidated by a newer upstream sign-off."""
    if stage != TAPEOUT and stage not in PIPELINE_EXIT:
        return []
    req = get(state, "pipeline_config.required_signoffs")
    if req is None:
        if stage != TAPEOUT:
            return []
        req = DEFAULT_REQUIRED_SIGNOFFS
    elif not (isinstance(req, list) and req and all(isinstance(s, str) and s for s in req)):
        return ["pipeline_config.required_signoffs must be a non-empty list of stage names"]
    hist = [h for h in state.get("history") or [] if isinstance(h, dict)]
    bad = []
    latest_proceed = {}
    for s in dict.fromkeys(req):
        if s == stage:
            continue
        entries = [(i, h) for i, h in enumerate(hist) if h.get("stage") == s]
        if not entries:
            bad.append(f"required sign-off {s} not recorded: run it (or remove it from "
                       "pipeline_config.required_signoffs with the user's approval) before " + stage)
        elif entries[-1][1].get("decision") != "proceed":
            bad.append(f"required sign-off {s}: latest entry is {entries[-1][1].get('decision')!r}, "
                       f"not proceed: re-run it before {stage}")
        elif needs_evidence(s, "proceed") and not entries[-1][1].get("evidence"):
            bad.append(f"required sign-off {s} has no evidence recorded: re-record it with "
                       "stage-done --evidence")
        else:
            latest_proceed[s] = entries[-1][0]
    for up, downs in INVALIDATES.items():
        up_idx = last(hist, (up,))
        if up_idx < 0:
            continue
        for dn in downs:
            if dn in latest_proceed and up_idx > latest_proceed[dn]:
                bad.append(f"required sign-off {dn} is stale (older than latest {up}): "
                           f"re-run it before {stage}")
    return bad


def _limit_bad(where, field, value, limit, kind):
    if not num(limit):
        return None
    if not num(value):
        return f"{where}: {field} not reported as a number"
    v = abs(value) if kind == "max" and field in MAGNITUDE_METRICS else value
    if (kind == "max" and v > limit) or (kind == "min" and v < limit):
        return f"{where}: {field} {value:g} {'>' if kind == 'max' else '<'} limit {limit:g}"
    return None


def converter_gate(state, stage):
    """ADC/DAC sign-off: measured static and dynamic results inside constraints.converter."""
    spec = get(state, "constraints.converter")
    if stage not in CONVERTER_BLOCKS or spec is None:
        return []
    if not isinstance(spec, dict):
        return ["constraints.converter must be an object"]
    where = CONVERTER_BLOCKS[stage]
    res = get(state, where)
    if not isinstance(res, dict):
        return [f"{where} missing: run converter_characterization before {stage}"]
    bad = []
    static = res.get("static")
    if not isinstance(static, dict):
        bad.append(f"{where}.static missing: measure INL/DNL (code density / code sweep)")
        static = {}
    else:
        bad += [f"{where}.static.{f} not reported as a number" for f in ("inl_lsb", "dnl_lsb")
                if not num(static.get(f))]
    for lim, (f, kind) in CONVERTER_STATIC.items():
        if num(static.get(f)):
            bad.append(_limit_bad(f"{where}.static", f, static.get(f), spec.get(lim), kind))
    if spec.get("no_missing_codes") and static.get("missing_codes") not in (0, False, []):
        bad.append(f"{where}.static.missing_codes is {static.get('missing_codes')!r}: no missing codes required")
    if spec.get("monotonic") and static.get("monotonic") is not True:
        bad.append(f"{where}.static.monotonic is {static.get('monotonic')!r}: monotonicity required")
    rows = res.get("dynamic")
    if not isinstance(rows, list) or not rows:
        bad.append(f"{where}.dynamic rows missing: measure SNR/SNDR/SFDR per corner and f_in")
        rows = []
    for i, r in enumerate(rows):
        if not isinstance(r, dict):
            bad.append(f"{where}.dynamic row {i} malformed")
            continue
        if r.get("pass") is not True:
            bad.append(f"{where}.dynamic row {i} ({r.get('corner')}, {r.get('fin_hz')}) does not pass")
        for lim, (f, kind) in CONVERTER_DYNAMIC.items():
            if num(spec.get(lim)):
                bad.append(_limit_bad(f"{where}.dynamic row {i}", f, r.get(f), spec.get(lim), kind))
    return [b for b in bad if b]


# Power-up rows each sign-off reads; the condition that makes them required.
POWER_UP_ROWS = {"sim_signoff": "sim.power_up", "tapeout_signoff": "post_layout.power_up"}
# constraints.power_up limit -> row field (both maxima).
POWER_UP_LIMITS = {"startup_time_max_s": "startup_time_s", "inrush_max_a": "inrush_peak_a"}
CHIP_PV_ZERO = ("chip_drc_violations", "chip_erc_violations", "chip_antenna_violations")


def power_up_gate(state, stage):
    """Start-up / sequencing / POR rows: required where the flow says so, and all passing."""
    if stage not in POWER_UP_ROWS:
        return []
    where = POWER_UP_ROWS[stage]
    rows = get(state, where)
    spec = get(state, "constraints.power_up")
    if rows is not None and not isinstance(rows, list):
        return [f"{where} must be a list of rows (one per corner, ramp, sequence)"]
    if stage == "sim_signoff":
        required = spec is not None
        why = "constraints.power_up is set"
    else:
        required = bool(get(state, "sim.power_up"))
        why = "sim.power_up has rows (re-run power_up on the extracted netlist)"
    if not rows:
        return [f"{where} rows missing: {why}"] if required else []
    limits = spec if isinstance(spec, dict) else {}
    bad = []
    for i, r in enumerate(rows):
        tag = f"{where} row {i}"
        if not isinstance(r, dict):
            bad.append(f"{tag} malformed")
            continue
        tag += f" ({r.get('corner')}, ramp {r.get('ramp_s')}, {r.get('sequence')})"
        if r.get("started") is not True:
            bad.append(f"{tag}: block did not start (started is {r.get('started')!r})")
        if r.get("pass") is not True:
            bad.append(f"{tag} does not pass")
        if r.get("back_power"):
            bad.append(f"{tag}: back-powering reported ({r.get('back_power')!r})")
        for lim, f in POWER_UP_LIMITS.items():
            if num(limits.get(lim)):
                v = r.get(f)
                if not num(v):
                    bad.append(f"{tag}: {f} not reported as a number")
                elif v > limits[lim]:
                    bad.append(f"{tag}: {f} {v:g} > limit {limits[lim]:g}")
    return bad


def chip_pv_gate(state, stage):
    """Integration sign-off: full-chip DRC/ERC clean, density closed, chip power-up passing."""
    if stage != "integration_signoff":
        return []
    pv = get(state, "ams_integration.chip_pv")
    if not isinstance(pv, dict):
        return ["ams_integration.chip_pv missing: run chip_drc_erc (full-chip DRC/ERC) before "
                "integration_signoff"]
    bad = []
    for k in CHIP_PV_ZERO:
        v = pv.get(k)
        if not num(v):
            bad.append(f"ams_integration.chip_pv.{k} not reported as a number")
        elif v != 0:
            bad.append(f"ams_integration.chip_pv.{k} is {v:g}: must be 0 (unwaived)")
    if pv.get("chip_density_pass") is not True:
        bad.append(f"ams_integration.chip_pv.chip_density_pass is {pv.get('chip_density_pass')!r}: "
                   "close every waived_to_chip_fill block on the filled chip")
    if get(state, "constraints.power_up") is not None and \
            get(state, "ams_integration.power_up_pass") is not True:
        bad.append("ams_integration.power_up_pass is not true: chip power-up sequencing must pass "
                   "(constraints.power_up is set)")
    return bad


def metric_direction(leaf):
    """'min' when higher is better (lowering loosens; worst corner is min),
    'max' when lower is better (raising loosens; worst corner is max), else None."""
    k = leaf.lower()
    base = k[6:] if k.startswith("worst_") else k
    parts = set(base.split("_"))
    if "max" in parts or base in LOWER_IS_BETTER or k in LOWER_IS_BETTER:
        return "max"
    if "min" in parts or base in HIGHER_IS_BETTER or k in HIGHER_IS_BETTER:
        return "min"
    return None


def _lookup_all_nums(metrics, res, candidates):
    """Return every numeric value found across both design_state and --metrics so neither
    can mask a failing value in the other."""
    vals = []
    for src in (res, metrics):
        if not isinstance(src, dict):
            continue
        for c in candidates:
            if num(src.get(c)):
                vals.append(src[c])
    return vals


def _check_spec_candidates(where, key_name, lim, kind, metrics, res, candidates):
    vals = _lookup_all_nums(metrics, res, candidates)
    if not vals:
        return [f"{where}: {key_name} not reported as a number (limit {lim:g})"]
    return [err for v in vals if (err := _limit_bad(where, key_name, v, lim, kind))]


def specs_gate(state, stage, metrics):
    """General analog spec closure: constraints.specs vs sim / post_layout results and --metrics."""
    block = {"sim_signoff": "sim", "tapeout_signoff": "post_layout"}.get(stage)
    if not block:
        return []
    spec = get(state, "constraints.specs")
    if not isinstance(spec, dict):
        return []
    res = state.get(block) or {}
    bad = []
    for fc in _lookup_all_nums(metrics, res, ("failing_corners",)):
        if fc > 0:
            bad.append(f"{block}: failing_corners is {fc:g}: must be 0 before {stage}")
    for key_name, (cands, kind) in ANALOG_SPECS.items():
        lim = spec.get(key_name)
        if not num(lim):
            continue
        bad += _check_spec_candidates(block, key_name, lim, kind, metrics, res, cands)
    return bad


def yield_gate(state, stage, metrics):
    """Monte Carlo yield gate: constraints.yield target_sigma and mc_samples."""
    block = {"sim_signoff": "sim", "tapeout_signoff": "post_layout"}.get(stage)
    if not block:
        return []
    yld = get(state, "constraints.yield")
    if not isinstance(yld, dict):
        return []
    res = state.get(block) or {}
    bad = []
    if num(yld.get("target_sigma")):
        bad += _check_spec_candidates(block, "mc_yield_sigma", yld["target_sigma"], "min",
                                      metrics, res, ("mc_yield_sigma",))
    if num(yld.get("mc_samples")):
        bad += _check_spec_candidates(block, "mc_samples", yld["mc_samples"], "min",
                                      metrics, res, ("mc_samples",))
    return bad


def rf_gate(state, stage, metrics):
    """RF spec closure: constraints.rf_specs vs design_state.rf and --metrics."""
    if stage != "rf_signoff":
        return []
    spec = get(state, "constraints.rf_specs")
    if not isinstance(spec, dict):
        return []
    res = state.get("rf") or {}
    bad = []
    for key_name, (cands, kind) in RF_SPECS.items():
        lim = spec.get(key_name)
        if not num(lim):
            continue
        bad += _check_spec_candidates("rf", key_name, lim, kind, metrics, res, cands)
    return bad


def pv_gate(state, stage, metrics, evidence=None):
    """Physical verification gate when physical_verification/pv state is present."""
    if stage != "pv_signoff":
        return []
    pv = state.get("physical_verification") if state.get("physical_verification") is not None else state.get("pv")
    if not isinstance(pv, dict):
        return []
    bad = []
    for k in ("drc_violations", "lvs_errors", "antenna_violations"):
        vals = _lookup_all_nums(metrics, pv, (k,))
        if not vals:
            bad.append(f"physical_verification.{k} not reported as a number")
        else:
            for v in vals:
                if v != 0:
                    bad.append(f"physical_verification.{k} is {v:g}: must be 0 (unwaived)")
    disp = pv.get("density_disposition")
    if disp == "pass":
        dens = pv.get("density_pct")
        layers = {k: v for k, v in (dens or {}).items() if k not in ("min_rule_pct", "max_rule_pct")} \
            if isinstance(dens, dict) else {}
        lo = dens.get("min_rule_pct") if isinstance(dens, dict) else None
        hi = dens.get("max_rule_pct") if isinstance(dens, dict) else None
        if not num(lo) or not layers or not all(num(v) for v in layers.values()):
            bad.append("density pass needs measured physical_verification.density_pct {layer: pct, "
                       "min_rule_pct: N}: a rulecheck reported NOT EXECUTED is not a pass")
        else:
            bad += [f"density {k} {v:g}% outside [{lo:g}, {hi if num(hi) else 100:g}]%"
                    for k, v in layers.items() if v < lo or (num(hi) and v > hi)]
    elif disp != "waived_to_chip_fill":
        bad.append(f"physical_verification.density_disposition is {disp!r}: close density (pass with "
                   "measured density_pct) or record waived_to_chip_fill before pv_signoff")
    if evidence is not None:
        has_drc = any(
            (ev.get("profile") in DRC_PROFILES and ev.get("profile") != "klayout")
            or (ev.get("profile") == "klayout"
                and (ev.get("summary") or {}).get("violations") == 0)
            for ev in evidence
        )
        has_lvs = any(
            ev.get("profile") in LVS_PROFILES
            or (ev.get("profile") == "klayout"
                and (ev.get("summary") or {}).get("lvs_match") is True)
            for ev in evidence
        )
        if not has_drc:
            bad.append("pv_signoff: missing DRC tool evidence (calibre/klayout DRC/magic/icv/pegasus)")
        if not has_lvs:
            bad.append("pv_signoff: missing LVS tool evidence (calibre-lvs/netgen/klayout LVS/icv-lvs/pegasus-lvs)")
    return bad


def device_map_unverified(state, root):
    """The LVS device map circuit-design records must say how it was checked against the deck."""
    p = get(state, "pdk.lvs_device_map") or get(state, "circuit.lvs_device_map")
    if not isinstance(p, str):
        return []
    try:
        m = json.loads((Path(root or ".") / p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [f"lvs_device_map {p} not readable JSON"]
    if isinstance(m, dict) and m.get("verified") is True and m.get("verified_by"):
        return []
    return [f"lvs_device_map {p} is not verified: set verified=true and verified_by (the deck DEVICE "
            "statements or the LVS run each name was checked against); an inferred map is provisional"]


def gate(state, stage, decision, metrics=None, evidence=None, root=None):
    """Sign-off preconditions that prose alone did not enforce; return the unmet ones."""
    if decision != "proceed":
        return []
    pa = state.get("pending_approval")
    if isinstance(pa, dict) and pa.get("status") not in ("approved", "rejected") \
            and stage not in PIPELINE_EXIT:
        return [f"pending_approval ({pa.get('type')}: {pa.get('constraint_ref') or pa.get('reason')}) "
                "is unresolved: no stage proceeds until the user answers it"]
    if stage == "design_review":
        bad = device_map_unverified(state, root)
        if bad:
            return bad
    return (converter_gate(state, stage) + power_up_gate(state, stage) + chip_pv_gate(state, stage)
            + specs_gate(state, stage, metrics) + yield_gate(state, stage, metrics)
            + rf_gate(state, stage, metrics) + pv_gate(state, stage, metrics, evidence)
            + _gate(state, stage, metrics) + required_signoffs(state, stage))


def _gate(state, stage, metrics):
    hist = state.get("history") or []
    if not isinstance(hist, list):
        return ["history must be a list"]
    if stage == "device_sizing" and last(hist, ("topology_selection",)) <= last(hist, ("architecture_signoff",)):
        return ["topology_selection not recorded after the latest architecture_signoff: "
                "record it (gated) before device_sizing"]
    if stage in ("device_sizing", "design_review"):
        return out_of_contract(get(state, "architecture.loop_budget.contract"), metrics or {})
    if stage == "topology_selection" and last(hist, ("architecture_signoff",)) < last(hist, BUDGET):
        return ["architecture re-budgeted after its last architecture_signoff: "
                "re-run architecture_signoff before topology_selection"]
    if stage in PIPELINE_EXIT:
        if state.get("pending_approval"):
            return []
        frs = state.get("fix_requests") or []
        if not isinstance(frs, list):
            return ["fix_requests must be a list"]
        return [f"fix_request {f.get('id') if isinstance(f, dict) else f!r} is "
                f"{f.get('status') if isinstance(f, dict) else 'malformed'}: service and verify it, "
                "or escalate via pending_approval, before pipeline_complete" for f in frs
                if not isinstance(f, dict) or f.get("status") not in ("verified", "abandoned")]
    if stage in CLOSED_LOOP_ROWS:
        where = CLOSED_LOOP_ROWS[stage]
        rows = get(state, where)
        req = get(state, "architecture.loop_budget.requires_simulation") or []
        if not isinstance(req, list):
            return ["architecture.loop_budget.requires_simulation must be a list of metric names"]
        if rows is not None and not isinstance(rows, list):
            return [f"{where} must be a list of rows (one per lock point/corner)"]
        if req and not rows:
            return [f"{where} rows missing: requires_simulation figures need simulated values"]
        bad = [f"{where} row {i}: {k} not simulated" for i, r in enumerate(rows or [])
               for k in req if not isinstance(r, dict) or r.get(k) is None
               or r.get(k + "_source") == "analytic"]
        bad += [f"{where} row {i} ({r.get('corner')}, N={r.get('n')}) has pass=false: a failing row "
                "is not a sign-off; fix it or escalate" for i, r in enumerate(rows or [])
                if isinstance(r, dict) and r.get("pass") is False]
        if stage == "tapeout_signoff" and rows:
            red = [r.get("netlist_reduction") for r in rows if isinstance(r, dict)]
            bad += [f"{where} row {i}: netlist_reduction missing (none, or the reduction used)"
                    for i, x in enumerate(red) if not x]
            if any(x and x != "none" for x in red) and get(state, "post_layout.full_netlist_check.agree") is not True:
                bad.append("rows signed on a reduced netlist need post_layout.full_netlist_check.agree=true "
                           "(the worst row re-run on the full extracted netlist)")
        return bad
    if stage not in ("architecture_signoff", "topology_selection"):
        return []
    if not (get(state, "constraints.closed_loop") or get(state, "architecture.loop_budget")):
        return ["constraints.closed_loop missing: write the design state before recording sign-off"] \
            if stage == "architecture_signoff" and get(state, "architecture") is None else []
    lb = "architecture.loop_budget."
    bad = [lb + k + " missing" for k in ("contract", "requires_simulation", "t_slew_s")
           if not get(state, lb + k)]
    if stage == "architecture_signoff":
        bad += [b for b in out_of_contract(get(state, lb + "contract"), {}) if b.startswith("contract ")]
        rec, pre = get(state, lb + "requires_simulation_recipes") or {}, get(state, lb + "pre_layout_only") or []
        bad += [f"{lb}requires_simulation_recipes.{k} missing: name the stage and testbench that measure "
                "it, or list it in pre_layout_only" for k in get(state, lb + "requires_simulation") or []
                if isinstance(k, str) and k not in pre
                and not (isinstance(rec, dict) and isinstance(rec.get(k), dict) and rec[k].get("stage"))]
    slew, tmax = get(state, lb + "t_slew_s"), get(state, "constraints.closed_loop.lock_time_max_s")
    if get(state, "constraints.closed_loop") is not None:
        if slew is not None and not num(slew):
            bad.append(f"{lb}t_slew_s must be a number in seconds, got {slew!r}")
        if not num(tmax):
            bad.append(f"constraints.closed_loop.lock_time_max_s must be a number in seconds, got {tmax!r}")
    if num(slew) and num(tmax) and slew >= tmax:
        bad.append(f"t_slew_s {slew:g} >= lock_time_max_s {tmax:g}: acquisition does not close")
    return bad


def leaves(d, pre=""):
    for k, v in (d or {}).items():
        if isinstance(v, dict):
            yield from leaves(v, pre + k + ".")
        else:
            yield pre + k, v


def spec_loosened(state):
    """constraints limits relaxed or removed since spec freeze (direction-aware across all
    analog/RF specs and strict-true converter flags). Only the user relaxes a spec via an approved pending_approval."""
    frozen = state.get("spec_frozen")
    if not isinstance(frozen, dict):
        return []
    now = dict(leaves(state.get("constraints")))
    bad = []
    for k, old in leaves(frozen):
        leaf = k.rsplit(".", 1)[-1]
        if old is True and leaf in BOOL_STRICT_TRUE:
            if now.get(k) is not True:
                bad.append(f"constraints.{k} relaxed {old!r} -> {now.get(k)!r} after spec freeze: "
                           "a spec limit is the user's; restore it, or escalate via pending_approval")
            continue
        if not num(old):
            continue
        dirn = metric_direction(leaf)
        if dirn is None:
            continue
        new = now.get(k)
        if not num(new):
            bad.append(f"constraints.{k} removed or nulled (was {old:g}) after spec freeze: a spec "
                       "limit is the user's; restore it, or escalate via pending_approval")
        elif (dirn == "max" and new > old) or (dirn == "min" and new < old):
            bad.append(f"constraints.{k} relaxed {old:g} -> {new:g} after spec_capture: a spec limit is "
                       "the user's; restore it, or escalate via pending_approval for the user to relax it")
    return bad


def contract_widened(state):
    """loop_budget.contract ranges widened, or a *derate*/*margin* guard-band cut, since the last
    architecture_signoff froze them. Only the user widens what downstream stages were sized to."""
    frozen = state.get("contract_frozen")
    if not isinstance(frozen, dict):
        return []
    lb = get(state, "architecture.loop_budget") or {}
    bad = []
    for k, old in (frozen.get("contract") or {}).items():
        new = (lb.get("contract") or {}).get(k)
        if isinstance(old, list) and isinstance(new, list) and len(old) == len(new) == 2 \
                and all(num(x) for x in old + new) and (new[0] < old[0] or new[1] > old[1]):
            bad.append(f"contract {k} widened {old} -> {new} after architecture_signoff")
    now = dict(leaves(lb))
    for k, old in leaves(frozen.get("guard") or {}):
        new = now.get(k)
        if num(old) and num(new) and new < old:
            bad.append(f"loop_budget.{k} cut {old:g} -> {new:g} after architecture_signoff")
    return [b + ": fit the design to the contract, or escalate via pending_approval for the user "
            "to approve the re-budget" for b in bad]


def guard(lb):
    return {k: v for k, v in leaves(lb) if num(v) and ("derate" in k.rsplit(".", 1)[-1]
                                                       or "margin" in k.rsplit(".", 1)[-1])}


def needs_evidence(stage, decision):
    return decision == "proceed" and stage.endswith("_signoff") and stage not in NO_EVIDENCE


def check_evidence(files, metrics):
    """Re-parse each wrap-tool summary's raw log; return (records, problems)."""
    profiles = wrap.load_profiles()
    recs, bad = [], []
    measured = {}
    for f in files:
        try:
            ev = json.loads(Path(f).read_text(encoding="utf-8"))
            assert isinstance(ev, dict)
        except (OSError, ValueError, AssertionError):
            bad.append(f"{f}: not a readable wrap-tool JSON summary")
            continue
        log = ev.get("raw_log") or ""
        if not log or not Path(log).is_file():
            bad.append(f"{f}: raw_log {log!r} not found: the run cannot be checked")
            continue
        job = ev.get("job") or {}
        if isinstance(job, dict) and job.get("state") == "submit_failed":
            bad.append(f"{f}: the job never ran (submit_failed)")
            continue
        if ev.get("status") in ("FAIL", "LINT_FAIL"):
            bad.append(f"{f}: wrapper reported status {ev.get('status')}: not sign-off evidence")
            continue
        rc = ev.get("exit_code")
        name = (ev.get("profile") or ev.get("tool") or "generic").lower()
        pname, prof = wrap.resolve(profiles, name, [])
        if pname == "generic" and ev.get("tool") in wrap.SHELLS:
            bad.append(f"{f}: {ev.get('tool')} launcher parsed with the generic profile, so the tool's own "
                       "errors were never checked: re-run with wrap-tool --profile <tool>")
            continue
        text = Path(log).read_text(errors="replace")
        rep = ev.get("report")
        if rep and Path(rep).is_file():
            text += "\n" + Path(rep).read_text(errors="replace")
        status, summary, errs, _ = wrap.summarise(prof, text, rc if isinstance(rc, int) else 1)
        if rc != 0 or status == "FAIL":
            bad.append(f"{f}: {ev.get('tool')} exit {rc}, status {status} on re-parse"
                       + (f" ({errs[0]})" if errs else "") + ": not sign-off evidence")
            continue
        meas = summary.get("measures") if prof.get("measures") else (ev.get("summary") or {}).get("measures") or {}
        for mk, mv in (meas or {}).items():
            if num(mv):
                measured.setdefault(mk.lower(), []).append((mv, log))
        recs.append({"file": f, "tool": ev.get("tool"), "profile": pname, "status": status,
                     "summary": summary, "raw_log": log,
                     "job_id": job.get("id") if isinstance(job, dict) else None})
    for k, v in (metrics or {}).items():
        if not num(v):
            continue
        kl = k.lower()
        base = kl[6:] if kl.startswith("worst_") else kl
        key_found = kl if kl in measured else (base if base in measured else None)
        if key_found is None:
            continue
        vals = [x for x, _ in measured[key_found]]
        if len(vals) == 1:
            if not math.isclose(v, vals[0], rel_tol=1e-6, abs_tol=1e-15):
                bad.append(f"--metrics {k}={v:g} disagrees with {vals[0]:g} measured in {measured[key_found][0][1]}")
        else:
            dirn = metric_direction(k)
            if base in MAGNITUDE_METRICS:
                worst = max(vals, key=abs)
                if not math.isclose(abs(v), abs(worst), rel_tol=1e-6, abs_tol=1e-15):
                    bad.append(f"--metrics {k}={v:g} disagrees with worst-case {worst:g} across {len(vals)} evidence logs")
            elif dirn == "min":
                worst = min(vals)
                if not math.isclose(v, worst, rel_tol=1e-6, abs_tol=1e-15):
                    bad.append(f"--metrics {k}={v:g} disagrees with worst-case {worst:g} across {len(vals)} evidence logs")
            elif dirn == "max":
                worst = max(vals)
                if not math.isclose(v, worst, rel_tol=1e-6, abs_tol=1e-15):
                    bad.append(f"--metrics {k}={v:g} disagrees with worst-case {worst:g} across {len(vals)} evidence logs")
            elif not any(math.isclose(v, x, rel_tol=1e-6, abs_tol=1e-15) for x in vals):
                bad.append(f"--metrics {k}={v:g} disagrees with measured values {vals} across {len(vals)} evidence logs")
    if not files:
        bad.append("no --evidence: pass the wrap-tool summary_json of every run this sign-off rests on")
    return recs, bad


@contextlib.contextmanager
def locked(path):
    """Exclusive lock on <path>.lock for a read-modify-write (POSIX flock, Windows msvcrt)."""
    lp = Path(str(path) + ".lock")
    lp.parent.mkdir(parents=True, exist_ok=True)
    with open(lp, "a+") as f:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


def _target_mode(path):
    """mkstemp creates 0600; keep the replaced file's mode, else the umask default."""
    try:
        return os.stat(path).st_mode & 0o7777
    except OSError:
        mask = os.umask(0)
        os.umask(mask)
        return 0o666 & ~mask


def atomic_write(path, text):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, _target_mode(path))
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_state(path, state):
    atomic_write(path, json.dumps(state, indent=2))


def memory(args, state, now, metrics, signoff):
    mr = _load("memory_root", HERE.parent / "skills" / "analog-memory-keeper" / "memory_root.py")
    d = mr.resolve_memory_root(args.memory_root) / args.domain
    d.mkdir(parents=True, exist_ok=True)
    runs = state.setdefault("memory_runs", {})
    session = state.get("pipeline_session_id")
    cur = runs.get(args.agent)
    if isinstance(cur, str):  # pre-session format
        cur = {"run_id": cur, "session": session}
    if not isinstance(cur, dict) or cur.get("session") != session or cur.get("closed"):
        cur = {"run_id": f"{args.domain}_{now:%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}", "session": session}
    runs[args.agent] = cur
    run_id = cur["run_id"]
    exp = d / "experiences.jsonl"
    with locked(exp):
        lines = []
        if exp.exists():
            for x in exp.read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(x)
                except ValueError:
                    continue  # one bad line must not lose this stage's record
                if isinstance(rec, dict):
                    lines.append(rec)
        rec = next((x for x in lines if x.get("run_id") == run_id), None)
        if rec is None:
            rec = {"run_id": run_id, "domain": args.domain, "agent": args.agent,
                   "design_name": state.get("design_name"), "pipeline_session_id": session,
                   "pdk": (state.get("constraints") or {}).get("pdk"), "stages_completed": [],
                   "key_metrics": {}, "issues_encountered": [], "fixes_applied": [],
                   "signoff_achieved": False, "notes": ""}
            lines.append(rec)
        rec["timestamp"] = now.isoformat()
        if args.stage not in rec.setdefault("stages_completed", []):
            rec["stages_completed"].append(args.stage)
        if not isinstance(rec.get("key_metrics"), dict):
            rec["key_metrics"] = {}
        rec["key_metrics"].update(metrics)
        if args.decision != "proceed" and args.reason:
            rec.setdefault("issues_encountered", []).append(f"{args.stage}: {args.reason}")
        if signoff:
            rec["signoff_achieved"] = True
        atomic_write(exp, "".join(json.dumps(x) + "\n" for x in lines))
    atomic_write(d / "run_state.md",
                 f"run_id: {run_id}\ndesign_name: {state.get('design_name')}\nagent: {args.agent}\n"
                 f"last_stage: {args.stage}\nlast_decision: {args.decision}\nupdated: {now.isoformat()}\n")
    if signoff or args.decision == "abandoned":
        cur["closed"] = True  # the next stage-done for this agent starts a new run record
    return str(exp)


def parse_metrics(text):
    if not text:
        return {}
    try:
        if text.startswith("@"):  # --metrics @file.json: no shell quoting of JSON
            text = Path(text[1:]).read_text(encoding="utf-8")
        m = json.loads(text)
    except OSError as e:
        raise Refused(f"--metrics file not readable: {e}")
    except ValueError as e:
        raise Refused(f"--metrics is not valid JSON: {e}")
    if not isinstance(m, dict):
        raise Refused("--metrics must be a JSON object {name: value | [min, max]}")
    return m


def record(a, path, root):
    state = wrap.load_state(strict=True)
    if a.verify is not None:
        bad = stale(state, a.verify, root)
        return {"ok": not bad, "stale": [f"{f}: {why}" for f, why in bad]}, 3 if bad else 0
    metrics = parse_metrics(a.metrics)
    bad = stale(state, a.used, root)
    if bad:
        return {"ok": False, "stale": [f"{f}: {why}" for f, why in bad],
                "hint": "reconcile: re-run the stage that owns the file, or re-record it "
                        "with --produced before consuming it"}, 3
    missing = [f for f in a.produced if not Path(f).is_file()]
    if missing:
        raise Refused(f"--produced files not found: {missing}")
    evidence, ev_bad = [], []
    if a.evidence or needs_evidence(a.stage, a.decision):
        evidence, ev_bad = check_evidence(a.evidence, metrics)
    unmet = gate(state, a.stage, a.decision, metrics, evidence if (a.evidence or needs_evidence(a.stage, a.decision)) else None, root)
    pa = state.get("pending_approval")
    user_ok = (isinstance(pa, dict) and pa.get("status") == "approved" and pa.get("approved_by") == "user"
               and bool(pa.get("approved_at")) and pa.get("approved_at") != state.get("spec_frozen_approval"))
    if a.decision == "proceed" and not user_ok:
        unmet += spec_loosened(state)
        if a.stage == "architecture_signoff":
            unmet += contract_widened(state)
    unmet += ev_bad
    if unmet:
        return {"ok": False, "unmet_signoff": unmet}, 3
    now = datetime.datetime.now(datetime.timezone.utc)
    arts = state.setdefault("artifacts", {})
    for f in a.produced:
        arts[key(f, root)] = {"sha256": sha(f), "stage": a.stage, "agent": a.agent,
                              "timestamp": now.isoformat()}
    for ev in evidence:
        for f in (ev["file"], ev["raw_log"]):
            arts[key(f, root)] = {"sha256": sha(f), "stage": a.stage, "agent": a.agent,
                                  "timestamp": now.isoformat(), "evidence": True}
    entry = {"timestamp": now.isoformat(), "agent": a.agent, "stage": a.stage, "decision": a.decision,
             "confidence": a.confidence, "failure_class": a.failure_class,
             "retry_strategy": RETRY[a.failure_class],
             "suggested_next_step": a.next or ("proceed" if a.decision == "proceed" else "escalate"),
             "reason": a.reason or "", "constraint_ref": a.constraint_ref,
             "artifacts_used": {key(f, root): sha(f) for f in a.used} or None,
             "metrics": metrics or None,
             "evidence": [{"summary_json": key(ev["file"], root), "tool": ev["tool"],
                           "profile": ev["profile"], "status": ev["status"],
                           "raw_log": key(ev["raw_log"], root), "job_id": ev["job_id"]}
                          for ev in evidence] or None}
    signoff = a.decision == "proceed" and (a.stage.endswith("_signoff") or a.stage in FINAL)
    warnings = []
    entry["memory_record"] = None
    if a.domain:
        try:
            entry["memory_record"] = memory(a, state, now, metrics, signoff)
        except (OSError, ValueError) as e:
            warnings.append(f"memory record not written: {e}")
    state.setdefault("history", []).append(entry)
    if a.decision == "proceed" and (a.stage == "spec_capture" or user_ok or not state.get("spec_frozen")) and state.get("constraints"):
        state["spec_frozen"] = json.loads(json.dumps(state["constraints"]))
        if user_ok:
            state["spec_frozen_approval"] = pa.get("approved_at")
    if a.decision == "proceed" and a.stage == "architecture_signoff":
        lb = get(state, "architecture.loop_budget") or {}
        state["contract_frozen"] = json.loads(json.dumps({"contract": lb.get("contract") or {},
                                                          "guard": guard(lb)}))
    state["updated_at"] = now.isoformat()
    write_state(path, state)
    out = {"ok": True, "history_len": len(state["history"]), "memory": entry["memory_record"],
           "produced": [key(f, root) for f in a.produced]}
    if warnings:
        out["warnings"] = warnings
    return out, 0


def main():
    ap = argparse.ArgumentParser(usage=__doc__.split("\n\n")[1])
    for opt in ("agent", "stage", "reason", "constraint-ref", "domain", "metrics", "memory-root"):
        ap.add_argument("--" + opt)
    ap.add_argument("--decision", choices=DECISIONS)
    ap.add_argument("--confidence", choices=CONFIDENCE)
    ap.add_argument("--failure-class", default="none", choices=sorted(RETRY))
    ap.add_argument("--retry", default=None, choices=sorted(set(RETRY.values())))
    ap.add_argument("--next", default=None)
    ap.add_argument("--produced", nargs="*", default=[])
    ap.add_argument("--used", nargs="*", default=[])
    ap.add_argument("--evidence", nargs="*", default=[])
    ap.add_argument("--verify", nargs="*")
    a = ap.parse_args()
    if a.verify is None:
        if not (a.agent and a.stage and a.decision and a.confidence):
            ap.error("--agent, --stage, --decision and --confidence are required")
        if a.retry and a.retry != RETRY[a.failure_class]:
            ap.error(f"--retry {a.retry} conflicts with failure_class {a.failure_class} "
                     f"(schema requires {RETRY[a.failure_class]}); omit --retry")
    path = wrap.state_path().resolve()
    try:
        with locked(path):
            out, rc = record(a, path, path.parent)
    except (Refused, wrap.StateError) as e:
        out, rc = {"ok": False, "error": str(e)}, 3
    print(json.dumps(out, indent=2))
    return rc


if __name__ == "__main__":
    sys.exit(main())
