---
name: analog-pipeline-orchestration
description: >
  Cross-domain loop orchestration for the analog/mixed-signal + RF design pipeline.
  Provides the fix_request protocol, iteration-cap logic, the authoritative
  design_state.json constraints schema, failure classification, and approval
  checkpoints. Use when driving the closed-loop spec↔circuit↔layout feedback cycle.
version: 1.2.0
author: hdl-tools
license: MIT
allowed-tools: Read, Write, Bash
---

# Skill: Pipeline Orchestration

## Invocation

- **If invoked by a user** presenting a pipeline loop task: immediately spawn the
  `analog-pipeline-orchestrator` agent (bare name; see Dispatch pattern) and pass the full user
  request and any available context. Do not execute stages directly.
- **If invoked inside another orchestrator**: read `design_state.json`, summarise open
  `fix_requests[]`, and return — do not spawn subagents (anti-recursion rule).

## Purpose

This skill provides the closed-loop feedback protocol for analog design. When a spec
violation, non-convergence, or yield miss is found during simulation, post-layout
sign-off, or AMS verification, it must be communicated to the selected servicer (via the
fix_request `route_to` hint — `circuit-design` by default, or `behavioral-modeling`) in a
machine-actionable way, and the pipeline must iterate until the spec is met or the
iteration cap is reached.

The protocol has three participants:

| Participant | Role |
|---|---|
| **circuit-simulation-orchestrator** / **post-layout-signoff-orchestrator** / **ams-verification-orchestrator** / **physical-verification-orchestrator** / **parasitic-extraction-orchestrator** / **ams-integration-orchestrator** / **rf-design-orchestrator** | Detects the failure; writes a `fix_request` entry to `design_state.fix_requests[]` with `status=open`; terminates with `decision=escalate`. |
| **circuit-design-orchestrator** / **behavioral-modeling-orchestrator** / **custom-layout-orchestrator** / **em-modeling-orchestrator** / **analog-architecture-orchestrator** | Reads the open `fix_request`; sets `status=claimed`; the circuit servicer re-sizes/re-tops the circuit, the modeling servicer re-authors/re-validates the behavioral model, the layout servicer repairs the layout (DRC/LVS/parasitic/reliability), the em servicer re-solves the passive and republishes the `em` block, the architecture servicer re-budgets when a measured block parameter leaves `architecture.loop_budget.contract`; sets `status=fixed` with `circuit_response`; terminates. The servicer is chosen by the entry's `route_to` hint (default `circuit-design`). |
| **analog-pipeline-orchestrator** | Detects open entries; assigns a `pipeline_session_id`; dispatches the chosen servicer (circuit-design, behavioral-modeling, custom-layout, em-modeling, or analog-architecture) then re-validation in sequence; enforces configurable per-class caps (default 3 each, via `pipeline_config.max_cross_domain_iterations` for performance and `max_hygiene_iterations` for hygiene fixes); sets `verified` after a passing re-validation; archives resolved entries on signoff; escalates via `pending_approval` if cap exceeded. |

## Domain Rules

### fix_request Schema (authoritative)

All entries in `design_state.fix_requests[]` must conform to this schema:

```json
{
  "id": "fr_<pipeline_session_id>_<YYYYMMDD>_<HHMMSS>_<seq>",
  "created_at": "<ISO-8601>",
  "updated_at": "<ISO-8601>",
  "created_by": "circuit-simulation-orchestrator | post-layout-signoff-orchestrator | ams-verification-orchestrator | physical-verification-orchestrator | parasitic-extraction-orchestrator | ams-integration-orchestrator | rf-design-orchestrator | reliability-orchestrator | circuit-design-orchestrator",
  "failure_class": "spec_violation | convergence | functional | yield | drc_lvs | connectivity | reliability | matching",
  "retry_strategy": "refine",
  "fix_class": "hygiene | performance   (optional; default performance)",
  "route_to": "circuit-design | behavioral-modeling | custom-layout | em-modeling | analog-architecture   (optional; omit for default circuit-design)",
  "analysis_name": "<analysis or testbench name, e.g. ac_stability, tran_settling>",
  "spec_or_metric": "<violated spec key, e.g. phase_margin_deg, nf_db, or null>",
  "corner": "<failing corner, e.g. ss_125C_vmin, or null>",
  "waveform_path": "<path or null>",
  "log_path": "<path or null>",
  "suspected_circuit": {
    "block": "<block/cell name>",
    "device": "<device or net, or null>",
    "netlist": "<netlist path or null>",
    "schematic_ref": "<schematic ref or null>"
  },
  "summary": "<one-line failure description>",
  "expected_behavior": "<spec excerpt or target value>",
  "observed_behavior": "<measured value / observed behaviour>",
  "session_id": "<pipeline_session_id or null>",
  "status": "open | claimed | fixed | verified | abandoned",
  "circuit_response": null,
  "history": []
}
```

`route_to` is **optional** (default `circuit-design` when absent) — it names the servicer the
analog-pipeline-orchestrator dispatches: `behavioral-modeling` for a model fault (RNM/cosim divergence
indicting the model), `custom-layout` for a physical fault (DRC/LVS from physical-verification,
or parasitic reduction from post-layout/extraction), `em-modeling` for a passive fault (an
rf-design-detected passive shortfall — low Q / under-spec SRF — that needs an automated EM
re-solve), `analog-architecture` when a measured block parameter (e.g. Kvco, Icp) leaves the
`architecture.loop_budget.contract` range and the budget itself must change, or `circuit-design`
for a circuit fault. Producers set it; the analog-pipeline-orchestrator reads it. Omitting it preserves the legacy circuit-design routing.

The RF emphasis tier is wired into this loop: `rf-design-orchestrator` is a producer. An RF spec
miss that needs device-level rework opens a `fix_request` with `route_to: circuit-design`; an
RF-detected passive shortfall opens one with `route_to: em-modeling` so the EM re-solve runs
closed-loop. Both carry `created_by: rf-design-orchestrator`, so re-validation dispatches back to
`rf-design-orchestrator` (see Dispatch pattern).

`failure_class` for a fix_request is restricted to `{spec_violation, convergence, functional,
yield, drc_lvs, connectivity, reliability, matching}` — the cross-domain repair classes.
(The broader history enum also includes `tool_error`/`spec_gap`/`resource_limit`, which are
stage-local or escalate directly.) `drc_lvs` maps to `retry_strategy: regenerate`;
`connectivity`, `reliability`, and `matching` map to `refine`.

`fix_class` is **optional** (default `performance`). Producers set `hygiene` for DRC/LVS/
antenna/density/connectivity fixes with no spec impact (substrate taps, antenna diodes, fill,
grid snaps); anything that can move a spec is `performance`. The two classes have separate
iteration budgets (see Iteration cap).

Extracted-parasitic **degradation estimates are advisory**: `parasitic-extraction-orchestrator`
records them (`pex.degradation`) and does not open a `spec_violation`. Only
`post-layout-signoff-orchestrator`, which simulates the extracted netlist against the spec,
opens performance fix_requests from PEX. A legacy extraction `spec_violation` entry is not
serviced; the pipeline dispatches post-layout sign-off instead and closes the entry
`abandoned` with note `advisory, superseded by post-layout sign-off`.

Status lifecycle: `open → claimed → fixed → verified`, or `→ abandoned`. The servicer sets
`fixed`; the analog-pipeline-orchestrator sets `verified` once re-validation passes (a failing
re-validation opens a new entry instead). Only `verified`/`abandoned` entries are archived.

`circuit_response` (populated by the servicer — circuit-design, behavioral-modeling,
custom-layout, or em-modeling — on close; for an em re-solve `files_changed` lists the
republished Touchstone / fitted-model artifacts):
```json
{
  "fixed_at": "<ISO-8601>",
  "diff_summary": "<one-paragraph description of the circuit change>",
  "files_changed": ["sch/ldo_ota.sch", "netlist/ldo_ota.spice"],
  "commit_ref": null
}
```

`fix_request.history[]` — one entry per state transition:
```json
{
  "timestamp": "<ISO-8601>",
  "agent": "<agent name>",
  "from_status": "<previous status>",
  "to_status": "<new status>",
  "note": "<optional one-liner>"
}
```

### Ownership rules

- The chosen servicer (`circuit-design-orchestrator` by default, or `behavioral-modeling-orchestrator` when `route_to: behavioral-modeling`, or `custom-layout-orchestrator` when `route_to: custom-layout`, or `em-modeling-orchestrator` when `route_to: em-modeling`, or `analog-architecture-orchestrator` when `route_to: analog-architecture`) owns the `open→claimed` and `claimed→fixed|abandoned` transitions.
- Only the `analog-pipeline-orchestrator` sets `cross_domain_iteration_count`, `hygiene_iteration_count`, `pipeline_session_id`, `pipeline_config` (except `pipeline_config.compute`, written by analog-infrastructure), the `fixed→verified` transition, and moves resolved entries to `archive_fix_requests[]`. It writes the class counter **at dispatch time** (before spawning the servicer), so servicers never read a stale count.
- The `analog-pipeline-orchestrator` never edits design files (netlists, schematics, layout, testbenches, models, decks), even for a one-line fix such as a grid snap. It routes the change to the owner via a fix_request (re-dispatching the producer to open one if none exists) or escalates.
- Domain orchestrators **may** set `pending_approval` exclusively with `type: "checkpoint"` at their own sign-off stage; `type: "escalation"` remains the sole responsibility of the `analog-pipeline-orchestrator`.
- `approved_checkpoints[]` is written by the user (or by an orchestrator executing an explicit approval instruction) and read by all orchestrators.
- All agents may append to `fix_request.history[]` but must not overwrite each other's entries.
- An escalation against a domain sets that domain's `signoff` to false until the user answers; `stage-done` refuses every `proceed` (except `pipeline_complete`) while `pending_approval.status` is not `approved`/`rejected`.
- The pipeline does not exit while a fix_request it opened is open/claimed/fixed: it services and verifies it, or escalates via `pending_approval`. It ends with `stage-done --stage pipeline_complete`, which refuses otherwise, and also refuses while any stage in `pipeline_config.required_signoffs` lacks a current `proceed` (the tape-out gate).
- Verifying a fix_request (`fixed→verified`) re-runs the owning stage's sign-off (e.g. `pv_signoff`) so its domain `signoff` flag is recomputed; never set `verified` with the flag still false.
- Netlist-generator defects route to circuit-design; the pipeline never patches generators.
- Invalidation chain: a netlist change after layout invalidates layout → physical-verification → parasitic-extraction → post-layout-signoff. Reset their `signoff` flags and dispatch the chain in order without a second approval (the fix_request approval covers it).

### Iteration cap

Two counters, one per `fix_class`, each incremented once per servicer↔re-validation cycle
at dispatch time:

| `fix_class` | Counter | Cap (default) |
|---|---|---|
| `performance` (or absent) | `cross_domain_iteration_count` | `pipeline_config.max_cross_domain_iterations` (3) |
| `hygiene` | `hygiene_iteration_count` | `pipeline_config.max_hygiene_iterations` (3) |

Hygiene fixes never consume the performance budget. The orchestrator treats each cap as
"reaches or exceeds" (`>=`), writing a `pending_approval` entry and exiting as soon as the
counter for the entry's class is equal to or greater than its cap:

```json
{
  "pending_approval": {
    "type": "escalation",
    "stage": null,
    "agent": "analog-pipeline-orchestrator",
    "reason": "resource_limit: fix_request loop reached 3 cross-domain iterations — relax the spec, raise the cap, or accept current QoR",
    "fix_request_id": "<id>",
    "last_summary": "<last circuit_response.diff_summary>",
    "requires_user": true
  }
}
```

The user reviews the escalation, manually adjusts the circuit/spec, then clears
`pending_approval` (set to `null`) and resets the exhausted counter to 0 before
re-invoking the analog-pipeline-orchestrator. Optionally raise the matching cap.

### Pipeline session fields

- **`pipeline_session_id`** (`"ps_<YYYYMMDD>_<HHMMSS>"` or `null`): identifies the active run. Set on entry, cleared on successful signoff. Scopes divergence checks and archival to the current session.
- **`pipeline_config`** (object): user-tunable settings, written with defaults on first run, never overwritten if present.
  - `max_cross_domain_iterations` (integer, default 3): cap for performance fix_requests.
  - `max_hygiene_iterations` (integer, default 3): cap for hygiene fix_requests.
  - `checkpoints` (array of strings, default `[]`): stage names requiring human approval before sign-off. Example: `["arch_signoff", "schematic_signoff", "pex_signoff", "tapeout_signoff"]`.
  - `required_signoffs` (non-empty array of stage names): the **tape-out gate**. The pipeline writes it at intake from the domains this run includes; the user may edit it. `stage-done` refuses `tapeout_signoff --decision proceed` unless the latest `history[]` entry of every listed stage is a `proceed`, with evidence where that stage needs it, and refuses `pipeline_complete` on the same check (including `tapeout_signoff` itself) while the key is set. When the key is absent, `tapeout_signoff` uses the full-flow default `["architecture_signoff", "design_review", "sim_signoff", "layout_check", "pv_signoff", "pex_signoff", "reliability_signoff", "tapeout_signoff"]`, so tape-out is never ungated. Add the optional domains a run uses (`model_signoff`, `ams_signoff`, `integration_signoff`, `rf_signoff`, `em_signoff`, `char_signoff`). Remove a stage only with the user's approval, and say why in the `pending_approval` that asks.
  - `track_infrastructure` (bool, default false): opt-in infrastructure memory.
  - `compute` (object, written by analog-infrastructure; read by every orchestrator's `## Compute` section before any tool run):
    `{ "scheduler": "lsf | slurm | sge | none", "required": <bool>, "local_fallback": <bool>, "queues": { "<tool_class>": "<queue>" }, "job_shell": "<string> | null", "job_group": "<string> | null" }`.
    `queues` keys are free-form tool classes (e.g. `spice`, `rf_spice`, `pv`, `pex`, `default`); `job_shell` wraps the submitted command when the farm's job shell differs from the script's.
- **`cross_domain_iteration_count`** / **`hygiene_iteration_count`** (integers, default 0): per-class loop counters (see Iteration cap).
- **`jobs[]`** (optional, append-only, any stage): farm job ledger `{ "id", "stage", "tool", "queue", "submitted": "<ISO-8601>", "state", "rc", "log" }`.
- **`approved_checkpoints[]`**: `{ "stage": "<name>", "approved_at": "<ISO-8601>", "approved_by": "user" }`.
- **`archive_fix_requests[]`**: resolved entries moved here on successful signoff.

### Constraints Schema (authoritative)

`design_state.constraints` is the single source of truth for design-intent parameters
across all domain orchestrators. Defined once here; domain SKILL.md files reference these
keys and document their default fallbacks. The machine-readable schema ships next to this
skill as `design_state.schema.json` (validate state with it). See also
[`docs/design_state_schema.md`](../../../../docs/design_state_schema.md).

```json
"constraints": {
  "supply": { "vdd_v": null, "vss_v": 0.0 },
  "specs": {
    "dc_gain_db": null,
    "gbw_hz": null,
    "phase_margin_deg": 60,
    "input_noise_nv_rthz": null,
    "psrr_db": null,
    "cmrr_db": null,
    "offset_mv_max": null,
    "power_mw": null,
    "settling_ns": null,
    "thd_db": null,
    "iip3_dbm": null
  },
  "rf_specs": {
    "nf_db": null,
    "gain_db": null,
    "s11_db_max": -10,
    "iip3_dbm": null,
    "p1db_dbm": null,
    "phase_noise_dbc_hz": null,
    "pae_pct": null,
    "evm_pct": null
  },
  "corners": {
    "source": "default",
    "process": ["tt", "ss", "ff", "sf", "fs"],
    "mismatch": true,
    "temp_c": [-40, 27, 125],
    "voltage_pct": [-10, 0, 10],
    "rc": [
      { "process": "ss", "temp_c": 125, "rc_corners": ["cworst", "rcworst"] },
      { "process": "ff", "temp_c": -40, "rc_corners": ["cbest", "rcbest"] },
      { "process": "*",  "temp_c": "*", "rc_corners": ["typical"] }
    ]
  },
  "yield": { "source": "default", "target_sigma": 3, "mc_samples": 200, "mc_corners": "worst" },
  "area_um2": null,
  "pdk": null,
  "closed_loop": {
    "f_ref_hz": null, "n_values": [], "lock_time_max_s": null, "lock_window_ppm": null,
    "ripple_max_v": null, "pm_min_deg": null, "power_max_w": null
  },
  "parasitic_margin": { "node_cap_f": null, "speed_derate": null, "gain_derate_pct": null },
  "ground_domains": [],
  "manufacturing_grid_um": null,
  "power_up": {
    "supplies": [{ "name": null, "ramp_s": [null, null] }],
    "sequences": [],
    "startup_time_max_s": null,
    "inrush_max_a": null,
    "por": { "vth_rise_v": null, "vth_fall_v": null, "hyst_min_v": null, "delay_s": [null, null] },
    "brownout": { "vth_v": null, "filter_s": null }
  },
  "converter": {
    "type": null, "architecture": null, "resolution_bits": null, "fs_hz": null,
    "full_scale_vpp": null, "bw_hz": null, "osr": null,
    "inl_lsb_max": null, "dnl_lsb_max": null, "inl_definition": null,
    "no_missing_codes": null, "monotonic": null,
    "enob_min": null, "enob_reference": null, "snr_db_min": null, "sndr_db_min": null,
    "sfdr_dbc_min": null, "thd_db_max": null, "amp_dbfs": -1, "fin_hz": [], "calibration": null
  }
}
```

Non-null values are **documented defaults**. `null` values must be supplied by the user
for constraint-bearing domains.

Writers and readers of the newer keys:

- `closed_loop` (PLL or any feedback loop; written by analog-architecture): every
  `n_values` entry × every corner must pass lock (`lock_time_max_s` within
  `lock_window_ppm`), `ripple_max_v`, `pm_min_deg`, `power_max_w` at transistor level, in
  circuit-simulation and again post-layout. Absent for open-loop blocks.
- `parasitic_margin` (written by analog-architecture with a default guard-band): pre-layout
  sizing and simulation must pass the specs with `node_cap_f` added to every high-speed node,
  or at `speed_derate` × the required speed, and with `gain_derate_pct` gain headroom.
- `ground_domains` (written by analog-architecture; read by circuit-design, custom-layout,
  physical-verification): array of
  `{ "name", "pins": ["<pin>"], "bulk_net", "isolation": "shared | substrate_cut | deep_nwell | triple_well" }`.
- `supplies` (optional; multi-rail AMS blocks): array of `{ "name", "vdd_v", "vss_v", "voltage_pct" }`
  when a block or chip has multiple supply domains (`avdd`, `dvdd`, `iovdd`, charge-pump/negative
  rails) with independent voltage tolerances beyond the primary `constraints.supply`.
- `power_up` (written by analog-architecture from the SPEC; read by circuit-simulation
  `power_up`, post-layout-signoff and ams-integration): supply ramp ranges, allowed power-up /
  power-down orders (`sequences`: each an ordered list of supply names), start-up time and inrush
  limits, POR thresholds / hysteresis / delay and brown-out threshold / filter. Absent keys leave
  ramps at 1 µs and 10 ms and allow every order; absent POR or brown-out thresholds on a block
  that has one are a `spec_gap`. Every power-up run starts from 0 V, never a DC operating point.
- `converter` (ADC or DAC blocks only; written by analog-architecture from the SPEC; read by
  circuit-simulation `converter_characterization` and post-layout-signoff): resolution, sample
  rate, full scale, and the INL/DNL, missing-code, monotonicity, ENOB/SNR/SNDR/SFDR/THD limits.
  When it is set, `stage-done` refuses `sim_signoff` / `tapeout_signoff` unless `sim.converter` /
  `post_layout.converter` hold measured static and dynamic results within these limits. Absent
  for any other block.
- `manufacturing_grid_um` (read by circuit-design): every W/L/R/C drawn dimension is snapped
  to this grid before netlisting.

#### Default sign-off corner set and Monte Carlo policy

This is the one place the default corner set and Monte Carlo policy are defined; every other
skill points here. It applies only where the SPEC is silent. Whatever the SPEC states
(corners, temperatures, supply range, RC corners, sample count, sigma) wins, key by key.

analog-architecture (`spec_capture`) writes the result into `constraints.corners` and
`constraints.yield`, with `source: "spec"` when the SPEC gave the values and `source:
"default"` when this policy filled them in (`"mixed"` when it filled in only some keys). A
downstream stage that finds a key absent applies the same default, with a WARN in its history
`reason`; it never falls back to a nominal-only sweep.

**PVT (pre-layout and post-layout):**

| Key | Default |
|---|---|
| `corners.process` | `["tt", "ss", "ff", "sf", "fs"]` (the PDK's names for them; a PDK without skewed SF/FS models runs the corners it ships and records the missing ones) |
| `corners.temp_c` | `[-40, 27, 125]` |
| `corners.voltage_pct` | `[-10, 0, 10]` (supply ±10% around `supply.vdd_v`) |
| `corners.mismatch` | `true` |

The sweep is the full product: 5 process × 3 temperature × 3 supply = 45 points per testbench.

**RC corners (post-layout only), `corners.rc`:** each PVT point is simulated on the extracted
netlist of the RC corners paired with it. The rows are matched in order and the first match wins:

| Process | Temperature | RC corners |
|---|---|---|
| `ss` | hottest (`max(temp_c)`) | `cworst`, `rcworst` |
| `ff` | coldest (`min(temp_c)`) | `cbest`, `rcbest` |
| every other point | any | `typical` |

parasitic-extraction therefore extracts every RC corner that `corners.rc` names (by default
`typical`, `cworst`, `rcworst`, `cbest`, `rcbest`). If the PDK ships no deck for one of
them, it extracts the ones it has, lists the missing ones in `pex.rc_corners_missing`, and
post-layout-signoff runs those pairs on `typical` and says so in its sign-off report.

**Monte Carlo, `constraints.yield`:**

- Where & what to vary (never double-count global process variation):
  - **Mismatch-only MC** at the worst PVT corner of each spec (`mc_corners: "worst"`), i.e. the limiting corner that `corner_analysis` (or `post_layout_corner_sim`) found for that spec (e.g. `ss/125C/Vmin`). Several specs that share a worst corner share one run.
  - **Global process + local mismatch MC** centered on nominal process (`tt`) across the limiting V/T extremes — **never** stack global-process MC on top of `ss`/`ff`/`sf`/`fs` corners (that double-counts global process to ~6σ and does not match foundry PDK `mc` sections).
- How many: at least `mc_samples` (default **200**) samples per worst corner. Fewer samples is a failed run, never a pass (see circuit-simulation §monte_carlo for the long-transient case). For replicated blocks (comparator arrays, DAC unit cells, SRAM sense amps with $N_{\text{inst}}$ instances), target high-sigma yield ($k \ge \Phi^{-1}(1 - P_{\text{fail}}/N_{\text{inst}})$, typically 4.5–6σ) via importance sampling or larger sample counts.
- Pass rule, per spec at its worst corner, with k = `target_sigma` (default 3):
  - For approximately Gaussian metrics: a **min** limit passes when $\mu - k\sigma \ge \text{limit}$; a **max** limit passes when $\mu + k\sigma \le \text{limit}$; a two-sided spec checks both.
  - For **non-Gaussian / extreme-value / bounded** metrics (e.g. `max |INL|`, `max |DNL|`, PLL lock time, slew rate, skewed PM/gain tails): check empirical quantiles / Clopper-Pearson binomial yield bounds rather than assuming Gaussianity; a normal $\mu + 3\sigma$ formula alone is insufficient on heavily skewed distributions.
  - A **typ**-only figure is reported, never gated.
- Record mean, σ, n, and the margin per spec (plus empirical quantile / worst sample for skewed distributions). The yield sigma reported is the smallest signed margin in σ over the gated specs: $(\mu - \text{limit}) / \sigma$ for a min limit, $(\text{limit} - \mu) / \sigma$ for a max limit (or equivalent quantile-mapped σ for non-Gaussian metrics). It passes when it is ≥ k.

#### Result blocks referenced by the loop

- `sim.closed_loop[]` and `post_layout.closed_loop[]`: one row per corner × N,
  `{ "corner", "n", "lock_time_s", "ripple_v", "f_err_ppm", "pm_deg", "power_w", "pass" }`.
  Re-validation of a closed-loop fix_request passes only when every row has `pass: true`.
- `physical_verification.density_disposition`: `"pass" | "waived_to_chip_fill" | "fail"`. A hard macro may waive
  density to chip-level fill only when the SPEC says so; the measured numbers are still
  recorded. `waived_to_chip_fill` does not block sign-off and opens no fix_request.

#### Required vs. optional constraints

| Constraint key | Required by (hard-fail if missing/null) |
|---|---|
| `supply.vdd_v` | circuit-design, circuit-simulation, all downstream |
| at least one non-null entry in `specs` (or `rf_specs` for RF blocks) | circuit-design, circuit-simulation, rf-design |
| `pdk` | circuit-design, custom-layout, physical-verification, extraction |

All other keys are **optional** — absent keys fall back to the schema default with a WARN.
`corners` and `yield` are optional because the default corner set and Monte Carlo policy
(above) fill them in; an absent `corners.process` means the five default process corners,
never `["tt"]` alone.

#### Stage-entry constraint validation rule

Every constraint-bearing domain orchestrator applies this rule at the **first stage** that
consumes design constraints. Skip entirely when invoked in fix-request-servicing mode (a
`fix_request.id` was passed in the prompt):

1. Read `design_state.constraints`. Treat missing key as `{}`.
2. For each key in this domain's **required** set: if missing or `null`, perform atomic
   RMW — set `pending_approval`:
   ```json
   {
     "type": "constraint_gap",
     "stage": "<entry stage name>",
     "agent": "<this-orchestrator>",
     "reason": "required constraint <key> missing from design_state.constraints",
     "fix_request_id": null,
     "last_summary": "<comma-separated list of missing keys>",
     "requires_user": true
   }
   ```
   Append a `history[]` entry: `decision: "escalate"`, `confidence: "high"`,
   `failure_class: "spec_gap"`, `retry_strategy: "escalate"`, `suggested_next_step: "escalate"`,
   `constraint_ref: "<missing key>"`. Print the gate message and **halt**.
3. For **optional** absent constraints: use the schema default, continue, and include a
   fallback note in the stage's history `reason` field.

#### Decision tagging via `constraint_ref`

In every `history[]` entry emitted after a stage that evaluates QoR against a constraint,
set `constraint_ref` to the primary constraint key compared in dot-path notation
(e.g. `"specs.phase_margin_deg"`, `"rf_specs.nf_db"`, `"yield.target_sigma"`). All other
history entries retain `constraint_ref: null`.

### Failure Classification & Retry Strategy

Every failure is categorised so recovery is determined programmatically. Two fields work
together on each `history[]` entry:

- `failure_class` — *what* went wrong.
- `retry_strategy` — *how* to recover, derived deterministically from `failure_class`.

`retry_strategy` ∈ `none | regenerate | refine | escalate`:

- **regenerate** — discard the faulty artifact and re-run the *generating* stage from a
  clean slate (tool crash, DRC/LVS, non-convergence needing a fresh testbench/options).
- **refine** — keep the artifact and re-run targeting a *specific* identified defect with
  detailed feedback (spec miss on a path, matching error, coverage hole). Usually carries
  a `fix_request`.
- **escalate** — halt and request human input (ambiguous spec, or a budget/cap hit).
- **none** — no failure (PASS or `await_approval`).

#### Mapping (authoritative — `failure_class` → default `retry_strategy`)

| `failure_class` | `retry_strategy` | rationale |
|---|---|---|
| `none` | `none` | no failure |
| `functional` | `refine` | re-run circuit design with the failing testbench |
| `spec_violation` | `refine` | re-size/re-top targeting the violated spec + corner |
| `matching` | `refine` | re-do device matching/layout targeting the mismatch |
| `yield` | `refine` | re-center design / widen margins targeting the MC tail |
| `convergence` | `regenerate` | re-run sim with a clean testbench / solver options |
| `drc_lvs` | `regenerate` | re-run layout/extraction from a clean state |
| `connectivity` | `refine` | re-run targeting the violated connection/connect rule |
| `reliability` | `refine` | re-run targeting the EM/IR/ESD violation |
| `tool_error` | `regenerate` | re-run the same stage from scratch |
| `spec_gap` | `escalate` | ambiguous/missing spec — needs user clarification |
| `resource_limit` | `escalate` | iteration cap / runtime exceeded — human decision |

Producers that emit a `fix_request` (simulation, post-layout, ams-verification, ams-integration)
set its `retry_strategy` to `refine` (their classes map to refine).

#### Actionable escalation guidance

Whenever `retry_strategy` resolves to `escalate` **or** a cap is hit, `pending_approval.reason`
must state both the `failure_class` and a plain-language description of what the user must
supply to unblock, e.g.:

- `spec_gap` → "spec_gap: clarify <ambiguous requirement> — provide the intended <value>."
- `resource_limit` → "resource_limit: loop cap (N) reached on <stage> — relax the spec, raise the cap, or accept current QoR."

### format_version

`design_state.json` for this marketplace uses a single working baseline:

- **`"1.0"`**: full schema — `constraints` (analog/RF), `fix_requests[]`,
  `cross_domain_iteration_count`, per-stage `history[]` (one entry per completed stage,
  each carrying `confidence`, `failure_class`, `retry_strategy`, `suggested_next_step`,
  `reason`, `constraint_ref`), `pipeline_config.checkpoints`, `approved_checkpoints[]`,
  and `pending_approval.type` (`checkpoint | escalation | constraint_gap`).

All orchestrators must set `format_version` to `"1.0"` if absent; never downgrade. Treat
missing `fix_requests`/`cross_domain_iteration_count` as `[]`/`0`; missing
`pipeline_config.checkpoints`/`approved_checkpoints` as `[]`; missing `pending_approval.type`
as `"escalation"`; missing `constraints` as `{}` (apply schema defaults; halt on first
missing required key). Missing `hygiene_iteration_count` ⇒ `0`; missing `fix_class` ⇒
`performance`; missing `pipeline_config.compute` ⇒ `{ "scheduler": "none" }`; missing
`jobs` ⇒ `[]`.

### Approval Checkpoints

Proactive human-in-the-loop gates at configurable stage boundaries. Orthogonal to the
failure-driven `pending_approval` (type `escalation`).

#### Gate logic (applied by every domain orchestrator at its sign-off stage)

1. **Skip the gate in fix-request-servicing mode** (a `fix_request.id` was passed).
2. Read `pipeline_config.checkpoints`. If the orchestrator's sign-off stage name appears in
   the list **and** not in `approved_checkpoints[].stage`: atomic RMW — set `pending_approval`
   with `type: "checkpoint"`, record the stage with `stage-done --decision await_approval`
   (`failure_class` `none`, `--next escalate`; it appends the `history[]` entry); do
   **not** set `signoff=true`; print the gate message and halt.
3. On re-invocation: if the stage now appears in `approved_checkpoints[]`, clear
   `pending_approval` (set null) and proceed to set `signoff=true`.

### Programmatic branching on standardized history[] fields

After a domain orchestrator completes, the analog-pipeline-orchestrator reads the terminal
`history[]` entry to decide retry/escalate without string-parsing prose. Decision table
(evaluated in order):

| `confidence` | `failure_class` | `suggested_next_step` | Pipeline action |
|---|---|---|---|
| any | `resource_limit` | any | Escalate via `pending_approval` — cap exceeded |
| `low` | any | any | Escalate — result unreliable |
| any | `tool_error` \| `convergence` | `retry_stage` | Re-dispatch the same orchestrator once; if still failing, escalate |
| any | `drc_lvs` | `loop_back_to:<stage>` | Re-dispatch the layout/extraction orchestrator from a clean slate |
| any | `spec_violation` from `parasitic-extraction-orchestrator` | any | Advisory degradation — do not service; dispatch post-layout-signoff as the spec judge |
| any | `spec_violation` \| `functional` \| `yield` | `escalate` | Append a new `fix_request` and loop back via circuit-design |
| any | `matching` \| `connectivity` \| `reliability` | `loop_back_to:<stage>` | Re-dispatch targeting the violation with QoR feedback |
| any | `spec_gap` | `escalate` | Escalate — ambiguous spec |
| `high` \| `medium` | `none` | `proceed` | Advance to next stage / signoff |
| any | any | `abandon` | Escalate — child reports unrecoverable |

Programmatic branches must read structured fields — do not re-derive intent from `reason`.

### Dispatch pattern (analog-pipeline-orchestrator)

Sequential dispatch — never parallel:
1. **Servicer** (fix the fault) — block until complete. Choose by the entry's `route_to` hint:
   `behavioral-modeling` → the modeling orchestrator; `custom-layout` → the custom-layout
   orchestrator; `em-modeling` → the em-modeling orchestrator (re-solves the passive in
   fix-servicing mode); `analog-architecture` → the architecture orchestrator (re-budgets with the
   measured block parameters), then circuit-design to implement the new budget; otherwise
   (default) circuit-design.
2. **Re-validation** — the orchestrator that validates the fix — block until complete, chosen by
   the producer (`created_by`): a simulation fix re-validates via circuit-simulation, an
   ams-verification fix via ams-verification, a physical-verification fix via
   physical-verification, an extraction fix via parasitic-extraction (then post-layout-signoff
   when the run requires post-layout sign-off), a post-layout fix via post-layout-signoff, an
   ams-integration fix via ams-integration, a reliability fix via reliability, a circuit-design
   contract fix (`route_to: analog-architecture`) via circuit-design (its `design_review` must
   proceed with every contract parameter in range) and then circuit-simulation, and an rf-design
   fix (RF spec miss → circuit-design, or passive shortfall → em-modeling) re-validates via
   rf-design.

Spawn form — use the **bare agent name**; hosts register bare profile names. Only if the host
rejects it, retry once with the plugin-prefixed form `<plugin>:<agent>` (plugin names are in
`.claude-plugin/marketplace.json`, e.g. `analog-design-circuit:circuit-design-orchestrator`):
- Circuit: `subagent_type: circuit-design-orchestrator`
- Modeling: `subagent_type: behavioral-modeling-orchestrator`
- Layout: `subagent_type: custom-layout-orchestrator`
- EM (servicer, passive re-solve): `subagent_type: em-modeling-orchestrator`
- Simulation: `subagent_type: circuit-simulation-orchestrator`
- AMS re-validation: `subagent_type: ams-verification-orchestrator`
- Physical-verification re-validation: `subagent_type: physical-verification-orchestrator`
- Extraction re-validation: `subagent_type: parasitic-extraction-orchestrator`
- Post-layout re-validation: `subagent_type: post-layout-signoff-orchestrator`
- AMS-integration re-validation: `subagent_type: ams-integration-orchestrator`
- RF re-validation: `subagent_type: rf-design-orchestrator`
- Reliability re-validation: `subagent_type: reliability-orchestrator`
- Architecture (servicer, re-budget): `subagent_type: analog-architecture-orchestrator`

Always pass the `fix_request.id` in the subagent prompt. Before spawning the servicer,
increment and persist the entry's class counter (see Iteration cap); after a passing
re-validation, set the entry `fixed → verified` with a `fix_request.history[]` entry.

## QoR Metrics

- `cross_domain_iteration_count` — performance servicer↔re-validation cycles (target: ≤ 2 for clean designs)
- `hygiene_iteration_count` — hygiene (DRC/LVS/antenna/density) fix cycles, reported separately
- `time_to_signoff` — wall-clock from first open `fix_request` to sign-off
- `escalation_rate` — fraction of sessions that hit the cap (target: < 10%)
- `fix_request_abandonment_rate` — fraction of `fix_requests` reaching `status=abandoned` (target: 0%)

## Output Required

- `design_state.json` with all `fix_requests[]` at terminal status (`verified` or `abandoned`)
- `design_state.json` with `cross_domain_iteration_count` and `hygiene_iteration_count` updated
- `<MEM>/meta/experiences.jsonl` entry for this run
- A console summary: which fix_requests were processed, how many iterations, and the outcome (converged / escalated / no open requests)
