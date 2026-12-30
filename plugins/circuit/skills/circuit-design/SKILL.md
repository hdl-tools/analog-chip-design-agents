---
name: circuit-design
description: >
  Analog circuit (schematic) design — topology selection, device sizing via gm/Id,
  biasing, schematic capture, pre-layout ERC, and design review. Use when designing
  an op-amp, comparator, bandgap, LDO, bias generator, or any analog block from a
  block specification through to a sign-off-ready schematic and netlist.
version: 1.2.0
author: hdl-tools
license: MIT
allowed-tools: Read, Write, Bash
---

# Skill: Circuit (Schematic) Design

## Invocation

- **If invoked by a user** presenting a circuit design task: immediately spawn the
  `analog-chip-design-agents:circuit-design-orchestrator` agent and pass the full user
  request and any available context. Do not execute stages directly.
- **If invoked by the `circuit-design-orchestrator` mid-flow** (including fix-request
  servicing): do not spawn a new agent. Treat this file as read-only — return the
  requested stage rules, sign-off criteria, or loop-back guidance.

Spawning the orchestrator from within an active orchestrator run causes recursive
delegation and must never happen.

## Pre-run Context

Before executing or advising on **any** stage, read the following if they exist:

1. `<MEM>/circuit/knowledge.md` — known topology pitfalls, successful sizing recipes,
   PDK device quirks. Incorporate its guidance into every stage decision.
2. `<MEM>/circuit/run_state.md` — current run identity (`run_id`, `design_name`, `pdk`,
   `last_stage`) for resume-after-interruption.

## Purpose

Guide analog block design from topology choice through a sign-off-ready, ERC-clean
schematic and SPICE netlist meeting the block's pre-layout electrical specs. Six stages
with explicit QoR gates and loop-back criteria enforced by the circuit-design orchestrator.

---

## Supported EDA Tools

### Open-Source
- **xschem** (`xschem`) — schematic capture and SPICE netlist export; de-facto open analog schematic tool, integrates with sky130/gf180mcu/ihp-sg13g2 PDKs (and the predictive academic PDKs freepdk45/asap7)
- **ngspice** (`ngspice`) — in-the-loop DC/AC sweeps during sizing
- **Qucs-S** (`qucs-s`) — schematic + simulation front-end
- **Hdl21 + VLSIR** (`python -m hdl21`) — programmatic (Python) analog schematic generation
- **BAG / BAG3** — generator-based analog design framework
- **gm/Id toolkits** — lookup-table-based sizing (Python; use `tools/gmid_lut.py` for LUT interpolation, Pelgrom mismatch area sizing, and canonical ngspice characterization deck generation)

### Proprietary (detect-only — never installed)
- **Cadence Virtuoso Schematic Editor** (`virtuoso`) — schematic capture with ADE
- **Synopsys Custom Compiler** (`custom_compiler`) — schematic and design entry
- **Siemens Tanner S-Edit** (`s-edit`) — schematic capture
- **MunEDA WiCkeD** / **Siemens Solido** — automated sizing, optimization, and yield
- **Spectre / HSPICE / ADICE** — when one of these is the target simulator, write netlists
  and testbenches in its native syntax; for ADICE load the `adice-reference` skill (when
  installed) for netlist, corner and measurement syntax rather than discovering it by trial

---

## Stage: topology_selection

### Domain Rules
1. Map each block spec (gain, bandwidth, noise, power, supply) to a candidate topology class (e.g. telescopic, folded-cascode, two-stage Miller, current-mirror OTA).
2. Reject topologies that cannot meet headroom from `design_state.constraints.supply.vdd_v` (count stacked Vds,sat + Vgs against supply).
3. For each viable candidate, record the dominant trade-off (gain vs swing, speed vs power, noise vs area).
4. Prefer the simplest topology that meets all specs with margin — do not over-design.
5. Document why the selected topology meets `design_state.constraints.specs` (or `rf_specs` for RF blocks).
6. **Block-class structural requirements** (apply whichever match the block):
   - **Fully-differential amplifiers:** include an explicit common-mode feedback (CMFB) topology (continuous-time or switched-cap) and budget its loop stability (PM/GM) independently of the differential loop.
   - **Bandgap / voltage references:** budget curvature/TC (ppm/°C across full temperature range), line regulation, startup under slow/fast/non-monotonic ramps and warm-start (residual node charge), and ensure the startup circuit fully shuts off in steady state so it adds zero TC error.
   - **Comparators (clocked/dynamic):** budget dynamic offset (internal latch capacitance & clock-feedthrough imbalance, not just static DC offset), metastability regeneration time constant ($\tau_{\text{reg}} = C_L / g_{m,\text{eff}}$ vs decision window), kickback charge onto the driving source impedance, and input-referred transient/Pnoise noise.
   - **Switched-capacitor stages:** plan bottom-plate sampling / dummy switches / differential cancellation for charge injection and clock feedthrough, bootstrapped switches where signal-dependent $R_{\text{on}}$ limits HD3/SFDR, and verify sampling aperture jitter against $\text{SNR}_{\text{jitter}} = -20\log_{10}(2\pi f_{\text{in}} \sigma_{t_j})$.
   - **LC / crystal oscillators:** budget negative-resistance startup margin ($|-R_{\text{neg}}| \ge 3\text{--}5\times R_{\text{tank,loss}}$ at worst PVT corner, typically SS/hot/Vmin) and integrated RMS phase jitter over the specified offset band $[f_1, f_2]$.
   - **LDO regulators:** budget pass-device dropout voltage at max load / SS / hot, worst-case compensation across zero-to-max load and min/max $C_{\text{out}}$ + ESR, and fast line/load transient undershoot/overshoot recovery.

### QoR Metrics to Evaluate
- Headroom feasibility: stacked Vdsat budget ≤ `supply.vdd_v` with ≥ 10% margin
- Predicted gain/bandwidth from hand analysis vs `specs.dc_gain_db` / `specs.gbw_hz`
- Topology count evaluated (target ≥ 2 candidates before selection)

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Insufficient headroom at low VDD | Switch to folded-cascode or current-reuse topology |
| Gain target unreachable single-stage | Add a second (Miller-compensated) stage |
| Noise target hard at low power | Increase input-pair gm (gm/Id), use PMOS input for 1/f |

### Output Required
- Topology decision record (candidates, trade-offs, selection rationale)
- Hand-analysis sizing targets (gm, Id, gm/Id per device)

---

## Stage: device_sizing

### Domain Rules
1. Size with the **gm/Id methodology**: pick gm/Id per device role (input pair high gm/Id ~15–20 for noise/offset; current sources low gm/Id ~5–8 for output swing).
2. Derive W/L from gm/Id lookup tables for the target `pdk` (e.g. `tools/gmid_lut.py size` / `emit-deck`); never guess W/L blindly.
3. Keep all transistors in the intended region (saturation for amplifying devices) with ≥ 50–100 mV Vds margin over Vdsat.
4. Match critical pairs (input differential pair, current mirrors) — equal L, integer-ratio W, same orientation; flag for common-centroid layout. Size their area from the mismatch budget with Pelgrom's law (`tools/gmid_lut.py pelgrom-diffpair` / `pelgrom-mirror`), σ(ΔVth) = A_VT/√(W·L) and σ(Δβ/β) = A_β/√(W·L), using the PDK's matching coefficients: for an input pair with a mirror load, the input-referred offset σ_os ≈ √(σ(ΔVth,in)² + (gm_mirror/gm_in)²·σ(ΔVth,mirror)²) (independent terms add in quadrature; add the β terms the same way when the pair runs at low gm/Id) must fit `specs.offset_mv` (or the budgeted share) at the required yield sigma; confirm with Monte Carlo. Keep matched devices away from well edges and with equal STI/diffusion surroundings (dummies), because the well-proximity and STI-stress layout effects shift Vth and mobility systematically and Pelgrom's law does not cover them.
5. Set channel length above PDK minimum for gain-critical devices (intrinsic gain, matching); minimum L only for speed-critical/switch devices.
6. Iterate sizing against ngspice DC operating-point until the gm/Id and bias targets are met.
7. Apply `design_state.constraints.parasitic_margin` before sign-off: add `node_cap_f` to
   every high-speed / high-impedance node (ring/VCO stages, outputs, loop-filter and bias
   nodes) in the pre-layout testbench, or meet speed specs at `speed_derate` × the required
   speed, and gain specs with `gain_derate_pct` margin. Oscillator, ring and divider stages
   need **both**: `node_cap_f` on each stage node and range at `speed_derate` (a ring sized
   at 5 fF/node has extracted at 19–27 fF/node and lost 1.6× in frequency). Minimum-cap sizing that passes only
   without the margin is a fail. If the key is absent, record a WARN.
   `node_cap_f` is lumped C only and misses wire resistance: for edge/pulse nets (PFD latches
   and reset path, divider stages, CP switch gates) also run the worst corner × N closed loop
   with an RC π per net (e.g. 200 Ω between two `node_cap_f`/2 caps) and confirm reset pulses
   still fire. A PFD that passed at 5 fF lumped latched on its extracted RC.
8. Phase margin of any feedback loop (including CMFB loops on fully-differential stages) must come from a loop model with **every** pole,
   including bias-mirror / V2I poles inside a VCO and the loop-filter poles — not a
   first-order block model.
9. Snap every W, L, R and C dimension (incl. derived resistor lengths) to
   `design_state.constraints.manufacturing_grid_um` (or the PDK grid) before netlist export;
   off-grid values fail strict LVS/DRC.

### QoR Metrics to Evaluate
- DC gain vs `specs.dc_gain_db`; GBW vs `specs.gbw_hz`
- All devices in saturation (Vds − Vdsat ≥ 50 mV) at the nominal corner
- Input-referred offset / matching consistent with `specs.offset_mv_max`
- Power vs `specs.power_mw`
- Specs met with `parasitic_margin` applied; all dimensions on the manufacturing grid

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Device leaves saturation over corners | Add Vds margin; lower current density (raise W) |
| Gain low | Increase L on gain devices; add cascode |
| Power over budget | Reduce bias current; raise gm/Id on non-critical branches |

### Output Required
- Device sizing table (W, L, multiplicity, gm/Id, Id per device)
- DC operating-point report

---

## Stage: biasing

### Domain Rules
1. Design a PVT-robust bias generator (constant-gm or bandgap-referenced) — do not rely on absolute resistor/threshold values.
2. Mirror reference currents with matched devices; cascode mirrors where output impedance matters.
3. Provide startup circuitry for any self-biased reference; verify it leaves the degenerate (zero-current) state on fast, slow, and non-monotonic supply ramps as well as warm-start (partial supply drop with residual node charge), and confirm the startup branch draws negligible (< 1%) current in steady state.
4. Budget bias headroom and ensure mirror devices stay saturated across corners.
5. Keep bias-line routing low-impedance and shielded (flag for layout).

### QoR Metrics to Evaluate
- Reference current spread across PVT (target < ±10%); bandgap TC (ppm/°C) and line regulation within spec
- Startup verified (no stable zero-current state across fast/slow/warm-start ramps; startup circuit off in steady state)
- Bias devices in saturation across corners

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Reference fails to start | Add/repair startup device; verify with tran from 0V |
| Large current spread over PVT | Use constant-gm bias; trim resistor type |

### Output Required
- Bias network schematic + reference-current report
- Startup verification (tran from 0)

---

## Stage: schematic_capture

### Domain Rules
1. Capture the full schematic in xschem (or generator code in Hdl21/BAG) with the selected sizing.
2. Parameterise device sizes and bias currents as symbols for easy sweep/corner runs.
3. Add explicit pin labels, supply/ground, and a documented testbench symbol for reuse.
4. Export a clean SPICE netlist targeting the chosen simulator; include the PDK model/corner include lines.
5. Keep hierarchy clean — one subcircuit per reusable block.
6. Export the LVS source netlist (CDL) yourself — circuit owns it, layout/PV consume it
   unchanged. Make it deck-aware: device names and R/C card syntax the PV rule deck reads,
   taken from a device-mapping file (simulation model → deck device name + card format) kept
   next to the netlist. R/C values come from the sized schematic, never from the deck's or
   the layout's extraction. Record the path in `circuit.lvs_netlist`.
7. CDL rules: no `params:` (or any parameter list) on the `.SUBCKT` line — LVS tools read
   extra tokens as pins ("wrong pin count"); write fixed values on the device cards. Device
   model names are the deck's extracted names, not the simulator's: read them from
   `pdk.lvs_device_map` (simulation model → deck device name, e.g. `nmos_sim → N`), which
   circuit-design records from the deck's device statements on first use. The `.SUBCKT` pin
   list must contain every top-level port, including trim/test pins. Write `verified: true` and
   `verified_by` (the deck DEVICE statements or LVS run each name was checked against) in the map
   only after checking; an inferred map is provisional and `stage-done` refuses `design_review`.
8. A defect in a netlist generator/exporter script is a circuit-design fault: fix the generator
   here; no other agent patches it.

### QoR Metrics to Evaluate
- Netlist exports without unresolved symbols/models
- All device parameters resolve (no defaulted/zero sizes)
- LVS netlist reads in the PV deck without rewriting (every device maps)

### Output Required
- Schematic source (`.sch` / generator script)
- Exported SPICE netlist with PDK includes
- Deck-aware LVS/CDL netlist + device-mapping file

---

## Stage: pre_layout_erc

### Domain Rules
1. Run electrical-rule checks: floating gates/nets, shorted supplies, undriven inputs, missing bulk/well ties.
2. Verify every MOS bulk is tied correctly (or to a documented well/bias net); with `constraints.ground_domains` set, each device's bulk ties to its domain's `bulk_net`.
3. Check for unintended DC paths VDD→VSS and missing series elements.
4. Confirm device terminals are connected (no dangling drain/source).
5. Resolve all ERC errors before review; document any intentional waivers.
6. In a netlist-only flow (no schematic-tool ERC, e.g. a hand-written netlist for a non-ngspice simulator), run a netlist-level ERC script covering rules 1–4 and keep it as the ERC report.

### QoR Metrics to Evaluate
- ERC errors = 0 (unwaived)
- Bulk/well connectivity: 100% of devices tied

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Floating bulk | Tie to supply/well-bias net |
| Undriven node | Add bias or remove dangling device |

### Output Required
- ERC report (clean or with documented waivers)

---

## Stage: design_review

### Sign-off Pass Criteria (all must pass at the nominal corner; corners are closed in circuit-simulation)
Op-amp rows apply only when their spec is non-null. Non-op-amp blocks (PLL, VCO,
reference, regulator, ...) sign off against every non-null spec in the block's spec table;
the op-amp fields of the `circuit` state block may stay null.

| Check | Criterion |
|-------|-----------|
| Block spec table | every non-null `design_state.constraints.specs` entry met |
| DC gain | ≥ `design_state.constraints.specs.dc_gain_db` |
| Phase margin | ≥ `design_state.constraints.specs.phase_margin_deg` (default: 60); loop model includes every pole |
| GBW | ≥ `design_state.constraints.specs.gbw_hz` |
| Power | ≤ `design_state.constraints.specs.power_mw` |
| Offset / matching | within `design_state.constraints.specs.offset_mv_max` |
| Closed loop (when `constraints.closed_loop` set) | transistor-level closed-loop run for **every** N in `n_values` (divider supports every N): lock time ≤ `lock_time_max_s`, ripple ≤ `ripple_max_v`, PM ≥ `pm_min_deg`, power ≤ `power_max_w` |
| Parasitic margin | all specs met with `constraints.parasitic_margin` applied |
| Manufacturing grid | all W/L/R/C dimensions on `constraints.manufacturing_grid_um` |
| ERC | 0 unwaived errors |
| All devices | in intended region with margin |

### Domain Rules
1. Review the schematic against the topology decision record and sizing table.
2. Confirm pre-layout AC/transient results meet specs with margin at nominal.
3. Flag layout-sensitive nets (matching pairs, sensitive high-Z nodes, bias lines) for the custom-layout domain.
4. Hand off the netlist + spec table to circuit-simulation for full corner/MC closure.

### Failure Escalation
- Spec miss at nominal → device_sizing
- Topology cannot meet spec → topology_selection
- ERC error → pre_layout_erc

### Output Required
- Pre-layout sign-off record (specs vs targets at nominal)
- Annotated netlist + layout-sensitivity notes for custom-layout
- Spec table for circuit-simulation corner closure

---

## Constraint Validation

See [`plugins/meta/skills/analog-pipeline-orchestration/SKILL.md`](../../../meta/skills/analog-pipeline-orchestration/SKILL.md) §Constraints Schema for the authoritative schema and stage-entry validation rule.

**Required at entry (`topology_selection`) — hard-fail if missing:**
- `constraints.supply.vdd_v` — supply for headroom budgeting
- at least one non-null entry in `constraints.specs` (or `constraints.rf_specs` for RF blocks)
- `constraints.pdk` — for device models / gm-Id tables

**Optional (schema defaults apply when absent):**
- `constraints.specs.phase_margin_deg` (default: 60)
- `constraints.yield.target_sigma` (default: 3)
- `constraints.closed_loop` (feedback loops / PLLs), `constraints.parasitic_margin`,
  `constraints.ground_domains`, `constraints.manufacturing_grid_um` — gate on them when set

Skip constraint validation entirely when invoked in fix-request-servicing mode (a
`fix_request.id` was passed in the prompt).

---

## Memory

### Run state and experience record (written by `stage-done`)
Every `stage-done --domain circuit` call writes `<MEM>/circuit/run_state.md` and upserts this run's
single line in `<MEM>/circuit/experiences.jsonl` (keyed by a `run_id` it allocates on the
first stage of the pipeline session). Do not write either file by hand. Pass measured
`key_metrics` with `--metrics` on the stage that produced them (`dc_gain_db`, `phase_margin_deg`, `gbw_hz`, `power_mw`, `erc_errors`); `signoff_achieved`
becomes `true` only when the sign-off stage is recorded with `--decision proceed`.

### Optional: claude-mem index
If `mcp__plugin_ecc_memory__add_observations` is available, emit each applied fix as an
observation to entity `analog-design-circuit-fixes` after the `stage-done` call.
Skip silently if absent — the JSONL file is the canonical record.
