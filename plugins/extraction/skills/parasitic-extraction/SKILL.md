---
name: parasitic-extraction
description: >
  Run RC and coupling extraction on the verified layout and build a back-annotated post-layout
  netlist for sign-off simulation. Use when extracting parasitics from a physically-clean GDS,
  building the PEX netlist for post-layout sign-off, or estimating parasitic degradation
  (advisory) for post-layout sign-off.
version: 1.2.0
author: hdl-tools
license: MIT
allowed-tools: Read, Write, Bash
---

# Skill: Parasitic Extraction

## Invocation

- **If invoked by a user** presenting an extraction task: immediately spawn the
  `analog-chip-design-agents:parasitic-extraction-orchestrator` agent and pass the full user
  request and any available context. Do not execute stages directly.
- **If invoked by the `parasitic-extraction-orchestrator` mid-flow**: do not spawn a new agent.
  Treat this file as read-only — return the requested stage rules, sign-off criteria, or
  loop-back guidance.

Spawning the orchestrator from within an active orchestrator run causes recursive delegation
and must never happen.

## Pre-run Context

Before executing or advising on **any** stage, read the following if they exist:

1. `<MEM>/extraction/knowledge.md` — known extraction-deck settings, coupling-net recipes,
   back-annotation pitfalls, PDK extraction quirks. Incorporate its guidance into every run.
2. `<MEM>/extraction/run_state.md` — current run identity for resume-after-interruption.

## Purpose

Extract R, C, and coupling parasitics from a physically-clean layout and build a
back-annotated post-layout netlist for sign-off simulation. Five stages with explicit QoR
gates. Extraction is the bridge between a clean GDS and post-layout sign-off; it gates on the
`pex_signoff` checkpoint. Degradation estimates are **advisory** (`pex.degradation`): extraction
never opens a `spec_violation` fix_request; post-layout sign-off judges the spec.

---

## Supported EDA Tools

### Open-Source
- **Magic** (`magic`) — `ext` / `ext2spice` RC extraction
- **KLayout** (`klayout`) — PEX (R + limited C) decks
- **FastCap / FastHenry** (`fastcap`, `fasthenry`) — field-solver capacitance/inductance for critical nets

### Proprietary (detect-only — never installed)
- **Synopsys StarRC** (`starrc`) — sign-off RC extraction
- **Cadence Quantus QRC** (`quantus`)
- **Siemens Calibre xRC / xACT** (`calibre`)
- **Silvaco Clever** — 3-D field-solver extraction

---

## Stage: extraction_setup

### Domain Rules
1. Configure the extraction deck for the target `constraints.pdk` and the required extraction type (R-only, RC, or RC+coupling) based on the block's sensitivity.
2. Define the RC corners to extract and the nets requiring coupling extraction (high-Z, matched, clock). The RC corners are every one that `constraints.corners.rc` names; where the SPEC gave none, the default pairing in [§Default sign-off corner set and Monte Carlo policy](../../../meta/skills/analog-pipeline-orchestration/SKILL.md) needs `typical`, `cworst`, `rcworst`, `cbest` and `rcbest`. Map each to the PDK's own deck name; a corner the PDK has no deck for is listed in `pex.rc_corners_missing`, not silently dropped.
3. Confirm the input GDS passed physical-verification (`design_state.physical_verification.signoff`) before extracting.
4. Select the extractor from the decks the PDK actually ships (a PDK may ship a StarRC or Calibre xRC deck and no Quantus deck, or the reverse); record the choice and the deck path. Do not assume the tool named first in this skill.

### QoR Metrics to Evaluate
- Extraction deck matches the PDK + requested type
- Coupling-net list covers sensitive/matched/clock nets

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Deck/PDK mismatch | Re-select the deck for `constraints.pdk` |
| Missing coupling nets | Add high-Z / matched / clock nets to the coupling list |

### Output Required
- Extraction configuration (deck, RC corners, coupling-net list)

---

## Stage: rc_extraction

### Domain Rules
1. Run RC extraction (Magic `ext2spice` / KLayout PEX); capture per-net R and ground C across the layout.
2. Verify extraction coverage — every routed net is extracted; flag unextracted or shorted nets.
3. Sanity-check `r_count` / `c_count` against layout complexity; an implausibly low count signals an extraction-deck error.

### QoR Metrics to Evaluate
- Extraction coverage = 100% of routed nets
- `r_count` / `c_count` plausible vs layout complexity
- R/C accuracy vs golden (where a reference exists)

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Net not extracted | Fix the extraction deck / layer map; re-run |
| Implausibly low R/C count | extraction_setup (deck error) (×2) |

### Output Required
- RC-extracted data (per-net R, ground C)

---

## Stage: coupling_extraction

### Domain Rules
1. Extract coupling capacitance for the sensitive/matched/clock nets in the coupling list; use FastCap field-solving for critical high-Z nodes where deck C is insufficient.
2. **RLCK & substrate coupling:** for RF/mmWave, high-speed clocks, or high-$di/dt$ supply/return paths where trace inductance or magnetic coupling matters, extract self and mutual inductance (RLCK via FastHenry, StarRC/Quantus inductance, or EM solver) rather than RC-only. Where noisy digital/switching circuits share a substrate with sensitive analog nodes, enable substrate-resistance network extraction (or explicitly document the substrate-coupling omission).
3. Confirm coupling completeness — every listed net has its dominant aggressors captured.
4. Report the worst coupling pairs for the post-layout sign-off and for layout feedback.

### QoR Metrics to Evaluate
- Coupling completeness for every listed net (C, plus RLCK / substrate R where applicable)
- `coupling_caps` captured for dominant aggressor/victim pairs

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Missing coupling on a high-Z net | Field-solve (FastCap) that net; add to the deck |
| Inductance ignored on high-speed / RF / power return | Extract RLCK (FastHenry / EM solver) and merge into the PEX netlist |
| Coupling looks large vs specs | Record in `pex.degradation` (advisory); post-layout sign-off decides |

### Output Required
- Coupling report (aggressor/victim pairs, `coupling_caps`, RLCK/substrate coverage)

---

## Stage: netlist_back_annotation

### Domain Rules
1. Build the back-annotated PEX netlist (extracted R/C merged onto the LVS-matched devices) targeting the post-layout simulator.
2. **LDE back-annotation verification:** confirm that extracted transistor instances carry layout-extracted Layout-Dependent Effect parameters (`sa`, `sb`, `sd` for LOD; `sca`, `scb`, `scc` for WPE; plus `nf`, `as`/`ad`, `ps`/`pd`) whenever the PDK model supports them — an extracted netlist that drops LDE parameters back to schematic defaults misses real systematic $V_{\text{th}}$/mobility shifts on matched pairs.
3. Preserve device/net names so post-layout results map back to the schematic and the `.measure` testbench.
4. Confirm the PEX netlist size/runtime is tractable; reduce/lump non-critical parasitics if the netlist is too large.
5. Sign-off extractors (StarRC, Calibre xRC) usually start from the LVS connectivity database: run the LVS/extraction-setup step the PDK recipe provides, then the extractor, then emit the netlist in the post-layout simulator's syntax (`pex.netlist_format`). If the extractor cannot write that syntax directly, use the converter the simulator or the site recipe provides; do not hand-translate.
6. Sanitise names the target simulator rejects (characters such as `/ : # [ ] .` or a leading digit in extractor-generated instance names, e.g. coupling-capacitor instances) with a scripted, reversible rename; write the map to `pex.name_map`. Rename instances only, never the pin/net names the testbench probes.
7. Reference the extracted netlist from the testbench with the simulator's include mechanism; do not paste it inline.
8. Smoke-test the netlist with one short simulation (parse + operating point) before `pex_signoff`.
9. Report back-annotation coverage = signal nets with parasitics / signal nets in the LVS netlist, as `pex.annotation_coverage_pct` with the missing nets listed. Never hand-edit SPEF/DSPF (including its NAME_MAP) to make it load; regenerate it from the extractor.
10. Find the site flow generically: ask the infrastructure stage / site recipe for the PDK's LVS-to-extraction runset and the extractor wrapper; if none exists, escalate (`constraint_gap`) instead of improvising one.

### QoR Metrics to Evaluate
- PEX netlist assembles and name-maps to the schematic
- LDE parameters (`sa`/`sb`/`sca`/`scb`/`scc`) verified present on extracted MOSFET instances (when supported by PDK)
- Netlist size/runtime within budget
- Netlist parses in the target simulator (smoke run passes)

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Names don't map to testbench | Preserve LVS net names; re-annotate |
| Extracted FETs missing LDE (`sa`/`sb`/WPE) | Enable LDE/LOD/WPE property extraction in the LVS/PEX deck |
| Netlist too large to simulate | Lump non-critical R/C; keep coupling on sensitive nets |
| Simulator rejects extractor instance names | Scripted reversible rename (`pex.name_map`); re-run the smoke test |
| Extractor cannot write the simulator's syntax | Use the simulator's / site recipe's converter; record `netlist_format` |

### Output Required
- Back-annotated PEX netlist + back-annotation map (including LDE coverage status)

---

## Stage: pex_signoff

### Sign-off Pass Criteria (all must pass)
| Check | Criterion |
|-------|-----------|
| Coverage | 100% of routed nets extracted and 100% of signal nets back-annotated (`pex.annotation_coverage_pct`); below 100% fails sign-off |
| LDE back-annotation | layout-extracted LOD/WPE parameters (`sa`/`sb`/`sca`/`scb`/`scc`) preserved on matched/active FETs where PDK supports them |
| R/C accuracy | within tolerance vs golden (where available) |
| Coupling | complete for every listed sensitive net (RLCK/substrate included where required) |
| Netlist | assembles, name-maps, simulatable within budget |
| RC corners | one netlist per required RC corner in `pex.netlists_by_rc` (`typical` also in `pex.netlist`); any the PDK cannot extract listed in `pex.rc_corners_missing` |

### Domain Rules
1. Confirm coverage, accuracy, coupling completeness, and a tractable PEX netlist.
2. Honour the `pex_signoff` checkpoint when configured (human approval before post-layout sign-off).
3. Hand the PEX netlist + back-annotation map to post-layout-signoff. Any degradation estimate (quick extracted-vs-schematic comparison) goes into `pex.degradation` with `advisory: true` and the worst nodes; it never sets `failure_class: spec_violation` and never opens a fix_request.

### Failure Escalation
- Extraction error → extraction_setup (×2)
- Large parasitic degradation → record `pex.degradation` (advisory); post-layout-signoff is the spec judge

### Output Required
- Extracted (PEX) netlist
- Parasitic / coupling report
- Back-annotation map
- Advisory degradation record (`pex.degradation`), when estimated

---

## Constraint Validation

See [`plugins/meta/skills/analog-pipeline-orchestration/SKILL.md`](../../../meta/skills/analog-pipeline-orchestration/SKILL.md) §Constraints Schema for the authoritative schema and stage-entry validation rule.

**Required at entry (`extraction_setup`) — hard-fail if missing:**
- `design_state.layout.gds` — the layout to extract
- `constraints.pdk` — for the extraction deck
- `design_state.physical_verification.signoff` true — extract only a physically-clean layout

Skip constraint validation entirely when invoked in fix-request-servicing mode.

---

## Memory

### Run state and experience record (written by `stage-done`)
Every `stage-done --domain extraction` call writes `<MEM>/extraction/run_state.md` and upserts this run's
single line in `<MEM>/extraction/experiences.jsonl` (keyed by a `run_id` it allocates on the
first stage of the pipeline session). Do not write either file by hand. Pass measured
`key_metrics` with `--metrics` on the stage that produced them (`r_count`, `c_count`, `coupling_caps`); `signoff_achieved`
becomes `true` only when the sign-off stage is recorded with `--decision proceed`.

### Optional: claude-mem index
If `mcp__plugin_ecc_memory__add_observations` is available, emit each extraction-deck fix as an
observation to entity `analog-design-extraction-fixes` after the `stage-done` call.
Skip silently if absent — the JSONL file is the canonical record.
