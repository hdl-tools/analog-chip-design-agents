# Memory System

Every domain orchestrator reads from and writes to a **two-tier, file-based memory store**.
No external database or service is required. The in-repo [`memory/`](../memory) tree is the
**version-controlled seed**; live memory lives in a **central, machine-level root** so learnings
persist across sessions and are shared by every working directory on the machine — not just the
directory the agent happened to launch from.

This page is the reader's overview. For the exact record schema, per-domain `key_metrics`
fields, and the atomic-write protocol, see [`memory/README.md`](../memory/README.md).

## Memory Root Resolution

The active root is resolved by
[`plugins/infrastructure/skills/analog-memory-keeper/memory_root.py`](../plugins/infrastructure/skills/analog-memory-keeper/memory_root.py)
— the single source of truth shared by orchestrators, `distill.py`, and `tools/qor_trends.py` —
in priority order: (1) an explicit `--memory-root`/`--memory-dir`, (2) `$CHIP_DESIGN_MEMORY_ROOT`,
(3) the central default `${XDG_DATA_HOME:-$HOME/.local/share}/chip-design-agents/analog/memory`
(`analog` and `digital` use separate subdirs). There is no further fallback: if the root cannot be
created the resolver exits non-zero, and agents never substitute a workspace `memory/` directory
(it may belong to the digital suite). On first resolution each `<domain>/knowledge.md` seed is
copied into the central root if absent (accumulated data is never overwritten; runtime files are
never seeded). Print the resolved path with `python3 <skill dir>/memory_root.py` (add `--init` to
seed + migrate), where `<skill dir>` is the installed `analog-memory-keeper` skill directory
(checkout: `plugins/infrastructure/skills/analog-memory-keeper/`). An installed plugin copy has
no seed tree; `install.sh` seeds the central root from the checkout. Below, `<MEM>` denotes the
resolved root. Per-project scoping: `export CHIP_DESIGN_MEMORY_ROOT="$PWD/analog-memory"`.

---

## Two Tiers

| Tier | File | Format | Role |
|------|------|--------|------|
| **Tier 1 — Experience log** | `<MEM>/<domain>/experiences.jsonl` | JSONL, one record per run | Machine-parseable run history. Upserted (overwritten by `run_id`) as each stage completes; grows over time; never hand-edited. |
| **Tier 2 — Distilled knowledge** | `<MEM>/<domain>/knowledge.md` | Markdown | Human- and agent-readable summary of failure patterns, successful tool flags, and PDK/device quirks. Seeded per domain and read by every orchestrator at session start. |

Tier 1 is the **append-only evidence**; Tier 2 is the **curated wisdom** distilled from it.
The two are linked by the `analog-memory-keeper` skill, which periodically folds new patterns from
the JSONL log into `knowledge.md`.

A third helper file, `<MEM>/<domain>/run_state.md`, records the active run's identity
(`run_id`, `design_name`, `pdk`, `tool`, `start_time`, `last_stage`) so an interrupted run
can be resumed.

---

## How an Orchestrator Uses Memory

Each of the 16 orchestrators follows the same protocol (see the `## Memory` section in any
`plugins/<domain>/agents/<domain>-orchestrator.md`):

1. **Session start — read.** Load `<MEM>/<domain>/knowledge.md` (Tier 2) for known pitfalls
   and tool flags, then `run_state.md` to resume an interrupted run if present. The shared
   `design_state.json` is read immediately after.
2. **Per stage — `stage-done --domain <domain>`.** The agent never writes memory files
   itself. On the first stage of a pipeline session `stage-done` allocates the `run_id`
   (kept in `design_state.memory_runs`); every call refreshes `<MEM>/<domain>/run_state.md`
   and upserts the run's single line in `<MEM>/<domain>/experiences.jsonl` under a lock, with
   the `--metrics` measured so far. `signoff_achieved` becomes `true` only when a sign-off or
   final stage is recorded with `--decision proceed`; the same `run_id` line is overwritten,
   never duplicated.

```text
                read knowledge.md ──► run flow ──► upsert experiences.jsonl
                       ▲                                      │
                       │            memory-keeper skill       │
                       └──────────── distils Tier 1 ◄─────────┘
```

---

## Domains

The store covers all 16 domains (14 design domains plus `analog-infrastructure` and `meta`), each
with its own subdirectory and seeded `knowledge.md`:

`analog-architecture` · `modeling` · `circuit` · `sim` · `ams-verification` · `layout` ·
`physical-verification` · `extraction` · `post-layout` · `reliability` ·
`characterization` · `rf` · `em` · `ams-integration` · `analog-infrastructure` · `meta`

Domain names the digital suite also uses carry an `analog-` prefix under `<MEM>` so a root shared
by both suites never mixes records; their seeds stay in `memory/architecture/` and
`memory/infrastructure/` (mapping: `DOMAIN_DIRS` in `memory_root.py`, which also renames old
unprefixed dirs in the central analog root).

Each domain records domain-appropriate `key_metrics` — e.g. `circuit` tracks `dc_gain_db`,
`phase_margin_deg`, `gbw_hz`, `power_mw`, `erc_errors`; `rf` tracks `nf_db`, `gain_db`,
`iip3_dbm`, `phase_noise_dbc_hz`. The authoritative field list per domain lives in
[`plugins/infrastructure/skills/analog-memory-keeper/distill.py`](../plugins/infrastructure/skills/analog-memory-keeper/distill.py)
(`METRIC_FIELDS`).

### Infrastructure memory is opt-in

The `analog-infrastructure` domain only writes an `experiences.jsonl` record when
`design_state.pipeline_config.track_infrastructure` is `true` (or the orchestrator is invoked
with `--track-memory`). Default is off because tool versions and quirks are environment-
specific. When enabled, records are **environment-keyed** with a `host`/`os`/`arch`
fingerprint and a `tool_versions` map.

---

## Distilling Knowledge (Tier 1 → Tier 2)

As runs accumulate, fold new issue/fix patterns and tool flags back into `knowledge.md` with
the `analog-memory-keeper` skill:

```text
/analog-design-infrastructure:analog-memory-keeper --domain circuit
/analog-design-infrastructure:analog-memory-keeper --all --min-records 10
```

The skill runs
[`distill.py`](../plugins/infrastructure/skills/analog-memory-keeper/distill.py), which reads the
JSONL records, computes metric ranges (min/median/max/latest), surfaces candidate issue/fix
pairs and tool flags, and **merges** them into `knowledge.md` without discarding still-valid
content. It skips domains below the `--min-records` threshold (default 5). `experiences.jsonl`
is never modified — it remains the source of truth.

---

## QoR Trends

Track how key metrics evolve across runs for a named design with
[`tools/qor_trends.py`](../tools/qor_trends.py). It reads the Tier-1 records, tabulates or
plots metric history, and flags regressions when a metric moves the wrong way between runs
(e.g. phase margin drops, DRC violations climb). See
[`docs/installation.md`](installation.md) for usage.

---

## Shared Design State

Separate from per-domain memory, `design_state.json` in the working directory is the
**cross-orchestrator** shared file. Every orchestrator reads it at session start (after
`knowledge.md`) and performs an atomic read-modify-write at session end, carrying
`constraints`, `fix_requests[]`, `history[]`, `pipeline_config`, and checkpoint state across
all domain boundaries. Its schema is documented in
[`docs/design_state_schema.md`](design_state_schema.md).

---

## See Also

- [`memory/README.md`](../memory/README.md) — full experience-record schema, per-domain
  `key_metrics` table, directory layout, and atomic-write protocol
- [`plugins/infrastructure/skills/analog-memory-keeper/SKILL.md`](../plugins/infrastructure/skills/analog-memory-keeper/SKILL.md)
  — distillation skill specification
- [`docs/design_state_schema.md`](design_state_schema.md) — shared cross-orchestrator state
