"""Parser tests for the per-tool shell wrappers that test_signoff_gates.py does not cover
(Xyce, Netgen, openEMS, OpenVAF), plus wrap-tool's netgen profile. Fake binaries only."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from test_wrappers import TOOLS, _exe, _run


def _wrap(wrapper: str, binary: str, tool_body: str, d: Path):
    """Run wrap-<wrapper>.sh against a fake <binary> that prints tool_body's output."""
    _exe(d, binary, tool_body)
    res = subprocess.run(["bash", str(TOOLS / f"wrap-{wrapper}.sh"), "x"], cwd=d,
                         capture_output=True, text=True, timeout=60,
                         env={"PATH": f"{d}:/usr/bin:/bin", "TMPDIR": str(d)})
    return res, json.loads(res.stdout)


def _echo(*lines: str) -> str:
    return "".join(f"echo '{ln}'\n" for ln in lines)


# ---- Xyce ------------------------------------------------------------------------------------

def test_xyce_measures_pass(tmp_path):
    res, out = _wrap("xyce", "Xyce", _echo("PM_DEG = 61.5", "GBW = 1.2e+07"), tmp_path)
    assert res.returncode == 0 and out["status"] == "PASS", out
    assert out["summary"]["measures"] == {"PM_DEG": 61.5, "GBW": 1.2e7}
    assert out["summary"]["convergence"] is True


def test_xyce_nonconvergence_fails_even_with_exit_zero(tmp_path):
    _, out = _wrap("xyce", "Xyce", _echo("Time step too small near t=1e-9"), tmp_path)
    assert out["status"] == "FAIL" and out["summary"]["convergence"] is False, out


def test_xyce_failed_measure_is_not_a_number(tmp_path):
    _, out = _wrap("xyce", "Xyce", _echo("PM_DEG = FAILED"), tmp_path)
    assert "PM_DEG" not in out["summary"]["measures"], out


def test_xyce_nonzero_exit_fails(tmp_path):
    res, out = _wrap("xyce", "Xyce", _echo("PM_DEG = 61.5") + "exit 2\n", tmp_path)
    assert res.returncode == 2 and out["status"] == "FAIL", out


# ---- Netgen ----------------------------------------------------------------------------------

@pytest.mark.parametrize("line", ["Circuits match uniquely.",
                                  "Final result: Circuits match with 2 symmetries."])
def test_netgen_match_passes(tmp_path, line):
    _, out = _wrap("netgen", "netgen", _echo(line), tmp_path)
    assert out["status"] == "PASS" and out["summary"]["lvs_match"] is True, out
    _exe(tmp_path, "netgen", _echo(line))
    _, out = _run(["--", "netgen", "-batch", "lvs"], tmp_path, [tmp_path])
    assert out["status"] == "PASS", out


@pytest.mark.parametrize("lines", [
    ("Netlists do not match.",),
    ("Circuits match uniquely.", "Property errors were found."),
    ("Subcircuit pins: mismatch on net VDD",),
    ("Netgen finished.",),  # no verdict at all is not a pass
])
def test_netgen_mismatch_or_no_verdict_fails(tmp_path, lines):
    _, out = _wrap("netgen", "netgen", _echo(*lines), tmp_path)
    assert out["status"] == "FAIL" and out["summary"]["lvs_match"] is False, out
    _exe(tmp_path, "netgen", _echo(*lines))
    res, out = _run(["--", "netgen", "-batch", "lvs"], tmp_path, [tmp_path])
    assert out["status"] == "FAIL", out


# ---- openEMS ---------------------------------------------------------------------------------

def test_openems_energy_and_timesteps(tmp_path):
    _, out = _wrap("openems", "openEMS",
                   _echo("Time for 12000 timesteps: 3.2 s", "end energy: 1.0e-4 (-50 dB) 0.012 %"),
                   tmp_path)
    assert out["status"] == "PASS", out
    assert out["summary"]["timesteps"] == 12000
    assert out["summary"]["final_energy_pct"] == pytest.approx(0.012)


def test_openems_error_fails(tmp_path):
    _, out = _wrap("openems", "openEMS", _echo("Error: unable to open file model.xml"), tmp_path)
    assert out["status"] == "FAIL" and out["errors"], out


# ---- OpenVAF ---------------------------------------------------------------------------------

def test_openvaf_compiles(tmp_path):
    _, out = _wrap("openvaf", "openvaf", _echo("Finished building ldo_model.osdi"), tmp_path)
    assert out["status"] == "PASS" and out["summary"]["compiled"] is True, out
    assert out["summary"]["osdi_output"] == "ldo_model.osdi"


def test_openvaf_error_fails(tmp_path):
    res, out = _wrap("openvaf", "openvaf",
                     _echo("error: unexpected token at ldo.va:12") + "exit 1\n", tmp_path)
    assert res.returncode == 1 and out["status"] == "FAIL", out
    assert out["summary"]["compiled"] is False


# ---- missing binary --------------------------------------------------------------------------

@pytest.mark.parametrize("wrapper", ["xyce", "netgen", "openems", "openvaf"])
def test_missing_tool_reports_fail(tmp_path, wrapper):
    res = subprocess.run(["bash", str(TOOLS / f"wrap-{wrapper}.sh")], cwd=tmp_path,
                         capture_output=True, text=True, timeout=60,
                         env={"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path)})
    out = json.loads(res.stdout)
    assert res.returncode == 1 and out["status"] == "FAIL" and "not found" in out["errors"][0]
