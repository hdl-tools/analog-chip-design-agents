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
    (tmp_path / "design_state.json").write_text("{}")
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
          "pipeline_config": {"required_signoffs": ["tapeout_signoff"]},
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


# ---- tape-out gate: pipeline_config.required_signoffs ------------------------------------------

def _h(stage, decision="proceed", evidence=True):
    return {"stage": stage, "decision": decision, "agent": "x",
            "evidence": [{"summary_json": "s.json"}] if evidence else None}


def _tapeout(tmp_path, state, stage="tapeout_signoff", agent="post-layout-signoff-orchestrator"):
    mem = tmp_path / "mem"
    mem.mkdir(exist_ok=True)
    (tmp_path / "design_state.json").write_text(json.dumps({"format_version": "1.0", **state}))
    args = ["--agent", agent, "--stage", stage, "--decision", "proceed"]
    if stage == "tapeout_signoff":
        args += ["--evidence", str(_evidence(tmp_path))]
    return _stage_done(args, tmp_path, mem)


def test_tapeout_default_list_applies_when_unset(tmp_path):
    res, out = _tapeout(tmp_path, {})
    assert res.returncode == 3, out
    missing = {u.split()[2] for u in out["unmet_signoff"]}
    assert missing == {"architecture_signoff", "design_review", "sim_signoff", "layout_check",
                       "pv_signoff", "pex_signoff", "reliability_signoff"}, out


def test_tapeout_passes_when_every_required_signoff_proceeded(tmp_path):
    req = ["architecture_signoff", "sim_signoff", "pv_signoff", "tapeout_signoff"]
    hist = [_h("architecture_signoff", evidence=False), _h("sim_signoff"), _h("pv_signoff")]
    res, out = _tapeout(tmp_path, {"pipeline_config": {"required_signoffs": req}, "history": hist})
    assert res.returncode == 0, out


@pytest.mark.parametrize("hist,why", [
    ([_h("pv_signoff"), _h("pv_signoff", decision="escalate")], "latest entry is 'escalate'"),
    ([_h("pv_signoff", evidence=False)], "no evidence recorded"),
    ([], "not recorded"),
])
def test_tapeout_refuses_unmet_required_signoff(tmp_path, hist, why):
    st = {"pipeline_config": {"required_signoffs": ["pv_signoff", "tapeout_signoff"]}, "history": hist}
    res, out = _tapeout(tmp_path, st)
    assert res.returncode == 3 and why in out["unmet_signoff"][0], out


@pytest.mark.parametrize("req", [[], "pv_signoff", [""]])
def test_tapeout_refuses_malformed_required_list(tmp_path, req):
    res, out = _tapeout(tmp_path, {"pipeline_config": {"required_signoffs": req}})
    assert res.returncode == 3 and "non-empty list" in out["unmet_signoff"][0], out


def test_pipeline_complete_checks_required_list_including_tapeout(tmp_path):
    st = {"pipeline_config": {"required_signoffs": ["sim_signoff", "tapeout_signoff"]},
          "history": [_h("sim_signoff")]}
    res, out = _tapeout(tmp_path, st, stage="pipeline_complete", agent="analog-pipeline-orchestrator")
    assert res.returncode == 3 and "tapeout_signoff not recorded" in out["unmet_signoff"][0], out
    st["history"].append(_h("tapeout_signoff"))
    res, out = _tapeout(tmp_path, st, stage="pipeline_complete", agent="analog-pipeline-orchestrator")
    assert res.returncode == 0, out


def test_pipeline_complete_without_list_is_not_tapeout_gated(tmp_path):
    """A front-end-only run (no required_signoffs set) can still complete."""
    res, out = _tapeout(tmp_path, {}, stage="pipeline_complete", agent="analog-pipeline-orchestrator")
    assert res.returncode == 0, out


# ---- ADC/DAC sign-off: constraints.converter -------------------------------------------------

CONV_SPEC = {"type": "adc", "resolution_bits": 10, "fs_hz": 1e8, "inl_lsb_max": 1.0,
             "dnl_lsb_max": 0.5, "enob_min": 9.0, "sfdr_dbc_min": 65, "thd_db_max": -62,
             "no_missing_codes": True}


def _conv_row(**kw):
    row = {"corner": "ss_125", "fin_hz": 4.9e7, "amp_dbfs": -1, "snr_db": 58, "sndr_db": 57.5,
           "sfdr_dbc": 70, "thd_db": -68, "enob": 9.26, "pass": True}
    return {**row, **kw}


def _conv_signoff(tmp_path, converter, stage="sim_signoff", spec=CONV_SPEC):
    mem = tmp_path / "mem"
    mem.mkdir(exist_ok=True)
    block = "sim" if stage == "sim_signoff" else "post_layout"
    st = {"format_version": "1.0", "constraints": {"converter": spec}, block: {"converter": converter},
          "pipeline_config": {"required_signoffs": [stage]}}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    args = ["--agent", "circuit-simulation-orchestrator", "--stage", stage, "--decision", "proceed",
            "--evidence", str(_evidence(tmp_path))]
    return _stage_done(args, tmp_path, mem)


GOOD_STATIC = {"inl_lsb": -0.8, "dnl_lsb": 0.4, "missing_codes": 0, "monotonic": True}


@pytest.mark.parametrize("stage", ["sim_signoff", "tapeout_signoff"])
def test_converter_signoff_passes_inside_limits(tmp_path, stage):
    res, out = _conv_signoff(tmp_path, {"static": GOOD_STATIC, "dynamic": [_conv_row()]}, stage)
    assert res.returncode == 0, out


@pytest.mark.parametrize("converter,why", [
    (None, "missing: run converter_characterization"),
    ({"dynamic": [_conv_row()]}, "static missing"),
    ({"static": {"dnl_lsb": 0.4}, "dynamic": [_conv_row()]}, "inl_lsb not reported"),
    ({"static": {**GOOD_STATIC, "inl_lsb": -1.3}, "dynamic": [_conv_row()]}, "inl_lsb -1.3 > limit 1"),
    ({"static": {**GOOD_STATIC, "missing_codes": 2}, "dynamic": [_conv_row()]}, "no missing codes"),
    ({"static": GOOD_STATIC, "dynamic": []}, "dynamic rows missing"),
    ({"static": GOOD_STATIC, "dynamic": [_conv_row(enob=8.7)]}, "enob 8.7 < limit 9"),
    ({"static": GOOD_STATIC, "dynamic": [_conv_row(sfdr_dbc=60)]}, "sfdr_dbc 60 < limit 65"),
    ({"static": GOOD_STATIC, "dynamic": [_conv_row(thd_db=-55)]}, "thd_db -55 > limit -62"),
    ({"static": GOOD_STATIC, "dynamic": [_conv_row(enob=None)]}, "enob not reported"),
    ({"static": GOOD_STATIC, "dynamic": [_conv_row(**{"pass": False})]}, "does not pass"),
])
def test_converter_signoff_refused(tmp_path, converter, why):
    res, out = _conv_signoff(tmp_path, converter)
    assert res.returncode == 3 and any(why in u for u in out["unmet_signoff"]), out


def test_no_converter_constraint_no_gate(tmp_path):
    res, out = _conv_signoff(tmp_path, None, spec=None)
    assert res.returncode == 0, out


# ---- power-up rows and full-chip DRC/ERC --------------------------------------------------------

def _pu_row(**kw):
    row = {"corner": "ss_125", "ramp_s": 1e-2, "sequence": ["avdd", "dvdd"], "started": True,
           "startup_time_s": 2e-5, "inrush_peak_a": 4e-3, "back_power": False, "pass": True}
    return {**row, **kw}


def _signoff(tmp_path, stage, state, agent="circuit-simulation-orchestrator"):
    mem = tmp_path / "mem"
    mem.mkdir(exist_ok=True)
    st = {"format_version": "1.0", "pipeline_config": {"required_signoffs": [stage]}, **state}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    args = ["--agent", agent, "--stage", stage, "--decision", "proceed",
            "--evidence", str(_evidence(tmp_path))]
    return _stage_done(args, tmp_path, mem)


PU_SPEC = {"startup_time_max_s": 5e-5, "inrush_max_a": 1e-2}


def test_power_up_rows_pass(tmp_path):
    res, out = _signoff(tmp_path, "sim_signoff",
                        {"constraints": {"power_up": PU_SPEC}, "sim": {"power_up": [_pu_row()]}})
    assert res.returncode == 0, out


def test_power_up_not_required_without_constraint_or_rows(tmp_path):
    res, out = _signoff(tmp_path, "sim_signoff", {"sim": {"power_up": []}})
    assert res.returncode == 0, out


@pytest.mark.parametrize("rows,why", [
    ([], "sim.power_up rows missing: constraints.power_up is set"),
    ([_pu_row(started=False)], "block did not start"),
    ([_pu_row(**{"pass": False})], "does not pass"),
    ([_pu_row(back_power="dvdd via ESD")], "back-powering"),
    ([_pu_row(startup_time_s=9e-5)], "startup_time_s 9e-05 > limit 5e-05"),
    ([_pu_row(inrush_peak_a=None)], "inrush_peak_a not reported"),
])
def test_power_up_rows_refused(tmp_path, rows, why):
    res, out = _signoff(tmp_path, "sim_signoff",
                        {"constraints": {"power_up": PU_SPEC}, "sim": {"power_up": rows}})
    assert res.returncode == 3 and any(why in u for u in out["unmet_signoff"]), out


def test_tapeout_needs_post_layout_power_up_when_sim_had_rows(tmp_path):
    st = {"sim": {"power_up": [_pu_row()]}, "post_layout": {"power_up": []}}
    res, out = _signoff(tmp_path, "tapeout_signoff", st, agent="post-layout-signoff-orchestrator")
    assert res.returncode == 3 and "post_layout.power_up rows missing" in out["unmet_signoff"][0], out
    st["post_layout"]["power_up"] = [_pu_row()]
    res, out = _signoff(tmp_path, "tapeout_signoff", st, agent="post-layout-signoff-orchestrator")
    assert res.returncode == 0, out


CLEAN_CHIP_PV = {"chip_drc_violations": 0, "chip_erc_violations": 0, "chip_antenna_violations": 0,
                 "chip_density_pass": True}


def _integration(tmp_path, ams, constraints=None):
    st = {"ams_integration": ams, "constraints": constraints or {}}
    return _signoff(tmp_path, "integration_signoff", st, agent="ams-integration-orchestrator")


def test_integration_signoff_passes_with_clean_chip_pv(tmp_path):
    res, out = _integration(tmp_path, {"chip_pv": CLEAN_CHIP_PV})
    assert res.returncode == 0, out


@pytest.mark.parametrize("ams,constraints,why", [
    ({}, None, "chip_pv missing: run chip_drc_erc"),
    ({"chip_pv": {**CLEAN_CHIP_PV, "chip_drc_violations": 3}}, None, "chip_drc_violations is 3"),
    ({"chip_pv": {**CLEAN_CHIP_PV, "chip_erc_violations": None}}, None, "chip_erc_violations not reported"),
    ({"chip_pv": {**CLEAN_CHIP_PV, "chip_antenna_violations": 1}}, None, "chip_antenna_violations is 1"),
    ({"chip_pv": {**CLEAN_CHIP_PV, "chip_density_pass": False}}, None, "chip_density_pass"),
    ({"chip_pv": CLEAN_CHIP_PV, "power_up_pass": False}, {"power_up": PU_SPEC}, "power_up_pass is not true"),
])
def test_integration_signoff_refused(tmp_path, ams, constraints, why):
    res, out = _integration(tmp_path, ams, constraints)
    assert res.returncode == 3 and any(why in u for u in out["unmet_signoff"]), out


# ---- P0-1: direction-aware spec_loosened, multi-corner evidence, analog/RF/MC/PV & staleness ----

def test_spec_loosened_catches_analog_rf_keys_deletion_and_no_spec_capture(tmp_path):
    """Direction-aware spec freeze catches loosening on specs without 'min'/'max' in their name,
    catches key removal/nulling, and freezes on the first proceed even without spec_capture."""
    mem = tmp_path / "mem"
    mem.mkdir()
    f = tmp_path / "design_state.json"
    base = {"format_version": "1.0",
            "constraints": {"specs": {"dc_gain_db": 60, "power_mw": 2.0, "phase_margin_deg": 60},
                            "rf_specs": {"nf_db": 2.5, "gain_db": 18, "iip3_dbm": -5}}}
    f.write_text(json.dumps(base))

    def sd(stage):
        return _stage_done(["--agent", "circuit-design-orchestrator", "--stage", stage,
                            "--decision", "proceed"], tmp_path, mem)

    # First proceed (starting directly at topology_selection, no spec_capture) freezes constraints.
    assert sd("topology_selection")[0].returncode == 0
    # Tightening is allowed: dc_gain_db 60 -> 65, power_mw 2.0 -> 1.5, nf_db 2.5 -> 2.0
    st = json.loads(f.read_text())
    st["constraints"]["specs"]["dc_gain_db"] = 65
    st["constraints"]["specs"]["power_mw"] = 1.5
    st["constraints"]["rf_specs"]["nf_db"] = 2.0
    f.write_text(json.dumps(st))
    assert sd("biasing")[0].returncode == 0

    # Loosening a higher-is-better spec without "min" in its name (dc_gain_db 60 -> 50) must fail.
    st = json.loads(f.read_text())
    st["constraints"]["specs"]["dc_gain_db"] = 50
    f.write_text(json.dumps(st))
    res, out = sd("biasing")
    assert res.returncode == 3 and any("dc_gain_db" in u for u in out["unmet_signoff"]), out

    # Loosening a lower-is-better spec without "max" in its name (nf_db 2.5 -> 3.2) must fail.
    st["constraints"]["specs"]["dc_gain_db"] = 60
    st["constraints"]["rf_specs"]["nf_db"] = 3.2
    f.write_text(json.dumps(st))
    res, out = sd("biasing")
    assert res.returncode == 3 and any("nf_db" in u for u in out["unmet_signoff"]), out

    # Deleting / nulling a frozen spec key must fail.
    st["constraints"]["rf_specs"]["nf_db"] = 2.5
    st["constraints"]["specs"]["power_mw"] = None
    f.write_text(json.dumps(st))
    res, out = sd("biasing")
    assert res.returncode == 3 and any("power_mw" in u for u in out["unmet_signoff"]), out


def test_multicorner_evidence_checks_worst_case(tmp_path):
    """Multiple corner evidence files measuring the same metric aggregate to worst-case,
    allowing the worst corner metric and refusing a cherry-picked better corner."""
    mem = tmp_path / "mem"
    mem.mkdir()
    (tmp_path / "design_state.json").write_text(json.dumps({"format_version": "1.0"}))
    ev1 = str(_evidence(tmp_path, "pm_deg = 68\nnf_db = 2.1"))
    ev2 = str(_evidence(tmp_path, "pm_deg = 52\nnf_db = 2.8"))
    base = ["--agent", "circuit-simulation-orchestrator", "--stage", "sim_signoff",
            "--decision", "proceed", "--evidence", ev1, ev2]
    # Cherry-picking the better corner (68 instead of 52, or 2.1 instead of 2.8) must be refused.
    res, out = _stage_done(base + ["--metrics", '{"pm_deg": 68, "nf_db": 2.8}'], tmp_path, mem)
    assert res.returncode == 3 and any("pm_deg" in u for u in out["unmet_signoff"]), out
    res, out = _stage_done(base + ["--metrics", '{"pm_deg": 52, "nf_db": 2.1}'], tmp_path, mem)
    assert res.returncode == 3 and any("nf_db" in u for u in out["unmet_signoff"]), out
    # Reporting the true worst-case across corners (min pm_deg = 52, max nf_db = 2.8) passes.
    res, out = _stage_done(base + ["--metrics", '{"pm_deg": 52, "nf_db": 2.8}'], tmp_path, mem)
    assert res.returncode == 0, out


def test_general_analog_specs_and_yield_gated(tmp_path):
    """sim_signoff / tapeout_signoff enforce constraints.specs and constraints.yield."""
    specs = {"dc_gain_db": 60, "phase_margin_deg": 60, "power_mw": 2.0}
    yld = {"target_sigma": 3.0, "mc_samples": 200}
    good_sim = {"worst_gain_db": 64, "worst_pm_deg": 62, "power_mw": 1.6,
                "mc_yield_sigma": 3.4, "mc_samples": 200, "failing_corners": 0}
    # Passing case
    res, out = _signoff(tmp_path, "sim_signoff",
                        {"constraints": {"specs": specs, "yield": yld}, "sim": good_sim})
    assert res.returncode == 0, out
    # Failing PM (< 60)
    res, out = _signoff(tmp_path, "sim_signoff",
                        {"constraints": {"specs": specs, "yield": yld},
                         "sim": {**good_sim, "worst_pm_deg": 51}})
    assert res.returncode == 3 and any("phase_margin_deg" in u for u in out["unmet_signoff"]), out
    # Failing power (> 2.0)
    res, out = _signoff(tmp_path, "sim_signoff",
                        {"constraints": {"specs": specs, "yield": yld},
                         "sim": {**good_sim, "power_mw": 2.4}})
    assert res.returncode == 3 and any("power_mw" in u for u in out["unmet_signoff"]), out
    # Failing MC sigma (< 3.0) and MC sample count (< 200)
    res, out = _signoff(tmp_path, "sim_signoff",
                        {"constraints": {"specs": specs, "yield": yld},
                         "sim": {**good_sim, "mc_yield_sigma": 2.4, "mc_samples": 50}})
    assert res.returncode == 3
    assert any("mc_yield_sigma" in u for u in out["unmet_signoff"]), out
    assert any("mc_samples" in u for u in out["unmet_signoff"]), out
    # Failing corners > 0
    res, out = _signoff(tmp_path, "sim_signoff",
                        {"constraints": {"specs": specs, "yield": yld},
                         "sim": {**good_sim, "failing_corners": 2}})
    assert res.returncode == 3 and any("failing_corners" in u for u in out["unmet_signoff"]), out


def test_rf_specs_gated_at_rf_signoff(tmp_path):
    """rf_signoff enforces constraints.rf_specs against design_state.rf / --metrics."""
    rf_specs = {"nf_db": 2.5, "gain_db": 18, "s11_db_max": -10}
    good_rf = {"nf_db": 2.2, "gain_db": 19.5, "s11_db": -12.5}
    res, out = _signoff(tmp_path, "rf_signoff",
                        {"constraints": {"rf_specs": rf_specs}, "rf": good_rf},
                        agent="rf-design-orchestrator")
    assert res.returncode == 0, out
    res, out = _signoff(tmp_path, "rf_signoff",
                        {"constraints": {"rf_specs": rf_specs}, "rf": {**good_rf, "nf_db": 2.9}},
                        agent="rf-design-orchestrator")
    assert res.returncode == 3 and any("nf_db" in u for u in out["unmet_signoff"]), out


def test_pv_signoff_checks_violations_and_requires_drc_and_lvs_evidence(tmp_path):
    """When physical_verification is present, pv_signoff requires 0 DRC/LVS/antenna violations
    and evidence covering both DRC and LVS."""
    mem = tmp_path / "mem"
    mem.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _exe(bindir, "calibre", 'if [[ "$1" == "-lvs" ]]; then echo "OVERALL COMPARISON RESULTS"; echo "   CORRECT"; else echo "--- TOTAL RULECHECKS EXECUTED = 40"; echo "--- TOTAL RESULTS GENERATED = 0 (0)"; fi\n')
    _, drc_ev = _run(["--", "calibre", "-drc", "r.tvf"], tmp_path, [bindir])
    _, lvs_ev = _run(["--", "calibre", "-lvs", "r.tvf"], tmp_path, [bindir])

    st = {"format_version": "1.0",
          "physical_verification": {"drc_violations": 0, "lvs_errors": 0, "antenna_violations": 0,
                                    "density_disposition": "pass",
                                    "density_pct": {"M1": 35.0, "min_rule_pct": 30}}}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    base = ["--agent", "physical-verification-orchestrator", "--stage", "pv_signoff", "--decision", "proceed"]
    # DRC evidence alone without LVS evidence must be refused
    res, out = _stage_done(base + ["--evidence", drc_ev["summary_json"]], tmp_path, mem)
    assert res.returncode == 3 and any("LVS" in u for u in out["unmet_signoff"]), out
    # Non-zero violation count must be refused even with clean evidence
    st["physical_verification"]["antenna_violations"] = 1
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    res, out = _stage_done(base + ["--evidence", drc_ev["summary_json"], lvs_ev["summary_json"]], tmp_path, mem)
    assert res.returncode == 3 and any("antenna_violations" in u for u in out["unmet_signoff"]), out
    # Clean counts + both DRC and LVS evidence passes
    st["physical_verification"]["antenna_violations"] = 0
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    res, out = _stage_done(base + ["--evidence", drc_ev["summary_json"], lvs_ev["summary_json"]], tmp_path, mem)
    assert res.returncode == 0, out


def test_tapeout_refuses_stale_downstream_signoff_after_upstream_rerun(tmp_path):
    """If design_review or layout_check re-runs after pv_signoff/pex_signoff, those older
    downstream sign-offs are stale and must block tapeout_signoff."""
    req = ["design_review", "layout_check", "pv_signoff", "pex_signoff", "tapeout_signoff"]
    stale_hist = [
        _h("design_review", evidence=False),
        _h("layout_check", evidence=False),
        _h("pv_signoff"),
        _h("pex_signoff"),
        _h("design_review", evidence=False),  # schematic changed after layout/PV/PEX!
    ]
    res, out = _tapeout(tmp_path, {"pipeline_config": {"required_signoffs": req}, "history": stale_hist})
    assert res.returncode == 3 and any("stale" in u for u in out["unmet_signoff"]), out


def test_metrics_cannot_mask_failing_design_state_and_negative_offset_fails(tmp_path):
    """Passing optimistic --metrics must never hide failing design_state values; negative offset_mv
    exceeding offset_mv_max in magnitude must fail."""
    specs = {"phase_margin_deg": 60, "offset_mv_max": 5.0}
    mem = tmp_path / "mem"
    mem.mkdir()
    ev = str(_evidence(tmp_path, "PM_DEG = 65"))
    # sim has failing worst_pm_deg=48 and failing_corners=2; passing --metrics must NOT mask them
    st = {"format_version": "1.0", "constraints": {"specs": specs},
          "sim": {"worst_pm_deg": 48, "offset_mv": 2.0, "failing_corners": 2}}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    res, out = _stage_done([
        "--agent", "circuit-simulation-orchestrator", "--stage", "sim_signoff",
        "--decision", "proceed", "--evidence", ev,
        "--metrics", '{"worst_pm_deg": 65, "failing_corners": 0}',
    ], tmp_path, mem)
    assert res.returncode == 3
    assert any("phase_margin_deg" in u for u in out["unmet_signoff"]), out
    assert any("failing_corners" in u for u in out["unmet_signoff"]), out

    # Negative offset_mv = -8.0 must fail offset_mv_max = 5.0
    st["sim"] = {"worst_pm_deg": 65, "offset_mv": -8.0, "failing_corners": 0}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    res, out = _stage_done([
        "--agent", "circuit-simulation-orchestrator", "--stage", "sim_signoff",
        "--decision", "proceed", "--evidence", ev,
    ], tmp_path, mem)
    assert res.returncode == 3 and any("offset_mv_max" in u for u in out["unmet_signoff"]), out


def test_klayout_lvs_only_and_empty_pv_and_failing_magic_summary_refused(tmp_path):
    """KLayout LVS-only evidence must not satisfy DRC; empty physical_verification: {} must not
    bypass pv_gate; failing wrap-magic.sh summary must never be upgraded to PASS."""
    mem = tmp_path / "mem"
    mem.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _exe(bindir, "klayout", 'echo "Congratulations! Netlists match."\n')
    _, kl_lvs = _run(["--", "klayout", "-b", "-r", "lvs.lylvs"], tmp_path, [bindir])
    st = {"format_version": "1.0",
          "physical_verification": {"drc_violations": 0, "lvs_errors": 0, "antenna_violations": 0}}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    base = ["--agent", "physical-verification-orchestrator", "--stage", "pv_signoff", "--decision", "proceed"]
    # KLayout LVS-only must fail missing DRC evidence
    res, out = _stage_done(base + ["--evidence", kl_lvs["summary_json"]], tmp_path, mem)
    assert res.returncode == 3 and any("missing DRC" in u for u in out["unmet_signoff"]), out

    # Empty physical_verification: {} must NOT bypass pv_gate
    st["physical_verification"] = {}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    res, out = _stage_done(base + ["--evidence", kl_lvs["summary_json"]], tmp_path, mem)
    assert res.returncode == 3 and any("drc_violations" in u for u in out["unmet_signoff"]), out

    # Failing wrap-magic.sh summary ("12 DRC errors", exit 0) must be refused by stage-done --evidence
    _, magic_fail = _sh_wrapper("magic", 'echo "12 DRC errors"\n', tmp_path)
    assert magic_fail["status"] == "FAIL" and magic_fail.get("summary_json")
    (tmp_path / "design_state.json").write_text(json.dumps({"format_version": "1.0"}))
    res, out = _stage_done(base + ["--evidence", magic_fail["summary_json"]], tmp_path, mem)
    assert res.returncode == 3, out


def test_metric_direction_avoids_substring_false_positives_and_handles_uppercase(tmp_path):
    """'vdd_nominal' / 'timing_margin_ps' must not match 'min'; uppercase SPICE measures like
    PM_DEG must aggregate worst-case across multiple corner logs."""
    mem = tmp_path / "mem"
    mem.mkdir()
    f = tmp_path / "design_state.json"
    st = {"format_version": "1.0",
          "constraints": {"supply": {"vdd_nominal": 1.8}, "specs": {"phase_margin_deg": 60}}}
    f.write_text(json.dumps(st))
    assert _stage_done(["--agent", "a", "--stage", "spec_capture", "--decision", "proceed"],
                       tmp_path, mem)[0].returncode == 0
    # Changing vdd_nominal (not a min/max limit) must not trigger false 'min' substring match
    st = json.loads(f.read_text())
    st["constraints"]["supply"]["vdd_nominal"] = 1.75
    f.write_text(json.dumps(st))
    assert _stage_done(["--agent", "a", "--stage", "biasing", "--decision", "proceed"],
                       tmp_path, mem)[0].returncode == 0

    # Uppercase SPICE .measure PM_DEG across two corners must enforce worst-case (min)
    ev1 = str(_evidence(tmp_path, "PM_DEG = 70"))
    ev2 = str(_evidence(tmp_path, "PM_DEG = 61"))
    (tmp_path / "design_state.json").write_text(json.dumps({"format_version": "1.0"}))
    base = ["--agent", "circuit-simulation-orchestrator", "--stage", "sim_signoff",
            "--decision", "proceed", "--evidence", ev1, ev2]
    res, out = _stage_done(base + ["--metrics", '{"PM_DEG": 70}'], tmp_path, mem)
    assert res.returncode == 3, out
    res, out = _stage_done(base + ["--metrics", '{"PM_DEG": 61}'], tmp_path, mem)
    assert res.returncode == 0, out


def test_stale_check_catches_unlisted_upstream_rerun_and_architecture_rerun(tmp_path):
    """Even when design_review or architecture_signoff is omitted from required_signoffs,
    re-running it after pv_signoff/pex_signoff must invalidate downstream sign-offs."""
    req = ["pv_signoff", "pex_signoff", "tapeout_signoff"]
    hist = [_h("pv_signoff"), _h("pex_signoff"), _h("design_review", evidence=False)]
    res, out = _tapeout(tmp_path, {"pipeline_config": {"required_signoffs": req}, "history": hist})
    assert res.returncode == 3 and any("stale" in u for u in out["unmet_signoff"]), out

    hist2 = [_h("pv_signoff"), _h("pex_signoff"), _h("architecture_signoff", evidence=False)]
    res, out = _tapeout(tmp_path, {"pipeline_config": {"required_signoffs": req}, "history": hist2})
    assert res.returncode == 3 and any("stale" in u for u in out["unmet_signoff"]), out


def test_spec_loosened_catches_boolean_converter_relaxation(tmp_path):
    """Flipping no_missing_codes or monotonic from True to False after freeze must be refused."""
    mem = tmp_path / "mem"
    mem.mkdir()
    f = tmp_path / "design_state.json"
    st = {"format_version": "1.0",
          "constraints": {"converter": {"no_missing_codes": True, "monotonic": True}}}
    f.write_text(json.dumps(st))
    assert _stage_done(["--agent", "a", "--stage", "spec_capture", "--decision", "proceed"],
                       tmp_path, mem)[0].returncode == 0
    st = json.loads(f.read_text())
    st["constraints"]["converter"]["no_missing_codes"] = False
    f.write_text(json.dumps(st))
    res, out = _stage_done(["--agent", "a", "--stage", "biasing", "--decision", "proceed"],
                           tmp_path, mem)
    assert res.returncode == 3 and any("no_missing_codes" in u for u in out["unmet_signoff"]), out


def _pl(tmp_path, row, extra=None):
    return _tapeout(tmp_path, {"pipeline_config": {"required_signoffs": ["tapeout_signoff"]},
                               "post_layout": {"closed_loop": [dict({"corner": "ss", "n": 5, "pass": True}, **row)],
                                               **(extra or {})}})


def test_tapeout_signoff_refuses_a_failing_row(tmp_path):
    """R7: 12/12 rows failed ripple, yet nothing stopped a proceed."""
    res, out = _pl(tmp_path, {"pass": False, "netlist_reduction": "none"})
    assert res.returncode == 3 and "pass=false" in res.stdout, out


def test_tapeout_signoff_on_reduced_netlist_needs_full_netlist_agreement(tmp_path):
    """R6/R7: an Elmore/MOR-reduced netlist locked where the full extraction did not."""
    res, _ = _pl(tmp_path, {})
    assert res.returncode == 3 and "netlist_reduction missing" in res.stdout
    res, _ = _pl(tmp_path, {"netlist_reduction": "elmore_tau_1ps"})
    assert res.returncode == 3 and "full_netlist_check" in res.stdout
    res, _ = _pl(tmp_path, {"netlist_reduction": "elmore_tau_1ps"},
                      {"full_netlist_check": {"agree": False}})
    assert res.returncode == 3
    res, out = _pl(tmp_path, {"netlist_reduction": "elmore_tau_1ps"},
                        {"full_netlist_check": {"agree": True}})
    assert res.returncode == 0, out
    assert _pl(tmp_path, {"netlist_reduction": "none"})[0].returncode == 0


@pytest.mark.parametrize("pv,ok", [
    ({}, False),
    ({"density_disposition": "pass"}, False),                       # R7: "pass" with no run behind it
    ({"density_disposition": "pass", "density_pct": {"M1": 3.0, "min_rule_pct": 30}}, False),
    ({"density_disposition": "pass", "density_pct": {"M1": 35.0, "M2": 41.0, "min_rule_pct": 30}}, True),
    ({"density_disposition": "waived_to_chip_fill"}, True),
])
def test_pv_signoff_density_needs_measured_numbers(tmp_path, pv, ok):
    mem = tmp_path / "mem"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _exe(bindir, "calibre", 'if [[ "$1" == "-lvs" ]]; then echo "   CORRECT"; else echo "--- TOTAL RULECHECKS EXECUTED = 40"; echo "--- TOTAL RESULTS GENERATED = 0 (0)"; fi\n')
    evs = [_run(["--", "calibre", f, "r.tvf"], tmp_path, [bindir])[1]["summary_json"] for f in ("-drc", "-lvs")]
    pv = {"drc_violations": 0, "lvs_errors": 0, "antenna_violations": 0, **pv}
    (tmp_path / "design_state.json").write_text(json.dumps({"physical_verification": pv}))
    args = ["--agent", "physical-verification-orchestrator", "--stage", "pv_signoff", "--decision", "proceed",
            "--evidence", *evs]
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


def test_contract_widening_is_caught_at_any_stage(tmp_path):
    """R8 G92: re-budget recorded as signal_chain_budgeting skipped the architecture_signoff check."""
    lb = {"t_slew_s": 1e-6, "contract": {"icp_a": [2.55e-6, 3.45e-6]}, "requires_simulation": ["pm_deg"],
          "requires_simulation_recipes": {"pm_deg": {"stage": "sim_signoff"}}}
    st = {"constraints": {"closed_loop": {"lock_time_max_s": 5e-6}}, "architecture": {"loop_budget": lb}}
    assert _sd(tmp_path, st, "architecture_signoff")[0].returncode == 0
    st = json.loads((tmp_path / "design_state.json").read_text())
    st["architecture"]["loop_budget"]["contract"]["icp_a"] = [2.3e-6, 4e-6]
    for stage in ("signal_chain_budgeting", "biasing"):
        res, out = _sd(tmp_path, st, stage)
        assert res.returncode == 3 and any("widened" in u for u in out["unmet_signoff"]), out
    st["pending_approval"] = {"status": "approved", "approved_by": "user", "approved_at": "t1"}
    assert _sd(tmp_path, st, "signal_chain_budgeting")[0].returncode == 0
    st = json.loads((tmp_path / "design_state.json").read_text())
    st["pending_approval"] = None
    assert _sd(tmp_path, st, "biasing")[0].returncode == 0


def test_design_review_refuses_a_provisional_lvs_device_map(tmp_path):
    """R7 G84: a device map inferred from deck files reached PV unverified."""
    m = tmp_path / "map.json"
    st = {"pdk": {"lvs_device_map": "map.json"}}
    m.write_text(json.dumps({"status": "inferred from deck files, unverified", "map": {}}))
    res, out = _sd(tmp_path, st, "design_review")
    assert res.returncode == 3 and "not verified" in out["unmet_signoff"][0], out
    m.write_text(json.dumps({"verified": True, "verified_by": "deck DEVICE MN(N) MP(P)", "map": {}}))
    assert _sd(tmp_path, st, "design_review")[0].returncode == 0
