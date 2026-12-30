---
name: custom-layout
description: >
  Floorplan, generate matched devices, and place/route analog blocks with symmetry, shielding,
  and matching constraints to a clean, DRC-ready layout. Use when turning a sign-off-ready
  schematic into a GDS layout, or servicing a fix_request that repairs the layout after a
  DRC/LVS or parasitic-degradation failure.
version: 1.2.0
author: hdl-tools
license: MIT
allowed-tools: Read, Write, Bash
---

# Skill: Custom Layout

## Invocation

- **If invoked by a user** presenting a layout task: immediately spawn the
  `analog-chip-design-agents:custom-layout-orchestrator` agent and pass the full user request
  and any available context. Do not execute stages directly.
- **If invoked by the `custom-layout-orchestrator` mid-flow** (including fix-request
  servicing): do not spawn a new agent. Treat this file as read-only — return the requested
  stage rules, sign-off criteria, or loop-back guidance.

Spawning the orchestrator from within an active orchestrator run causes recursive delegation
and must never happen.

## Pre-run Context

Before executing or advising on **any** stage, read the following if they exist:

1. `<MEM>/layout/knowledge.md` — known matching recipes, density/antenna fixes, PDK layer
   quirks. Incorporate its guidance into every placement/routing decision.
2. `<MEM>/layout/run_state.md` — current run identity (`run_id`, `design_name`, `pdk`,
   `last_stage`) for resume-after-interruption.

## Purpose

Turn a sign-off-ready schematic + netlist into a DRC-ready GDS layout that honours analog
matching, symmetry, and shielding constraints. Six stages with explicit QoR gates and
loop-back criteria enforced by the custom-layout orchestrator. Custom-layout also **services**
fix_requests routed to it (DRC/LVS repairs from physical-verification; parasitic-reduction
from post-layout / extraction).

---

## Supported EDA Tools

### Open-Source
- **Magic** (`magic`) — layout editor + DRC/extraction; sky130/gf180mcu/ihp-sg13g2 support (freepdk45/asap7 predictive PDKs are usable but academic — asap7 FinFET/multi-patterning rules are best handled in KLayout)
- **KLayout** (`klayout`) — layout viewer/editor, DRC/LVS decks, scripting (Python/Ruby)
- **gdsfactory / gdstk** (`python -m gdsfactory`) — programmatic GDS generation
- **ALIGN** / **MAGICAL** — analog layout automation (place & route)
- **BAG / BAG3** layout generators — generator-based parametric layout

### Proprietary (detect-only — never installed)
- **Cadence Virtuoso Layout** (`virtuoso`) — XL / GXL / EAD (constraint-driven, electrically-aware)
- **Synopsys Custom Compiler Layout** (`custom_compiler`)
- **Siemens Tanner L-Edit** (`l-edit`)
- **Silvaco Expert** — full-custom layout

### Headless path (batch-only sites)
When no interactive editor is available, pick one and record it in `layout.database`:
- **`oa`** — drive Virtuoso in batch (SKILL script) to instantiate PDK PCells, place, and
  route into an OA cellview, then stream out GDS. Keeps abstract/LEF and OA-based extraction.
- **`gds_only`** — dump each needed PDK PCell's geometry once (Virtuoso batch, one job per
  PCell set) and generate the layout with a gdstk/gdspy script that re-uses those dumps; never
  re-draw PCell internals by hand. Downstream stages must not assume an OA view exists.
Matching, dummy, guard-ring and shielding rules below apply equally to scripted layout.

---

## Stage: layout_floorplan

### Domain Rules
1. Read the block hierarchy and area target from `design_state.architecture` / `design_state.circuit` and `constraints.area_um2`; allocate per-block regions with aspect ratios suited to matching.
2. Place symmetry axes and reserve channels for sensitive/bias routing; keep matched differential paths on a common axis.
3. Budget guard-ring / shielding area for noise-sensitive and high-Z nodes flagged in circuit-design's layout-sensitivity notes.
4. Reserve area for fill, dummies, and antenna diodes so later finishing does not overflow the floorplan.
5. Partition the substrate per `constraints.ground_domains`: group each domain's devices in one
   region; `substrate_cut` → cover the region with the PDK's substrate-partition / substrate-cut
   marker so its `bulk_net` is a separate substrate net; `deep_nwell` / `triple_well` → place the
   domain's NMOS in an isolated p-well inside deep n-well; `shared` → one substrate tied to
   `bulk_net`. Two ground pins on one undivided substrate is an LVS short, not a source-netlist
   issue.

### QoR Metrics to Evaluate
- Floorplan area ≤ `constraints.area_um2` with ≥ 10% reserve
- Symmetry axes defined for all matched pairs
- Sensitive-net channels reserved
- One substrate region (or isolated well) per `constraints.ground_domains` entry

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Aspect ratio fights matching | Re-shape the block region; rotate to align matched gates |
| No room for guard rings | Re-budget floorplan; merge non-critical blocks |

### Output Required
- Floorplan (block regions, symmetry axes, reserved channels)

---

## Stage: device_generation

### Domain Rules
1. Generate matched devices with common-centroid / interdigitation per the circuit-design matching flags; equal L, integer-ratio W, and **identical gate orientation** (do not mirror-flip gates when asymmetric stress/implantation affects $V_{\text{th}}$).
2. Add dummy devices at array edges to equalise the lithographic and stress environment of matched pairs.
3. **Layout-Dependent Effects (LDE):** match STI diffusion-to-poly spacing (`sa`, `sb`, `sd`) for LOD (length of diffusion) and keep matched arrays equidistant from — and at least the PDK well-edge keep-out distance away from — N-well / deep-N-well edges (`sca`, `scb`, `scc` WPE). Match surrounding poly/active density so systematic $V_{\text{th}}$ and mobility shifts cancel across the pair.
4. Use the PDK's recommended device generators / PCells; never hand-draw matched arrays where a generator exists.
5. Tie bulks/wells correctly at the device level and stamp well-tap rings on matched arrays; each device's bulk/tap goes to its ground domain's `bulk_net` (`constraints.ground_domains`).

### QoR Metrics to Evaluate
- Matched arrays common-centroid / interdigitated with 100% perimeter dummy coverage and identical orientation parity
- LDE symmetry: matched `sa`/`sb` and well-edge distance across every matched pair
- Bulk/well taps present on every array
- Devices pass cell-level DRC

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Mismatch from edge / LDE effects | Add/extend dummy rows; move array away from well edges; equalise `sa`/`sb` |
| Missing well tap | Stamp tap ring; tie to the documented bias net |

### Output Required
- Generated matched-device cells + device-matching report (centroid, orientation, dummy coverage, LDE spacing)

---

## Stage: analog_placement

### Domain Rules
1. Place devices symmetrically about the floorplan axes; keep matched pairs adjacent and equidistant from heat/IR sources (power transistors, LDO pass FETs, clock drivers).
2. Minimise the length and asymmetry of sensitive/high-Z nets; place the input pair away from digital/switching aggressors.
3. **Substrate noise isolation:** separate noisy digital/high-$di/dt$ injectors from sensitive analog wells using deep-N-well (where available) and double guard rings (p+ substrate ring + n+ ring) tied via low-inductance Kelvin connections to quiet ground — never share the sensitive guard-ring return with a switching power rail.
4. Group by current domain; keep high-current and small-signal devices separated to limit substrate/IR coupling.
5. Honour the routing channels reserved in the floorplan.

### QoR Metrics to Evaluate
- Symmetry of matched placements (centroid offset near zero about the symmetry axis)
- Sensitive-net wirelength minimised
- Aggressor/victim separation and substrate guard-ring isolation respected

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Asymmetric matched placement | Mirror about the symmetry axis (keeping identical gate orientation); equalise neighbour context |
| Input pair near aggressor | Re-place away from switching nets; add double guard ring and shielding |

### Output Required
- Placed layout with symmetry honoured

---

## Stage: analog_routing

### Domain Rules
1. Route matched/differential nets with equal length, equal via counts, identical metal layers, and symmetric neighbouring metal context so parasitic $\Delta R$ and $\Delta C$ stay within budget (typically $< 1\text{--}2\%$ or the mismatch budget); shield sensitive and bias lines with grounded guard traces.
2. Width-size power/bias routing for EM and IR; keep bias lines low-impedance and Kelvin-sense reference/feedback nodes directly at the load or mirror source. Give loop-filter caps and charge-pump sources a wide, short return to one ground tie point (a few Ω; meet any `return_r_max_ohm` from circuit-design): a thin, long return tree turns every switching edge into control-voltage ripple.
3. Avoid routing aggressors over victims; insert shielding or spacing where coupling matters.
4. Keep antenna ratios within PDK limits as you route (defer diode insertion to finishing).

### QoR Metrics to Evaluate
- Matched-net $\Delta R$/$\Delta C$, length, via-count, and layer symmetry quantified
- Sensitive nets shielded; bias lines wide/low-Z
- No coupling-critical aggressor-over-victim crossings

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Matched nets length/R/C-mismatched | Add matched detours; equalise via count and symmetric metal layers/neighbours |
| Coupling onto a high-Z node | Re-route with spacing; add a grounded shield trace |

### Output Required
- Routed layout (matched, shielded sensitive nets)

---

## Stage: layout_finishing

### Domain Rules
1. Insert metal fill to meet density windows without violating sensitive-net spacing; exclude fill over matched/high-Z nodes where it perturbs matching.
2. Add antenna diodes where antenna ratios exceed PDK limits.
3. Add dummy fill and complete well/substrate taps; finalise seal-ring / IO context if at block top.
4. Re-confirm matching is not disturbed by fill/dummies.
5. Hard macro whose spec defers fill to chip level: do not add block fill; place fill-exclude /
   blockage markers over matched and high-Z nets so chip-level fill stays off them, and record
   the measured density (PV sets `density_disposition: waived_to_chip_fill`).

### QoR Metrics to Evaluate
- Density within the PDK window
- Antenna ratios within limits
- Matching unperturbed by fill

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Fill perturbs matching | Add fill-exclude over matched/high-Z nets |
| Density below window | Add dummy fill in non-critical regions |

### Output Required
- Finished layout (fill, diodes, taps)

---

## Stage: layout_check

### Sign-off Pass Criteria (all must pass before hand-off to physical-verification)
| Check | Criterion |
|-------|-----------|
| Pre-DRC geometry | clean (no obvious spacing/width/density flags) |
| Matching/symmetry | matched arrays common-centroid + identical orientation + perimeter dummies + LDE spacing matched + symmetric routing ($\Delta R/\Delta C$ within budget) |
| Shielding | sensitive/bias nets shielded; substrate guard rings Kelvin-tied |
| Antenna | ratios within PDK limits |
| Density | within the PDK window (hard macro with chip-level fill: exclude markers placed, density recorded) |
| Substrate | one region / isolated well per `constraints.ground_domains` entry |

### Domain Rules
1. Run only an in-tool geometry pre-check (Magic/KLayout quick DRC) and resolve obvious violations. Sign-off DRC, LVS and PEX are never run here: the pipeline dispatches the physical-verification and parasitic-extraction orchestrators for them.
1a. Before hand-off, check that the layout's top-level pin list equals the `.SUBCKT` pin list of `circuit.lvs_netlist` (including trim/test pins); a missing pin is fixed here, not dropped from the CDL.
2. Confirm matching, symmetry, shielding, density, and antenna readiness against the QoR gates. Fill `matching_sigma_pct` and `density_pct`, and list per matched group: centroid symmetry, orientation parity, dummy coverage, LDE (`sa`/`sb`/well-edge) parity, $\Delta R/\Delta C$ routing symmetry, guard rings, and shields; a null metric needs a reason in `notes`.
2a. Make every change in the database named in `layout.database`. With `oa`, edit the OA cellview and re-stream the GDS from it after each change; never patch the streamed GDS with a script. Record `layout.gds` and `layout.oa_cell` (the cell it was streamed from) together, so the GDS and its source cell never diverge.
3. Hand off the GDS + device-matching report to physical-verification (DRC/LVS) and extraction. The LVS source is circuit-design's deck-aware LVS/CDL export (`circuit.lvs_netlist`), unmodified; never rewrite device names, R/C cards, bulk nets, or values (in particular never take C values from the layout's own extraction — that makes LVS circular).

### Failure Escalation
- Geometry/spacing fail → analog_routing (×3)
- Placement asymmetry fail → analog_placement (×3)
- Loop exceeds cap → escalate to the user

### Output Required
- GDS / layout database
- Device-matching report
- Pre-DRC summary + layout-sensitivity notes for extraction

---

## Constraint Validation

See [`plugins/meta/skills/analog-pipeline-orchestration/SKILL.md`](../../../meta/skills/analog-pipeline-orchestration/SKILL.md) §Constraints Schema for the authoritative schema and stage-entry validation rule.

**Required at entry (`layout_floorplan`) — hard-fail if missing:**
- `design_state.circuit.netlist` (or `schematic_ref`) — the design to lay out
- `constraints.pdk` — for layers, design rules, and device generators

**Optional (schema defaults apply when absent):**
- `constraints.area_um2` — area gating skipped (with a note) when absent
- `constraints.ground_domains` — when absent, assume one `shared` substrate; if the netlist has
  more than one ground pin, raise a `constraint_gap` instead of merging them

Skip constraint validation entirely when invoked in fix-request-servicing mode (a
`fix_request.id` was passed in the prompt).

---

## Memory

### Run state and experience record (written by `stage-done`)
Every `stage-done --domain layout` call writes `<MEM>/layout/run_state.md` and upserts this run's
single line in `<MEM>/layout/experiences.jsonl` (keyed by a `run_id` it allocates on the
first stage of the pipeline session). Do not write either file by hand. Pass measured
`key_metrics` with `--metrics` on the stage that produced them (`matching_sigma_pct`, `density_pct`, `area_um2`); `signoff_achieved`
becomes `true` only when the sign-off stage is recorded with `--decision proceed`.

### Optional: claude-mem index
If `mcp__plugin_ecc_memory__add_observations` is available, emit each applied fix as an
observation to entity `analog-design-layout-fixes` after the `stage-done` call.
Skip silently if absent — the JSONL file is the canonical record.
