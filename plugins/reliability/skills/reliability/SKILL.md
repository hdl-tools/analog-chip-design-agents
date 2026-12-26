---
name: reliability
description: >
  Run electromigration, IR-drop, ESD, latch-up, and aging (HCI/NBTI) analyses on a
  signed-off analog layout and sign off long-term reliability. Use when verifying that
  power/signal routing and devices survive the rated current, voltage, and lifetime, or
  re-validating after a custom-layout / circuit-design fix_request was serviced. Opens
  fix_requests routed to custom-layout (EM/IR) or circuit-design (ESD).
version: 1.2.0
author: hdl-tools
license: MIT
allowed-tools: Read, Write, Bash
---

# Skill: Reliability

## Invocation

- **If invoked by a user** presenting a reliability task: immediately spawn the
  `analog-chip-design-agents:reliability-orchestrator` agent and pass the full user request and
  any available context. Do not execute stages directly.
- **If invoked by the `reliability-orchestrator` mid-flow** (including re-validation): do not
  spawn a new agent. Treat this file as read-only — return the requested stage rules, sign-off
  criteria, or loop-back guidance.

Spawning the orchestrator from within an active orchestrator run causes recursive delegation and
must never happen.

## Pre-run Context

Before executing or advising on **any** stage, read the following if they exist:

1. `<MEM>/reliability/knowledge.md` — known EM/IR/ESD/latch-up/aging patterns, fixes, and
   PDK/tool quirks. Incorporate its guidance into every check.
2. `<MEM>/reliability/run_state.md` — current run identity for resume-after-interruption.

## Purpose

Sign off long-term reliability of a physically-clean, extracted analog block: electromigration
(EM) current-density margin, IR-drop on the power grid, ESD protection, latch-up immunity, and
aging (HCI/NBTI) degradation over the rated lifetime. Six stages with explicit QoR gates. EM/IR
faults the design cannot self-resolve open a `fix_request` routed to custom-layout (widen/strap);
an ESD shortfall routes to circuit-design (add/resize clamps).

---

## Supported EDA Tools

### Open-Source
- **ngspice** (`ngspice`) — EM/IR estimation harnesses (branch currents → current density; grid
  IR from extracted R network)
- **KLayout** (`klayout`) — density / current-density scripts, wire-width auditing on the PEX'd GDS
- **Magic** (`magic`) — layer/width extraction feeding the EM current-density check

### Proprietary (detect-only — never installed)
- **Cadence Voltus / Legato Reliability** (`voltus`) — EM/IR + aging sign-off
- **Ansys RedHawk / Totem & PathFinder** (`redhawk`) — power-grid EM/IR and ESD
- **Siemens Calibre PERC** (`calibre`) — ESD / latch-up topology checks
- **Magwel** — 3-D EM/IR / ESD field solver

> **Open-PDK capability boundary:** Open PDKs (sky130, gf180mcu, ihp-sg13g2) rarely ship foundry-qualified HCI/NBTI/TDDB aging model decks, BSIM self-heating (SHE) thermal networks, or Calibre PERC ESD/latch-up rule sets. When those models or decks are absent, perform first-order SPICE terminal-voltage SOA, metal/via EM current-density, and static/dynamic IR checks, and explicitly record missing foundry aging/SHE/PERC sign-off as `unverified_no_pdk_model` (WARN/waiver) — never claim full foundry aging or PERC sign-off without the foundry models.

---

## Stage: em_analysis

### Domain Rules
1. Extract per-branch average ($I_{\text{avg}}$), RMS ($I_{\text{rms}}$), and peak ($I_{\text{peak}}$) currents from the post-layout (PEX) netlist driven at the
   rated `constraints.specs` operating point; map each onto its metal-layer width and **via count** from the layout.
2. Compare current density against the PDK EM limit per layer and per via type (Black's-equation budget at
   `constraints.corners.temp_c` max); compute `em_margin_pct` = (limit − actual) / limit × 100.
3. **Unidirectional (DC) vs bidirectional (AC/signal) & via-array EM:**
   - Power/ground straps and DC bias nets use the unidirectional **$I_{\text{avg}}$** limit.
   - Bidirectional AC/signal/clock nets must satisfy **all three** foundry limits where defined: $I_{\text{avg}}$ (average EM), $I_{\text{rms}}$ (Joule self-heating $\Delta T$), and $I_{\text{peak}}$ (high-current pulse stress).
   - **Via arrays:** check per-via current limits and account for current crowding in multi-via stacks (never rely on a single via on a power, bias, or high-current driver net; use redundant via arrays sized with crowding derating).
4. An EM violation the design cannot self-resolve opens a `fix_request` to custom-layout
   (`failure_class: reliability`, `retry_strategy: refine`, widen/strap the net or expand the via array).
5. Self-heating: for high-power-density devices (output stages, LDO pass devices, PA cells, and
   any FinFET/SOI device) simulate with the PDK self-heating model (thermal resistance enabled) and
   use the device and local-metal temperature rise, not the ambient corner, for the EM limit here
   and for `aging_analysis` (if the PDK omits SHE parameters, document the analytical $\Delta T = P \cdot R_{\text{th}}$ estimate and flag `unverified_no_pdk_model`).

### QoR Metrics to Evaluate
- `em_margin_pct` ≥ 0 on every metal segment and via array (target ≥ 10% guard band)
- All power/ground straps within DC $I_{\text{avg}}$ EM limits; AC/signal nets within $I_{\text{avg}}$, $I_{\text{rms}}$, and $I_{\text{peak}}$ limits at max temperature (including self-heating $\Delta T$)

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Current density over limit on a strap | fix_request → custom-layout (widen / add parallel strap) |
| Via current over limit or single via on high-current net | fix_request → custom-layout (expand to redundant via array) |
| Narrow signal net near a driver exceeds RMS/peak EM | fix_request → custom-layout (widen / shorten / split) |

### Output Required
- EM current-density report (per-net and per-via-array DC/RMS/peak margin, worst offenders)

---

## Stage: ir_drop

### Domain Rules
1. Build the power-grid resistance network from the extracted netlist; inject the per-block
   current load and solve static (and dynamic, where switching loads exist) IR drop.
2. Compute `ir_drop_pct` = worst (vdd_rail − local_vdd) / `constraints.supply.vdd_v` × 100; the
   local supply at every device must stay within the analog headroom budget.
3. Check ground bounce symmetrically on the vss network — analog matching is sensitive to it.
4. An IR-drop violation opens a `fix_request` to custom-layout (`failure_class: reliability`, `retry_strategy: refine`, strap/mesh the grid).

### QoR Metrics to Evaluate
- `ir_drop_pct` ≤ budget (default ≤ 5% of vdd unless `constraints` tightens it)
- Ground bounce within the same budget on vss

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Excessive droop at a far device | fix_request → custom-layout (add grid strap / widen rail) |
| Single-point grid feed | fix_request → custom-layout (mesh the grid / add vias) |

### Output Required
- IR-drop map / report (worst-case droop, grid weak points)

---

## Stage: esd_check

### Domain Rules
1. Verify every pad/IO has a complete ESD path (clamp + diodes) meeting the target protection
   level (e.g. 2 kV HBM); check clamp trigger/hold and series-resistance budget.
2. Confirm cross-domain (supply-to-supply) clamps exist and the discharge current path has
   adequate metal width (ties into EM).
3. Cover both stress models the SPEC names: **HBM** (pad-to-pad, discharge through the
   clamps and the supply bus) and **CDM** (the package discharges through the die in about a
   nanosecond with amperes of peak current). For CDM, every gate oxide connected to a pad, or
   crossing a supply/ground domain boundary, needs a local secondary protection (series resistor
   plus local clamp) next to the gate; the primary pad clamp is too far away.
4. Check the **ESD design window** for every clamp, at the ESD current: the trigger voltage
   must stay above the pin's maximum operating voltage (with margin for overshoot), the clamped
   voltage (trigger or holding voltage plus IR drop along the discharge path) must stay below the
   failure voltage of what it protects (gate-oxide breakdown, junction or snapback of the output
   drivers), and a snapback clamp's holding voltage must stay above the maximum supply, or a
   triggered clamp latches on in normal operation.
5. Route by root cause: a **clamp/topology** shortfall (missing/undersized clamp, wrong
   trigger/hold, series-resistance budget) is a circuit-design gap — open a `fix_request` to
   circuit-design (`failure_class: spec_violation`, add/resize the clamp). A **layout-induced**
   shortfall (discharge-metal width, missing/weak ties) is a routing gap — open a `fix_request`
   to custom-layout (`failure_class: reliability`, `retry_strategy: refine`, widen the ESD bus / add ties).

### QoR Metrics to Evaluate
- `esd_violations` = 0 (every IO/supply has a qualified discharge path)
- Clamp size / series resistance within the protection budget
- HBM and CDM targets from the SPEC met; every clamp inside its ESD design window

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Missing / undersized clamp | fix_request → circuit-design (add / resize ESD device) |
| Discharge metal too narrow | fix_request → custom-layout (widen the ESD bus) |
| Pad- or domain-crossing gate oxide without local CDM protection | fix_request → circuit-design (add series R + local clamp) |
| Clamp holding voltage below the maximum supply | fix_request → circuit-design (non-snapback clamp, or stack devices) |

### Output Required
- ESD coverage report (per-IO path + clamp adequacy)

---

## Stage: latchup_check

### Domain Rules
1. Run topology/geometry latch-up checks: well/substrate tap density and spacing, guard-ring
   continuity around injectors (IO drivers, large switches), n+/p+ spacing rules.
2. Confirm guard rings separate noisy/high-current devices from sensitive analog wells.
3. Latch-up fixes are usually layout (taps/rings): open a `fix_request` (`failure_class: reliability`, `retry_strategy: refine`) to custom-layout; a missing guard-ring *intent* may route to circuit-design.

### QoR Metrics to Evaluate
- Tap spacing / guard-ring rules pass (0 violations)
- Injector-to-sensitive-well separation within the PDK latch-up rule

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Tap too far from device | fix_request → custom-layout (add well/substrate tap) |
| Missing guard ring at an injector | fix_request → custom-layout (add guard ring) |

### Output Required
- Latch-up check report (tap/guard-ring status)

---

## Stage: aging_analysis

### Domain Rules
1. Apply HCI/NBTI/PBTI aging models at the rated lifetime (e.g. 10 yr) and worst-case
   temperature/voltage corner; re-simulate the key `constraints.specs` on the aged netlist.
2. Compute degradation (e.g. Vth shift, gm/gain loss) and confirm post-aging specs still meet
   their margins; flag the worst-aging device.
3. A fresh-vs-aged spec failure is a design-margin gap: open a `fix_request` to circuit-design
   (`failure_class: spec_violation`, add margin / de-rate stress).
4. **TDDB** (gate-oxide breakdown): compare every device's gate-oxide voltage, as a DC value and
   as a duty-weighted transient stress, against the PDK lifetime limit for its oxide type
   (thin/thick) at the rated lifetime and maximum temperature. A thin-oxide device on a pad or a
   higher supply is the usual offender.
5. **Safe operating area (SOA)**: run the transient scenarios where voltages peak (power-up and
   power-down in every supply sequence, load and line steps, start-up of regulators and
   references, output short) and check each device's |Vgs|, |Vds|, |Vgd| and |Vbs| against the PDK
   SOA limits for its device type. A violation that lasts only a transient still counts.

### QoR Metrics to Evaluate
- Post-aging key specs within margin at end-of-life
- 0 TDDB and 0 SOA violations across the transient scenarios
- Aging degradation (gain/offset/Vth shift) within the budget

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Spec drifts out of range when aged | fix_request → circuit-design (add margin / lower stress) |
| One device dominates aging | fix_request → circuit-design (up-size / re-bias the stressed device) |
| Gate-oxide stress above the TDDB limit / SOA exceeded in a transient | fix_request → circuit-design (thick-oxide device, cascode, clamp or sequencing) |

### Output Required
- Aging report (degradation per spec, end-of-life margins)

---

## Stage: reliability_signoff

### Sign-off Pass Criteria (all must pass)
| Check | Criterion |
|-------|-----------|
| EM | `em_margin_pct` ≥ 0 on every net (≥ 10% guard preferred) |
| IR-drop | `ir_drop_pct` ≤ budget (default 5% of vdd) |
| ESD | `esd_violations` = 0 (every IO/supply qualified) |
| Latch-up | tap/guard-ring rules pass |
| Aging | end-of-life specs within margin |

### Domain Rules
1. Confirm EM, IR, ESD, latch-up, and aging all pass (or carry only documented waivers).
2. Mark the block reliability-clean and hand off to characterization / tape-out.
3. Report each serviced `fix_request` re-validation as PASS or FAIL with the measured value and the wrap-tool `summary_json` it came from; never set the entry's status yourself (the analog-pipeline-orchestrator moves `fixed → verified`).

### Failure Escalation
- EM / IR fail → `fix_request` (`failure_class: reliability`) → custom-layout (widen / strap)
- ESD clamp/topology fail → `fix_request` (`failure_class: spec_violation`) → circuit-design
- ESD discharge-metal / ties fail → `fix_request` (`failure_class: reliability`) → custom-layout
- Aging spec fail → `fix_request` (`failure_class: spec_violation`) → circuit-design
- Latch-up tap/ring fail → `fix_request` (`failure_class: reliability`) → custom-layout

### Output Required
- Reliability sign-off report (EM, IR, ESD, latch-up, aging)
- `fix_request` entries for any unresolved violations

---

## Constraint Validation

See [`plugins/meta/skills/analog-pipeline-orchestration/SKILL.md`](../../../meta/skills/analog-pipeline-orchestration/SKILL.md) §Constraints Schema for the authoritative schema and stage-entry validation rule.

**Required at entry (`em_analysis`) — hard-fail if missing:**
- `design_state.layout.gds` — the signed-off layout (for metal widths / current density)
- `design_state.pex.netlist` (or `design_state.post_layout`) — the extracted netlist for current
  / IR solving
- `constraints.pdk` — for EM limits, ESD/latch-up rules, aging models
- `constraints.supply.vdd_v` — for IR-drop percentage and ESD budgets

Skip constraint validation entirely when invoked in re-validation / fix-request-servicing mode
(a `fix_request.id` was passed in the prompt).

---

## Memory

### Run state and experience record (written by `stage-done`)
Every `stage-done --domain reliability` call writes `<MEM>/reliability/run_state.md` and upserts this run's
single line in `<MEM>/reliability/experiences.jsonl` (keyed by a `run_id` it allocates on the
first stage of the pipeline session). Do not write either file by hand. Pass measured
`key_metrics` with `--metrics` on the stage that produced them (`em_margin_pct`, `ir_drop_pct`, `esd_violations`); `signoff_achieved`
becomes `true` only when the sign-off stage is recorded with `--decision proceed`.

### Optional: claude-mem index
If `mcp__plugin_ecc_memory__add_observations` is available, emit each EM/IR/ESD fix as an
observation to entity `analog-design-reliability-fixes` after the `stage-done` call.
Skip silently if absent — the JSONL file is the canonical record.
