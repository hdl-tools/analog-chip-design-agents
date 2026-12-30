---
name: analog-architecture
description: >
  Capture top-level analog/mixed-signal specs, budget noise/linearity/power across a signal
  chain, allocate per-block specifications, and assess feasibility before circuit design
  begins. Use when planning a receiver front-end, data-converter front-end, sensor AFE,
  PLL/clock, or PMIC from a system spec down to a per-block specification contract.
version: 1.2.0
author: hdl-tools
license: MIT
allowed-tools: Read, Write, Bash
---

# Skill: Analog Architecture

## Invocation

- **If invoked by a user** presenting an architecture/budgeting task: immediately spawn the
  `analog-chip-design-agents:analog-architecture-orchestrator` agent and pass the full user
  request and any available context. Do not execute stages directly.
- **If invoked by the `analog-architecture-orchestrator` mid-flow**: do not spawn a new
  agent. Treat this file as read-only — return the requested stage rules, sign-off criteria,
  or loop-back guidance.

Spawning the orchestrator from within an active orchestrator run causes recursive delegation
and must never happen.

## Pre-run Context

Before executing or advising on **any** stage, read the following if they exist:

1. `<MEM>/analog-architecture/knowledge.md` — known budgeting recipes, cascade pitfalls,
   process/topology trade-offs. Incorporate its guidance into every allocation decision.
   (A `memory/architecture/` directory is the digital suite's domain — never read it.)
2. `<MEM>/analog-architecture/run_state.md` — current run identity (`run_id`, `design_name`,
   `pdk`, `last_stage`) for resume-after-interruption.

## Purpose

Translate a top-level system specification into a closed, feasible per-block specification
contract. Architecture is the **upstream** domain: it budgets noise, linearity, power, and
area across the signal chain and hands circuit-design a per-block spec table. Five stages
with explicit QoR gates and loop-back criteria enforced by the analog-architecture
orchestrator. Architecture is intentionally **technology-light** — it runs from system specs
and does not require a `pdk`.

---

## Supported EDA Tools

### Open-Source
- **Python budgeting** (`python`, NumPy / **scikit-rf**) — cascaded noise/linearity/power math
- **Jupyter** (`jupyter`) — interactive budget exploration and documentation
- **ngspice** (`ngspice`) / **Xyce** (`Xyce`) — behavioral-source sanity checks of allocations

### Proprietary (detect-only — never installed)
- **Cadence ADE Assembler / Spectre** (`spectre`) — system/behavioral verification
- **Keysight SystemVue** — system-level signal-chain modeling
- **MATLAB / Simulink** (`matlab`) — system models and budget analysis

---

## Stage: spec_capture

### Domain Rules
1. Capture the top-level system specs from design intent: full-chain SNR or ENOB, total gain, bandwidth, input signal level, supply (`design_state.constraints.supply.vdd_v`), total power (`constraints.specs.power_mw`), and area (`constraints.area_um2`). Record each as a budget target.
2. Classify the chain type (receiver front-end, data-converter front-end, sensor AFE, PLL/clock, PMIC) — the class fixes which budget (noise vs linearity vs power) dominates.
3. Translate system requirements into budgetable quantities: input-referred noise (nV/√Hz or integrated µVrms over BW), IIP3/THD targets, and per-stage gain. For RF chains use `constraints.rf_specs` (`nf_db`, `iip3_dbm`, `gain_db`).
4. Establish the reference impedance and signal convention (single-ended vs differential, 50 Ω vs high-Z) so noise and linearity math is consistent across blocks.
5. Flag any spec that is null but required for budgeting as a `spec_gap` escalation candidate — do not invent a missing top-level target.
5a. Record spec semantics with each target: whether it is a **min** or **max** limit (a guaranteed bound over the stated conditions and corners) or only **typ** (nominal corner, informative; never a sign-off gate), and the conditions it holds under (load, temperature range, supply range, source/load impedance, bandwidth). Downstream sign-off checks a min/max limit at every corner within those conditions; a typ-only number with no limit is a `spec_gap` if a block must be signed off against it.
6. PLL / any feedback loop: capture `constraints.closed_loop` = `{f_ref_hz, n_values, lock_time_max_s, lock_window_ppm, ripple_max_v, pm_min_deg, power_max_w}` from the spec (`pm_min_deg` default 50 when the spec is silent, noted). `n_values` lists **every** divide ratio the block must support. Do not invent a different key.
6a. Corners and Monte Carlo: record the SPEC's PVT corners, RC corners, sample count and sigma target in `constraints.corners` and `constraints.yield` with `source: "spec"`. For every key the SPEC leaves out, write the default from [§Default sign-off corner set and Monte Carlo policy](../../../meta/skills/analog-pipeline-orchestration/SKILL.md) (TT/SS/FF/SF/FS × −40/27/125 °C × supply ±10 %; SS-hot with Cworst/RCworst, FF-cold with Cbest/RCbest, others typical; ≥ 200 Monte Carlo samples per worst corner, pass on mean ∓ 3σ) and set `source` to `"default"` or `"mixed"`. Note the defaulted keys in the stage's history `reason`. A nominal-only corner set is never the default.
6b. Power-up: capture `constraints.power_up` from the SPEC: each supply's ramp-time range, the
   allowed power-up and power-down orders, the start-up time limit, POR rising/falling thresholds,
   hysteresis and delay, brown-out threshold and filter time, and the inrush limit. Leave a key
   the SPEC does not give absent; the simulation default then applies to ramps and orders only.
   A block with a POR or brown-out detector whose SPEC gives no thresholds is a `spec_gap`.
6c. Data converters (ADC or DAC block): capture `constraints.converter` = `{type, architecture,
   resolution_bits, fs_hz, full_scale_vpp, bw_hz, osr, inl_lsb_max, dnl_lsb_max, inl_definition,
   no_missing_codes, monotonic, enob_min, enob_reference, snr_db_min, sndr_db_min, sfdr_dbc_min,
   thd_db_max, amp_dbfs, fin_hz, calibration}` from the SPEC.
   - `enob_reference` is `full_scale` or `input_level`; `inl_definition` is `endpoint` or `best_fit`.
   - Leave a limit the SPEC does not give absent; never derive one. An ENOB target alone does not
     fix SFDR or INL.
   - Budget a system ENOB into noise and distortion with SNDR = 6.02·ENOB + 1.76 dB, and record
     the split.
7. Ground / supply domains: from the pin list, record one `constraints.ground_domains` entry per ground domain `{name, pins, bulk_net, isolation}`. Separate grounds (e.g. an analog and a digital ground) on one common substrate need an isolation other than `shared` (`substrate_cut`, `deep_nwell` or `triple_well`, whichever the process offers) unless the spec says they are tied; otherwise LVS stamps the whole substrate with one ground and fails.

### QoR Metrics to Evaluate
- All required top-level budget targets present and non-null (or `spec_gap` raised)
- Chain type classified; dominant budget identified
- Signal convention and reference impedance recorded
- `constraints.corners` and `constraints.yield` populated, each with `source`
- Closed-loop chains: `constraints.closed_loop` complete; multi-ground blocks: `constraints.ground_domains` set

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Missing top-level noise/linearity target | Raise `spec_gap`; request the system spec from the user |
| Ambiguous single-ended vs differential | Fix the convention before budgeting; differential doubles swing, halves even-order distortion |
| ENOB given but no noise/distortion split | Allocate ENOB to a noise floor + distortion budget (e.g. 6.02·N + 1.76 dB SNDR target) |

### Output Required
- System-spec record (targets, chain type, dominant budget)
- Signal convention + reference-impedance note

---

## Stage: signal_chain_budgeting

### Domain Rules
1. Compute the cascaded noise budget with the Friis equation: `F = F1 + (F2−1)/G1 + (F3−1)/(G1·G2) + …` (linear power gains); allocate so early stages carry low NF / high gain. Convert to input-referred noise density and integrate over BW.
2. Compute the cascaded linearity budget: `1/IIP3_tot = 1/IIP3_1 + G1/IIP3_2 + (G1·G2)/IIP3_3 + …` (linear power units); later stages dominate distortion as gain accumulates, so back-load gain only as far as the noise budget allows.
3. Allocate the power budget per block as a fraction of `constraints.specs.power_mw`, weighting blocks by their noise/linearity demand (low-noise input stages and output drivers get more); keep ≥ 10% reserve.
4. Estimate per-block area as a fraction of `constraints.area_um2` from device-count / passive-area heuristics; keep ≥ 15% reserve for routing and matching dummies.
5. Verify the budget closes: summed allocations meet the top spec with margin. If noise + linearity + power cannot simultaneously close, mark the chain infeasible and trigger the spec_capture renegotiation loop.
6. Closed-loop chains (PLL: PFD + charge pump + loop filter + VCO + divider) are budgeted with a **loop model**, not a cascade. For a type-2 charge-pump PLL with a series-RC plus shunt-C filter:
   `L(s) = (Icp / 2π) · Z(s) · Kvco(s) / s · 1/N · e^(−s·Td)`,
   `Z(s) = (1 + s·R·C1) / (s·(C1+C2)·(1 + s·R·C1·C2/(C1+C2)))`,
   `Kvco(s) = Kvco / (1 + s/ωm)` (Kvco in rad/s/V) where `ωm` is the VCO's voltage-to-current / bias-mirror pole, and `Td` the PFD/divider delay (≈ half a reference period for a sampled loop). Include **every** pole — omitting the bias-mirror pole overstates PM.
   - Kvco is a range: take `[min, max]` across the tuning range and corners, not one point. For a non-linear VCO curve, evaluate Kvco at each lock point `f = N·f_ref` (each N × corner), since the slope can vary 2× across N; budget PM/ripple at those lock-point slopes.
   - Never widen a contract range to match a measured circuit value (or cut a `*derate*`/`*margin*` guard-band) without an approved `pending_approval` (`stage-done` refuses the re-sign-off); out-of-contract measurements mean the circuit or the budget is re-done. Any contract or loop-filter/Icp change is a re-budget: re-run every N × corner check and record `architecture_signoff` again (`stage-done` refuses `topology_selection` until you do). Icp, R, C1, C2 come from the spec and Kvco range: choose the unity-gain bandwidth `ωc ≤ 2π·f_ref/10`, place the zero `1/(R·C1)` ≈ `ωc/4` and the pole `≈ 4·ωc`, then solve Icp for `|L(jωc)| = 1`.
   - Evaluate PM, lock time (to `lock_window_ppm`) and ripple (`≈ Icp·(t_rst·mismatch + t_skew) / C2` per reference cycle, where `t_rst` is the PFD minimum reset pulse and `t_skew` the up/down switch skew; never let `Δt_on → 0`: until circuit-design measures them, budget the conservative floor `Icp·t_rst / C2` with `t_rst` ≥ a few gate delays of the node) for **every** N in `closed_loop.n_values` × Kvco min/max; the budget closes only when the worst point meets `pm_min_deg`, `lock_time_max_s`, `ripple_max_v`.
   - Check the VCO range covers `N_max · f_ref` at the slow corner and `N_min · f_ref` at the fast corner, with the `parasitic_margin.speed_derate` applied. Put that derated reach in the contract so `stage-done` enforces it at device_sizing/design_review, e.g. `"f_vco_max_ss_bare_hz": [speed_derate·N_max·f_ref, 1e12]` (bare schematic, no node_cap_f); prose alone was signed past.
   - Derive each contract range from the corner spread the requirement forces (e.g. the ss/ff frequency ratio fixes the Kvco ratio), not a nominal guess, and state how each key is measured (e.g. Kvco = local df/dV at each lock point), so circuit-design and circuit-simulation measure the same thing.
   - Budget **acquisition**, not only the linear loop: the worst-case lock time from `en_i` rise includes the large-signal slew of vtune across its whole range, `t_slew ≈ C_total·ΔV_tune / Icp` (ΔV_tune from start voltage to the lock voltage at the slow/fast extreme), plus about 4/(ζ·ωc) settling. A budget whose linear PM passes but whose slew time exceeds `lock_time_max_s` does not close.
   - Write every assumed block parameter the budget depends on as a contract range in `architecture.loop_budget.contract`, e.g. `{"kvco_hz_per_v": [min, max], "icp_a": [min, max], "v_tune_lock_v": [min, max]}`. Circuit-design must loop back here when a measured value leaves its range.
   - An analytic budget is not a PM sign-off: list the figures it predicts (PM, lock time, ripple) in `architecture.loop_budget.requires_simulation`, so circuit-simulation reports them from simulation. List only figures every downstream stage that checks them can measure; a figure that needs a forced input (e.g. `vco_range_per_corner` needs a vctl sweep) must name its testbench recipe in `requires_simulation_recipes`, else mark it `pre_layout_only`. Give **every** listed figure an entry `requires_simulation_recipes.<k> = {"stage": ..., "testbench": ...}` naming the stage that measures it (or list it in `pre_layout_only`); `stage-done` refuses `architecture_signoff` otherwise.
   - Per-block sub-budgets (power, area, noise) are your allocations, not spec limits: when a block misses its share but the chain still fits the top spec, re-allocate within the spec yourself before escalating. Never write a looser limit into `constraints`: those are the user's spec, and `stage-done` refuses any stage that relaxed one after `spec_capture` (escalate via `pending_approval` instead).
   - A conclusion drawn from an idealised model (e.g. "a fixed Icp cannot reach the PM target") is medium confidence: record the model and its assumptions in `architecture.loop_budget` and let circuit-design confirm at transistor level before changing the architecture.

### QoR Metrics to Evaluate
- Closed-loop chains: worst-case PM / lock time / ripple over every N × Kvco extreme meet `constraints.closed_loop`
- Cascaded input-referred noise ≤ target (`specs.input_noise_nv_rthz` × √BW, or `rf_specs.nf_db`) with ≥ 1 dB margin
- Cascaded IIP3 ≥ `specs.iip3_dbm` (or `rf_specs.iip3_dbm`); cascaded THD ≤ `specs.thd_db`
- Σ per-block power ≤ `specs.power_mw` with ≥ 10% reserve
- Σ per-block area ≤ `area_um2` with ≥ 15% reserve

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Cascaded NF exceeds target | Raise front-stage gain / lower front-stage NF; move gain earlier in the chain |
| Cascaded IIP3 below target | Reduce back-stage gain or add back-stage linearity (degeneration); back-load gain less |
| Power budget overruns | Trade gain for current on noise-non-critical stages; share bias |
| Budget cannot close (noise vs power conflict) | Renegotiate top spec (spec_capture loop) or change chain architecture |
| PLL PM fails only at one N / Kvco extreme | Re-place zero/pole for the worst point or narrow ωc; do not drop that N |
| Loop PM looks fine on paper, fails in circuit | A pole was omitted (bias-mirror, divider delay, C2); add it to L(s) |

### Output Required
- Cascaded budget worksheet (noise, IIP3, power, area per stage)
- Budget-closure summary with per-spec margin
- Closed-loop chains: loop budget (`architecture.loop_budget`) with the poles modelled and the per-N worst case

---

## Stage: topology_partitioning

### Domain Rules
1. Partition the chain into implementable blocks (LNA, mixer, VGA, filter, ADC driver, bias/reference, etc.) and assign each its allocated noise/linearity/gain/power/area sub-budget.
2. For each block, name a candidate circuit-topology class feasible at `constraints.supply.vdd_v` — headroom check: stacked Vdsat + Vgs ≤ vdd with ≥ 10% margin — so circuit-design inherits a viable starting point.
3. Choose partition boundaries that minimise inter-block matching/interface sensitivity (do not split a matched differential path across blocks).
4. Produce the **per-block specification table** — the contract handed to circuit-design — keyed to `constraints.specs` / `rf_specs` field names so downstream QoR gates compare like-for-like.
5. Layout guard-band: write `constraints.parasitic_margin` so pre-layout sizing does not sign off on schematic-only speed. When the user gave none, use the default `{node_cap_f: 5e-15, speed_derate: 1.5, gain_derate_pct: 10}` (5 fF on every high-speed / high-impedance node, or required speed × 1.5, plus 10 % gain headroom) and note it; tighten or relax from `knowledge.md` or a previous extraction of the same block. Minimum-size ring oscillators, dividers and high-Z nodes can lose a quarter to a half of their schematic speed once extracted.

### QoR Metrics to Evaluate
- Every block has a non-null allocated spec set
- Every block has a supply-feasible candidate topology class
- Partition boundaries do not bisect matched paths
- `constraints.parasitic_margin` set (user value or default guard-band)

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| No topology meets headroom at low VDD | Re-allocate gain; choose folded/current-reuse class; flag for circuit-design |
| Matched pair split across blocks | Move the boundary so the pair stays in one block |
| Block sub-budget infeasible alone | Merge with a neighbour or re-allocate from reserve |

### Output Required
- Block partition diagram / list
- Per-block specification table (keyed to `specs` / `rf_specs`)

---

## Stage: behavioral_feasibility

### Domain Rules
1. Sanity-check each block's allocated spec with a first-order behavioral model (Python/NumPy, or an ngspice/Xyce behavioral source) — e.g. an ideal-gain + noise-source model to confirm the noise allocation is physically reachable at the allotted power.
2. Cross-check the cascaded budget end-to-end with a chain-level behavioral sim; confirm integrated output noise / distortion meets the top spec with the allocated per-block numbers.
3. Flag blocks whose allocation requires unrealistic FoM (e.g. NF below the kT floor at the allotted current) and loop back to topology_partitioning to re-allocate.
4. Record feasibility risk (low/medium/high) per block for the sign-off record and for circuit-design prioritisation.

### QoR Metrics to Evaluate
- Chain-level behavioral sim meets top spec with the allocated numbers
- No block requires sub-kT-floor noise or unphysical FoM
- Per-block feasibility risk recorded

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Block needs NF below kT floor at allotted current | Raise the block's power/area allocation, or relax the top spec |
| Chain sim misses top spec despite closed paper budget | Re-check cascade gains; account for impedance mismatch loss |
| Feasibility high-risk on the dominant block | Prioritise it for early circuit-design; widen its reserve |

### Output Required
- Per-block behavioral feasibility results
- Chain-level behavioral verification + per-block risk rating

---

## Stage: architecture_signoff

### Sign-off Pass Criteria (all must pass)
| Check | Criterion |
|-------|-----------|
| Noise budget | cascaded input-referred noise ≤ target (`specs.input_noise_nv_rthz` / `rf_specs.nf_db`) with margin |
| Linearity budget | cascaded IIP3 ≥ `specs.iip3_dbm` (or `rf_specs.iip3_dbm`); THD ≤ `specs.thd_db` |
| Power budget | Σ block power ≤ `specs.power_mw` |
| Area budget | Σ block area ≤ `area_um2` |
| Per-block specs | every block has a feasible, allocated spec set |
| Feasibility | no block flagged infeasible by behavioral_feasibility |
| Closed loop | (closed-loop chains) loop budget meets `constraints.closed_loop` for every N × Kvco extreme |
| Contract keys | `constraints.parasitic_margin` set; `constraints.ground_domains` set for multi-ground blocks |

### Domain Rules
1. Review the per-block spec table against the cascaded budget and the behavioral feasibility results.
2. Confirm every budget (noise, linearity, power, area) closes with margin and no block is infeasible.
3. Hand the per-block specification table to circuit-design as its `constraints.specs` source per block; downstream circuit-design reads `architecture.blocks[].specs`.
4. Merge `constraints.closed_loop`, `constraints.parasitic_margin` and `constraints.ground_domains` into `design_state.json` (fill nulls only; never overwrite a user value). Circuit-design, simulation, layout, PV and post-layout gate on them.

### Failure Escalation
- Budget cannot close → spec_capture (renegotiate top spec) → escalate
- Block infeasible at allocation → topology_partitioning (re-allocate)
- Missing top-level spec → escalate (`failure_class: spec_gap`)

### Output Required
- Signed architecture record (budgets vs targets, per-block specs)
- Per-block specification contract for circuit-design
- Feasibility / risk assessment

---

## Constraint Validation

See [`plugins/meta/skills/analog-pipeline-orchestration/SKILL.md`](../../../meta/skills/analog-pipeline-orchestration/SKILL.md) §Constraints Schema for the authoritative schema and stage-entry validation rule.

**Required at entry (`spec_capture`) — hard-fail if missing:**
- `constraints.supply.vdd_v` — for per-block headroom feasibility
- at least one top-level budget target among `constraints.specs.power_mw`, `input_noise_nv_rthz`, `iip3_dbm` (or the `rf_specs` equivalents), or `constraints.area_um2`

**Optional (no default required):**
- `constraints.pdk` — architecture is technology-light; absence is not a failure
- `constraints.area_um2` — area budgeting is skipped (with a note) when absent

**Required for closed-loop chains (PLL / feedback loop):** f_ref, the N set, lock time, ripple
and power from the spec → `constraints.closed_loop`; missing → `spec_gap`.

**Fix-request servicing mode (`route_to: analog-architecture`):** when invoked with a
`fix_request.id` (e.g., measured `Kvco` or `Icp` left `architecture.loop_budget.contract`),
skip entry constraint validation and checkpoint gates, claim the entry (`open → claimed`),
re-budget at `signal_chain_budgeting` using the measured block ranges without relaxing user
`constraints` (escalate via `pending_approval` if no feasible re-budget exists), re-run
`architecture_signoff`, and close `claimed → fixed` with `circuit_response` so
`analog-pipeline-orchestrator` can dispatch `circuit-design` to implement the updated budget.
Architecture does not open `fix_request`s itself.

---

## Memory

### Run state and experience record (written by `stage-done`)
Every `stage-done --domain analog-architecture` call writes `<MEM>/analog-architecture/run_state.md` and upserts this run's
single line in `<MEM>/analog-architecture/experiences.jsonl` (keyed by a `run_id` it allocates on the
first stage of the pipeline session). Do not write either file by hand. Pass measured
`key_metrics` with `--metrics` on the stage that produced them (`noise_budget_nv`, `power_budget_mw`, `area_estimate_um2`); `signoff_achieved`
becomes `true` only when the sign-off stage is recorded with `--decision proceed`.

### Optional: claude-mem index
If `mcp__plugin_ecc_memory__add_observations` is available, emit each budgeting decision as an
observation to entity `analog-design-architecture-fixes` after the `stage-done` call.
Skip silently if absent — the JSONL file is the canonical record.
