---
name: physical-verification
description: >
  Run DRC, LVS, antenna/ERC, and density/DFM checks on an analog layout and sign off a
  physically-clean GDS. Use when verifying a custom layout against the foundry rule deck and
  the source netlist, or re-validating after a custom-layout fix_request was serviced. Opens
  fix_requests routed to custom-layout on DRC/LVS failures.
version: 1.2.0
author: hdl-tools
license: MIT
allowed-tools: Read, Write, Bash
---

# Skill: Physical Verification

## Invocation

- **If invoked by a user** presenting a physical-verification task: immediately spawn the
  `analog-chip-design-agents:physical-verification-orchestrator` agent and pass the full user
  request and any available context. Do not execute stages directly.
- **If invoked by the `physical-verification-orchestrator` mid-flow** (including re-validation):
  do not spawn a new agent. Treat this file as read-only — return the requested stage rules,
  sign-off criteria, or loop-back guidance.

Spawning the orchestrator from within an active orchestrator run causes recursive delegation
and must never happen.

## Pre-run Context

Before executing or advising on **any** stage, read the following if they exist:

1. `<MEM>/physical-verification/knowledge.md` — known DRC waiver patterns, LVS debug recipes,
   antenna fixes, PDK deck quirks. Incorporate its guidance into every check.
2. `<MEM>/physical-verification/run_state.md` — current run identity for resume-after-interruption.

## Purpose

Verify a custom layout against the foundry rule deck and the source netlist: DRC, LVS,
antenna/ERC, and density/DFM, ending in a physically-clean sign-off. Five stages with explicit
QoR gates. On a DRC or LVS failure the layout cannot self-resolve, this domain opens a
`fix_request` routed by the analog-pipeline-orchestrator to custom-layout.

---

## Supported EDA Tools

### Open-Source
- **Magic** (`magic`) — DRC and device extraction for LVS
- **Netgen** (`netgen`) — LVS (layout-vs-schematic netlist comparison)
- **KLayout** (`klayout`) — DRC / LVS decks (sky130/gf180mcu/ihp-sg13g2; predictive freepdk45/asap7, the latter with multi-patterning/coloring rules), antenna checks

### Proprietary (detect-only — never installed)
- **Siemens Calibre nmDRC / nmLVS** (`calibre`) — industry DRC/LVS sign-off
- **Synopsys IC Validator (ICV)** (`icv`)
- **Cadence Pegasus / Assura** (`pegasus`)
- **Silvaco Guardian** — DRC/LVS/ERC

### Headless sign-off decks (Calibre and similar, batch only)
1. Write a thin rule file (e.g. TVF or SVRF) per check that sets the layout/source paths and
   top cell, then includes the site's recipe/deck unchanged; never copy or edit deck rules.
2. Run hierarchically (`calibre -drc -hier`, `calibre -lvs -hier`); write a results DB and a
   summary per run under the run directory.
3. Set every deck variable/switch the deck documents as gating a check. Common traps: density
   checks that run only when a density switch is set; text- or net-name based checks that need
   variables; LVS ERC (path checks) that fail every rule unless the power and ground net names
   are declared. Unset, these are silently skipped or fail wholesale.
4. Before trusting a result, read the summary's executed-rulecheck count per check group; a
   group that executed 0 rulechecks is a setup error (`tool_error`), not a pass.
5. Record the wrapper, the switches set, and the executed-rulecheck counts in the PV report.

---

## Stage: drc

### Domain Rules
1. Run the foundry DRC deck (Magic + KLayout, or the proprietary deck via the headless rules above) for the target `constraints.pdk`; resolve every violation to 0 unwaived.
2. Fix spacing/width/enclosure now; defer density/antenna-adjacent rules to their dedicated stages.
3. Document any intentional waiver with a foundry-acceptable justification; an undocumented waiver is a failure. A waiver the user approved stays approved on re-runs while the same rule fails with an equal or smaller count; ask again only when the count grows or a new rule fails.
4. A DRC failure the layout cannot self-resolve opens a `fix_request` to custom-layout (`failure_class: drc_lvs`).

### QoR Metrics to Evaluate
- `drc_violations` = 0 (unwaived)
- All waivers documented

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Spacing/width violation | fix_request → custom-layout (re-route/re-space) |
| Enclosure/via rule | fix_request → custom-layout (fix the via stack) |

### Output Required
- DRC report (clean or with documented waivers)

---

## Stage: lvs

### Domain Rules
1. Extract the layout devices (Magic, or the proprietary deck) and compare against circuit-design's deck-aware LVS/CDL export `design_state.circuit.lvs_netlist` (else `circuit.netlist`) (Netgen or the deck's LVS); devices **and** nets must match.
1a. Before LVS, compare the CDL `.SUBCKT` port list with the layout top-cell pins; any difference is a `connectivity` fix_request (missing layout pin → custom-layout, missing CDL pin → circuit-design). Device-name mismatches against the deck are a circuit-design fix_request (`pdk.lvs_device_map`).
1b. Never write, regenerate or "fix up" the LVS source netlist: device-name, card-format or hierarchy mismatches against the deck are a circuit-design fix_request (`pdk.lvs_device_map`, flat/hierarchical CDL). A verifier-made source makes LVS check the verifier against itself.
2. Resolve shorts, opens, and device-parameter mismatches; a net mismatch is a `connectivity` fault, a device mismatch a `drc_lvs` fault.
3. Confirm bulk/well connectivity matches the schematic intent and `constraints.ground_domains`: a substrate/ground-net conflict (two ground nets merged through one substrate) is a `connectivity` fix_request to custom-layout (substrate cut or isolated well per the domain's `isolation`).
4. Never edit the LVS source (device names, R/C cards, bulk nets, values) to make LVS pass; a result on a rewritten source is not evidence. If the source is not readable by the deck, open a fix_request to circuit-design for its LVS export.
5. **Sign-off LVS hygiene (common silicon traps):**
   - **No silent virtual connections:** disable `VIRTUAL CONNECT` (`VIRTUAL CONNECT COLON NO` / `VIRTUAL CONNECT NAME` off) at sign-off so disconnected power/ground/signal shapes are never masked by matching text labels (waive only for documented chip-level power-mesh pins).
   - **Multi-finger `nf` vs multiplier `m`:** verify that parallel/series device reduction does not hide a difference between `m` separate single-finger devices and one `nf`-finger device (`W_total = m * nf * W_finger`), because gate resistance $R_g$, diffusion parasitics, and LDE (`sa`/`sb`) differ sharply even when total $W$ matches.
   - **Parameter tolerances:** record the deck's W/L/R/C comparison tolerances and tighten them where matched analog components require exact geometry parity.
6. An LVS failure the layout cannot self-resolve opens a `fix_request` to custom-layout.

### QoR Metrics to Evaluate
- `lvs_errors` = 0 (devices + nets matched, with `VIRTUAL CONNECT` off)
- Bulk/well connectivity and `m`/`nf` device geometry match schematic

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Net short/open | fix_request → custom-layout (`connectivity`) |
| Device parameter or `m`/`nf` mismatch | fix_request → custom-layout (`drc_lvs`) |
| Open masked by `VIRTUAL CONNECT` | Disable virtual connect; fix physical routing in custom-layout (`connectivity`) |
| Substrate conflict between ground pins | fix_request → custom-layout (`connectivity`; partition per `constraints.ground_domains`) |
| Source cards/device names unreadable by the deck | fix_request → circuit-design (LVS export) |

### Output Required
- LVS report (device + net match status, virtual-connect setting, parameter tolerances)

---

## Stage: antenna_erc

### Domain Rules
1. Run antenna checks; confirm gate antenna ratios are within PDK limits (diodes are added in custom-layout finishing).
2. Run geometric ERC: floating gates, missing taps, unintended high-impedance gate nets. Declare the power/ground net names (all `constraints.ground_domains` nets included) to the deck first.
3. Route any residual antenna/ERC fixes back to custom-layout.

### QoR Metrics to Evaluate
- `antenna_violations` = 0
- ERC clean (no floating gates / missing taps)

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Antenna ratio exceeded | fix_request → custom-layout (add diode / jog metal) |
| Floating gate | fix_request → custom-layout (tie / add tap) |

### Output Required
- Antenna + ERC report

---

## Stage: density_dfm

### Domain Rules
1. Verify metal/poly density within the PDK window (per layer, per window); flag under/over-filled regions.
2. Run available DFM / recommended-rule checks; report (do not necessarily block) recommended-rule hits.
3. Route density fixes to custom-layout finishing (fill add/remove). A density rulecheck reported NOT EXECUTED is not a pass: set the deck's density switch and re-run. Record measured per-layer `physical_verification.density_pct` with `min_rule_pct` (and `max_rule_pct`); `stage-done` refuses `pv_signoff` with `density_disposition: pass` without them.
4. Set `physical_verification.density_disposition`: `pass` when in window; `waived_to_chip_fill` when the spec says the block is a hard macro filled at chip level (normal for macros: record the per-layer numbers, open no fix_request, and confirm fill-exclude markers cover matched/high-Z nets); otherwise `fail` and open a fix_request.

### QoR Metrics to Evaluate
- Density within the PDK window for every layer (numbers recorded even when waived to chip fill)
- `density_disposition` set
- DFM recommended-rule hits reported

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Density below window | fix_request → custom-layout (add dummy fill) |
| Density above window | fix_request → custom-layout (thin fill near the net) |

### Output Required
- Density / DFM report

---

## Stage: pv_signoff

### Sign-off Pass Criteria (all must pass)
| Check | Criterion |
|-------|-----------|
| DRC | `drc_violations` = 0 (unwaived) |
| LVS | `lvs_errors` = 0 (devices + nets matched) |
| Antenna | `antenna_violations` = 0 |
| ERC | clean (no floating gates / missing taps) |
| Density | within the PDK window, or `density_disposition: waived_to_chip_fill` (hard macro) |
| LVS source | `circuit.lvs_netlist`, unmodified |

### Domain Rules
1. Confirm DRC, LVS, antenna, ERC, and density all pass (or carry only documented waivers).
2. Mark the layout physically clean and hand off to extraction.
3. Report each serviced `fix_request` re-validation as PASS or FAIL with the measured value and the wrap-tool `summary_json` it came from; never set the entry's status yourself (the analog-pipeline-orchestrator moves `fixed → verified`).

### Failure Escalation
- DRC fail → `fix_request` (`failure_class: drc_lvs`) → custom-layout
- LVS net mismatch → `fix_request` (`failure_class: connectivity`) → custom-layout
- LVS device mismatch → `fix_request` (`failure_class: drc_lvs`) → custom-layout

### Output Required
- PV sign-off report (DRC, LVS, antenna, ERC, density)
- `fix_request` entries for any unresolved violations

---

## Chip scope (full-chip DRC/ERC)

The stages above sign off one block. A block-clean layout is not a chip-clean layout: abutment
and top-level routing between blocks, the IO/ESD ring, the seal ring, chip fill and every
supply-domain crossing exist only in the assembled top. ams-integration runs these rules at its
`chip_drc_erc` stage on the assembled top GDS, with the same wrappers, `wrap-tool` profiles and
deck-setup rules as above (switches set, executed-rulecheck counts read, 0 executed = `tool_error`).

### Domain Rules
1. Use the PDK's full-chip deck with the chip top cell, not a block or macro deck. Turn on the
   switches the deck documents for chip-only checks (seal ring, pad/bond, die corner, chip density).
2. **Full-chip DRC.** Run the whole deck on the chip: inter-block spacing and abutment,
   top-level routing over and between blocks, IO ring and pad rules, seal ring, and density after
   chip fill. Run it flat, or hierarchically with context, so block boundaries are checked.
   Never carry a block's clean DRC across its boundary.
3. **Close the block density waivers.** Every block whose `physical_verification.density_disposition`
   is `waived_to_chip_fill` must be in window on the filled chip, with its fill-exclude markers
   still covering its matched / high-Z nets. A density waiver never reaches tape-out.
4. **Full-chip ERC.** Declare every supply and ground net of every power domain (from the power
   intent and `constraints.ground_domains`), then check:
   - floating wells, substrate regions and gates; every well and substrate tie on the net its
     domain intends;
   - gates driven from another power domain without the level shifter or isolation the power
     intent requires;
   - overvoltage: a device whose terminals can see more than its rating (a thin-oxide device on an
     I/O or high-voltage net);
   - ESD paths: every pad has a discharge path to every supply and ground through its clamp, with
     the deck's path-resistance limits where it has them;
   - supply-to-supply shorts, unintended merged domains, and floating top-level pins;
   - antenna on top-level routing.
5. Waivers: only ones the PDK or the SPEC allows, each listed with its rule, location and reason.
   An undocumented waiver is a violation.

### QoR Metrics to Evaluate
- `chip_drc_violations` = 0 (unwaived), with executed-rulecheck counts recorded per group
- `chip_erc_violations` = 0 (unwaived); `chip_antenna_violations` = 0
- `chip_density_pass`: every layer in window after fill, including blocks waived to chip fill

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Spacing / short at a block boundary or in top routing | fix_request (`drc_lvs`, `fix_class: hygiene`) → custom-layout |
| Block waived to chip fill is out of window after fill | fix_request (`drc_lvs`, `hygiene`) → custom-layout (fill / exclude markers) |
| Cross-domain gate without level shifter / isolation | Loop back → `top_assembly` (power-intent rework) |
| Pad with no ESD path to a supply | Loop back → `top_assembly` (IO/ESD ring) |
| Thin-oxide device on an over-rated net | fix_request (`spec_violation`) → circuit-design (device choice) |
| Well / substrate tied to the wrong domain | fix_request (`connectivity`) → custom-layout |

### Output Required
- Full-chip DRC and ERC reports (deck, switches, executed-rulecheck counts, violations, waivers)
- Chip density report, with every `waived_to_chip_fill` block closed

---

## Constraint Validation

See [`plugins/meta/skills/analog-pipeline-orchestration/SKILL.md`](../../../meta/skills/analog-pipeline-orchestration/SKILL.md) §Constraints Schema for the authoritative schema and stage-entry validation rule.

**Required at entry (`drc`) — hard-fail if missing:**
- `design_state.layout.gds` — the layout to verify
- `constraints.pdk` — for the rule/extraction decks
- `design_state.circuit.lvs_netlist` (else `circuit.netlist`) — the LVS reference (required at `lvs`)

**Optional:**
- `constraints.ground_domains` — ground/substrate intent for LVS and ERC; absent means one shared substrate

Skip constraint validation entirely when invoked in re-validation / fix-request-servicing mode
(a `fix_request.id` was passed in the prompt).

---

## Memory

### Run state and experience record (written by `stage-done`)
Every `stage-done --domain physical-verification` call writes `<MEM>/physical-verification/run_state.md` and upserts this run's
single line in `<MEM>/physical-verification/experiences.jsonl` (keyed by a `run_id` it allocates on the
first stage of the pipeline session). Do not write either file by hand. Pass measured
`key_metrics` with `--metrics` on the stage that produced them (`drc_violations`, `lvs_errors`, `antenna_violations`); `signoff_achieved`
becomes `true` only when the sign-off stage is recorded with `--decision proceed`.

### Optional: claude-mem index
If `mcp__plugin_ecc_memory__add_observations` is available, emit each DRC/LVS fix as an
observation to entity `analog-design-physical-verification-fixes` after writing to
`experiences.jsonl`. Skip silently if absent — the JSONL file is the canonical record.
