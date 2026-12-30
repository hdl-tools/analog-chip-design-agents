"""Regression tests for the sign-off gates: each test pins one way a design could previously
pass sign-off (or lose state) when it should not. No EDA tool is needed: fake binaries only."""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from test_wrappers import REPO, TOOLS, _evidence, _exe, _run, _stage_done, _state

SCHEMA = json.loads((REPO / "plugins/meta/skills/analog-pipeline-orchestration/design_state.schema.json")
                    .read_text())


def _sh_wrapper(name: str, tool_body: str, d: Path):
    """Run plugins/infrastructure/tools/wrap-<name>.sh against a fake <name> binary."""
    _exe(d, name, tool_body)
    res = subprocess.run(["bash", str(TOOLS / f"wrap-{name}.sh"), "x"], cwd=d, capture_output=True,
                         text=True, timeout=60, env={"PATH": f"{d}:/usr/bin:/bin", "TMPDIR": str(d)})
    return res, json.loads(res.stdout)


# ---- wrapper parsers -------------------------------------------------------------------------

@pytest.mark.parametrize("line", ["ERROR : Netlists don't match", "LVS: Netlists do not match"])
def test_klayout_lvs_mismatch_fails(tmp_path, line):
    _, out = _sh_wrapper("klayout", f'echo "{line}"\n', tmp_path)
    assert out["summary"]["lvs_match"] is False and out["status"] == "FAIL", out
    _exe(tmp_path, "klayout", f'echo "{line}"\n')
    _, out = _run(["--", "klayout", "-b", "-r", "lvs.lylvs"], tmp_path, [tmp_path])
    assert out["status"] == "FAIL" and out["summary"]["lvs_mismatch"] is True, out


def test_klayout_lvs_match_passes(tmp_path):
    _, out = _sh_wrapper("klayout", 'echo "Congratulations! Netlists match."\n', tmp_path)
    assert out["summary"]["lvs_match"] is True and out["status"] == "PASS", out


def test_magic_drc_count_fails(tmp_path):
    _, out = _sh_wrapper("magic", 'echo "Total DRC errors found: 12"\n', tmp_path)
    assert out["summary"]["drc_violations"] == 12 and out["status"] == "FAIL", out
    _, out = _sh_wrapper("magic", 'echo "Total DRC errors found: 0"\n', tmp_path)
    assert out["summary"]["drc_violations"] == 0 and out["status"] == "PASS", out
    _exe(tmp_path, "magic", 'echo "Total DRC errors found: 3"\n')
    _, out = _run(["--", "magic", "-dnull", "-noconsole", "drc.tcl"], tmp_path, [tmp_path])
    assert out["status"] == "FAIL" and out["summary"]["drc_violations"] == 3, out


def test_spice_measure_parsing_is_strict(tmp_path):
    body = 'echo "date = 2024.01.02"\necho "status = Error"\necho "vout = 1.5e-3"\n'
    _, out = _sh_wrapper("ngspice", body, tmp_path)
    assert out["summary"]["measures"] == {"vout": pytest.approx(1.5e-3)}, out
    _exe(tmp_path, "ngspice", body)
    res, out = _run(["--", "ngspice", "-b", "tb.cir"], tmp_path, [tmp_path])
    assert out["summary"]["measures"] == {"vout": pytest.approx(1.5e-3)}, (res.stderr, out)


def test_wrap_tool_quoted_args_do_not_crash(tmp_path):
    _exe(tmp_path, "echo2", 'echo "$@"\n')
    res, out = _run(["--", "echo2", "it's a test"], tmp_path, [tmp_path])
    assert res.returncode == 0 and out["status"] == "PASS", (res.stderr, out)


FAKE_BSUB_NO_ID = """# a site submit wrapper that never prints a job id; returns the job's rc
while [[ $# -gt 0 && $1 == -* ]]; do shift; done
"$@"
"""


def test_farm_job_that_ran_and_failed_is_not_rerun_locally(tmp_path):
    runs = tmp_path / "runs"
    _exe(tmp_path, "bsub", FAKE_BSUB_NO_ID)
    _exe(tmp_path, "adice5", f'echo run >> {runs}\necho "vout = 1"\nexit 5\n')
    for fallback in (True, False):
        runs.unlink(missing_ok=True)
        _state(tmp_path, scheduler="lsf", required=True, local_fallback=fallback,
               queues={"default": "q"}, submit=["bsub", "-K"])
        res, out = _run(["--farm", "--", "adice5", "tb.use"], tmp_path, [tmp_path])
        assert res.returncode == 5 and out["job"]["state"] == "exit", out
        assert runs.read_text().count("run") == 1, "tool ran twice"
        assert out["summary"]["measures"]["vout"] == 1.0, "the job's own log was overwritten"


# ---- stage-done: state integrity -------------------------------------------------------------

def test_corrupt_state_is_never_replaced(tmp_path):
    mem = tmp_path / "mem"
    bad = '{"history": [{"stage": "x"}], "fix_requests": [{"id": "fr-1", "status": "open"}],}'
    (tmp_path / "design_state.json").write_text(bad)
    res, out = _stage_done(["--agent", "analog-pipeline-orchestrator", "--stage", "pipeline_complete",
                            "--decision", "proceed"], tmp_path, mem)
    assert res.returncode == 3 and "not valid JSON" in out["error"], out
    assert (tmp_path / "design_state.json").read_text() == bad


def test_parallel_stage_done_loses_nothing(tmp_path):
    mem = tmp_path / "mem"
    (tmp_path / "design_state.json").write_text("{}")

    def one(i):
        return _stage_done(["--agent", f"a{i}", "--domain", "sim", "--stage", f"s{i}",
                            "--decision", "escalate", "--failure-class", "spec_violation",
                            "--reason", "r"], tmp_path, mem)[0].returncode
    with ThreadPoolExecutor(10) as ex:
        assert list(ex.map(one, range(20))) == [0] * 20
    st = json.loads((tmp_path / "design_state.json").read_text())
    assert len(st["history"]) == 20
    assert len((mem / "sim" / "experiences.jsonl").read_text().splitlines()) == 20


# ---- stage-done: input validation ------------------------------------------------------------

def test_decision_and_confidence_are_validated(tmp_path):
    mem = tmp_path / "mem"
    (tmp_path / "design_state.json").write_text("{}")
    base = ["--agent", "a", "--stage", "pipeline_complete"]
    cmd = [sys.executable, str(TOOLS / "stage-done.py"), "--memory-root", str(mem)]
    for extra in (["--decision", "Proceed", "--confidence", "high"],
                  ["--decision", "proceed"],  # no --confidence
                  ["--decision", "proceed", "--confidence", "high", "--failure-class", "bogus"]):
        res = subprocess.run(cmd + base + extra, cwd=tmp_path, capture_output=True, text=True)
        assert res.returncode == 2, (extra, res.stdout, res.stderr)
    assert json.loads((tmp_path / "design_state.json").read_text()) == {}


def test_retry_strategy_follows_schema(tmp_path):
    mem = tmp_path / "mem"
    (tmp_path / "design_state.json").write_text(json.dumps({"format_version": "1.0"}))
    for fc in ("spec_violation", "convergence", "tool_error", "drc_lvs", "spec_gap", "none"):
        res, out = _stage_done(["--agent", "a", "--stage", "s", "--decision",
                                "escalate" if fc != "none" else "proceed", "--failure-class", fc],
                               tmp_path, mem)
        assert res.returncode == 0, out
    hist = json.loads((tmp_path / "design_state.json").read_text())["history"]
    v = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/historyEntry"})
    for h in hist:
        assert not list(v.iter_errors(h)), h
    res = subprocess.run([sys.executable, str(TOOLS / "stage-done.py"), "--agent", "a", "--stage", "s",
                          "--decision", "escalate", "--confidence", "low", "--failure-class",
                          "spec_violation", "--retry", "escalate"], cwd=tmp_path, capture_output=True, text=True)
    assert res.returncode == 2 and "conflicts" in res.stderr


def test_malformed_inputs_are_refused_not_crashed(tmp_path):
    mem = tmp_path / "mem"
    st = {"architecture": {"loop_budget": {"contract": {"kvco": [1, 2]}}},
          "history": [{"stage": "topology_selection", "decision": "proceed"}]}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    sz = ["--agent", "circuit-design-orchestrator", "--stage", "design_review", "--decision", "proceed"]
    for m in ('{"kvco": true}', '{"kvco": []}', "[1]", "not json"):
        res, out = _stage_done(sz + ["--metrics", m], tmp_path, mem)
        assert res.returncode == 3 and not res.stderr, (m, res.stderr, out)
    st["architecture"]["loop_budget"]["contract"] = {"kvco": [1]}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    res, out = _stage_done(sz + ["--metrics", '{"kvco": 1.5}'], tmp_path, mem)
    assert res.returncode == 3 and "not a numeric" in out["unmet_signoff"][0], out
    res, out = _stage_done(["--agent", "x", "--stage", "s", "--decision", "proceed",
                            "--used", "nope.ckt"], tmp_path, mem)
    assert res.returncode == 3 and "missing" in out["stale"][0], out
    res, out = _stage_done(["--verify", "nope.ckt"], tmp_path, mem)
    assert res.returncode == 3 and "missing" in out["stale"][0], out


def test_closed_loop_lock_time_must_be_numeric(tmp_path):
    mem = tmp_path / "mem"
    st = {"constraints": {"closed_loop": {"lock_time_max_s": "5e-6"}},
          "architecture": {"loop_budget": {"t_slew_s": 9e-3, "contract": {"k": [1, 2]},
                                           "requires_simulation": ["pm_deg"]}}}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    res, out = _stage_done(["--agent", "analog-architecture-orchestrator", "--stage", "architecture_signoff",
                            "--decision", "proceed"], tmp_path, mem)
    assert res.returncode == 3 and any("lock_time_max_s" in u for u in out["unmet_signoff"]), out


@pytest.mark.parametrize("stage", ["pipeline_complete", "pipeline_signoff"])
def test_pipeline_exit_gate_cannot_be_renamed_around(tmp_path, stage):
    mem = tmp_path / "mem"
    (tmp_path / "design_state.json").write_text(json.dumps(
        {"fix_requests": [{"id": "fr-1", "status": "fixed"}], "pending_approval": None}))
    res, out = _stage_done(["--agent", "analog-pipeline-orchestrator", "--stage", stage,
                            "--decision", "proceed"], tmp_path, mem)
    assert res.returncode == 3 and "fr-1" in out["unmet_signoff"][0], out


# ---- stage-done: evidence --------------------------------------------------------------------

def test_signoff_needs_passing_evidence(tmp_path):
    mem = tmp_path / "mem"
    (tmp_path / "design_state.json").write_text(
        json.dumps({"physical_verification": {"density_disposition": "waived_to_chip_fill"}}))
    args = ["--agent", "physical-verification-orchestrator", "--stage", "pv_signoff", "--decision", "proceed"]
    res, out = _stage_done(args, tmp_path, mem)
    assert res.returncode == 3 and "no --evidence" in out["unmet_signoff"][0], out
    # a FAIL run is not evidence, even if its JSON summary was edited to say PASS
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _exe(bindir, "calibre", 'echo "--- TOTAL RULECHECKS EXECUTED = 40"\necho "--- TOTAL RESULTS GENERATED = 3 (5)"\n')
    _, ev = _run(["--", "calibre", "-drc", "r.tvf"], tmp_path, [bindir])
    forged = dict(ev, status="PASS")
    Path(ev["summary_json"]).write_text(json.dumps(forged))
    res, out = _stage_done(args + ["--evidence", ev["summary_json"]], tmp_path, mem)
    assert res.returncode == 3 and "not sign-off evidence" in out["unmet_signoff"][0], out
    # a missing log cannot be checked
    gone = dict(ev, raw_log=str(tmp_path / "gone.log"))
    (tmp_path / "gone.json").write_text(json.dumps(gone))
    res, out = _stage_done(args + ["--evidence", str(tmp_path / "gone.json")], tmp_path, mem)
    assert res.returncode == 3 and "not found" in out["unmet_signoff"][0], out
    # a clean run is
    _exe(bindir, "calibre", 'echo "--- TOTAL RULECHECKS EXECUTED = 40"\necho "--- TOTAL RESULTS GENERATED = 0 (0)"\n')
    _, ev = _run(["--", "calibre", "-drc", "r.tvf"], tmp_path, [bindir])
    res, out = _stage_done(args + ["--evidence", ev["summary_json"]], tmp_path, mem)
    assert res.returncode == 0, out
    h = json.loads((tmp_path / "design_state.json").read_text())["history"][-1]
    assert h["evidence"][0]["profile"] == "calibre" and h["evidence"][0]["status"] == "PASS"


def test_metrics_must_match_evidence(tmp_path):
    mem = tmp_path / "mem"
    (tmp_path / "design_state.json").write_text("{}")
    ev = str(_evidence(tmp_path, "pm_deg = 48"))
    args = ["--agent", "circuit-simulation-orchestrator", "--stage", "sim_signoff", "--decision", "proceed",
            "--evidence", ev]
    res, out = _stage_done(args + ["--metrics", '{"pm_deg": 61}'], tmp_path, mem)
    assert res.returncode == 3 and "disagrees" in out["unmet_signoff"][0], out
    res, out = _stage_done(args + ["--metrics", '{"pm_deg": 48}'], tmp_path, mem)
    assert res.returncode == 0, out
    (tmp_path / "m.json").write_text('{"pm_deg": 61}')  # @file form, no shell quoting
    res, out = _stage_done(args + ["--metrics", f"@{tmp_path / 'm.json'}"], tmp_path, mem)
    assert res.returncode == 3 and "disagrees" in out["unmet_signoff"][0], out


# ---- stage-done: memory records --------------------------------------------------------------

def test_memory_run_closes_at_signoff_and_survives_bad_lines(tmp_path):
    mem = tmp_path / "mem"
    (mem / "sim").mkdir(parents=True)
    (mem / "sim" / "experiences.jsonl").write_text("{not json\n[1, 2]\n")
    (tmp_path / "design_state.json").write_text("{}")
    ev = str(_evidence(tmp_path))
    common = ["--agent", "circuit-simulation-orchestrator", "--domain", "sim", "--decision", "proceed"]
    for _ in range(2):
        assert _stage_done(common + ["--stage", "dc_op", "--metrics", '{"power_mw": 1.0}'],
                           tmp_path, mem)[0].returncode == 0
        assert _stage_done(common + ["--stage", "sim_signoff", "--evidence", ev],
                           tmp_path, mem)[0].returncode == 0
    recs = [json.loads(x) for x in (mem / "sim" / "experiences.jsonl").read_text().splitlines()]
    assert len(recs) == 2 and recs[0]["run_id"] != recs[1]["run_id"]
    assert all(r["signoff_achieved"] and r["stages_completed"] == ["dc_op", "sim_signoff"] for r in recs)


def test_tapeout_signoff_refuses_analytic_post_layout_pm(tmp_path):
    """Post-layout closed-loop PM must be simulated on the extracted netlist, as at sim_signoff."""
    mem = tmp_path / "mem"
    mem.mkdir()
    st = {"format_version": "1.0",
          "architecture": {"loop_budget": {"requires_simulation": ["pm_deg"]}},
          "post_layout": {"closed_loop": [{"corner": "ss", "n": 40, "pm_deg": 52,
                                           "pm_deg_source": "analytic", "netlist_reduction": "none"}]}}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    ev = str(_evidence(tmp_path))
    args = ["--agent", "post-layout-signoff-orchestrator", "--stage", "tapeout_signoff",
            "--decision", "proceed", "--evidence", ev]
    res, out = _stage_done(args, tmp_path, mem)
    assert res.returncode == 3 and "post_layout.closed_loop row 0: pm_deg" in res.stdout, res.stdout
    st["post_layout"]["closed_loop"][0]["pm_deg_source"] = "loop_gain_ac"
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    assert _stage_done(args, tmp_path, mem)[0].returncode == 0


def _tapeout(tmp_path, row, extra=None):
    mem = tmp_path / "mem"
    mem.mkdir(exist_ok=True)
    st = {"post_layout": {"closed_loop": [dict({"corner": "ss", "n": 5, "pass": True}, **row)], **(extra or {})}}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    args = ["--agent", "post-layout-signoff-orchestrator", "--stage", "tapeout_signoff",
            "--decision", "proceed", "--evidence", str(_evidence(tmp_path))]
    return _stage_done(args, tmp_path, mem)


def test_tapeout_signoff_refuses_a_failing_row(tmp_path):
    """R7: 12/12 rows failed ripple, yet nothing stopped a proceed."""
    res, out = _tapeout(tmp_path, {"pass": False, "netlist_reduction": "none"})
    assert res.returncode == 3 and "pass=false" in res.stdout, out


def test_tapeout_signoff_on_reduced_netlist_needs_full_netlist_agreement(tmp_path):
    """R6/R7: an Elmore/MOR-reduced netlist locked where the full extraction did not."""
    res, _ = _tapeout(tmp_path, {})
    assert res.returncode == 3 and "netlist_reduction missing" in res.stdout
    res, _ = _tapeout(tmp_path, {"netlist_reduction": "elmore_tau_1ps"})
    assert res.returncode == 3 and "full_netlist_check" in res.stdout
    res, _ = _tapeout(tmp_path, {"netlist_reduction": "elmore_tau_1ps"},
                      {"full_netlist_check": {"agree": False}})
    assert res.returncode == 3
    res, out = _tapeout(tmp_path, {"netlist_reduction": "elmore_tau_1ps"},
                        {"full_netlist_check": {"agree": True}})
    assert res.returncode == 0, out
    assert _tapeout(tmp_path, {"netlist_reduction": "none"})[0].returncode == 0


@pytest.mark.parametrize("pv,ok", [
    ({}, False),
    ({"density_disposition": "pass"}, False),                       # R7: "pass" with no run behind it
    ({"density_disposition": "pass", "density_pct": {"M1": 3.0, "min_rule_pct": 30}}, False),
    ({"density_disposition": "pass", "density_pct": {"M1": 35.0, "M2": 41.0, "min_rule_pct": 30}}, True),
    ({"density_disposition": "waived_to_chip_fill"}, True),
])
def test_pv_signoff_density_needs_measured_numbers(tmp_path, pv, ok):
    mem = tmp_path / "mem"
    (tmp_path / "design_state.json").write_text(json.dumps({"physical_verification": pv}))
    args = ["--agent", "physical-verification-orchestrator", "--stage", "pv_signoff", "--decision", "proceed",
            "--evidence", str(_evidence(tmp_path))]
    res, out = _stage_done(args, tmp_path, mem)
    assert (res.returncode == 0) == ok, out


def _sd(tmp_path, st, stage, agent="a"):
    mem = tmp_path / "mem"
    mem.mkdir(exist_ok=True)
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    return _stage_done(["--agent", agent, "--stage", stage, "--decision", "proceed"], tmp_path, mem)


def test_no_stage_proceeds_past_an_unresolved_escalation(tmp_path):
    """R7 G79: architecture.signoff stayed true and downstream ran while its escalation was pending."""
    st = {"pending_approval": {"type": "escalation", "status": "pending", "constraint_ref": "fr-1"}}
    res, out = _sd(tmp_path, st, "biasing")
    assert res.returncode == 3 and "unresolved" in out["unmet_signoff"][0], out
    assert _sd(tmp_path, st, "pipeline_complete")[0].returncode == 0
    st["pending_approval"].update(status="approved", approved_by="user", approved_at="t1")
    assert _sd(tmp_path, st, "biasing")[0].returncode == 0


def test_architecture_cannot_widen_its_own_contract(tmp_path):
    """R7 G78: two re-budgets widened Kvco to fit silicon and proposed cutting the derate."""
    lb = {"t_slew_s": 1e-6, "contract": {"kvco": [250e6, 450e6]}, "requires_simulation": ["pm_deg"],
          "requires_simulation_recipes": {"pm_deg": {"stage": "sim_signoff"}}, "vco": {"speed_derate": 1.5}}
    st = {"constraints": {"closed_loop": {"lock_time_max_s": 5e-6}}, "architecture": {"loop_budget": lb}}
    assert _sd(tmp_path, st, "architecture_signoff")[0].returncode == 0
    st = json.loads((tmp_path / "design_state.json").read_text())
    st["architecture"]["loop_budget"]["contract"]["kvco"] = [300e6, 450e6]  # narrowing is fine
    assert _sd(tmp_path, st, "architecture_signoff")[0].returncode == 0
    st = json.loads((tmp_path / "design_state.json").read_text())
    st["architecture"]["loop_budget"]["contract"]["kvco"] = [300e6, 1e9]
    st["architecture"]["loop_budget"]["vco"]["speed_derate"] = 1.34
    res, out = _sd(tmp_path, st, "architecture_signoff")
    assert res.returncode == 3 and len(out["unmet_signoff"]) == 2, out
    st["pending_approval"] = {"status": "approved", "approved_by": "user", "approved_at": "t1"}
    assert _sd(tmp_path, st, "architecture_signoff")[0].returncode == 0


def test_design_review_refuses_a_provisional_lvs_device_map(tmp_path):
    """R7 G84: a device map inferred from deck files reached PV unverified."""
    m = tmp_path / "map.json"
    st = {"pdk": {"lvs_device_map": "map.json"}}
    m.write_text(json.dumps({"status": "inferred from deck files, unverified", "map": {}}))
    res, out = _sd(tmp_path, st, "design_review")
    assert res.returncode == 3 and "not verified" in out["unmet_signoff"][0], out
    m.write_text(json.dumps({"verified": True, "verified_by": "deck DEVICE MN(N) MP(P)", "map": {}}))
    assert _sd(tmp_path, st, "design_review")[0].returncode == 0
