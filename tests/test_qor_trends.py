"""Unit tests for tools/qor_trends.py."""

from __future__ import annotations

import json

from conftest import write_experiences


def test_as_number_coercions(qor_trends):
    assert qor_trends.as_number(True) == 1.0
    assert qor_trends.as_number(False) == 0.0
    assert qor_trends.as_number(3) == 3.0
    assert qor_trends.as_number(2.5) == 2.5
    assert qor_trends.as_number("4.2") == 4.2
    assert qor_trends.as_number("not-a-number") is None
    assert qor_trends.as_number(None) is None


def test_collect_points_filters_by_design_and_metric(qor_trends, tmp_path):
    mem = tmp_path / "memory"
    write_experiences(mem, "circuit", [
        {"timestamp": "2026-01-01T00:00:00Z", "domain": "circuit",
         "design_name": "a", "pdk": "sky130", "tool_used": "ngspice",
         "key_metrics": {"phase_margin_deg": 60, "nf_db": 2.0}},
        {"timestamp": "2026-01-02T00:00:00Z", "domain": "circuit",
         "design_name": "b", "pdk": "sky130", "tool_used": "ngspice",
         "key_metrics": {"phase_margin_deg": 55}},
    ])
    pts = qor_trends.collect_points(str(mem), "a", None, {"phase_margin_deg"})
    # Only design "a", only the requested metric.
    assert [p["value"] for p in pts] == [60.0]
    assert all(p["metric"] == "phase_margin_deg" for p in pts)


def test_summarize_flags_higher_is_better_regression(qor_trends, tmp_path):
    mem = tmp_path / "memory"
    write_experiences(mem, "circuit", [
        {"timestamp": "2026-01-01T00:00:00Z", "domain": "circuit",
         "design_name": "a", "key_metrics": {"phase_margin_deg": 65}},
        {"timestamp": "2026-01-02T00:00:00Z", "domain": "circuit",
         "design_name": "a", "key_metrics": {"phase_margin_deg": 50}},
    ])
    pts = qor_trends.collect_points(str(mem), "a", None, None)
    rows, alerts = qor_trends.summarize(pts, "none", 5.0)
    row = next(r for r in rows if r["metric"] == "phase_margin_deg")
    assert row["regressed"] is True          # higher-is-better metric fell
    assert any("phase_margin_deg" in a for a in alerts)


def test_summarize_flags_lower_is_better_regression(qor_trends, tmp_path):
    mem = tmp_path / "memory"
    write_experiences(mem, "rf", [
        {"timestamp": "2026-01-01T00:00:00Z", "domain": "rf",
         "design_name": "lna", "key_metrics": {"nf_db": 2.0}},
        {"timestamp": "2026-01-02T00:00:00Z", "domain": "rf",
         "design_name": "lna", "key_metrics": {"nf_db": 2.6}},
    ])
    pts = qor_trends.collect_points(str(mem), "lna", None, None)
    rows, alerts = qor_trends.summarize(pts, "none", 5.0)
    row = next(r for r in rows if r["metric"] == "nf_db")
    assert row["regressed"] is True          # lower-is-better metric rose
    assert any("nf_db" in a for a in alerts)


def test_summarize_threshold_gating(qor_trends, tmp_path):
    mem = tmp_path / "memory"
    write_experiences(mem, "circuit", [
        {"timestamp": "2026-01-01T00:00:00Z", "domain": "circuit",
         "design_name": "a", "key_metrics": {"phase_margin_deg": 60.0}},
        {"timestamp": "2026-01-02T00:00:00Z", "domain": "circuit",
         "design_name": "a", "key_metrics": {"phase_margin_deg": 59.0}},
    ])
    pts = qor_trends.collect_points(str(mem), "a", None, None)
    # ~1.7% drop is below a 5% threshold -> not a regression.
    rows, alerts = qor_trends.summarize(pts, "none", 5.0)
    assert next(r for r in rows if r["metric"] == "phase_margin_deg")["regressed"] is False
    assert not alerts
    # ...but above a 1% threshold it is.
    rows, alerts = qor_trends.summarize(pts, "none", 1.0)
    assert next(r for r in rows if r["metric"] == "phase_margin_deg")["regressed"] is True


def test_summarize_handles_zero_first_value(qor_trends, tmp_path):
    mem = tmp_path / "memory"
    write_experiences(mem, "physical-verification", [
        {"timestamp": "2026-01-01T00:00:00Z", "domain": "physical-verification",
         "design_name": "a", "key_metrics": {"drc_violations": 0}},
        {"timestamp": "2026-01-02T00:00:00Z", "domain": "physical-verification",
         "design_name": "a", "key_metrics": {"drc_violations": 3}},
    ])
    pts = qor_trends.collect_points(str(mem), "a", None, None)
    rows, _ = qor_trends.summarize(pts, "none", 5.0)
    row = next(r for r in rows if r["metric"] == "drc_violations")
    # first==0, delta!=0 -> pct is +inf (guarded division), still a regression.
    assert row["pct"] == float("inf")
    assert row["regressed"] is True


def test_main_returns_nonzero_on_regression(qor_trends, tmp_path, capsys):
    mem = tmp_path / "memory"
    write_experiences(mem, "circuit", [
        {"timestamp": "2026-01-01T00:00:00Z", "domain": "circuit",
         "design_name": "a", "key_metrics": {"phase_margin_deg": 65}},
        {"timestamp": "2026-01-02T00:00:00Z", "domain": "circuit",
         "design_name": "a", "key_metrics": {"phase_margin_deg": 40}},
    ])
    rc = qor_trends.main(["--design", "a", "--memory-dir", str(mem)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "regression alert" in out

    # CSV mode never gates (returns 0) even when a regression exists.
    rc_csv = qor_trends.main(["--design", "a", "--memory-dir", str(mem), "--format", "csv"])
    assert rc_csv == 0


def test_main_missing_memory_dir(qor_trends, tmp_path):
    assert qor_trends.main(["--memory-dir", str(tmp_path / "nope")]) == 2


def test_committed_fixture_parses(qor_trends, fixtures_dir, tmp_path):
    # The worked-example fixture loads and trends without error.
    mem = tmp_path / "memory"
    (mem / "circuit").mkdir(parents=True)
    (mem / "circuit" / "experiences.jsonl").write_text(
        (fixtures_dir / "sample_experiences.jsonl").read_text())
    pts = qor_trends.collect_points(str(mem), "demo_ota", None, {"phase_margin_deg"})
    assert len(pts) == 5
    rows, alerts = qor_trends.summarize(pts, "none", 5.0)
    # phase_margin_deg trends 65 -> 48 (higher-is-better): a regression.
    assert any(a for a in alerts if "phase_margin_deg" in a)


def test_db_metrics_regress_on_absolute_change(qor_trends, tmp_path):
    mem = tmp_path / "memory"
    write_experiences(mem, "rf", [
        {"timestamp": "2026-01-01T00:00:00Z", "design_name": "a",
         "key_metrics": {"phase_noise_dbc_hz": -120, "nf_db": 0.0}},
        [1, 2],  # valid JSON, not a record
        {"timestamp": "2026-01-02T00:00:00Z", "design_name": "a",
         "key_metrics": {"phase_noise_dbc_hz": -115, "nf_db": 0.3}},
    ])
    pts = qor_trends.collect_points(str(mem), "a", None, None)
    rows, alerts = qor_trends.summarize(pts, "none", 5.0)
    by = {r["metric"]: r for r in rows}
    # 5 dB worse phase noise is only 4.2 %, but it is a regression
    assert by["phase_noise_dbc_hz"]["regressed"]
    # +0.3 dB NF from 0 dB is +inf %, but below the 0.5 dB threshold
    assert not by["nf_db"]["regressed"] and by["nf_db"]["pct"] == float("inf")
    assert all("none=" not in a for a in alerts)


def test_ams_converter_rf_and_chip_pv_metric_directions(qor_trends, tmp_path):
    mem = tmp_path / "memory"
    write_experiences(mem, "sim", [
        {"timestamp": "2026-01-01T00:00:00Z", "design_name": "adc1",
         "key_metrics": {
             "enob": 11.4, "sndr_db": 70.5, "snr_db": 72.0, "sfdr_dbc": 82.0,
             "inl_lsb": -0.3, "dnl_lsb": -0.8, "missing_codes": 0,
             "gain_margin_db": 14.0, "mu": 1.35, "delta_mag": 0.45,
             "startup_time_s": 5e-6, "chip_drc_violations": 0,
             "matching_sigma_pct": 0.4,
         }},
        {"timestamp": "2026-01-02T00:00:00Z", "design_name": "adc1",
         "key_metrics": {
             "enob": 10.2, "sndr_db": 63.0, "snr_db": 66.0, "sfdr_dbc": 81.0,
             "inl_lsb": -0.9, "dnl_lsb": 0.2, "missing_codes": 2,
             "gain_margin_db": 9.0, "mu": 0.92, "delta_mag": 0.80,
             "startup_time_s": 12e-6, "chip_drc_violations": 4,
             "matching_sigma_pct": 0.9,
         }},
    ])
    pts = qor_trends.collect_points(str(mem), "adc1", None, None)
    rows, alerts = qor_trends.summarize(pts, "none", 5.0)
    by = {r["metric"]: r for r in rows}
    higher = ("enob", "sndr_db", "snr_db", "sfdr_dbc", "gain_margin_db", "mu")
    lower = ("inl_lsb", "dnl_lsb", "missing_codes", "delta_mag",
             "startup_time_s", "chip_drc_violations", "matching_sigma_pct")
    for m in higher:
        assert by[m]["direction"] == "higher", f"wrong direction for {m}"
        assert by[m]["regressed"] is True, f"expected regression for {m}"
    # sfdr_dbc dropped 1.0 dB (-1.2%, below 5% pct threshold) -> verifies _dbc log threshold
    assert by["sfdr_dbc"]["regressed"] is True
    for m in lower:
        assert by[m]["direction"] == "lower", f"wrong direction for {m}"
    # Signed magnitude metrics: inl_lsb -0.3 -> -0.9 (|INL| tripled) regresses;
    # dnl_lsb -0.8 -> +0.2 (|DNL| shrank 4x) improved -> must NOT regress.
    assert by["inl_lsb"]["regressed"] is True
    assert by["dnl_lsb"]["regressed"] is False
    for m in ("missing_codes", "delta_mag", "startup_time_s",
              "chip_drc_violations", "matching_sigma_pct"):
        assert by[m]["regressed"] is True, f"expected regression for {m}"
    assert len(alerts) == 12

