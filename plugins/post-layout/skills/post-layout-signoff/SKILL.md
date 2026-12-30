---
name: post-layout-signoff
description: >
  Run post-PEX corner and Monte-Carlo simulation on the extracted netlist, re-verify specs
  against the pre-layout design, and gate tape-out. Use when closing a block's specs on the
  extracted netlist, quantifying parasitic degradation, or driving the tape-out approval gate.
  Opens fix_requests routed to custom-layout or circuit-design on post-layout spec loss.
version: 1.2.0
author: hdl-tools
license: MIT
allowed-tools: Read, Write, Bash
---

# Skill: Post-Layout Sign-off

## Invocation

- **If invoked by a user** presenting a post-layout sign-off task: immediately spawn the
  `analog-chip-design-agents:post-layout-signoff-orchestrator` agent and pass the full user
  request and any available context. Do not execute stages directly.
- **If invoked by the `post-layout-signoff-orchestrator` mid-flow** (including re-validation):
  do not spawn a new agent. Treat this file as read-only — return the requested stage rules,
  sign-off criteria, or loop-back guidance.

Spawning the orchestrator from within an active orchestrator run causes recursive delegation
and must never happen.

## Pre-run Context

Before executing or advising on **any** stage, read the following if they exist:

1. `<MEM>/post-layout/knowledge.md` — known parasitic-degradation patterns, stability/CMRR
   loss recipes, corner re-sim pitfalls. Incorporate its guidance into every analysis.
2. `<MEM>/post-layout/run_state.md` — current run identity for resume-after-interruption.

## Purpose

Close the design on the extracted (PEX) netlist: re-run corners/Monte-Carlo, re-verify specs
versus the pre-layout design, quantify parasitic degradation, and gate tape-out. Five stages
with explicit QoR gates. On a post-layout spec loss the sign-off cannot absorb, this domain
opens a `fix_request` routed to custom-layout (parasitic reduction) or circuit-design
(re-design). The final `tapeout_signoff` stage is a human-approval checkpoint.

---

## Supported EDA Tools

### Open-Source
- **ngspice** (`ngspice`) / **Xyce** (`Xyce`) — corner/MC simulation on the extracted netlist
- **PySpice** (`python -m PySpice`) — scripted corner / Monte-Carlo orchestration and post-processing

### Proprietary (detect-only — never installed)
- **Cadence Spectre / Spectre X / APS** (`spectre`)
- **Synopsys PrimeSim / FineSim** (`primesim`)
- **Siemens AFS (Analog FastSPICE)** (`afs`)

---

## Stage: pex_netlist_assembly

### Domain Rules
1. Assemble the post-layout testbench around the PEX netlist from `design_state.pex.netlist`, reusing the pre-layout `.measure` testbench so specs compare like-for-like.
2. Confirm device/net names map between the PEX netlist and the testbench; resolve any unmapped probes. Also confirm LDE parameters (`sa`/`sb`/`sca`/`scb`/`scc`) survived back-annotation on matched FETs when supported by the PDK.
3. **Package / bondwire / bump parasitics:** when the block connects to off-chip pins (LDO output/supply, RF/IO pads, external reference/bypass cap), include the SPEC's package/bondwire/bump RLC model (or a documented default, e.g., $1\text{--}3\text{ nH}$ bondwire inductance + pad capacitance + ESD capacitance) on supply, ground, and signal pins — $L\,di/dt$ ground/supply bounce and package resonance often expose ringing or stability loss invisible with ideal supplies.
4. Include the PDK model corners and the sign-off corner set from `constraints.corners`; where the SPEC gave none, the default set in [§Default sign-off corner set and Monte Carlo policy](../../../meta/skills/analog-pipeline-orchestration/SKILL.md). Pair each PVT point with its RC-corner netlist from `pex.netlists_by_rc` per `constraints.corners.rc` (default: SS-hot with `cworst` and `rcworst`, FF-cold with `cbest` and `rcbest`, every other point with `typical`). A pair whose RC corner is in `pex.rc_corners_missing` runs on `typical` and is named in the sign-off report.
5. A derived netlist (MOR-reduced SPEF, back-annotated LCKT) is valid only for the extraction it came from: record its source path and sha256 next to it and rebuild it whenever `pex.netlist` changes; never load a reduced netlist whose recorded source hash differs from the current `pex.netlist`.
6. Sign off on the full extracted netlist. A reduced netlist (Elmore/MOR) is for sweeps only: write `netlist_reduction` (`"none"` or the method) in every `post_layout.closed_loop` row; when any row is reduced, run the worst case(s) on the full netlist and record `post_layout.full_netlist_check = {cases, agree}` (agree: same lock/fail outcome and metrics within 10 %). `stage-done` refuses `tapeout_signoff` otherwise, and refuses any row with `pass: false`. A reduced netlist once locked where the full one did not.
7. Keep the pre-layout clock edge rates (realistic, not ideal sub-ps edges) so ripple is compared like-for-like.
8. If `pex.netlist` does not load in the sign-off simulator, open a fix_request to parasitic-extraction (`pex.netlist_format`); never write your own netlist converter here.

### QoR Metrics to Evaluate
- PEX netlist + testbench assemble and name-map (with LDE parameters preserved)
- Package/bondwire RLC models included on external/supply pins where applicable
- Sign-off corner set present, with every PVT point paired with its RC-corner netlist

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Probe net not found in PEX | Re-map names; re-extract with preserved net names |
| Missing corner includes | Add the PDK corner `.lib` lines |
| Supply ringing only with bondwire inductance | Add on-chip decoupling / damping; re-verify stability with package RLC |

### Output Required
- Assembled post-layout testbench (PEX netlist + package RLC + `.measure`)

---

## Stage: post_layout_corner_sim

### Domain Rules
1. Re-run AC/transient/noise `.measure` across every (PVT, RC) pair on the extracted netlists, then Monte-Carlo under the same policy as pre-layout (mismatch-only at the worst post-layout PVT/RC corner, and/or global process + local mismatch at `tt` across V/T extremes — never stacking global-process MC onto `ss`/`ff`): ≥ `constraints.yield.mc_samples` samples (default 200) per worst corner, each gated spec passing mean ∓ k·σ (or empirical quantile / binomial bound for non-Gaussian metrics), k = `constraints.yield.target_sigma` (default 3).
2. Collect the worst-case per spec and the limiting corner, exactly as circuit-simulation does pre-layout.
3. Use tight solver tolerances; the added parasitics can change convergence — re-tune options, not specs.
4. **Substrate & supply-coupling check:** where digital/switching aggressors share a die or substrate with the analog block, inject the worst-case aggressor switching / substrate-noise stimulus into the extracted coupling/substrate network and verify SNR/spurs/PSRR/jitter stay within spec.
5. Closed-loop blocks (`constraints.closed_loop` set): run the closed-loop lock transient on the extracted netlist for **every** N in `closed_loop.n_values` × every sign-off corner (the testbench divider must support every N; none may be skipped), measure lock time (to `lock_window_ppm`), ripple, f error and power from `.measure`, measure PM on the extracted netlist with one of the circuit-simulation methods (`loop_gain_ac`, `pss_pac` or `step_fit`, see that skill), and write one `post_layout.closed_loop[]` row per (corner, N): `{corner, n, lock_time_s, ripple_v, f_err_ppm, pm_deg, pm_deg_source, power_w, pass}`. A loop model fed with post-layout Kvco/Icp is `analytic`: record it only as a cross-check; `stage-done` refuses `tapeout_signoff` while a `requires_simulation` figure is null or `analytic`.
6. Power-up (when circuit-simulation ran `power_up`): re-run it on the extracted netlist from 0 V, following [circuit-simulation §power_up](../../../simulation/skills/circuit-simulation/SKILL.md), at the corners and ramps where pre-layout margin was smallest and at the slow ramp at every corner. Added capacitance and leakage can stall a start-up path or shift a POR threshold. Write one `post_layout.power_up[]` row per (corner, ramp, sequence) in the same format as `sim.power_up[]`.
7. Converters (`constraints.converter` set): re-run the dynamic tests of [circuit-simulation §converter_characterization](../../../simulation/skills/circuit-simulation/SKILL.md) on the extracted netlist (coherent FFT, transient noise on) at every corner for the low and near-Nyquist f_in. Coupling, reference/supply IR drop and sampling-switch parasitics show up here first. Re-run static INL/DNL with the extracted capacitances or resistances, at the worst corner, under the Monte Carlo rule. Write `post_layout.converter` in the `sim.converter` format; `stage-done` refuses `tapeout_signoff` while it is missing or out of `constraints.converter`.
8. Submit the corner × N matrix as one batch (job array or the simulator's batch tool) per the agent's Compute rules, not one hand-written submit per point.

### QoR Metrics to Evaluate
- All specs measured at every corner on the extracted netlist
- Limiting corner identified per spec
- Closed-loop blocks: `post_layout.closed_loop` has a row for every corner × N

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Non-convergence with parasitics | Re-tune solver options / `.nodeset` (don't relax specs) |
| Corner missing | Add the corner to the sweep |

### Output Required
- Post-layout corner matrix (spec × corner, worst-case highlighted)

---

## Stage: spec_reverification

### Domain Rules
1. Compare each post-layout spec against `constraints.specs` (the same gates circuit-simulation used); a miss at any corner is a post-layout `spec_violation`.
2. Attribute each miss to its parasitic cause (added C on a high-Z node, coupling, R on a bias line) to choose the fix route; start from extraction's advisory `pex.degradation.worst_nodes`. This stage, not extraction, decides whether a degradation is a spec violation.
3. Decide the route: parasitic-reduction faults → custom-layout; fundamental margin loss → circuit-design.
4. On a trimmable design, trim the way the part is trimmed in production before declaring a miss. A process corner stands in for a die, so on the extracted netlist search the trim code **per process corner at the test condition** the SPEC names (trim temperature and supply; default 27 °C, nominal supply), starting from the pre-layout code. Then hold that code fixed and sweep the remaining temperature and supply corners: a part cannot re-trim when it gets hot. Record the code per process corner and the test condition used. Choose a different code per temperature or supply point only if the SPEC says the part trims at several conditions (or runs a background calibration); never re-search per corner silently. Only a miss with the production-trimmed code is a failure.

### QoR Metrics to Evaluate
- Every spec passes at every corner on the extracted netlist
- Each miss attributed to a parasitic cause

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| PM/CMRR lost to coupling | `fix_request` → custom-layout (shield/re-route), `route_to: custom-layout` |
| Fundamental margin loss | `fix_request` → circuit-design (re-compensate), `route_to: circuit-design` |

### Output Required
- Spec-reverification table (pre- vs post-layout, cause per miss)

---

## Stage: margin_analysis

### Domain Rules
1. Quantify degradation vs pre-layout per spec (`spec_degradation_pct`) and the remaining margin at the limiting corner.
2. Flag parasitic-induced stability / CMRR / PSRR loss explicitly; confirm phase margin (`worst_pm_deg`) still meets spec with margin.
3. Assess Monte-Carlo yield on the extracted netlist where applicable.

### QoR Metrics to Evaluate
- `spec_degradation_pct` within the acceptable budget
- `worst_pm_deg` ≥ `specs.phase_margin_deg` with margin
- `failing_corners` = 0

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Degradation over budget | `fix_request` (custom-layout or circuit-design per cause) |
| Stability margin thin | `fix_request` → circuit-design (re-compensate) |

### Output Required
- Margin / degradation analysis (per spec, vs pre-layout)

---

## Stage: tapeout_signoff

### Sign-off Pass Criteria (all must pass)
| Check | Criterion |
|-------|-----------|
| Post-layout specs | pass at all sign-off corners on the extracted netlist |
| Degradation | `spec_degradation_pct` within budget |
| Stability | `worst_pm_deg` ≥ `specs.phase_margin_deg` with margin |
| Yield | every gated spec passes mean ∓ `target_sigma`·σ at its worst post-layout corner, ≥ `mc_samples` samples per corner |
| Closed loop | (when `constraints.closed_loop` set) every (corner, N) row of `post_layout.closed_loop` has `pass: true` |
| Power-up | (when `sim.power_up` has rows) every `post_layout.power_up` row has `pass: true` (`stage-done` gate) |
| Converter | (when `constraints.converter` set) `post_layout.converter` static and every dynamic row within `constraints.converter` (`stage-done` gate) |
| Required sign-offs | every stage in `pipeline_config.required_signoffs` (default: the full analog flow) has a current `proceed` with evidence; `stage-done` refuses `tapeout_signoff` otherwise |
| Tape-out checkpoint | `tapeout_signoff` checkpoint approved (human) |

### Domain Rules
1. Confirm every post-layout spec passes with margin and degradation is within budget.
2. Before recording `tapeout_signoff`, list `pipeline_config.required_signoffs` (default: `architecture_signoff`, `design_review`, `sim_signoff`, `layout_check`, `pv_signoff`, `pex_signoff`, `reliability_signoff`) against `history[]` and put the result in the tape-out checklist. A missing or stale sign-off is not yours to fill in: record `--decision escalate` naming it, and the pipeline dispatches its owner.
2a. Honour the `tapeout_signoff` checkpoint — halt for human approval before declaring tape-out ready.
3. Produce the tape-out checklist; report each serviced `fix_request` re-validation as PASS or FAIL with the measured value and the wrap-tool `summary_json` it came from; never set the entry's status yourself (the analog-pipeline-orchestrator moves `fixed → verified`).

### Failure Escalation
- Post-layout spec miss (parasitic) → `fix_request` (`spec_violation`, `fix_class: performance`, `route_to: custom-layout`)
- Post-layout spec miss (fundamental) → `fix_request` (`spec_violation`, `fix_class: performance`, `route_to: circuit-design`)
- Closed-loop row fails at any (corner, N) → same routing; name the corner and N in the fix_request
- Loop exceeds cap → escalate at the tape-out gate

### Output Required
- Post-layout sign-off report
- Margin / degradation analysis
- Tape-out checklist + `fix_request` entries for any unresolved violations

---

## Constraint Validation

See [`plugins/meta/skills/analog-pipeline-orchestration/SKILL.md`](../../../meta/skills/analog-pipeline-orchestration/SKILL.md) §Constraints Schema for the authoritative schema and stage-entry validation rule.

**Required at entry (`pex_netlist_assembly`) — hard-fail if missing:**
- `design_state.pex.netlist` — the extracted netlist to sign off
- at least one non-null entry in `constraints.specs` — the specs to re-verify

**Optional (schema defaults apply when absent):**
- `constraints.specs.phase_margin_deg` (default: 60)
- `constraints.yield.target_sigma` (default: 3), `constraints.yield.mc_samples` (default: 200 per worst corner)
- `constraints.corners` (default: TT/SS/FF/SF/FS × −40/27/125 °C × supply ±10 %, RC pairing as in rule 3 of `pex_netlist_assembly`); apply with a WARN, never nominal only

Skip constraint validation entirely when invoked in re-validation / fix-request-servicing mode.

---

## Memory

### Run state and experience record (written by `stage-done`)
Every `stage-done --domain post-layout` call writes `<MEM>/post-layout/run_state.md` and upserts this run's
single line in `<MEM>/post-layout/experiences.jsonl` (keyed by a `run_id` it allocates on the
first stage of the pipeline session). Do not write either file by hand. Pass measured
`key_metrics` with `--metrics` on the stage that produced them (`worst_pm_deg`, `spec_degradation_pct`, `failing_corners`); `signoff_achieved`
becomes `true` only when the sign-off stage is recorded with `--decision proceed`.

### Optional: claude-mem index
If `mcp__plugin_ecc_memory__add_observations` is available, emit each post-layout fix as an
observation to entity `analog-design-post-layout-fixes` after the `stage-done` call.
Skip silently if absent — the JSONL file is the canonical record.
