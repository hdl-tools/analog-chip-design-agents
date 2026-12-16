#!/usr/bin/env python3
"""stage-done.py — record one completed stage: history entry, artifact hashes, memory record.

usage: stage-done --agent A --stage S --decision proceed|escalate|abandoned|await_approval
                  [--confidence high|medium|low] [--failure-class C] [--retry R] [--next N]
                  [--reason TEXT] [--constraint-ref KEY] [--domain D] [--metrics JSON]
                  [--produced FILE ...] [--used FILE ...] [--memory-root DIR]
       stage-done --verify FILE ...   (exit 3 if a file differs from its recorded hash)

Call it once as each stage completes (never batch at session end). It appends one history[]
entry to design_state.json (found like wrap-tool: $DESIGN_STATE, else cwd and its parents),
records sha256 of --produced files under artifacts{}, and checks every --used file against
artifacts{}: a file edited after it was recorded fails with exit 3 and nothing is written,
so a stage never consumes or signs off a netlist other than the one it budgeted/verified.
`architecture_signoff --decision proceed` on a closed-loop design also needs loop_budget.contract,
requires_simulation and t_slew_s < closed_loop.lock_time_max_s (exit 3 otherwise). Ordering:
a re-budget needs a new architecture_signoff before topology_selection, which in turn must follow
the latest sign-off before device_sizing; sim_signoff needs every requires_simulation figure
non-null (and not `<k>_source: analytic`) in each sim.closed_loop row. device_sizing and design_review
proceed need --metrics reporting every loop_budget.contract key inside its range.
pipeline_complete proceed is refused while any fix_request is open/claimed/fixed and
pending_approval is null (service it, or escalate).
It also upserts this run's line in <MEM>/<domain>/experiences.jsonl and <MEM>/<domain>/run_state.md.
"""
import argparse, datetime, hashlib, importlib.util, json, os, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wrap = _load("wrap_tool", HERE / "wrap-tool.py")


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def key(p, root):
    p = Path(p).resolve()
    try:
        return str(p.relative_to(root))
    except ValueError:
        return str(p)


def stale(state, files, root):
    """Files whose current hash differs from the recorded one (or that were never recorded)."""
    arts = state.get("artifacts") or {}
    return [(f, "not recorded" if key(f, root) not in arts else "changed since recorded")
            for f in files if (arts.get(key(f, root)) or {}).get("sha256") != sha(f)]


def get(d, path):
    for k in path.split("."):
        d = d.get(k) if isinstance(d, dict) else None
    return d


BUDGET = ("signal_chain_budgeting", "topology_partitioning")


def last(hist, stages):
    """Index of the latest proceed entry for any of stages, else -1."""
    return max((i for i, h in enumerate(hist) if h.get("stage") in stages
                and h.get("decision") == "proceed"), default=-1)


def out_of_contract(contract, metrics):
    """Contract keys not reported in metrics, or reported (scalar or [lo, hi]) outside [min, max]."""
    bad = []
    for k, (lo, hi) in (contract or {}).items():
        v = metrics.get(k)
        vals = v if isinstance(v, list) else [v]
        if v is None or not all(isinstance(x, (int, float)) for x in vals):
            bad.append(f"--metrics {k} not reported: measure it at every lock point")
        elif min(vals) < lo or max(vals) > hi:
            bad.append(f"{k} {vals} outside contract [{lo:g}, {hi:g}]: re-size, or escalate for a re-budget")
    return bad


def gate(state, stage, decision, metrics=None):
    """Sign-off preconditions that prose alone did not enforce; return the unmet ones."""
    if decision != "proceed":
        return []
    hist = state.get("history") or []
    if stage == "device_sizing" and last(hist, ("topology_selection",)) <= last(hist, ("architecture_signoff",)):
        return ["topology_selection not recorded after the latest architecture_signoff: "
                "record it (gated) before device_sizing"]
    if stage in ("device_sizing", "design_review"):
        return out_of_contract(get(state, "architecture.loop_budget.contract"), metrics or {})
    if stage == "topology_selection" and last(hist, ("architecture_signoff",)) < last(hist, BUDGET):
        return ["architecture re-budgeted after its last architecture_signoff: "
                "re-run architecture_signoff before topology_selection"]
    if stage == "pipeline_complete" and not state.get("pending_approval"):
        return [f"fix_request {f.get('id')} is {f.get('status')}: service and verify it, or escalate via "
                "pending_approval, before pipeline_complete" for f in state.get("fix_requests") or []
                if f.get("status") in ("open", "claimed", "fixed")]
    if stage == "sim_signoff":
        rows = get(state, "sim.closed_loop")
        req = get(state, "architecture.loop_budget.requires_simulation") or []
        if req and not rows:
            return ["sim.closed_loop rows missing: requires_simulation figures need simulated values"]
        return [f"sim.closed_loop row {i}: {k} not simulated" for i, r in enumerate(rows or [])
                for k in req if r.get(k) is None or r.get(k + "_source") == "analytic"]
    if stage not in ("architecture_signoff", "topology_selection"):
        return []
    if not (get(state, "constraints.closed_loop") or get(state, "architecture.loop_budget")):
        return ["constraints.closed_loop missing: write the design state before recording sign-off"] \
            if stage == "architecture_signoff" and get(state, "architecture") is None else []
    lb = "architecture.loop_budget."
    bad = [lb + k + " missing" for k in ("contract", "requires_simulation", "t_slew_s")
           if not get(state, lb + k)]
    slew, tmax = get(state, lb + "t_slew_s"), get(state, "constraints.closed_loop.lock_time_max_s")
    if isinstance(slew, (int, float)) and isinstance(tmax, (int, float)) and slew >= tmax:
        bad.append(f"t_slew_s {slew:g} >= lock_time_max_s {tmax:g}: acquisition does not close")
    return bad


def write_state(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    os.replace(tmp, path)


def memory(args, state, now):
    mr = _load("memory_root", HERE.parent / "skills" / "analog-memory-keeper" / "memory_root.py")
    d = mr.resolve_memory_root(args.memory_root) / args.domain
    d.mkdir(parents=True, exist_ok=True)
    runs = state.setdefault("memory_runs", {})
    run_id = runs.setdefault(args.agent, f"{args.domain}_{now:%Y%m%d_%H%M%S}")
    exp = d / "experiences.jsonl"
    lines = [json.loads(x) for x in exp.read_text().splitlines() if x.strip()] if exp.exists() else []
    rec = next((x for x in lines if x.get("run_id") == run_id), None)
    if rec is None:
        rec = {"run_id": run_id, "domain": args.domain, "design_name": state.get("design_name"),
               "pdk": (state.get("constraints") or {}).get("pdk"), "stages_completed": [],
               "key_metrics": {}, "issues_encountered": [], "fixes_applied": [],
               "signoff_achieved": False, "notes": ""}
        lines.append(rec)
    rec["timestamp"] = now.isoformat()
    if args.stage not in rec["stages_completed"]:
        rec["stages_completed"].append(args.stage)
    rec["key_metrics"].update(json.loads(args.metrics) if args.metrics else {})
    if args.decision != "proceed" and args.reason:
        rec["issues_encountered"].append(f"{args.stage}: {args.reason}")
    exp.write_text("".join(json.dumps(x) + "\n" for x in lines))
    (d / "run_state.md").write_text(
        f"run_id: {run_id}\ndesign_name: {state.get('design_name')}\nagent: {args.agent}\n"
        f"last_stage: {args.stage}\nlast_decision: {args.decision}\nupdated: {now.isoformat()}\n")
    return str(exp)


def main():
    ap = argparse.ArgumentParser(usage=__doc__.split("\n\n")[1])
    for opt in ("agent", "stage", "decision", "reason", "constraint-ref", "domain", "metrics",
                "memory-root"):
        ap.add_argument("--" + opt)
    ap.add_argument("--confidence", default="medium")
    ap.add_argument("--failure-class", default="none")
    ap.add_argument("--retry", default=None)
    ap.add_argument("--next", default=None)
    ap.add_argument("--produced", nargs="*", default=[])
    ap.add_argument("--used", nargs="*", default=[])
    ap.add_argument("--verify", nargs="*")
    a = ap.parse_args()
    path = wrap.state_path().resolve()
    state = wrap.load_state()
    root = path.parent
    if a.verify is not None:
        bad = stale(state, a.verify, root)
        print(json.dumps({"ok": not bad, "stale": [f"{f}: {why}" for f, why in bad]}, indent=2))
        return 3 if bad else 0
    if not (a.agent and a.stage and a.decision):
        ap.error("--agent, --stage and --decision are required")
    bad = stale(state, a.used, root)
    if bad:
        print(json.dumps({"ok": False, "stale": [f"{f}: {why}" for f, why in bad],
                          "hint": "reconcile: re-run the stage that owns the file, or re-record it "
                                  "with --produced before consuming it"}, indent=2))
        return 3
    unmet = gate(state, a.stage, a.decision, json.loads(a.metrics) if a.metrics else {})
    if unmet:
        print(json.dumps({"ok": False, "unmet_signoff": unmet}, indent=2))
        return 3
    now = datetime.datetime.now(datetime.timezone.utc)
    arts = state.setdefault("artifacts", {})
    for f in a.produced:
        arts[key(f, root)] = {"sha256": sha(f), "stage": a.stage, "agent": a.agent,
                              "timestamp": now.isoformat()}
    retry = a.retry or {"none": "none"}.get(a.failure_class, "escalate" if a.decision == "escalate" else "refine")
    entry = {"timestamp": now.isoformat(), "agent": a.agent, "stage": a.stage, "decision": a.decision,
             "confidence": a.confidence, "failure_class": a.failure_class, "retry_strategy": retry,
             "suggested_next_step": a.next or ("proceed" if a.decision == "proceed" else "escalate"),
             "reason": a.reason or "", "constraint_ref": a.constraint_ref,
             "artifacts_used": {key(f, root): sha(f) for f in a.used} or None}
    entry["memory_record"] = memory(a, state, now) if a.domain else None
    state.setdefault("history", []).append(entry)
    state["updated_at"] = now.isoformat()
    write_state(path, state)
    print(json.dumps({"ok": True, "history_len": len(state["history"]), "memory": entry["memory_record"],
                      "produced": [key(f, root) for f in a.produced]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
