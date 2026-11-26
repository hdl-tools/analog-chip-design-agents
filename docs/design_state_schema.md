# `design_state.json` — shared cross-orchestrator state (analog/mixed-signal + RF)

`design_state.json` lives in the working directory and is the shared state file all
domain orchestrators read at session start and merge into on termination. It mirrors
the role of the reference repo's `design_state.json`, re-targeted to analog/RF.

> **Status: finalised in Phase 1.** The authoritative schema lives in
> [`plugins/meta/skills/analog-pipeline-orchestration/SKILL.md`](../plugins/meta/skills/analog-pipeline-orchestration/SKILL.md)
> (§Constraints Schema, §fix_request Schema, §Failure Classification). The working
> baseline is `format_version "1.0"`. This document summarises the constraints shape that
> domain SKILL/orchestrators reference for their QoR thresholds.
>
> **Machine-readable companion:** `design_state.schema.json` (JSON Schema 2020-12) encodes the
> enums, required fields, and the `failure_class → retry_strategy` map. It ships with the
> `analog-design-meta` plugin at
> [`plugins/meta/skills/analog-pipeline-orchestration/design_state.schema.json`](../plugins/meta/skills/analog-pipeline-orchestration/design_state.schema.json)
> (so an installed suite can validate: use the `analog-pipeline-orchestration` skill directory);
> [`docs/design_state.schema.json`](design_state.schema.json) is an identical copy, checked by CI
> (see `.github/workflows/validate.yml`). Validate a state file with
> `python3 -c "import json,sys;from jsonschema import Draft202012Validator as V;V(json.load(open(sys.argv[1]))).validate(json.load(open(sys.argv[2])))" <skill dir>/design_state.schema.json path/to/design_state.json`.

## Constraints

Domain QoR gates read thresholds from `design_state.constraints`, falling back to
documented per-skill defaults when a key is absent.

```jsonc
{
  "design_name": "my_ldo",
  "format_version": "1.0",
  "constraints": {
    "supply":   { "vdd_v": 1.8, "vss_v": 0.0 },

    "specs": {                          // analog block specs (per top-level block)
      "dc_gain_db": 60,
      "gbw_hz": 1e7,
      "phase_margin_deg": 60,
      "input_noise_nv_rthz": 10,
      "psrr_db": 70,
      "cmrr_db": 80,
      "offset_mv_max": 5,
      "power_mw": 2.0,
      "settling_ns": 100,
      "thd_db": -60,
      "iip3_dbm": 0
    },

    "rf_specs": {                       // populated for rf-design / em-modeling
      "nf_db": 3,
      "gain_db": 20,
      "s11_db_max": -10,
      "iip3_dbm": -5,
      "p1db_dbm": 0,
      "phase_noise_dbc_hz": -100,
      "pae_pct": 30,
      "evm_pct": 3
    },

    "corners": {                        // PVT + analog statistical
      "process": ["tt", "ss", "ff", "sf", "fs"],
      "mismatch": true,
      "temp_c": [-40, 27, 125],
      "voltage_pct": [-10, 0, 10]
    },

    "yield":   { "target_sigma": 3, "mc_samples": 1000 },
    "area_um2": 50000,
    "pdk": "sky130",                    // sky130 | gf180mcu | ihp-sg13g2 | freepdk45 (predictive) | asap7 (predictive) | <proprietary, detect-only>

    "closed_loop": {                    // PLL / any feedback loop; written by analog-architecture
      "f_ref_hz": 1e8, "n_values": [2, 4, 5], "lock_time_max_s": 5e-6,
      "lock_window_ppm": 1000, "ripple_max_v": 5e-3, "pm_min_deg": 50, "power_max_w": 1.5e-3
    },
    "parasitic_margin": {               // pre-layout guard-band; architecture sets, circuit/sim must pass with it
      "node_cap_f": 1e-14, "speed_derate": 0.7, "gain_derate_pct": null
    },
    "ground_domains": [                 // architecture sets; circuit, layout, PV use
      { "name": "analog", "pins": ["avss"], "bulk_net": "avss",
        "isolation": "substrate_cut" }  // shared | substrate_cut | deep_nwell | triple_well
    ],
    "manufacturing_grid_um": 0.005      // circuit snaps W/L/R/C dimensions to it; null = unknown
  }
}
```

### Required vs optional

- **Required at the first design stage** (hard-fail / escalate if missing):
  `supply.vdd_v`, at least one entry in `specs` (or `rf_specs` for RF blocks),
  `corners.process` (≥ 1), and `pdk`.
- **Optional** (per-skill defaults apply): individual `specs`/`rf_specs` fields not
  relevant to the block, `yield.target_sigma` (default 3), `area_um2`,
  `corners.temp_c` / `voltage_pct`.

### Closed-loop results

`sim.closed_loop` and `post_layout.closed_loop` hold one row per corner × N (every
`constraints.closed_loop.n_values` entry):

```jsonc
[ { "corner": "tt", "n": 4, "lock_time_s": 1.3e-6, "ripple_v": 2.2e-3, "f_err_ppm": 12,
    "pm_deg": 55, "power_w": 1.1e-3, "pass": true } ]
```

## Compute and jobs

`pipeline_config.compute` is written by analog-infrastructure (`compute_discovery`) and read by
every orchestrator before any tool run (each agent's `## Compute` section):

```jsonc
"pipeline_config": {
  "compute": {
    "scheduler": "lsf",                 // lsf | slurm | sge | none
    "required": true,                   // every EDA run must go to the scheduler
    "local_fallback": false,            // never run locally if a submit fails
    "queues": { "spice": "<queue>", "pv": "<queue>", "default": "<queue>" },  // free-form tool classes
    "job_shell": "bash",                // wrap each job command (farm login shell may be csh); null = none
    "job_group": null,
    "job_setup": null,                  // shell line run in the job before the tool, e.g. ". /abs/setup/env.sh"
    "submit": null,                     // site blocking-submit argv replacing the built-in flags,
                                        // e.g. ["bsub","-K","2","-q","{queue}","-o","{log}","-e","{log}"]
    "wrapper": "/abs/path/wrap-tool.py" // resolved `wrap-tool` (install.sh puts it on PATH)
  },
  "max_hygiene_iterations": 3
}
```

`jobs` is an optional append-only ledger, one entry per scheduler job from any stage:
`{ "id", "stage", "tool", "queue", "submitted", "state", "rc", "log" }`. `wrap-tool.py --farm`
prints this entry as the `job` field of its JSON.

## fix_request classes and caps

- `fix_class`: `"hygiene"` (DRC / LVS / antenna / density / connectivity fixes with no spec
  impact) or `"performance"` (default). Hygiene fix_requests count against top-level
  `hygiene_iteration_count` (cap `pipeline_config.max_hygiene_iterations`, default 3);
  `cross_domain_iteration_count` counts performance fix_requests only.
- `status` adds `verified` (re-validation passed, before archive):
  `open → claimed → fixed → verified`, or `abandoned`; only `verified`/`abandoned` entries move
  to `archive_fix_requests[]` on sign-off.
- `physical_verification.density_disposition`: `"pass" | "waived_to_chip_fill" | "fail"`. Hard macros may waive
  density to chip-level fill when the SPEC says so; the measured numbers are still recorded.

## Per-domain merged fields

On termination each orchestrator merges its domain block (current merged shape,
Phase 1–4), e.g.:

```jsonc
{
  "architecture": { "chain_type": "…", "blocks": [ { "name": "…", "specs": {…}, "topology_class": "…", "feasibility": "low|medium|high" } ],
                    "noise_budget_nv": null, "power_budget_mw": null, "area_estimate_um2": null, "signoff": false },
  "modeling":    { "model_source": "…", "osdi": "…", "connect_modules": ["…"], "model_error_pct": null, "sim_speedup_x": null, "rnm_coverage_pct": null, "signoff": false },
  "ams":         { "testbench": "…", "functional_coverage_pct": null, "rnm_mismatch_count": null, "regression_failures": null, "specs_pass": false, "signoff": false },
  "circuit":     { "netlist": "…", "lvs_netlist": "…", "dc_gain_db": null, "phase_margin_deg": null, "signoff": false },
  "sim":         { "specs_pass": false, "mc_yield_sigma": null, "closed_loop": [], "signoff": false },
  "layout":      { "gds": "…", "database": "oa|gds_only", "area_um2": null, "matching_sigma_pct": null, "density_pct": null, "signoff": false },
  "physical_verification": { "drc_violations": null, "lvs_errors": null, "antenna_violations": null, "signoff": false },
  "pex":         { "netlist": "…", "netlist_format": "…", "name_map": "…", "r_count": null, "c_count": null, "coupling_caps": null, "degradation": {…}, "signoff": false },
  "post_layout": { "specs_pass": false, "worst_pm_deg": null, "spec_degradation_pct": null, "failing_corners": null, "closed_loop": [], "signoff": false },
  "reliability": { "em_margin_pct": null, "ir_drop_pct": null, "esd_violations": null, "signoff": false },
  "char":        { "lib": "…", "views": {…}, "views_consistent": false, "sv_model_validated": false, "lib_arcs": null, "char_error_pct": null, "corners_covered": null, "signoff": false },
  "rf":          { "nf_db": null, "gain_db": null, "iip3_dbm": null, "phase_noise_dbc_hz": null,
                   "p1db_dbm": null, "pae_pct": null, "evm_pct": null, "k_factor": null, "s11_db": null, "signoff": false },
  "em":          { "touchstone": "…", "fitted_model": "…", "q_factor": null, "srf_ghz": null,
                   "fit_error_pct": null, "passivity_pass": false, "signoff": false },
  "ams_integration": { "top_netlist": "…", "top_lvs_errors": null, "ams_sim_pass": false,
                   "connect_rule_errors": null, "functional_coverage_pct": null,
                   "power_intent_pass": false, "esd_ring_complete": false,
                   "island_isolation_pass": false, "signoff": false }
}
```

Op-amp fields (`dc_gain_db`, `phase_margin_deg`, `gbw_hz`) may be null for non-op-amp blocks;
those sign off against their own spec table. `circuit.lvs_netlist` is the deck-aware CDL that
layout and PV use unchanged as the LVS source (fallback `circuit.netlist`). `pex.degradation`
is advisory; only post-layout sign-off turns it into a performance fix_request.

The `architecture` block is **upstream**: it is written by the analog-architecture
orchestrator before circuit design begins, and circuit-design reads
`architecture.blocks[].specs` as its per-block `constraints.specs` source. The physical tier
flows `layout → physical_verification → pex → post_layout`, and the sign-off-depth tier continues
`reliability → char` on the extracted netlist (reliability EM/IR/ESD/latch-up/aging, then
characterization of the `.lib` + behavioral views). AMS verification, physical-verification,
post-layout, reliability, and rf-design open `fix_request`s with an optional `route_to` hint
(`circuit-design` | `behavioral-modeling` | `custom-layout` | `em-modeling`) so the
analog-pipeline-orchestrator dispatches the right servicer — e.g. a DRC/LVS fault
(`failure_class: drc_lvs`/`connectivity`) routes to `custom-layout`, a parasitic-induced post-layout
spec loss to `custom-layout` or `circuit-design`, an EM/IR reliability fault to `custom-layout` and
an ESD/aging shortfall to `circuit-design`, and an RF passive shortfall to `em-modeling`.
Characterization is a terminal consumer: its loop-backs are stage-local and it escalates to the user
rather than opening a cross-domain `fix_request`.

The RF emphasis tier (`em → rf`) is wired into the cross-domain loop. `em-modeling` writes the `em`
block (Touchstone + fitted lumped model) which `rf-design` reads as a passive data dependency. RF
loop-backs are stage-local first (spec/stability → `topology_matching`, convergence →
`harmonic_balance`; em: passivity/fit → `meshing`/`geometry_definition`); when a stage-local cap is
exhausted, `rf-design` **opens** a `fix_request` (`created_by: rf-design-orchestrator`,
`failure_class: spec_violation`): `route_to: circuit-design` for a device-level spec miss, or
`route_to: em-modeling` when an on-chip passive (low Q / under-spec SRF) is the limiter — the latter
triggering an **automated** EM re-solve. `em-modeling` is the **servicer** for those entries
(claim → re-solve → republish the `em` block → `fixed` with a `circuit_response`); it never opens a
`fix_request` itself. Re-validation routes back to `rf-design-orchestrator` (selected by
`created_by`).

The mixed-signal top domain (`ams_integration`) is **downstream of every block**: it qualifies the
signed-off IP, assembles the top, and runs chip-level AMS sim. It is wired into the cross-domain
loop — on a top-LVS/connectivity fault it opens a `fix_request` (`failure_class: connectivity`,
`route_to: custom-layout`), on a block functional/spec miss it routes to `circuit-design`
(`functional`/`spec_violation`), and on a connect-module/RNM divergence to `behavioral-modeling`
(`functional`); the analog-pipeline-orchestrator re-validates the fix via the ams-integration orchestrator.
Its `integration_signoff` stage is a human-approval checkpoint (chip tape-out gate).

## History trace

A `history[]` array records each stage decision (timestamp, agent, stage, decision,
confidence, `failure_class`, `retry_strategy`, `suggested_next_step`, reason,
`constraint_ref`). The failure-classification enum and `failure_class → retry_strategy`
mapping are carried over from the reference repo and finalised in Phase 1, with analog
additions such as `convergence` and `yield`/`matching` failure classes.
