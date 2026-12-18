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
                                           "pm_deg_source": "analytic"}]}}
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
