"""TDD unit tests for reusable AMS/RF engineering utilities under tools/.

Covers:
- tools/ams_stability.py: Tian bidirectional loop gain, stability metrics, ngspice probe emitter
- tools/ams_converter.py: IEEE 1241/1658 coherent planner, FFT dynamic specs, INL/DNL, MC yield bounds
- tools/rf_sparam.py: Touchstone .s2p parser, Rollett K, Edwards-Sinsky mu/mu', passivity, inductor Q/SRF
- tools/gmid_lut.py: gm/Id lookup-table sizing & Pelgrom mismatch area calculation
"""

from __future__ import annotations

import cmath
import csv
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TOOLS = REPO / "tools"
sys.path.insert(0, str(TOOLS))


# ---------------------------------------------------------------------------
# 1. tools/ams_stability.py — Tian bidirectional loop gain & stability metrics
# ---------------------------------------------------------------------------

def _solve_2port_tian(y11, y12, y21, y22):
    """Exact linear 2-port response for Tian probe (vy - vx = Vi, iy - ix = Ii)."""
    ysum = y11 + y12 + y21 + y22
    # Run 1: Vi = 1, Ii = 0
    vy1 = (y11 + y21) / ysum
    vx1 = vy1 - 1.0
    iy1 = y21 * vx1 + y22 * vy1
    # Run 2: Vi = 0, Ii = 1
    vy2 = 1.0 / ysum
    iy2 = (y21 + y22) / ysum
    return vy1, iy1, vy2, iy2


def test_tian_loop_gain_exact_unilateral_and_bilateral_and_orientation_invariant():
    import ams_stability

    # Unilateral 2-pole op-amp: A(s) = A0 / ((1 + s/wp1)*(1 + s/wp2)), Zo=1k, Zi=10k
    a0 = 1000.0  # 60 dB
    fp1 = 1e3
    fp2 = 1e6
    zo = 1e3
    zi = 10e3

    freqs = [10 ** (1 + i * 0.05) for i in range(141)]  # 10 Hz .. 100 MHz
    t_fwd = []
    t_rev = []
    t_expected = []
    for f in freqs:
        s = 1j * 2 * math.pi * f
        a_s = a0 / ((1 + s / (2 * math.pi * fp1)) * (1 + s / (2 * math.pi * fp2)))
        # Add realistic small reverse path y21 (bilateral Miller coupling)
        y11 = 1.0 / zo
        y12 = a_s / zo
        y21 = 1j * 2 * math.pi * f * 50e-15  # 50 fF reverse coupling
        y22 = 1.0 / zi
        vy1, iy1, vy2, iy2 = _solve_2port_tian(y11, y12, y21, y22)
        t_fwd.append(ams_stability.tian_loop_gain(vy1, iy1, vy2, iy2))

        # Swap ports x <-> y to prove orientation invariance
        vy1_r, iy1_r, vy2_r, iy2_r = _solve_2port_tian(y22, y21, y12, y11)
        t_rev.append(ams_stability.tian_loop_gain(vy1_r, iy1_r, vy2_r, iy2_r))
        t_expected.append((y12 + y21) / (y11 + y22))

    for tf, tr, te in zip(t_fwd, t_rev, t_expected):
        assert abs(tf - te) / max(1.0, abs(te)) < 1e-10
        assert abs(tr - te) / max(1.0, abs(te)) < 1e-10

    metrics = ams_stability.extract_stability_metrics(freqs, t_fwd)
    # Effective DC gain = 1000 * 10k / 11k = 909.09 -> 59.17 dB
    assert abs(metrics["dc_gain_db"] - 20 * math.log10(1000.0 * 10 / 11)) < 0.05
    # With fp1=1kHz, fp2=1MHz, A_dc=909.09: exact UGF ~ 739 kHz, PM ~ 53.5 deg
    assert 650e3 < metrics["ugf_hz"] < 850e3
    assert 50.0 < metrics["pm_deg"] < 57.0
    assert metrics["stable"] is True
    assert metrics["positive_feedback_at_dc"] is False


def test_tian_detects_negative_phase_margin_and_gain_margin():
    import ams_stability

    # 3-pole unstable loop: A0=1000, poles at 10k, 100k, 200k -> negative PM and negative GM
    freqs = [10 ** (2 + i * 0.02) for i in range(251)]  # 100 Hz .. 10 MHz
    loop = []
    for f in freqs:
        s = 1j * 2 * math.pi * f
        t = 1000.0 / (
            (1 + s / (2 * math.pi * 10e3))
            * (1 + s / (2 * math.pi * 100e3))
            * (1 + s / (2 * math.pi * 200e3))
        )
        loop.append(t)

    metrics = ams_stability.extract_stability_metrics(freqs, loop)
    assert metrics["pm_deg"] < 0.0
    assert metrics["gm_db"] is not None and metrics["gm_db"] < 0.0
    assert metrics["stable"] is False


def test_tian_detects_positive_feedback_at_dc():
    import ams_stability

    freqs = [10.0, 100.0, 1e3, 1e4, 1e5]
    # Negative real loop gain at DC -> positive feedback!
    loop = [-100.0 / (1 + 1j * f / 1e3) for f in freqs]
    metrics = ams_stability.extract_stability_metrics(freqs, loop)
    assert metrics["positive_feedback_at_dc"] is True
    assert metrics["stable"] is False


def test_tian_cli_emit_subckt_and_json_eval(tmp_path: Path):
    res = subprocess.run(
        [sys.executable, str(TOOLS / "ams_stability.py"), "emit-subckt"],
        capture_output=True, text=True, check=True,
    )
    assert ".subckt tian_probe" in res.stdout
    assert "tian_v" in res.stdout and "tian_i" in res.stdout

    # Evaluate from a JSON trace file via CLI
    freqs = [10 ** (1 + i * 0.05) for i in range(121)]
    rows = []
    for f in freqs:
        s = 1j * 2 * math.pi * f
        a_s = 100.0 / ((1 + s / (2 * math.pi * 1e3)) * (1 + s / (2 * math.pi * 1e5)))
        vy1, iy1, vy2, iy2 = _solve_2port_tian(1e-3, a_s * 1e-3, 0.0, 1e-4)
        rows.append({
            "freq_hz": f,
            "vy1": [vy1.real, vy1.imag],
            "iy1": [iy1.real, iy1.imag],
            "vy2": [vy2.real, vy2.imag],
            "iy2": [iy2.real, iy2.imag],
        })
    p = tmp_path / "tian.json"
    p.write_text(json.dumps(rows))
    res2 = subprocess.run(
        [sys.executable, str(TOOLS / "ams_stability.py"), "analyze", str(p)],
        capture_output=True, text=True, check=True,
    )
    out = json.loads(res2.stdout)
    assert out["stable"] is True
    assert 40.0 < out["pm_deg"] < 65.0


# ---------------------------------------------------------------------------
# 2. tools/ams_converter.py — IEEE 1241/1658 ADC/DAC analyzer
# ---------------------------------------------------------------------------

def test_converter_coherent_planner_coprime_odd():
    import ams_converter

    plan = ams_converter.plan_coherent(fs=100e6, n=1024, fin_target=10e6)
    assert math.gcd(plan["m"], plan["n"]) == 1
    assert plan["m"] % 2 == 1
    assert abs(plan["fin_exact"] - (plan["m"] / plan["n"]) * 100e6) < 1e-9
    assert abs(plan["fin_exact"] - 10e6) < 200e3


def test_converter_fft_ideal_quantized_sine_and_aliased_harmonic():
    import ams_converter

    fs = 100e6
    n = 1024
    # Pick coherent M near 37% of fs so 2nd/3rd harmonics fold into Nyquist!
    plan = ams_converter.plan_coherent(fs=fs, n=n, fin_target=37e6)
    m = plan["m"]
    fin = plan["fin_exact"]

    # 12-bit ideal quantizer with -0.5 dBFS amplitude (FS = 2.0 Vpp -> amp = 1.0 V)
    bits = 12
    lsb = 2.0 / (2 ** bits)
    samples = []
    for k in range(n):
        v = 0.99 * math.sin(2 * math.pi * fin * k / fs)
        q = round(v / lsb) * lsb
        samples.append(q)

    res = ams_converter.analyze_fft(samples, fs=fs, full_scale_vpp=2.0, window="rect")
    # Ideal 12-bit ENOB is ~12.0 bits (SNDR ~ 74 dB)
    assert 71.0 < res["sndr_db"] < 76.0
    assert 11.5 < res["enob"] < 12.4
    assert res["fundamental_bin"] == m

    # Inject known -60 dBc 3rd harmonic (which aliases into Nyquist!) and check THD/SFDR
    samples_hd3 = [
        math.sin(2 * math.pi * m * k / n) + 1e-3 * math.sin(2 * math.pi * 3 * m * k / n)
        for k in range(n)
    ]
    res_hd3 = ams_converter.analyze_fft(samples_hd3, fs=fs, full_scale_vpp=2.0, window="rect")
    assert abs(res_hd3["sfdr_db"] - 60.0) < 0.5
    assert abs(res_hd3["thd_db"] - (-60.0)) < 0.5

    # Non-coherent sine with 4-term Blackman-Harris window should still recover ~60 dB SFDR
    fin_nc = (m + 0.37) * fs / n
    samples_nc = [
        math.sin(2 * math.pi * fin_nc * k / fs) + 1e-3 * math.sin(2 * math.pi * 2 * fin_nc * k / fs)
        for k in range(n)
    ]
    res_nc = ams_converter.analyze_fft(samples_nc, fs=fs, full_scale_vpp=2.0, window="bh4")
    assert abs(res_nc["sfdr_db"] - 60.0) < 1.0
    assert res_nc["sndr_db"] > 58.0


def test_converter_dac_and_adc_histogram_inl_dnl():
    import ams_converter

    # 4-bit DAC (16 codes) with a known +0.4 LSB bow at code 8 and monotonic ramp
    n_codes = 16
    dac_vals = [k + 0.4 * math.sin(math.pi * k / (n_codes - 1)) for k in range(n_codes)]
    dac_res = ams_converter.analyze_dac_linearity(dac_vals)
    assert dac_res["monotonic"] is True
    assert abs(dac_res["max_abs_inl_endpoint_lsb"] - 0.4) < 0.05
    assert dac_res["max_abs_inl_best_fit_lsb"] < dac_res["max_abs_inl_endpoint_lsb"]

    # Non-monotonic DAC
    bad_dac = list(range(16))
    bad_dac[7], bad_dac[8] = 8.2, 7.8
    assert ams_converter.analyze_dac_linearity(bad_dac)["monotonic"] is False

    # ADC ramp histogram with 1 missing code at code 5
    counts = [100] * 16
    counts[5] = 0
    counts[6] = 200
    adc_res = ams_converter.analyze_adc_histogram(counts, stimulus="ramp")
    assert adc_res["missing_codes"] == 1
    assert abs(adc_res["min_dnl_lsb"] - (-1.0)) < 1e-6
    assert abs(adc_res["max_dnl_lsb"] - 1.0) < 1e-6

    # Ideal 6-bit ADC sine histogram (overdriven slightly) -> near-zero INL/DNL
    nbits = 6
    nc = 2 ** nbits
    hist = [0] * nc
    n_samp = 200000
    for i in range(n_samp):
        # Full-scale sine covering [-1.02, +1.02] mapped to [0, nc-1]
        v = 1.02 * math.sin(2 * math.pi * (i + 0.5) / n_samp)
        code = int(math.floor((v + 1.0) * 0.5 * nc))
        code = max(0, min(nc - 1, code))
        hist[code] += 1
    sine_res = ams_converter.analyze_adc_histogram(hist, stimulus="sine")
    assert sine_res["missing_codes"] == 0
    assert sine_res["max_abs_inl_endpoint_lsb"] < 0.15
    assert sine_res["max_abs_dnl_lsb"] < 0.15


def test_converter_yield_bounds_clopper_pearson_and_non_gaussian():
    import ams_converter

    # 300/300 passing -> exact 95% Clopper-Pearson lower bound is 0.05^(1/300) = 0.990066
    samples = [1.0 + 0.01 * ((i % 7) - 3) for i in range(300)]
    res = ams_converter.analyze_yield_bounds(samples, spec_min=0.5, spec_max=1.5, confidence=0.95)
    assert res["n"] == 300
    assert res["n_pass"] == 300
    assert abs(res["clopper_pearson_lower"] - (0.05 ** (1.0 / 300.0))) < 1e-6
    assert res["equivalent_sigma_lower"] > 2.3

    # Heavily skewed non-Gaussian distribution (e.g. startup time with long right tail)
    skewed = [1.0] * 90 + [1.2] * 5 + [10.0, 15.0, 20.0, 25.0, 30.0]
    res_skew = ams_converter.analyze_yield_bounds(skewed, spec_max=12.0, confidence=0.95)
    assert res_skew["n_fail"] == 4
    assert res_skew["non_gaussian_warning"] is True
    assert res_skew["clopper_pearson_lower"] < res_skew["pass_rate"]


# ---------------------------------------------------------------------------
# 3. tools/rf_sparam.py — Touchstone .s2p stability, passivity, inductor Q/SRF
# ---------------------------------------------------------------------------

def test_rf_sparam_touchstone_stability_passivity_and_inductor(tmp_path: Path):
    import rf_sparam

    # 1. Construct a passive reciprocal 2-port series L=2 nH with R=3 Ohm and parallel C=0.5 pF
    # SRF = 1 / (2*pi*sqrt(L*C)) = 5.0329 GHz
    z0 = 50.0
    l_val = 2e-9
    r_val = 3.0
    c_val = 0.5e-12
    s2p_lines = ["# GHZ S RI R 50", "! Series RLC inductor model"]
    for f_ghz in [0.5, 1.0, 2.0, 3.0, 4.0, 4.5, 5.0, 5.5, 6.0, 8.0]:
        w = 2 * math.pi * f_ghz * 1e9
        y_ser = 1.0 / (r_val + 1j * w * l_val) + 1j * w * c_val
        # 2-port series admittance Y = [[y_ser, -y_ser], [-y_ser, y_ser]]
        # Convert to S: S11 = S22 = 1 / (1 + 2*z0*y_ser), S12 = S21 = 2*z0*y_ser / (1 + 2*z0*y_ser)
        denom = 1.0 + 2.0 * z0 * y_ser
        s11 = 1.0 / denom
        s21 = (2.0 * z0 * y_ser) / denom
        s2p_lines.append(
            f"{f_ghz:.3f} {s11.real:.8f} {s11.imag:.8f} {s21.real:.8f} {s21.imag:.8f} "
            f"{s21.real:.8f} {s21.imag:.8f} {s11.real:.8f} {s11.imag:.8f}"
        )
    ind_file = tmp_path / "inductor.s2p"
    ind_file.write_text("\n".join(s2p_lines) + "\n")

    parsed = rf_sparam.parse_touchstone_s2p(ind_file)
    report = rf_sparam.analyze_s2p(parsed, extract_inductor=True)
    assert report["passive"] is True
    assert report["min_passivity_eig"] >= -1e-9
    assert report["max_reciprocity_err"] < 1e-7
    assert report["unconditionally_stable"] is True
    assert report["min_k"] >= 1.0 - 1e-6
    assert report["min_mu"] >= 1.0 - 1e-6
    ind = report["inductor"]
    assert ind is not None
    # Low-frequency inductance near 2 nH, SRF near 5.03 GHz
    assert abs(ind["l_low_freq_nh"] - 2.0) < 0.15
    assert abs(ind["srf_ghz"] - 5.033) < 0.15
    assert ind["peak_q"] > 5.0

    # 2. Active potentially unstable 2-port (DB format, MHz) — must fail unconditional stability & passivity
    active_file = tmp_path / "unstable_lna.s2p"
    active_file.write_text(
        "# MHZ S DB R 50\n"
        "1000  -6.0  -45.0   15.0  120.0  -12.0   40.0  -6.0  -30.0\n"
        "2000  -10.0 -90.0   12.0   80.0  -20.0   30.0  -10.0 -60.0\n"
    )
    active_rep = rf_sparam.analyze_s2p(rf_sparam.parse_touchstone_s2p(active_file))
    assert active_rep["passive"] is False
    assert active_rep["unconditionally_stable"] is False
    assert active_rep["min_mu"] < 1.0
    assert active_rep["worst_stability_freq_hz"] == pytest.approx(1e9)


# ---------------------------------------------------------------------------
# 4. tools/gmid_lut.py — gm/Id LUT sizing & Pelgrom mismatch area
# ---------------------------------------------------------------------------

def test_gmid_lut_query_and_pelgrom_area(tmp_path: Path):
    import gmid_lut

    lut_csv = tmp_path / "nmos_lut.csv"
    with lut_csv.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["L_um", "gm_id", "id_w_uA_um", "gm_gds", "ft_ghz", "vdsat_mv"])
        # L = 0.18 um
        w.writerow([0.18, 10.0, 20.0, 25.0, 40.0, 200.0])
        w.writerow([0.18, 15.0, 6.0, 40.0, 20.0, 130.0])
        w.writerow([0.18, 20.0, 1.0, 55.0, 6.0, 90.0])
        # L = 0.50 um
        w.writerow([0.50, 10.0, 7.0, 60.0, 10.0, 210.0])
        w.writerow([0.50, 15.0, 2.0, 90.0, 5.0, 135.0])
        w.writerow([0.50, 20.0, 0.35, 120.0, 1.5, 95.0])

    lut = gmid_lut.load_lut_csv(lut_csv)
    # Query at L=0.18 um, gm/Id=12.5 V^-1, Id=65 uA -> id_w=13 uA/um -> W=5.0 um
    res = gmid_lut.size_device(lut, l_um=0.18, target_gm_id=12.5, target_id_ua=65.0)
    assert abs(res["id_w_ua_per_um"] - 13.0) < 1e-6
    assert abs(res["w_um"] - 5.0) < 1e-6
    assert abs(res["gm_gds"] - 32.5) < 1e-6
    assert abs(res["ft_ghz"] - 30.0) < 1e-6

    # Query with target_gm_ms instead of target_id_ua: gm = 1.25 mS at gm/Id=12.5 -> Id = 100 uA
    res_gm = gmid_lut.size_device(lut, l_um=0.18, target_gm_id=12.5, target_gm_ms=1.25)
    assert abs(res_gm["id_ua"] - 100.0) < 1e-6
    assert abs(res_gm["w_um"] - (100.0 / 13.0)) < 1e-6

    # Bilinear interpolation at intermediate L = 0.34 um (midpoint between 0.18 and 0.50)
    res_mid = gmid_lut.size_device(lut, l_um=0.34, target_gm_id=15.0, target_id_ua=40.0)
    assert abs(res_mid["id_w_ua_per_um"] - 4.0) < 1e-6
    assert abs(res_mid["w_um"] - 10.0) < 1e-6

    # Pelgrom area calculation: A_VT = 5 mV*um, A_beta = 2 %*um, gm/Id = 10 V^-1
    # Target 3-sigma offset <= 3 mV => sigma_vos = 1.0 mV
    # Beta term = (1000/10) * 0.02 = 2.0 mV*um -> numerator = 5^2 + 2^2 = 29 -> WL_min = 29 um^2
    pelg = gmid_lut.pelgrom_diffpair_area(
        a_vt_mv_um=5.0, a_beta_pct_um=2.0, gm_id=10.0, max_offset_mv=3.0, k_sigma=3.0
    )
    assert abs(pelg["sigma_vos_target_mv"] - 1.0) < 1e-9
    assert abs(pelg["min_wl_um2"] - 29.0) < 1e-6

    # Current mirror mismatch check at W*L = 25 um^2, gm/Id=10, A_VT=5 mV*um, A_beta=2 %*um:
    # sigma_dI/I = sqrt((10 * 0.005)^2 + 0.02^2) / 5 = sqrt(0.0025 + 0.0004) / 5 = sqrt(0.0029)/5
    cm = gmid_lut.pelgrom_mirror_mismatch(
        a_vt_mv_um=5.0, a_beta_pct_um=2.0, gm_id=10.0, w_um=10.0, l_um=2.5
    )
    assert abs(cm["sigma_di_over_i_pct"] - (100.0 * math.sqrt(0.0029) / 5.0)) < 1e-6


def test_all_ams_tools_cli_entrypoints_and_formats(tmp_path: Path):
    # 1. ams_stability wrdata (6-column ngspice format)
    v_file = tmp_path / "tian_v.txt"
    i_file = tmp_path / "tian_i.txt"
    v_lines, i_lines = [], []
    for k in range(41):
        f = 10.0 ** (2 + k * 0.1)
        s = 1j * 2 * math.pi * f
        a_s = 100.0 / ((1 + s / (2 * math.pi * 1e3)) * (1 + s / (2 * math.pi * 2e5)))
        vy1, iy1, vy2, iy2 = _solve_2port_tian(1e-3, a_s * 1e-3, 0.0, 1e-4)
        v_lines.append(f"{f:.6e} {vy1.real:.9e} {vy1.imag:.9e} {f:.6e} {iy1.real:.9e} {iy1.imag:.9e}")
        i_lines.append(f"{f:.6e} {vy2.real:.9e} {vy2.imag:.9e} {f:.6e} {iy2.real:.9e} {iy2.imag:.9e}")
    v_file.write_text("\n".join(v_lines) + "\n")
    i_file.write_text("\n".join(i_lines) + "\n")
    res_stab = subprocess.run(
        [sys.executable, str(TOOLS / "ams_stability.py"), "analyze",
         "--v-wrdata", str(v_file), "--i-wrdata", str(i_file)],
        capture_output=True, text=True, check=True,
    )
    stab_out = json.loads(res_stab.stdout)
    assert stab_out["stable"] is True and stab_out["pm_deg"] > 50.0

    # 2. ams_converter CLI: plan-coherent + yield-bounds
    res_plan = subprocess.run(
        [sys.executable, str(TOOLS / "ams_converter.py"), "plan-coherent",
         "--fs", "100e6", "--n", "1024", "--fin-target", "10e6"],
        capture_output=True, text=True, check=True,
    )
    plan_out = json.loads(res_plan.stdout)
    assert plan_out["m"] % 2 == 1 and math.gcd(plan_out["m"], 1024) == 1

    mc_file = tmp_path / "mc.json"
    mc_file.write_text(json.dumps([1.0] * 100))
    res_mc = subprocess.run(
        [sys.executable, str(TOOLS / "ams_converter.py"), "yield-bounds",
         str(mc_file), "--min", "0.5", "--max", "1.5"],
        capture_output=True, text=True, check=True,
    )
    assert json.loads(res_mc.stdout)["n_pass"] == 100

    # 3. rf_sparam CLI with MA format (matched 6 dB attenuator: S11=S22=0, S21=S12=0.5)
    att = tmp_path / "atten.s2p"
    att.write_text("# GHZ S MA R 50\n1.0 0.0 0.0 0.5 0.0 0.5 0.0 0.0 0.0\n")
    res_rf = subprocess.run(
        [sys.executable, str(TOOLS / "rf_sparam.py"), str(att)],
        capture_output=True, text=True, check=True,
    )
    rf_out = json.loads(res_rf.stdout)
    assert rf_out["passive"] is True and rf_out["unconditionally_stable"] is True
    assert abs(rf_out["min_passivity_eig"] - 0.75) < 1e-6

    # 4. gmid_lut CLI: pelgrom-diffpair + emit-deck
    res_p = subprocess.run(
        [sys.executable, str(TOOLS / "gmid_lut.py"), "pelgrom-diffpair",
         "--a-vt", "5.0", "--a-beta", "2.0", "--gm-id", "10.0", "--max-offset-mv", "3.0"],
        capture_output=True, text=True, check=True,
    )
    assert abs(json.loads(res_p.stdout)["min_wl_um2"] - 29.0) < 1e-6
    res_dk = subprocess.run(
        [sys.executable, str(TOOLS / "gmid_lut.py"), "emit-deck", "--model", "nfet_01v8"],
        capture_output=True, text=True, check=True,
    )
    assert "nfet_01v8" in res_dk.stdout and "wrdata" in res_dk.stdout


def test_p2_review_regression_fixes(tmp_path: Path):
    import ams_converter
    import ams_stability
    import rf_sparam
    import gmid_lut

    # 1. Non-coherent pure sine at half-bin offset with bh4 must achieve > 80 dB SNR & > 90 dB SFDR
    fs, n = 100e6, 1024
    fin_half = (37 + 0.5) * fs / n
    pure_nc = [math.sin(2 * math.pi * fin_half * k / fs) for k in range(n)]
    res_bh4 = ams_converter.analyze_fft(pure_nc, fs=fs, window="bh4")
    assert res_bh4["snr_db"] > 80.0
    assert res_bh4["sfdr_db"] > 90.0

    # 2. Unilateral 2-port with |S11| > 1 must NOT be unconditionally stable
    unilat = tmp_path / "unilat_unstable.s2p"
    unilat.write_text("# GHZ S RI R 50\n1.0  1.2 0.0  10.0 0.0  0.0 0.0  0.0 0.0\n")
    rep_u = rf_sparam.analyze_s2p(rf_sparam.parse_touchstone_s2p(unilat))
    assert rep_u["unconditionally_stable"] is False
    assert rep_u["min_mu_prime"] < 1.0

    # 3. Non-S Touchstone file (# GHZ Y RI R 50) must be rejected
    y_file = tmp_path / "yparam.s2p"
    y_file.write_text("# GHZ Y RI R 50\n1.0 0.02 0 0 0 0 0 0.02 0\n")
    with pytest.raises(ValueError, match="S-parameters"):
        rf_sparam.parse_touchstone_s2p(y_file)

    # 4. Series inductor with realistic 8-digit .s2p rounding must not suffer 0/0 cancellation
    z0, l_val, r_val, c_val = 50.0, 2e-9, 3.0, 0.5e-12
    lines = ["# GHZ S RI R 50"]
    for f_ghz in [0.5, 1.0, 2.0, 3.0, 4.0, 5.0, 5.5, 6.0]:
        w = 2 * math.pi * f_ghz * 1e9
        y_ser = 1.0 / (r_val + 1j * w * l_val) + 1j * w * c_val
        denom = 1.0 + 2.0 * z0 * y_ser
        s11 = 1.0 / denom + 1e-8  # 8-digit perturbation
        s21 = (2.0 * z0 * y_ser) / denom
        s22 = 1.0 / denom - 1e-8
        lines.append(
            f"{f_ghz:.3f} {s11.real:.8f} {s11.imag:.8f} {s21.real:.8f} {s21.imag:.8f} "
            f"{s21.real:.8f} {s21.imag:.8f} {s22.real:.8f} {s22.imag:.8f}"
        )
    pert_ind = tmp_path / "pert_ind.s2p"
    pert_ind.write_text("\n".join(lines) + "\n")
    rep_ind = rf_sparam.analyze_s2p(rf_sparam.parse_touchstone_s2p(pert_ind), extract_inductor=True)
    assert abs(rep_ind["inductor"]["l_low_freq_nh"] - 2.0) < 0.15

    # 5. AC sweep ending before UGF (|T| > 1 everywhere) must NOT report stable=True
    short_freqs = [10.0, 100.0, 1e3, 1e4]
    short_t = [1000.0 / (1 + 1j * f / 1e3) for f in short_freqs]
    m_short = ams_stability.extract_stability_metrics(short_freqs, short_t)
    assert m_short["stable"] is False
    assert m_short["sweep_reached_ugf"] is False

    # 6. Leading-phase UGF crossing (+147 deg) has PM = +33 deg (not +327 deg)
    lead_freqs = [10.0, 100.0, 1e3]
    lead_t = [cmath.rect(0.5, math.radians(150.0)), cmath.rect(1.0, math.radians(147.0)), cmath.rect(2.0, math.radians(140.0))]
    m_lead = ams_stability.extract_stability_metrics(lead_freqs, lead_t)
    assert 30.0 < m_lead["pm_deg"] < 36.0

    # 7. Ramp ADC histogram best-fit INL includes T0=0 and normalizes by best-fit slope
    # Exact bowed 4-bit ramp: 14 interior codes with linear bow -> compare against DAC equivalent
    bow_counts = [100] + [100 + int(round(12 * math.cos(math.pi * k / 14))) for k in range(14)] + [100]
    ramp_res = ams_converter.analyze_adc_histogram(bow_counts, stimulus="ramp")
    # Build transitions explicitly and check exact agreement with analyze_dac_linearity
    interior = bow_counts[1:-1]
    avg = sum(interior) / len(interior)
    trans = [0.0]
    for c in interior:
        trans.append(trans[-1] + c / avg)
    dac_equiv = ams_converter.analyze_dac_linearity(trans)
    assert abs(ramp_res["max_abs_inl_best_fit_lsb"] - dac_equiv["max_abs_inl_best_fit_lsb"]) < 1e-6

    # 8. gmid_lut emit-deck outputs vdsat_mv in mV and validates positive target_id_ua
    deck = gmid_lut.emit_char_deck("nfet_01v8", 1.8)
    assert "vdsat_mv" in deck and "wr_singlescale" in deck
    with pytest.raises(ValueError):
        gmid_lut.size_device({0.18: [{"gm_id": 10.0, "id_w_uA_um": 20.0, "gm_gds": 25.0, "ft_ghz": 40.0, "vdsat_mv": 200.0}]}, l_um=0.18, target_gm_id=10.0, target_id_ua=-5.0)

    # 9. rf_sparam CLI --passivity-tol and --stability-tol control Touchstone rounding boundary
    # Lossless through-line perturbed by 2e-8 (simulating 8-digit ASCII Touchstone rounding):
    rounded_thru = tmp_path / "rounded_thru.s2p"
    rounded_thru.write_text("# GHZ S RI R 50\n1.0  0.0 0.0  1.00000002 0.0  1.00000002 0.0  0.0 0.0\n")
    res_strict = subprocess.run(
        [sys.executable, str(TOOLS / "rf_sparam.py"), str(rounded_thru),
         "--passivity-tol", "1e-9", "--stability-tol", "1e-9"],
        capture_output=True, text=True, check=True,
    )
    out_strict = json.loads(res_strict.stdout)
    assert out_strict["passive"] is False and out_strict["unconditionally_stable"] is False
    res_default = subprocess.run(
        [sys.executable, str(TOOLS / "rf_sparam.py"), str(rounded_thru)],
        capture_output=True, text=True, check=True,
    )
    out_default = json.loads(res_default.stdout)
    assert out_default["passive"] is True and out_default["unconditionally_stable"] is True


