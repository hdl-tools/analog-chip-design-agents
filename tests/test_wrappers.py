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
    assert out["status"] == "WARN" and out["summary"]["rulechecks_executed"] == 0, out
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
