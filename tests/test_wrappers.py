"""Generic wrapper tests (no EDA tool needed).

Fake tool binaries and a fake ``bsub`` on PATH exercise the profile-driven parser and the
farm submit path of ``plugins/infrastructure/tools/wrap-tool.py``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TOOLS = REPO / "plugins" / "infrastructure" / "tools"
WRAP = TOOLS / "wrap-tool.py"

FAKE_BSUB = """# fake LSF: drop options, run the job command, report like bsub -K
while [[ $# -gt 0 && $1 == -* ]]; do
  case $1 in -K) shift ;; -o|-e|-q|-g) shift 2 ;; *) shift ;; esac
done
echo "Job <42> is submitted to queue <q_test>."
"$@"
"""


def _exe(d: Path, name: str, body: str) -> Path:
    p = d / name
    p.write_text("#!/usr/bin/env bash\n" + body)
    p.chmod(0o755)
    return p


def _run(args, cwd: Path, path_dirs=(), env=None):
    e = dict(os.environ, WRAP_LOG_DIR=str(cwd / "logs"))
    e["PATH"] = os.pathsep.join([str(p) for p in path_dirs] + [e["PATH"]])
    e.update(env or {})
    res = subprocess.run([sys.executable, str(WRAP), *args], cwd=cwd, capture_output=True,
                         text=True, timeout=60, env=e)
    return res, json.loads(res.stdout)


def _state(d: Path, **compute):
    (d / "design_state.json").write_text(json.dumps(
        {"format_version": "1.0", "pipeline_config": {"compute": compute}}))


def test_profiles_resolve():
    profiles = json.loads((TOOLS / "tool-profiles.json").read_text())
    for name, prof in profiles.items():
        if name.startswith("_"):
            continue
        assert prof.get("extends", "generic") in profiles, name
        for other in (prof.get("arg_profiles") or {}).values():
            assert other in profiles, (name, other)


def test_spectre_profile(tmp_path):
    _exe(tmp_path, "spectre", 'echo "spectre completes with 0 errors, 0 warnings, and 2 notices."\n')
    res, out = _run(["--", "spectre", "in.scs"], tmp_path, [tmp_path])
    assert res.returncode == 0 and out["status"] == "PASS" and out["profile"] == "spectre", out
    assert out["summary"]["completed"] is True and out["job"] is None
    _exe(tmp_path, "spectre", 'echo "spectre terminated prematurely due to fatal error."\n')
    _, out = _run(["--", "spectre", "in.scs"], tmp_path, [tmp_path])
    assert out["status"] == "FAIL", out


def test_calibre_drc_and_lvs(tmp_path):
    _exe(tmp_path, "calibre", 'echo "--- TOTAL RULECHECKS EXECUTED = 0"\necho "--- TOTAL RESULTS GENERATED = 0 (0)"\n')
    _, out = _run(["--", "calibre", "-drc", "-hier", "r.tvf"], tmp_path, [tmp_path])
    # zero rulechecks executed means the deck never ran: a tool_error, never a clean DRC
    assert out["status"] == "FAIL" and out["summary"]["rulechecks_executed"] == 0, out
    _exe(tmp_path, "calibre", 'echo "--- TOTAL RULECHECKS EXECUTED = 40"\necho "--- TOTAL RESULTS GENERATED = 3 (5)"\n')
    _, out = _run(["--", "calibre", "-drc", "-hier", "r.tvf"], tmp_path, [tmp_path])
    assert out["status"] == "FAIL" and out["summary"]["results"] == 3, out
    _exe(tmp_path, "calibre", 'echo "OVERALL COMPARISON RESULTS"\necho "   INCORRECT"\n')
    _, out = _run(["--", "calibre", "-lvs", "-hier", "r.tvf"], tmp_path, [tmp_path])
    assert out["profile"] == "calibre-lvs" and out["status"] == "FAIL", out
    _exe(tmp_path, "calibre", 'echo "OVERALL COMPARISON RESULTS"\necho "   CORRECT"\n')
    _, out = _run(["--", "calibre", "-lvs", "-hier", "r.tvf"], tmp_path, [tmp_path])
    assert out["status"] == "PASS" and out["summary"]["lvs_correct"] is True, out
    _exe(tmp_path, "calibre", 'echo "nothing compared"\n')
    _, out = _run(["--", "calibre", "-lvs", "r.tvf"], tmp_path, [tmp_path])
    assert out["status"] == "FAIL", out


def test_adice_measures_and_nonconvergence(tmp_path):
    _exe(tmp_path, "adice5", 'echo "vripple = 2.5e-3"\necho "tlock = 1.4e-6"\n')
    _, out = _run(["--", "adice5", "-b", "tb.use"], tmp_path, [tmp_path])
    assert out["profile"] == "adice5" and out["status"] == "PASS", out
    assert out["summary"]["measures"] == {"vripple": 2.5e-3, "tlock": 1.4e-6}
    _exe(tmp_path, "adice5", 'echo "timestep too small at t=1e-9"\n')
    _, out = _run(["--", "adice5", "-b", "tb.use"], tmp_path, [tmp_path])
    assert out["status"] == "FAIL" and out["summary"]["convergence"] is False, out


def test_unknown_tool_generic_and_missing_tool(tmp_path):
    _exe(tmp_path, "mytool", 'echo "WARNING: soft thing"\n')
    _, out = _run(["--", "mytool"], tmp_path, [tmp_path])
    assert out["profile"] == "generic" and out["status"] == "WARN", out
    res, out = _run(["--", str(tmp_path / "none")], tmp_path)
    assert res.returncode == 1 and out["status"] == "FAIL" and "tool not found" in out["errors"][0]


def test_f10_forced_batch(tmp_path):
    _exe(tmp_path, "f10", 'echo "args: $*"\n')
    res, out = _run(["--", "f10", "run.py"], tmp_path, [tmp_path])
    assert "args: -b run.py" in Path(out["raw_log"]).read_text(), out


def test_site_profile_override(tmp_path):
    site = tmp_path / "site.json"
    site.write_text(json.dumps({"mytool": {"class": "spice", "errors": "BAD"}}))
    _exe(tmp_path, "mytool", 'echo "BAD row"\n')
    _, out = _run(["--", "mytool"], tmp_path, [tmp_path], env={"WRAP_TOOL_PROFILES": str(site)})
    assert out["profile"] == "mytool" and out["status"] == "FAIL", out


def test_farm_submit_lsf(tmp_path):
    _exe(tmp_path, "bsub", FAKE_BSUB)
    _exe(tmp_path, "adice5", 'echo "vripple = 2.5e-3"\n')
    _state(tmp_path, scheduler="lsf", required=True, local_fallback=False,
           queues={"spice": "q_spice", "default": "q_def"}, job_shell="bash", job_group=None)
    res, out = _run(["--farm", "--stage", "closed_loop", "--", "adice5", "-b", "tb.use"],
                    tmp_path, [tmp_path])
    assert res.returncode == 0 and out["status"] == "PASS", (res.stderr, out)
    assert out["summary"]["measures"]["vripple"] == pytest.approx(2.5e-3)
    job = out["job"]
    assert job["id"] == "42" and job["queue"] == "q_spice" and job["stage"] == "closed_loop"
    assert job["state"] == "done" and job["rc"] == 0


FAKE_RS_BSUB = """# fake site bsub wrapper: -K needs a count; prints 'Job ID: n'; returns the job rc
[[ $1 == -K && $2 =~ ^[0-9]+$ ]] || { echo "*ERROR*, bsub: expected non-negative integer for -K option."; exit 1; }
shift 2
while [[ $# -gt 0 && $1 == -* ]]; do shift 2; done
echo "Job ID: 97346027, Queue: normal"
"$@"
"""


def test_submit_template_job_setup_and_parent_state(tmp_path):
    _exe(tmp_path, "bsub", FAKE_RS_BSUB)
    _exe(tmp_path, "adice5", 'echo "vripple = $VR"\n')
    (tmp_path / "env.sh").write_text("export VR=1.5e-3\n")
    _state(tmp_path, scheduler="lsf", required=True, local_fallback=False, queues={"default": "normal"},
           job_shell="bash", job_setup=f". {tmp_path}/env.sh",
           submit=["bsub", "-K", "2", "-q", "{queue}", "-o", "{log}"])
    scratch = tmp_path / "sim" / "tt"
    scratch.mkdir(parents=True)
    res, out = _run(["--stage", "closed_loop", "--", "adice5", "-b", "tb.use"], scratch, [tmp_path])
    assert res.returncode == 0 and out["status"] == "PASS", (res.stderr, out)
    assert out["summary"]["measures"]["vripple"] == pytest.approx(1.5e-3)
    assert out["job"]["id"] == "97346027" and out["job"]["queue"] == "normal"


def test_rs_tool_failure_is_not_submit_failure(tmp_path):
    _exe(tmp_path, "bsub", FAKE_RS_BSUB)
    _exe(tmp_path, "adice5", "exit 3\n")
    _state(tmp_path, scheduler="lsf", required=True, local_fallback=False, queues={"default": "normal"},
           submit=["bsub", "-K", "2", "-q", "{queue}"])
    res, out = _run(["--", "adice5"], tmp_path, [tmp_path])
    assert res.returncode == 3 and out["job"]["state"] == "exit", out


def test_check_compute(tmp_path):
    _exe(tmp_path, "bsub", FAKE_RS_BSUB)
    (tmp_path / "design_state.json").write_text(json.dumps(
        {"compute": {"scheduler": "site-wrapper", "queues": {"sim/tool": "sim_q"}}}))
    res, out = _run(["--check"], tmp_path, [tmp_path])
    assert res.returncode == 2 and "top-level `compute`" in out["errors"][0], out
    _state(tmp_path, scheduler="lsf", required=True, local_fallback=False,
           queues={"adice5": "sim_q"})
    res, out = _run(["--check"], tmp_path, [tmp_path])
    assert res.returncode == 2 and any("no queue for classes" in e for e in out["errors"]), out
    _state(tmp_path, scheduler="lsf", required=True, local_fallback=False,
           queues={"spice": "sim_q", "default": "normal"}, submit=["bsub", "-K", "2", "-q", "{queue}"])
    res, out = _run(["--check"], tmp_path, [tmp_path])
    assert res.returncode == 0 and out["ok"] and out["wrapper"].endswith("wrap-tool.py"), out


def test_lint_fail_skips_submit(tmp_path):
    _exe(tmp_path, "bsub", 'echo SUBMITTED > "$PWD/submitted"\n')
    _exe(tmp_path, "lintuse", 'grep -q BAD "$1" && { echo "line 3: syntax error"; exit 1; }; exit 0\n')
    (tmp_path / "bad.use").write_text("go\nBAD\n")
    (tmp_path / "ok.use").write_text("go\n")
    _state(tmp_path, scheduler="lsf", required=True, local_fallback=False, queues={"default": "normal"},
           lint={".use": ["lintuse", "{file}"]})
    res, out = _run(["--", "bash", "-c", ". env.sh; adice5 -b bad.use"], tmp_path, [tmp_path])
    assert res.returncode == 4 and out["status"] == "LINT_FAIL", out
    assert "bad.use" in out["errors"][0] and not (tmp_path / "submitted").exists()
    res, out = _run(["--check"], tmp_path, [tmp_path])
    assert out["ok"], out


def test_queue_by_tool_name_before_class(tmp_path):
    _exe(tmp_path, "bsub", 'echo "$@" > "$PWD/argv"; echo "Job <7> is submitted."; shift 4; "$@"\n')
    _exe(tmp_path, "spectre", "echo ok\n")
    _exe(tmp_path, "adice5", "echo ok\n")
    _state(tmp_path, scheduler="lsf", required=True, local_fallback=False,
           submit=["bsub", "-q", "{queue}", "-K"],
           queues={"adice": "q_adice", "spectre": "q_rf", "spice": "q_spice", "default": "normal"})
    for args, q in ((["--", "spectre", "x"], "q_rf"), (["--", "adice5", "x"], "q_adice"),
                    (["--profile", "adice", "--", "bash", "-c", "adice5 x"], "q_adice"),
                    (["--", "bash", "-c", "true"], "normal")):
        res, out = _run(args, tmp_path, [tmp_path])
        assert (tmp_path / "argv").read_text().split()[1] == q, (args, out)
    assert _run(["--check"], tmp_path, [tmp_path])[1]["ok"]


def test_calibre_ignores_rule_echo_and_pvmgr_transcript_notice(tmp_path):
    _exe(tmp_path, "calibre", "echo 'ERROR = INT BAD_EDGE <= 0.24 ABUT < 90 REGION'\n"
         "echo 'Error: No .transcript file found in directory pv/drc'\n"
         "echo 'TOTAL RULECHECKS EXECUTED = 1333'; echo 'TOTAL DRC RESULTS GENERATED = 0'\n")
    res, out = _run(["--", "calibre", "-drc", "x"], tmp_path, [tmp_path])
    assert out["status"] == "PASS", out
    _exe(tmp_path, "calibre", "echo 'ERROR: layer M9 not defined'\n"
         "echo 'TOTAL RULECHECKS EXECUTED = 1333'; echo 'TOTAL DRC RESULTS GENERATED = 0'\n")
    assert _run(["--", "calibre", "-drc", "x"], tmp_path, [tmp_path])[1]["status"] == "FAIL"


def test_shell_launcher_without_profile_is_not_evidence(tmp_path):
    res, out = _run(["--", "bash", "-c", "echo done"], tmp_path)
    assert out["status"] == "WARN" and "generic profile" in out["warnings"][0], out


def _stage_done(args, cwd, mem):
    if "--confidence" not in args and "--verify" not in args:
        args = [*args, "--confidence", "high"]
    res = subprocess.run([sys.executable, str(TOOLS / "stage-done.py"), *args, "--memory-root", str(mem)],
                         cwd=cwd, capture_output=True, text=True, timeout=60)
    return res, json.loads(res.stdout)


def _evidence(d: Path, measures: str = "pm_deg = 55", tool: str = "ngspice") -> Path:
    """A real wrap-tool run of a fake simulator: returns its summary_json path."""
    bindir = d / "fakebin"
    bindir.mkdir(exist_ok=True)
    _exe(bindir, tool, f'echo "{measures}"\n')
    res, out = _run(["--", tool, "tb.cir"], d, [bindir])
    assert res.returncode == 0 and out["status"] == "PASS", out
    return Path(out["summary_json"])


def test_stage_done_history_memory_and_provenance(tmp_path):
    mem = tmp_path / "mem"
    mem.mkdir()
    _state(tmp_path, scheduler="none")
    (tmp_path / "circuit").mkdir()
    vco = tmp_path / "circuit" / "vco.ckt"
    vco.write_text("rdeg_l=30u\n")
    common = ["--agent", "circuit-design-orchestrator", "--domain", "circuit", "--decision", "proceed"]
    res, out = _stage_done(common + ["--stage", "biasing", "--produced", "vco.ckt"],
                           tmp_path / "circuit", mem)
    assert res.returncode == 0, res.stderr
    res, out = _stage_done(common + ["--stage", "design_review"], tmp_path, mem)
    st = json.loads((tmp_path / "design_state.json").read_text())
    assert [h["stage"] for h in st["history"]] == ["biasing", "design_review"]
    assert st["artifacts"]["circuit/vco.ckt"]["stage"] == "biasing"
    lines = (mem / "circuit" / "experiences.jsonl").read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["stages_completed"] == ["biasing", "design_review"]
    assert "last_stage: design_review" in (mem / "circuit" / "run_state.md").read_text()
    vco.write_text("rdeg_l=105u\n")
    sim = ["--agent", "circuit-simulation-orchestrator", "--domain", "sim", "--decision", "proceed",
           "--stage", "corner_analysis", "--used", "circuit/vco.ckt"]
    res, out = _stage_done(sim, tmp_path, mem)
    assert res.returncode == 3 and "changed since recorded" in out["stale"][0], out
    assert len(json.loads((tmp_path / "design_state.json").read_text())["history"]) == 2


def test_stage_done_architecture_signoff_gate(tmp_path):
    mem = tmp_path / "mem"
    mem.mkdir()
    st = {"constraints": {"closed_loop": {"lock_time_max_s": 5e-6}},
          "architecture": {"loop_budget": {"t_slew_s": 7e-6}}}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    args = ["--agent", "analog-architecture-orchestrator", "--stage", "architecture_signoff",
            "--decision", "proceed"]
    res, out = _stage_done(args, tmp_path, mem)
    assert res.returncode == 3 and len(out["unmet_signoff"]) == 3, out
    st["architecture"]["loop_budget"].update(t_slew_s=2e-6, contract={"icp_a": [1e-6, 2e-6]},
                                             requires_simulation=["pm_deg"])
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    res, out = _stage_done(args, tmp_path, mem)
    assert res.returncode == 3 and "requires_simulation_recipes.pm_deg" in out["unmet_signoff"][0], out
    st["architecture"]["loop_budget"].update(requires_simulation_recipes={"pm_deg": {"stage": "sim_signoff", "testbench": "loop_ac"}})
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    assert _stage_done(args, tmp_path, mem)[0].returncode == 0
    (tmp_path / "design_state.json").write_text("{}")
    assert _stage_done(args, tmp_path, mem)[0].returncode == 3
    st["architecture"]["loop_budget"].pop("contract")
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    topo = ["--agent", "circuit-design-orchestrator", "--stage", "topology_selection", "--decision", "proceed"]
    assert _stage_done(topo, tmp_path, mem)[0].returncode == 3
    sizing = ["--agent", "circuit-design-orchestrator", "--stage", "device_sizing", "--decision", "proceed"]
    res, out = _stage_done(sizing, tmp_path, mem)
    assert res.returncode == 3 and "topology_selection" in out["unmet_signoff"][0], out


def test_spec_limit_relaxed_only_by_user(tmp_path):
    mem = tmp_path / "mem"
    mem.mkdir()
    f = tmp_path / "design_state.json"
    st = {"constraints": {"closed_loop": {"ripple_max_v": 0.01, "pm_min_deg": 50}}}
    f.write_text(json.dumps(st))
    def sd(stage):
        return _stage_done(["--agent", "a", "--stage", stage, "--decision", "proceed"], tmp_path, mem)
    assert sd("spec_capture")[0].returncode == 0
    st = json.loads(f.read_text())
    st["constraints"]["closed_loop"].update(ripple_max_v=0.025, pm_min_deg=60, c2_f_max=1e-12)
    f.write_text(json.dumps(st))
    res, out = sd("biasing")
    assert res.returncode == 3 and len(out["unmet_signoff"]) == 1 and "ripple_max_v" in out["unmet_signoff"][0], out
    st["pending_approval"] = {"status": "approved", "approved_by": "user", "approved_at": "t1"}
    f.write_text(json.dumps(st))
    assert sd("biasing")[0].returncode == 0
    st = json.loads(f.read_text())
    st["constraints"]["closed_loop"]["ripple_max_v"] = 0.05
    f.write_text(json.dumps(st))
    assert sd("biasing")[0].returncode == 3  # an approval is consumed once


def test_stage_done_pipeline_complete_needs_serviced_fix_requests(tmp_path):
    mem = tmp_path / "mem"
    mem.mkdir()
    st = {"fix_requests": [{"id": "fr-1", "status": "open"}], "pending_approval": None}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    args = ["--agent", "analog-pipeline-orchestrator", "--stage", "pipeline_complete", "--decision", "proceed"]
    res, out = _stage_done(args, tmp_path, mem)
    assert res.returncode == 3 and "fr-1" in out["unmet_signoff"][0], out
    st["pending_approval"] = {"type": "escalation"}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    assert _stage_done(args, tmp_path, mem)[0].returncode == 0


def test_stage_done_rebudget_ordering_and_sim_evidence(tmp_path):
    mem = tmp_path / "mem"
    mem.mkdir()
    lb = {"t_slew_s": 1e-6, "contract": {"kvco": [1, 2]}, "requires_simulation": ["pm_deg"],
          "requires_simulation_recipes": {"pm_deg": {"stage": "sim_signoff"}}}
    st = {"constraints": {"closed_loop": {"lock_time_max_s": 5e-6}}, "architecture": {"loop_budget": lb}}
    (tmp_path / "design_state.json").write_text(json.dumps(st))

    def sd(agent, stage, *extra):
        if stage == "device_sizing" and not extra:
            extra = ("--metrics", '{"kvco": [1.2, 1.8]}')
        return _stage_done(["--agent", agent, "--stage", stage, "--decision", "proceed", *extra],
                           tmp_path, mem)[0].returncode
    arch, cd = "analog-architecture-orchestrator", "circuit-design-orchestrator"
    assert sd(arch, "architecture_signoff") == 0
    assert sd(cd, "topology_selection") == 0
    assert sd(cd, "device_sizing") == 0
    assert sd(arch, "signal_chain_budgeting") == 0
    assert sd(cd, "topology_selection") == 3
    assert sd(arch, "architecture_signoff") == 0
    assert sd(cd, "device_sizing") == 3
    assert sd(cd, "topology_selection") == 0
    assert sd(cd, "device_sizing", "--metrics", "{}") == 3
    assert sd(cd, "device_sizing", "--metrics", '{"kvco": [1.5, 2.5]}') == 3
    assert sd(cd, "device_sizing") == 0
    sim = "circuit-simulation-orchestrator"
    assert sd(sim, "sim_signoff") == 3
    st = json.loads((tmp_path / "design_state.json").read_text())
    st["sim"] = {"closed_loop": [{"pm_deg": 50, "pm_deg_source": "analytic"}]}
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    ev = str(_evidence(tmp_path))
    assert sd(sim, "sim_signoff", "--evidence", ev) == 3
    st["sim"]["closed_loop"][0]["pm_deg_source"] = "loop_gain_ac"
    (tmp_path / "design_state.json").write_text(json.dumps(st))
    assert sd(sim, "sim_signoff") == 3  # no evidence
    shell_ev = _run(["--", "bash", "-c", "echo pm_deg = 55"], tmp_path)[1]["summary_json"]
    assert sd(sim, "sim_signoff", "--evidence", shell_ev) == 3  # generic-parsed launcher
    assert sd(sim, "sim_signoff", "--evidence", ev) == 0


def test_agents_never_use_repo_relative_wrapper_path():
    bad = [a.name for a in REPO.glob("plugins/*/agents/*.md")
           if "plugins/infrastructure/tools/wrap-tool.py" in a.read_text()]
    assert not bad, bad


def test_required_farm_never_runs_locally(tmp_path):
    marker = tmp_path / "ran_locally"
    _exe(tmp_path, "adice5", f"touch {marker}\n")
    _state(tmp_path, scheduler="lsf", required=True, local_fallback=False, queues={})
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin"}
    if shutil.which("bsub", path="/usr/bin:/bin"):
        pytest.skip("a real bsub is on /usr/bin")
    res, out = _run(["--", "adice5", "-b", "tb.use"], tmp_path, env=env)
    assert res.returncode == 125 and out["job"]["state"] == "submit_failed", out
    assert not marker.exists()


def test_every_orchestrator_has_compute_section():
    agents = sorted(REPO.glob("plugins/*/agents/*.md"))
    assert len(agents) == 16
    missing = [a.name for a in agents if "## Compute" not in a.read_text()]
    assert not missing, missing


# ---- P0-2: SPICE .measure clauses, Calibre empty-DRC fail, data-driven ensure_args, profiles ----

def test_spice_measures_with_trailing_at_trig_targ_clauses(tmp_path):
    """Real ngspice/Xyce .measure lines append at=/trig=/targ= after the value."""
    body = ('echo "pm_deg          =  6.2345e+01 at=  1.0500e+07"\n'
            'echo "t_settle        =  1.23e-07 targ=  2.23e-07 trig=  1.00e-07"\n'
            'echo "date = 2024.01.02"\n')
    _exe(tmp_path, "ngspice", body)
    res, out = _run(["--", "ngspice", "-b", "tb.cir"], tmp_path, [tmp_path])
    assert res.returncode == 0 and out["status"] == "PASS", out
    assert out["summary"]["measures"]["pm_deg"] == pytest.approx(62.345)
    assert out["summary"]["measures"]["t_settle"] == pytest.approx(1.23e-7)
    assert "date" not in out["summary"]["measures"]


def test_calibre_drc_requires_rulechecks_executed(tmp_path):
    """An empty or truncated Calibre DRC log exiting 0 must FAIL, not silently PASS."""
    _exe(tmp_path, "calibre", 'echo "Calibre started"\n')
    _, out = _run(["--", "calibre", "-drc", "-hier", "r.tvf"], tmp_path, [tmp_path])
    assert out["profile"] == "calibre" and out["status"] == "FAIL", out
    # Calibre LVS still passes without TOTAL RULECHECKS EXECUTED when OVERALL is CORRECT
    _exe(tmp_path, "calibre", 'echo "OVERALL COMPARISON RESULTS"\necho "   CORRECT"\n')
    _, out = _run(["--", "calibre", "-lvs", "-hier", "r.tvf"], tmp_path, [tmp_path])
    assert out["profile"] == "calibre-lvs" and out["status"] == "PASS", out


def test_ensure_args_is_profile_driven_not_hardcoded(tmp_path):
    """Forced flags come from profile.ensure_args in tool-profiles.json, not hardcoded tool checks."""
    profiles = json.loads((TOOLS / "tool-profiles.json").read_text())
    assert "f10" in profiles and profiles["f10"].get("ensure_args") == ["-b"]
    assert 'tool == "f10"' not in WRAP.read_text()
    site = tmp_path / "site.json"
    site.write_text(json.dumps({"mybatch": {"extends": "generic", "ensure_args": ["--batch"]}}))
    _exe(tmp_path, "mybatch", 'echo "args: $*"\n')
    _, out = _run(["--", "mybatch", "deck.in"], tmp_path, [tmp_path],
                  env={"WRAP_TOOL_PROFILES": str(site)})
    assert "args: --batch deck.in" in Path(out["raw_log"]).read_text(), out


@pytest.mark.parametrize("tool_name", [
    "hspice", "primesim", "afs", "xrun", "vcs", "verilator", "iverilog",
    "openvaf", "openems", "icv", "pegasus", "voltus", "redhawk",
    "liberate", "siliconsmart", "ads", "hfss", "emx",
])
def test_ams_rf_tool_profiles_present(tool_name):
    profiles = json.loads((TOOLS / "tool-profiles.json").read_text())
    assert tool_name in profiles, f"missing profile for {tool_name}"


def test_cocotb_xrun_vcs_icv_pegasus_calibre_perc_and_magic_profiles(tmp_path):
    """Profile regexes must not false-fail on clean summaries (FAIL=0, 0 error(s)) and must
    catch empty DRC logs (icv/pegasus) and all Magic DRC formats."""
    # cocotb clean summary with FAIL=0 must PASS; FAIL=1 must FAIL
    _exe(tmp_path, "cocotb", 'echo "TESTS=3 PASS=3 FAIL=0 SKIP=0"\n')
    _, out = _run(["--", "cocotb"], tmp_path, [tmp_path])
    assert out["status"] == "PASS", out
    _exe(tmp_path, "cocotb", 'echo "TESTS=3 PASS=2 FAIL=1 SKIP=0"\n')
    _, out = _run(["--", "cocotb"], tmp_path, [tmp_path])
    assert out["status"] == "FAIL", out

    # xrun / vcs clean summaries containing "0 error(s)" or "phase error = 0.2" must PASS
    _exe(tmp_path, "xrun", 'echo "xmsim: *N,DONE: 0 errors, 0 warnings"\necho "Max phase error = 0.2 deg"\n')
    _, out = _run(["--", "xrun", "tb.sv"], tmp_path, [tmp_path])
    assert out["status"] == "PASS", out
    _exe(tmp_path, "vcs", 'echo "Simulation finished with 0 error(s)"\n')
    _, out = _run(["--", "vcs", "tb.sv"], tmp_path, [tmp_path])
    assert out["status"] == "PASS", out

    # icv / pegasus empty DRC log exiting 0 must FAIL (require violations count)
    _exe(tmp_path, "icv", 'echo "ICV started"\n')
    _, out = _run(["--", "icv", "drc.rs"], tmp_path, [tmp_path])
    assert out["status"] == "FAIL", out
    _exe(tmp_path, "pegasus", 'echo "Pegasus started"\n')
    _, out = _run(["--", "pegasus", "drc.pvl"], tmp_path, [tmp_path])
    assert out["status"] == "FAIL", out

    # calibre -perc must not fail expecting DRC's TOTAL RULECHECKS EXECUTED
    _exe(tmp_path, "calibre", 'echo "Calibre PERC completed cleanly"\n')
    _, out = _run(["--", "calibre", "-perc", "perc.rules"], tmp_path, [tmp_path])
    assert out["status"] == "PASS", out

    # magic alternate DRC format ("12 DRC errors") must FAIL via wrap-tool.py too
    _exe(tmp_path, "magic", 'echo "12 DRC errors"\n')
    _, out = _run(["--", "magic", "-dnull", "drc.tcl"], tmp_path, [tmp_path])
    assert out["status"] == "FAIL", out


