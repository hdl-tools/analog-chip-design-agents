"""Real open-source tool smoke tests (ngspice via the infrastructure wrappers).

Exercises the actual EDA-tool path — ``plugins/infrastructure/tools/wrap-ngspice.sh``
and ``wrap-tool.py`` running four PDK-independent decks (divider, Tian op-amp loop
stability -> ``tools/ams_stability.py`` -> ``stage-done.py --evidence``, coherent ADC
sampler FFT -> ``tools/ams_converter.py``, and 2-port spiral inductor S-parameters ->
``tools/rf_sparam.py --inductor``). The ngspice-dependent tests are skipped where the
binary is unavailable; CI's ``ngspice-smoke`` job installs ngspice and fails if any of
them is skipped, while the main pytest job runs without it so the missing-tool fallback
stays covered. An always-on guard verifies all decks and wrappers are present and wired.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import sys

REPO = Path(__file__).resolve().parents[1]
WRAP = REPO / "plugins" / "infrastructure" / "tools" / "wrap-ngspice.sh"
WRAP_TOOL = REPO / "plugins" / "infrastructure" / "tools" / "wrap-tool.py"
STAGE_DONE = REPO / "plugins" / "infrastructure" / "tools" / "stage-done.py"
AMS_STABILITY = REPO / "tools" / "ams_stability.py"
AMS_CONVERTER = REPO / "tools" / "ams_converter.py"
RF_SPARAM = REPO / "tools" / "rf_sparam.py"
DECK = REPO / "examples" / "designs" / "ldo_pm" / "smoke" / "divider.sp"
TIAN_DECK = REPO / "examples" / "designs" / "ldo_pm" / "smoke" / "opamp_tian.sp"
ADC_DECK = REPO / "examples" / "designs" / "sar_adc_enob" / "smoke" / "adc_sampler_fft.sp"
IND_DECK = REPO / "examples" / "designs" / "lna_nf" / "smoke" / "inductor_sparam.sp"


def test_smoke_example_and_wrapper_present():
    # Always runs — keeps the worked examples and wrapper from silently disappearing.
    assert DECK.is_file(), f"missing smoke deck: {DECK}"
    assert TIAN_DECK.is_file(), f"missing Tian op-amp smoke deck: {TIAN_DECK}"
    assert ADC_DECK.is_file(), f"missing ADC FFT smoke deck: {ADC_DECK}"
    assert IND_DECK.is_file(), f"missing RF inductor S-param smoke deck: {IND_DECK}"
    assert WRAP.is_file(), f"missing wrapper: {WRAP}"
    assert os.access(WRAP, os.X_OK), f"wrapper not executable: {WRAP}"


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
def test_ngspice_wrapper_runs_divider():
    res = subprocess.run(
        ["bash", str(WRAP), "-b", str(DECK)],
        capture_output=True, text=True, timeout=60,
    )
    assert res.returncode == 0, f"wrapper failed:\n{res.stdout}\n{res.stderr}"

    payload = json.loads(res.stdout)
    assert payload["tool"] == "ngspice"
    assert payload["status"] == "PASS", payload
    assert payload["summary"]["convergence"] is True

    vmid = payload["summary"]["measures"].get("vmid")
    assert vmid is not None, f"no 'vmid' measure captured: {payload}"
    assert abs(vmid - 0.5) < 1e-3, f"expected vmid ~ 0.5 V, got {vmid}"


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
def test_ngspice_tian_opamp_to_stage_done_evidence(tmp_path: Path):
    """End-to-end AMS smoke flow: opamp_tian.sp -> wrap-ngspice.sh + wrap-tool.py
    -> tools/ams_stability.py -> stage-done.py --stage sim_signoff --evidence."""
    env = dict(os.environ, WRAP_LOG_DIR=str(tmp_path / "logs"))

    # 1. Run via wrap-ngspice.sh
    res = subprocess.run(
        ["bash", str(WRAP), "-b", str(TIAN_DECK)],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=60,
    )
    assert res.returncode == 0, f"wrap-ngspice failed:\n{res.stdout}\n{res.stderr}"
    payload = json.loads(res.stdout)
    assert payload["status"] == "PASS", payload
    assert payload["summary"]["convergence"] is True
    summary_json = Path(payload["summary_json"])
    assert summary_json.is_file()

    # 2. Extract exact bidirectional Tian stability metrics from ngspice wrdata
    v_wrdata = tmp_path / "tian_v.txt"
    i_wrdata = tmp_path / "tian_i.txt"
    assert v_wrdata.is_file() and i_wrdata.is_file()
    stab_res = subprocess.run(
        [sys.executable, str(AMS_STABILITY), "analyze",
         "--v-wrdata", str(v_wrdata), "--i-wrdata", str(i_wrdata)],
        capture_output=True, text=True, timeout=30, check=True,
    )
    stab = json.loads(stab_res.stdout)
    assert stab["stable"] is True
    assert stab["positive_feedback_at_dc"] is False
    assert 58.0 < stab["dc_gain_db"] < 61.0
    assert 70.0 < stab["pm_deg"] < 82.0
    assert 6.0e6 < stab["ugf_hz"] < 9.0e6

    # Verify agreement between ngspice scalar measures and Python Tian extractor
    meas = payload["summary"]["measures"]
    assert abs(stab["dc_gain_db"] - meas["dc_gain_db"]) < 0.1
    assert abs(stab["pm_deg"] - meas["phase_margin_deg"]) < 0.2
    assert abs(stab["ugf_hz"] - meas["gbw_hz"]) / meas["gbw_hz"] < 0.005

    # 3. Also verify wrap-tool.py --profile ngspice passes on the same deck (no title-line false positive)
    wt_dir = tmp_path / "wt"
    wt_dir.mkdir()
    wt_res = subprocess.run(
        [sys.executable, str(WRAP_TOOL), "--profile", "ngspice", "--log-dir", str(wt_dir / "logs"),
         "--", "ngspice", "-b", str(TIAN_DECK)],
        cwd=str(wt_dir), capture_output=True, text=True, timeout=60,
    )
    assert wt_res.returncode == 0, f"wrap-tool failed:\n{wt_res.stdout}\n{wt_res.stderr}"
    wt_payload = json.loads(wt_res.stdout)
    assert wt_payload["status"] == "PASS", wt_payload

    # 4. Feed real ngspice evidence into stage-done.py sim_signoff (passing specs -> exit 0)
    pass_dir = tmp_path / "sd_pass"
    pass_dir.mkdir()
    state = {
        "design_name": "ldo_error_amp_smoke",
        "constraints": {
            "supply": {"vdd_v": 1.8},
            "specs": {"dc_gain_db": 55.0, "phase_margin_deg": 60.0, "gbw_hz": 5.0e6},
            "yield": {"target_sigma": 3.0, "mc_samples": 200},
        },
        "sim": {
            "dc_gain_db": meas["dc_gain_db"],
            "phase_margin_deg": meas["phase_margin_deg"],
            "gbw_hz": meas["gbw_hz"],
            "mc_samples": 200,
            "mc_yield_sigma": 3.5,
        },
        "history": [],
    }
    (pass_dir / "design_state.json").write_text(json.dumps(state))
    mem_dir = tmp_path / "mem"
    sd_pass = subprocess.run(
        [
            sys.executable, str(STAGE_DONE),
            "--agent", "circuit-simulation-orchestrator",
            "--domain", "sim", "--stage", "sim_signoff",
            "--decision", "proceed", "--confidence", "high",
            "--memory-root", str(mem_dir),
            "--evidence", str(summary_json),
            "--metrics", json.dumps({
                "dc_gain_db": meas["dc_gain_db"],
                "phase_margin_deg": meas["phase_margin_deg"],
                "gbw_hz": meas["gbw_hz"],
            }),
        ],
        cwd=str(pass_dir), capture_output=True, text=True, timeout=30,
    )
    assert sd_pass.returncode == 0, f"stage-done rejected valid evidence:\n{sd_pass.stdout}\n{sd_pass.stderr}"

    # 5. Tightening spec above measured PM must make stage-done REFUSE sim_signoff
    fail_dir = tmp_path / "sd_fail"
    fail_dir.mkdir()
    state["constraints"]["specs"]["phase_margin_deg"] = 85.0
    (fail_dir / "design_state.json").write_text(json.dumps(state))
    sd_fail = subprocess.run(
        [
            sys.executable, str(STAGE_DONE),
            "--agent", "circuit-simulation-orchestrator",
            "--domain", "sim", "--stage", "sim_signoff",
            "--decision", "proceed", "--confidence", "high",
            "--memory-root", str(mem_dir),
            "--evidence", str(summary_json),
            "--metrics", json.dumps({"phase_margin_deg": meas["phase_margin_deg"]}),
        ],
        cwd=str(fail_dir), capture_output=True, text=True, timeout=30,
    )
    assert sd_fail.returncode != 0, "stage-done should refuse sim_signoff when measured PM < spec"


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
def test_ngspice_converter_fft_smoke(tmp_path: Path):
    """Real ngspice coherent sampler transient -> tools/ams_converter.py fft."""
    env = dict(os.environ, WRAP_LOG_DIR=str(tmp_path / "logs"))
    res = subprocess.run(
        ["bash", str(WRAP), "-b", str(ADC_DECK)],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=60,
    )
    assert res.returncode == 0, f"wrap-ngspice failed:\n{res.stdout}\n{res.stderr}"
    payload = json.loads(res.stdout)
    assert payload["status"] == "PASS", payload
    assert payload["summary"]["convergence"] is True

    raw = (tmp_path / "adc_samples.txt").read_text().splitlines()
    samples = [float(line.split()[1]) for line in raw if line.strip()][:256]
    assert len(samples) == 256
    samp_json = tmp_path / "samples.json"
    samp_json.write_text(json.dumps(samples))

    fft_res = subprocess.run(
        [sys.executable, str(AMS_CONVERTER), "fft", str(samp_json),
         "--fs", "10e6", "--full-scale-vpp", "2.0", "--window", "rect"],
        capture_output=True, text=True, timeout=30, check=True,
    )
    fft = json.loads(fft_res.stdout)
    assert fft["fundamental_bin"] == 17
    assert fft["max_spur_bin"] == 51  # 3 * 17 = HD3
    assert abs(fft["sfdr_db"] - 69.89) < 0.5
    assert abs(fft["thd_db"] - (-69.89)) < 0.5
    assert 10.8 < fft["enob"] < 11.5


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
def test_ngspice_rf_inductor_sparam_smoke(tmp_path: Path):
    """Real ngspice 2-port spiral inductor AC -> Touchstone .s2p -> tools/rf_sparam.py --inductor."""
    env = dict(os.environ, WRAP_LOG_DIR=str(tmp_path / "logs"))
    res = subprocess.run(
        ["bash", str(WRAP), "-b", str(IND_DECK)],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=60,
    )
    assert res.returncode == 0, f"wrap-ngspice failed:\n{res.stdout}\n{res.stderr}"
    payload = json.loads(res.stdout)
    assert payload["status"] == "PASS", payload
    assert payload["summary"]["convergence"] is True

    s2p = tmp_path / "inductor.s2p"
    s2p.write_text("# HZ S RI R 50\n" + (tmp_path / "inductor_s2p_ri.txt").read_text())

    rf_res = subprocess.run(
        [sys.executable, str(RF_SPARAM), str(s2p), "--inductor"],
        capture_output=True, text=True, timeout=30, check=True,
    )
    rep = json.loads(rf_res.stdout)
    assert rep["passive"] is True
    assert rep["reciprocal"] is True
    assert rep["unconditionally_stable"] is True
    ind = rep["inductor"]
    assert abs(ind["l_low_freq_nh"] - 2.0) < 0.1
    assert abs(ind["srf_ghz"] - 4.91) < 0.15
    assert ind["peak_q"] > 5.0


@pytest.mark.skipif(shutil.which("ngspice") is not None,
                    reason="ngspice present — detect-only fallback not exercised")
def test_wrapper_reports_missing_tool_cleanly():
    # Where ngspice is absent, the wrapper must still emit valid JSON and exit 1.
    res = subprocess.run(
        ["bash", str(WRAP), "-b", str(DECK)],
        capture_output=True, text=True, timeout=60,
    )
    assert res.returncode == 1
    payload = json.loads(res.stdout)
    assert payload["status"] == "FAIL"
    assert any("not found" in e for e in payload["errors"])
