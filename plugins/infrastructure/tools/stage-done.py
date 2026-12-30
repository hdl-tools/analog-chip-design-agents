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
in each post_layout.closed_loop row; both refuse a row with pass=false. tapeout_signoff also needs
netlist_reduction in each row, and full_netlist_check.agree=true when any row is reduced.
pv_signoff needs density_disposition pass (with measured density_pct inside min/max_rule_pct)
or waived_to_chip_fill. device_sizing and design_review
proceed need --metrics reporting every loop_budget.contract key inside its range.
pipeline_complete proceed is refused while any fix_request is open/claimed/fixed and
pending_approval is null (service it, or escalate). Any other proceed is refused while
pending_approval is unresolved (status not approved/rejected). A later architecture_signoff that
widens a contract range or cuts a loop_budget *derate*/*margin* frozen at the previous one needs a
user-approved pending_approval. design_review proceed needs the lvs_device_map JSON to carry
verified=true and verified_by.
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


def gate(state, stage, decision, metrics=None, root=None):
    """Sign-off preconditions that prose alone did not enforce; return the unmet ones."""
    if decision != "proceed":
        return []
    pa = state.get("pending_approval")
    if isinstance(pa, dict) and pa.get("status") not in ("approved", "rejected") \
            and stage not in PIPELINE_EXIT:
        return [f"pending_approval ({pa.get('type')}: {pa.get('constraint_ref') or pa.get('reason')}) "
                "is unresolved: no stage proceeds until the user answers it"]
    hist = state.get("history") or []
    if not isinstance(hist, list):
        return ["history must be a list"]
    if stage == "device_sizing" and last(hist, ("topology_selection",)) <= last(hist, ("architecture_signoff",)):
        return ["topology_selection not recorded after the latest architecture_signoff: "
                "record it (gated) before device_sizing"]
    if stage in ("device_sizing", "design_review"):
        bad = device_map_unverified(state, root) if stage == "design_review" else []
        return bad + out_of_contract(get(state, "architecture.loop_budget.contract"), metrics or {})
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
        rows = rows or []
        bad = [f"{where} row {i}: {k} not simulated" for i, r in enumerate(rows)
               for k in req if not isinstance(r, dict) or r.get(k) is None
               or r.get(k + "_source") == "analytic"]
        bad += [f"{where} row {i} ({r.get('corner')}, N={r.get('n')}) has pass=false: a failing "
                "case is not sign-off; fix it or escalate" for i, r in enumerate(rows)
                if isinstance(r, dict) and r.get("pass") is False]
        if stage == "tapeout_signoff":
            red = [r.get("netlist_reduction") if isinstance(r, dict) else None for r in rows]
            bad += [f"{where} row {i}: netlist_reduction missing: state \"none\" (full extracted "
                    "netlist) or the reduction used" for i, x in enumerate(red) if not x]
            if any(x and x != "none" for x in red) and \
                    get(state, "post_layout.full_netlist_check.agree") is not True:
                bad.append("rows use a reduced netlist but post_layout.full_netlist_check.agree is not "
                           "true: run the worst case(s) on the full extracted netlist and compare")
        return bad
    if stage == "pv_signoff":
        pv = get(state, "physical_verification") or get(state, "pv") or {}
        disp, dens = pv.get("density_disposition"), pv.get("density_pct")
        if disp not in ("pass", "waived_to_chip_fill"):
            return [f"physical_verification.density_disposition is {disp!r}: run the density checks "
                    "and set pass or waived_to_chip_fill"]
        if disp == "pass":
            lo = dens.get("min_rule_pct") if isinstance(dens, dict) else None
            layers = {k: v for k, v in (dens or {}).items() if k not in ("min_rule_pct", "max_rule_pct")}
            hi = dens.get("max_rule_pct") if isinstance(dens, dict) else None
            if not num(lo) or not layers or not all(num(v) for v in layers.values()):
                return ["density pass needs measured physical_verification.density_pct {layer: pct, "
                        "min_rule_pct: N}: a rulecheck reported NOT EXECUTED is not a pass"]
            return [f"density {k} {v:g}% outside [{lo:g}, {hi if num(hi) else 100:g}]%"
                    for k, v in layers.items() if v < lo or (num(hi) and v > hi)]
        return []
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
    """constraints limits relaxed since spec_capture froze them (a *max* raised or a *min* lowered).
    Only the user relaxes a spec: an approved pending_approval from the user re-freezes it."""
    frozen = state.get("spec_frozen")
    if not isinstance(frozen, dict):
        return []
    now = dict(leaves(state.get("constraints")))
    bad = []
    for k, old in leaves(frozen):
        new, leaf = now.get(k), k.rsplit(".", 1)[-1]
        if not (num(old) and num(new)):
            continue
        if ("max" in leaf and new > old) or ("min" in leaf and new < old):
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
        meas = summary.get("measures") or (ev.get("summary") or {}).get("measures") or {}
        for k, v in (metrics or {}).items():
            if k in meas and num(v) and num(meas[k]) and not math.isclose(v, meas[k], rel_tol=1e-6, abs_tol=1e-15):
                bad.append(f"--metrics {k}={v:g} disagrees with {meas[k]:g} measured in {log}")
        recs.append({"file": f, "tool": ev.get("tool"), "profile": pname, "status": status,
                     "raw_log": log, "job_id": job.get("id") if isinstance(job, dict) else None})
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
    unmet = gate(state, a.stage, a.decision, metrics, root)
    pa = state.get("pending_approval") or {}
    user_ok = (pa.get("status") == "approved" and pa.get("approved_by") == "user"
               and pa.get("approved_at") != state.get("spec_frozen_approval"))
    if a.decision == "proceed" and not user_ok:
        unmet += spec_loosened(state)
        if a.stage == "architecture_signoff":
            unmet += contract_widened(state)
    evidence = []
    if a.evidence or needs_evidence(a.stage, a.decision):
        evidence, ev_bad = check_evidence(a.evidence, metrics)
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
    if a.decision == "proceed" and (a.stage == "spec_capture" or user_ok) and state.get("constraints"):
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
