"""design_state.schema.json: shipped copy == docs copy, and the phase-2 keys validate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

jsonschema = pytest.importorskip("jsonschema")

REPO = Path(__file__).resolve().parents[1]
SHIPPED = REPO / "plugins" / "meta" / "skills" / "analog-pipeline-orchestration" / "design_state.schema.json"
DOCS = REPO / "docs" / "design_state.schema.json"


def _validator():
    schema = json.loads(SHIPPED.read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def _state():
    return {
        "format_version": "1.0",
        "cross_domain_iteration_count": 1,
        "hygiene_iteration_count": 2,
        "pipeline_config": {
            "max_hygiene_iterations": 3,
            "compute": {"scheduler": "lsf", "required": True, "local_fallback": False,
                        "queues": {"spice": "<queue>", "default": "<queue>"},
                        "job_shell": "bash", "job_group": None},
        },
        "jobs": [{"id": "1", "stage": "pvt_corners", "tool": "adice5", "queue": "<queue>",
                  "submitted": "2026-01-01T00:00:00Z", "state": "done", "rc": 0, "log": "x.log"}],
        "constraints": {
            "supply": {"vdd_v": 1.8}, "specs": {"power_mw": 1.5},
            "closed_loop": {"f_ref_hz": 1e8, "n_values": [2, 4, 5], "lock_time_max_s": 5e-6,
                            "lock_window_ppm": 1000, "ripple_max_v": 5e-3, "pm_min_deg": 50,
                            "power_max_w": 1.5e-3},
            "parasitic_margin": {"node_cap_f": 5e-15, "speed_derate": 1.5, "gain_derate_pct": 10},
            "ground_domains": [{"name": "analog", "pins": ["avss"], "bulk_net": "avss",
                                "isolation": "substrate_cut"}],
            "manufacturing_grid_um": 0.005,
        },
        "sim": {"closed_loop": [{"corner": "tt", "n": 4, "lock_time_s": 1.3e-6, "ripple_v": 2e-3,
                                 "f_err_ppm": 10, "pm_deg": 55, "power_w": 1e-3, "pass": True}]},
        "post_layout": {"closed_loop": []},
        "pv": {"density_disposition": "waived_to_chip_fill"},
    }


def test_shipped_schema_identical_to_docs_copy():
    assert SHIPPED.read_bytes() == DOCS.read_bytes()


def test_phase2_keys_validate():
    errs = list(_validator().iter_errors(_state()))
    assert not errs, [e.message for e in errs]


@pytest.mark.parametrize("path,value", [
    (("pipeline_config", "compute", "scheduler"), "pbs"),
    (("constraints", "ground_domains", 0, "isolation"), "moat"),
    (("pv", "density_disposition"), "waived"),
    (("sim", "closed_loop", 0, "n"), "four"),
])
def test_bad_enum_or_type_rejected(path, value):
    s = _state()
    d = s
    for k in path[:-1]:
        d = d[k]
    d[path[-1]] = value
    assert list(_validator().iter_errors(s))


def test_fix_request_verified_status_and_fix_class():
    fr = _validator().schema["$defs"]["fixRequest"]["properties"]
    assert "verified" in fr["status"]["enum"]
    assert fr["fix_class"]["enum"] == ["hygiene", "performance"]


META_SKILL = REPO / "plugins" / "meta" / "skills" / "analog-pipeline-orchestration" / "SKILL.md"

DEFAULT_CORNERS = {
    "source": "default",
    "process": ["tt", "ss", "ff", "sf", "fs"],
    "mismatch": True,
    "temp_c": [-40, 27, 125],
    "voltage_pct": [-10, 0, 10],
    "rc": [
        {"process": "ss", "temp_c": 125, "rc_corners": ["cworst", "rcworst"]},
        {"process": "ff", "temp_c": -40, "rc_corners": ["cbest", "rcbest"]},
        {"process": "*", "temp_c": "*", "rc_corners": ["typical"]},
    ],
}
DEFAULT_YIELD = {"source": "default", "target_sigma": 3, "mc_samples": 200, "mc_corners": "worst"}


def _documented_constraints():
    """The `"constraints": {...}` JSON block of the pipeline-orchestration skill."""
    text = META_SKILL.read_text(encoding="utf-8")
    start = text.index('"constraints": {')
    end = text.index("```", start)
    return json.loads("{" + text[start:end] + "}")["constraints"]


def test_documented_defaults_match_policy():
    c = _documented_constraints()
    assert c["corners"] == DEFAULT_CORNERS
    assert c["yield"] == DEFAULT_YIELD


def test_default_policy_validates():
    state = _state()
    state["constraints"]["corners"] = DEFAULT_CORNERS
    state["constraints"]["yield"] = DEFAULT_YIELD
    errs = list(_validator().iter_errors(state))
    assert not errs, [e.message for e in errs]


@pytest.mark.parametrize("key,bad", [
    ("corners", {"source": "guess"}),
    ("corners", {"process": []}),
    ("corners", {"rc": [{"process": "ss", "temp_c": 125}]}),
    ("yield", {"mc_samples": 0}),
    ("yield", {"mc_corners": "some"}),
])
def test_bad_corner_or_yield_rejected(key, bad):
    state = _state()
    state["constraints"][key] = bad
    assert list(_validator().iter_errors(state))


def test_power_up_constraints_validate():
    state = _state()
    state["constraints"]["power_up"] = {
        "supplies": [{"name": "avdd", "ramp_s": [1e-6, 1e-2]}, {"name": "dvdd", "ramp_s": [None, None]}],
        "sequences": [["avdd", "dvdd"], ["dvdd", "avdd"]],
        "startup_time_max_s": 5e-5, "inrush_max_a": None,
        "por": {"vth_rise_v": 1.5, "vth_fall_v": 1.4}, "brownout": {"vth_v": 1.45, "filter_s": 1e-6},
    }
    errs = list(_validator().iter_errors(state))
    assert not errs, [e.message for e in errs]


@pytest.mark.parametrize("bad", [
    {"supplies": [{"ramp_s": [1e-6, 1e-2]}]},          # supply without a name
    {"supplies": [{"name": "avdd", "ramp_s": [1e-6]}]},  # ramp is a [min, max] pair
    {"sequences": [[]]},                                 # empty order
])
def test_bad_power_up_rejected(bad):
    state = _state()
    state["constraints"]["power_up"] = bad
    assert list(_validator().iter_errors(state))


def test_converter_constraints_validate():
    state = _state()
    state["constraints"]["converter"] = {"type": "adc", "resolution_bits": 10, "fs_hz": 1e8,
                                         "inl_lsb_max": 1.0, "dnl_lsb_max": 0.5,
                                         "inl_definition": "endpoint", "enob_min": 9.0,
                                         "enob_reference": "full_scale", "sfdr_dbc_min": 65}
    errs = list(_validator().iter_errors(state))
    assert not errs, [e.message for e in errs]
    state["constraints"]["converter"]["type"] = "adc_sar"
    assert list(_validator().iter_errors(state))


def test_fix_request_allows_reliability_and_matching_classes():
    fr = _validator().schema["$defs"]["fixRequest"]["properties"]
    fc_enum = set(fr["failure_class"]["enum"])
    assert "reliability" in fc_enum and "matching" in fc_enum, fc_enum


def test_multi_rail_supplies_constraint_validates():
    state = _state()
    state["constraints"]["supplies"] = [
        {"name": "avdd", "vdd_v": 1.8, "vss_v": 0.0, "voltage_pct": [-5, 0, 5]},
        {"name": "dvdd", "vdd_v": 1.2, "vss_v": 0.0, "voltage_pct": [-10, 0, 10]},
    ]
    assert not list(_validator().iter_errors(state))
    # missing required vdd_v must be rejected
    state["constraints"]["supplies"] = [{"name": "avdd"}]
    assert list(_validator().iter_errors(state))

