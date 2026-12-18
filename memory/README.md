# Agent Memory System

This directory is the **version-controlled seed** for persistent, file-based memory used by the
analog/mixed-signal + RF design orchestrators. Live memory does **not** live here at runtime — it
lives in a central, machine-level root so any working directory shares the same accumulated
knowledge. Agents read memory at session start, write a run-state file before the first stage, and
upsert an experience record after each stage completes — no external infrastructure required.

## Where Memory Lives (Resolution)

The active memory root is resolved by
[`plugins/infrastructure/skills/analog-memory-keeper/memory_root.py`](../plugins/infrastructure/skills/analog-memory-keeper/memory_root.py)
— the single source of truth that orchestrators, `distill.py`, and `tools/qor_trends.py` all use —
in this priority order:

1. an explicit `--memory-root PATH` / `--memory-dir PATH` argument (scripts)
2. the `$CHIP_DESIGN_MEMORY_ROOT` environment variable
3. the central default `${XDG_DATA_HOME:-$HOME/.local/share}/chip-design-agents/analog/memory`
   (Windows: `%LOCALAPPDATA%\chip-design-agents\analog\memory`)

This in-repo tree is never used as a live root (an unwritable root is an error, not a fallback),
and agents never read a workspace `memory/` directory, which may belong to another suite.

On first resolution the central root is created and each `<domain>/knowledge.md` here is copied
in **if absent** (accumulated data is never overwritten; runtime `experiences.jsonl`/`run_state.md`
are never seeded). The analog and digital flavors use separate subdirs (`.../analog/` vs
`.../digital/`) so same-named domains never collide.

```bash
# Where does my data actually live?
python3 plugins/infrastructure/skills/analog-memory-keeper/memory_root.py
# Seed the central root + migrate any repo-local runtime data, then report:
python3 plugins/infrastructure/skills/analog-memory-keeper/memory_root.py --init
```

**Per-project scoping (opt-out of the central store):** `export CHIP_DESIGN_MEMORY_ROOT="$PWD/memory"`
or pass `--memory-root ./memory` to the scripts. Throughout this document, `<MEM>` denotes the
resolved root; orchestrators use the resolved absolute path, not the literal `memory/` directory.

## Two-Tier Design

### Tier 1 — `experiences.jsonl`
JSONL with per-stage upsert/overwrite by `run_id`. One record per orchestrator run, updated
as stages complete. Machine-parseable; grows over time; never edited manually.

### Tier 2 — `knowledge.md`
Human- and agent-readable distilled summary: known failure patterns, successful tool flags,
PDK/device quirks. Seeded here and periodically updated by the `analog-memory-keeper` skill
(`/analog-design-infrastructure:analog-memory-keeper --domain <domain>`) as records accumulate.

## Experience Record Schema

```json
{
  "run_id": "<domain>_<YYYYMMDD>_<HHMMSS>_<6 hex>",
  "timestamp": "<ISO-8601>",
  "domain": "<domain>",
  "design_name": "<from state>",
  "pdk": "<from state if known, else null>",
  "tool_used": "<primary tool>",
  "stages_completed": ["<stage>", "..."],
  "loop_backs": {"<stage>": "<count>"},
  "key_metrics": { "<domain-specific fields — see distill.py METRIC_FIELDS>" },
  "issues_encountered": ["<description>", "..."],
  "fixes_applied": ["<description>", "..."],
  "signoff_achieved": true,
  "notes": "<free-text observations>"
}
```

## Domains and key_metrics Fields

Each orchestrator passes its memory domain to `stage-done --domain`. Two seed folders here are
stored under an `analog-` prefix in the central root (`memory_root.DOMAIN_DIRS`) so they never
collide with the digital suite's domains of the same name; `memory_root.py --init` renames any
legacy unprefixed folder. The `key_metrics` fields are the ones `distill.py` (`METRIC_FIELDS`)
summarises.

| Domain (`<MEM>/<domain>/`) | Seed folder here | Orchestrator | key_metrics fields |
|---|---|---|---|
| `analog-architecture` | `architecture/` | analog-architecture-orchestrator | `noise_budget_nv`, `power_budget_mw`, `area_estimate_um2` |
| `modeling` | `modeling/` | behavioral-modeling-orchestrator | `model_error_pct`, `sim_speedup_x`, `rnm_coverage_pct` |
| `circuit` | `circuit/` | circuit-design-orchestrator | `dc_gain_db`, `phase_margin_deg`, `gbw_hz`, `power_mw`, `erc_errors` |
| `sim` | `sim/` | circuit-simulation-orchestrator | `worst_pm_deg`, `worst_gain_db`, `mc_yield_sigma`, `failing_corners`, `convergence_failures` |
| `ams-verification` | `ams-verification/` | ams-verification-orchestrator | `functional_coverage_pct`, `rnm_mismatch_count`, `regression_failures` |
| `layout` | `layout/` | custom-layout-orchestrator | `matching_sigma_pct`, `density_pct`, `area_um2` |
| `physical-verification` | `physical-verification/` | physical-verification-orchestrator | `drc_violations`, `lvs_errors`, `antenna_violations` |
| `extraction` | `extraction/` | parasitic-extraction-orchestrator | `r_count`, `c_count`, `coupling_caps` |
| `post-layout` | `post-layout/` | post-layout-signoff-orchestrator | `worst_pm_deg`, `spec_degradation_pct`, `failing_corners` |
| `reliability` | `reliability/` | reliability-orchestrator | `em_margin_pct`, `ir_drop_pct`, `esd_violations` |
| `characterization` | `characterization/` | characterization-orchestrator | `lib_arcs`, `char_error_pct`, `corners_covered` |
| `rf` | `rf/` | rf-design-orchestrator | `nf_db`, `gain_db`, `iip3_dbm`, `phase_noise_dbc_hz` |
| `em` | `em/` | em-modeling-orchestrator | `q_factor`, `srf_ghz`, `fit_error_pct` |
| `ams-integration` | `ams-integration/` | ams-integration-orchestrator | `top_lvs_errors`, `ams_sim_pass`, `connect_rule_errors` |
| `analog-infrastructure` | `infrastructure/` | analog-infrastructure-orchestrator (opt-in) | `tools_detected`, `tools_missing`, `wrappers_deployed`, `mcp_servers_configured` |
| `meta` | `meta/` | analog-pipeline-orchestrator | `cross_domain_iterations`, `fix_requests_processed`, `fix_requests_abandoned` |

## Directory Layout

```
memory/                       ← seed only; never a live root
├── README.md                 ← this file
├── designs/                  ← per-design metric history (future use)
├── <domain>/knowledge.md     ← one seed per domain above (copied to <MEM> if absent)
└── ...
```

Runtime files (`experiences.jsonl`, `run_state.md`) are written only under `<MEM>`, never here
(`.gitignore` and the npm package exclude them).

### Infrastructure memory (opt-in, environment-keyed)

The `infrastructure` domain is **opt-in**: the analog-infrastructure-orchestrator writes an
`experiences.jsonl` record only when `design_state.pipeline_config.track_infrastructure` is
`true` (or it is invoked with `--track-memory`). Default off — infrastructure state is
environment-specific. When enabled, each record carries an `environment` fingerprint
(`host`, `os`, `os_version`, `arch`) and a `key_metrics.tool_versions` map; records are
environment-keyed.

## Design State

`design_state.json` is the cross-orchestrator shared file in the working directory. Every
orchestrator reads it at session start (after `knowledge.md`) and performs an atomic
read-modify-write at session end. Its authoritative schema (constraints, `fix_requests[]`,
`history[]`, `pipeline_config`, checkpoints, `format_version "1.0"`) is defined in
[`plugins/meta/skills/analog-pipeline-orchestration/SKILL.md`](../plugins/meta/skills/analog-pipeline-orchestration/SKILL.md)
and summarised in [`docs/design_state_schema.md`](../docs/design_state_schema.md).

`stage-done` performs these writes for the agents: it takes a lock on `design_state.json`,
writes a temp file and renames it over the original, and rewrites `experiences.jsonl` under its
own lock, so parallel stages never lose an update.

## How Orchestrators Use This

- **Session start**: read `<MEM>/<domain>/knowledge.md` and `run_state.md` before stage 1.
- **Per stage**: call `stage-done --domain <domain> ...`. It allocates the `run_id` on the first
  stage of a pipeline session (kept in `design_state.memory_runs`), writes `run_state.md`, and
  upserts this run's single line in `experiences.jsonl` (`signoff_achieved` becomes `true` only
  when a sign-off or final stage proceeds).
- **Periodically**: run the `analog-memory-keeper` skill to distil records into `knowledge.md`.
