# analog-chip-design-agents

> Claude Code marketplace plugin — full analog / mixed-signal + RF chip design pipeline.
> 16 plugins · 14 design domains + infrastructure + meta pipeline orchestrator ·
> open-source **and** proprietary EDA tool coverage.

[![Validate](https://github.com/hdl-tools/analog-chip-design-agents/actions/workflows/validate.yml/badge.svg)](https://github.com/hdl-tools/analog-chip-design-agents/actions/workflows/validate.yml)

This marketplace mirrors the architecture of
[`digital-chip-design-agents`](https://github.com/hdl-tools/digital-chip-design-agents),
re-targeted to the analog/mixed-signal + RF flow.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/at-a-glance-dark.svg">
  <img alt="At a glance: 16 plugins (14 design domains plus infrastructure and meta), 16 orchestrator agents, 8 tape-out sign-offs, 5 PDKs, 6 AI assistants, 181 tests" src="docs/assets/at-a-glance-light.svg" width="100%">
</picture>

---

## The Pipeline

Each box is one plugin. Solid arrows are the forward flow; dashed arrows are the
`fix_request` loop-backs that the `meta` orchestrator drives, capped at 3 iterations per
class before it escalates to you.

```mermaid
flowchart TD
    SPEC([System / product spec]) --> ARCH

    subgraph FRONT["Front end"]
        ARCH["1 · Analog architecture<br/><sub>budgets, block specs, corners</sub>"]
        MOD["2 · Behavioral / AMS modeling<br/><sub>Verilog-A/AMS, RNM, OSDI</sub>"]
        CKT["3 · Circuit design<br/><sub>topology, sizing, schematic</sub>"]
        SIM["4 · Circuit simulation<br/><sub>corners, Monte Carlo, power-up</sub>"]
        AMSV["5 · AMS verification<br/><sub>analog ↔ digital co-sim</sub>"]
    end

    subgraph BACK["Back end"]
        LAY["6 · Custom layout<br/><sub>matched, shielded</sub>"]
        PV["7 · Physical verification<br/><sub>DRC, LVS, antenna, density</sub>"]
        PEX["8 · Parasitic extraction<br/><sub>one netlist per RC corner</sub>"]
        POST["9 · Post-layout sign-off<br/><sub>post-PEX corners + MC</sub>"]
    end

    subgraph SIGN["Sign-off deliverables"]
        REL["10 · Reliability<br/><sub>EM, IR, ESD, latch-up, aging</sub>"]
        CHAR["11 · Characterization<br/><sub>Liberty, models</sub>"]
    end

    subgraph RFT["RF / mmWave tier"]
        RF["12 · RF design<br/><sub>S-param, HB, Pnoise, load-pull</sub>"]
        EM["13 · EM modeling<br/><sub>inductors, lines, antennas</sub>"]
    end

    ARCH --> MOD --> CKT --> SIM --> AMSV --> LAY --> PV --> PEX --> POST
    POST --> REL & CHAR
    ARCH --> RF --> EM
    REL & CHAR & EM --> INT["14 · Mixed-signal integration<br/><sub>chip AMS sim, chip DRC/ERC</sub>"]
    INT --> TO([Tape-out])

    SIM -. "spec miss" .-> CKT
    POST -. "parasitic loss" .-> LAY
    POST -. "spec miss" .-> CKT
    PV -. "DRC / LVS" .-> LAY
    REL -. "EM / IR" .-> LAY
    RF -. "RF spec miss" .-> CKT
    AMSV -. "co-sim mismatch" .-> MOD

    META{{"meta · pipeline orchestrator<br/><sub>owns every fix_request loop</sub>"}}
    INFRA{{"infrastructure<br/><sub>tool detection, wrappers, MCP, memory</sub>"}}
```

---

## Available Plugins

| Plugin Name | Domain | Invoke When You Want To... |
|-------------|--------|----------------------------|
| `analog-design-architecture` | Analog Architecture | Budget noise/linearity/power across a signal chain, allocate block specs |
| `analog-design-modeling` | Behavioral / AMS Modeling | Write/compile Verilog-A/AMS · VHDL-AMS · SystemVerilog RNM; build connect modules |
| `analog-design-circuit` | Circuit (Schematic) Design | Pick a topology, size/bias devices, capture schematic, run pre-layout ERC |
| `analog-design-simulation` | Circuit Simulation | Run DC/AC/transient/noise, corners, Monte-Carlo; sign off electrical specs |
| `analog-design-ams-verification` | AMS Verification | Build AMS testbench, set connect rules, run analog↔digital co-sim, close coverage |
| `analog-design-layout` | Custom Layout | Floorplan, generate matched devices, place/route with symmetry/shielding |
| `analog-design-physical-verification` | Physical Verification | Run DRC, LVS, antenna/ERC, density/DFM and sign off |
| `analog-design-extraction` | Parasitic Extraction | RC + coupling extraction, build back-annotated post-layout netlist |
| `analog-design-post-layout` | Post-Layout Sign-off | Post-PEX corner + MC sim, re-verify specs, gate tape-out |
| `analog-design-reliability` | Reliability | EM / IR-drop / ESD / latch-up / aging analysis and sign-off |
| `analog-design-characterization` | Characterization | Generate Liberty/.lib + behavioral models, characterize timing/power/noise |
| `analog-design-rf` | RF / mmWave Design | S-param, harmonic balance, Pnoise/PAC, IP3, load-pull for LNA/mixer/VCO/PA |
| `analog-design-em` | EM Modeling | Solve EM for passives/antennas, extract/fit S-parameter models |
| `analog-design-ams-integration` | Mixed-Signal Integration | Qualify analog IP, assemble AMS top, chip-level AMS sim |
| `analog-design-infrastructure` | Infrastructure & Memory | Detect analog/RF tools, deploy wrappers, configure MCP, distil memory |
| `analog-design-meta` | Pipeline Orchestration | Drive closed-loop spec↔circuit↔layout feedback with iteration cap |

---

## Install

```bash
npx analog-chip-design-agents     # auto-detect your AI agents + install (add --yes for CI)
bash install.sh                   # clone-and-run alternative (macOS / Linux / Git Bash)
```

```mermaid
flowchart LR
    A["npx analog-chip-design-agents<br/>or bash install.sh"] --> B{"Detect AI<br/>assistants"}
    B --> C["Claude Code<br/><sub>marketplace plugins</sub>"]
    B --> D["Copilot · Gemini · OpenCode<br/>Codex · ChipAgents<br/><sub>generated native config</sub>"]
    A --> E["Seed memory<br/><sub>copied to the central &lt;MEM&gt; root</sub>"]
```

Selective install, Windows/PowerShell, other assistants (Copilot / Gemini / OpenCode / Codex / ChipAgents),
and QoR-trend tracking are all covered in **[docs/installation.md](docs/installation.md)**.

---

## How It Works

Every plugin pairs a **skill** (domain rules, QoR metrics, tool coverage) with an
**orchestrator agent** that runs its stages in order. Each stage ends with a call to
`stage-done`, which checks the evidence and records the result in the shared
`design_state.json` and in memory.

```mermaid
flowchart LR
    U([You]) --> O["Orchestrator agent<br/><sub>sequences stages,<br/>applies loop-backs</sub>"]
    S["SKILL.md<br/><sub>stage rules, QoR,<br/>tool coverage</sub>"] -. read first .-> O
    K["knowledge.md<br/><sub>distilled lessons</sub>"] -. read at start .-> O
    O --> W["wrap-tool<br/><sub>ngspice, Xyce, Magic,<br/>KLayout, Spectre, Calibre…</sub>"]
    W --> L[("Tool logs")]
    O --> G["stage-done<br/><sub>sign-off gate</sub>"]
    L --> G
    G --> DS[("design_state.json<br/><sub>shared across all 16 orchestrators</sub>")]
    G --> X[("experiences.jsonl<br/><sub>per-run records</sub>")]
    X -. analog-memory-keeper .-> K
```

### Sign-off gate

`stage-done` refuses a sign-off (exit code 3) unless the evidence holds. The orchestrator
cannot simply declare success: the tool logs are re-parsed, and the latest run must agree
with the metrics it reports.

```mermaid
flowchart LR
    R["stage-done &lt;stage&gt; proceed"] --> E{"Tool logs re-parsed<br/>and unchanged?"}
    E -- no --> X["Refused · exit 3"]
    E -- yes --> M{"Specs met at every corner<br/>and Monte Carlo ≥ 3σ?"}
    M -- no --> X
    M -- yes --> P{"Power-up, converter and<br/>closed-loop rows pass?"}
    P -- no --> X
    P -- yes --> C{"Chip DRC / ERC / antenna = 0?<br/><sub>integration_signoff</sub>"}
    C -- no --> X
    C -- yes --> Q{"All required sign-offs done?<br/><sub>tapeout_signoff</sub>"}
    Q -- no --> X
    Q -- yes --> OK["Signed off · recorded"]
```

### Fix-request loop

When a stage misses spec, it does not patch upstream work itself. It files a
`fix_request`, and the `meta` orchestrator routes it to the owning domain, re-runs the
failed sign-off, and stops at the iteration cap. A re-run that still fails opens a new
entry; once 3 cycles of the same class are used up, the loop stops and asks you to relax the
spec, raise the cap or accept the current result.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> open: stage misses spec
    open --> claimed: servicer picks it up
    claimed --> fixed: change made
    claimed --> abandoned: cannot fix
    fixed --> verified: failed sign-off re-run passes
    verified --> [*]: archived
    abandoned --> [*]: archived
```

---

## Engineering Utilities & Worked Examples

Pure Python standard-library utilities under [`tools/`](tools/) keep math-heavy AMS/RF sign-off calculations deterministic and reusable across simulators:

| Tool | Purpose |
|------|---------|
| [`tools/ams_stability.py`](tools/ams_stability.py) | Tian bidirectional loop-gain probe (`.subckt tian_probe` emitter, ngspice `wrdata` parser, exact DC gain / UGF / PM / GM & positive-feedback / sweep-range checks) |
| [`tools/ams_converter.py`](tools/ams_converter.py) | IEEE 1241/1658 coherent `M/N` planner, `rect`/`hann`/`bh4` FFT (SNR/SNDR/ENOB/SFDR/THD with aliased harmonics), DAC & ADC ramp/sine INL/DNL, and Clopper-Pearson MC yield bounds |
| [`tools/rf_sparam.py`](tools/rf_sparam.py) | Touchstone `.s2p` (`RI`/`MA`/`DB`) full-band Rollett $K$/$\lvert\Delta\rvert$, Edwards-Sinsky $\mu$/$\mu'$, $I - S^H S$ passivity eigenvalues, reciprocity, and differential inductor $L$/peak $Q$/SRF |
| [`tools/gmid_lut.py`](tools/gmid_lut.py) | `gm/Id` lookup-table 1D/bilinear transistor sizing, Pelgrom differential-pair & current-mirror mismatch calculators, and canonical ngspice characterization deck emitter |
| [`tools/qor_trends.py`](tools/qor_trends.py) | Multi-run QoR trend tracking and regression alerting across analog, RF, converter, reliability, and chip-PV metrics |

Worked cross-domain scenarios and PDK-independent `ngspice` smoke decks live under [`examples/designs/`](examples/designs/):

- **`ldo_pm`** — LDO error-amp phase-margin fix loop (`circuit-simulation` → `circuit-design`), plus real `ngspice` divider and two-stage Miller Tian loop-stability smoke decks (`smoke/divider.sp`, `smoke/opamp_tian.sp`).
- **`lna_nf`** — RF LNA noise-figure passive-Q fix loop (`rf-design` → `em-modeling`), plus real `ngspice` 2-port spiral inductor S-parameter smoke deck (`smoke/inductor_sparam.sp`).
- **`sar_adc_enob`** — Multi-supply (`AVDD`/`DVDD`) 12-bit SAR ADC SFDR/ENOB fix loop (`circuit-simulation` → `circuit-design`), plus real `ngspice` coherent sampler nonlinearity FFT smoke deck (`smoke/adc_sampler_fft.sp`).
- **`ldo_reliability_em`** — Multi-supply LDO metal & via-array EM fix loop (`reliability` → `custom-layout` via `failure_class: reliability`).

---

## Documentation

| Doc | What's in it |
|-----|--------------|
| [docs/installation.md](docs/installation.md) | Every install path, all supported agents, QoR trends |
| [docs/architecture.md](docs/architecture.md) | How the Skill + Orchestrator pattern works, repo structure |
| [docs/memory_system.md](docs/memory_system.md) | Two-tier per-domain memory: tiers, orchestrator protocol, distilling, QoR trends |
| [docs/design_state_schema.md](docs/design_state_schema.md) | Shared cross-orchestrator `design_state.json` schema |
| [docs/pdk_support.md](docs/pdk_support.md) | PDK / tool coverage matrix (detect-only vs run-in-loop) |
| [docs/PLAN.md](docs/PLAN.md) | Design rationale, end-to-end pipeline, phased roadmap |
| [docs/CHANGELOG.md](docs/CHANGELOG.md) | Phase-by-phase delivery history |
| [docs/FUTURE_WORK.md](docs/FUTURE_WORK.md) | Deferred enhancements (deeper tool / PDK coverage) |

---

## Memory System

Each domain orchestrator reads from and writes to a two-tier persistent memory store in a
central, machine-level root `<MEM>` (default
`${XDG_DATA_HOME:-~/.local/share}/chip-design-agents/analog/memory`; override with
`$CHIP_DESIGN_MEMORY_ROOT`), so every working directory shares the same knowledge. The repo's
`memory/` folder is only the seed that the installers copy in.

- **`<MEM>/<domain>/knowledge.md`** — distilled summaries (failure patterns, tool flags,
  PDK/device quirks) read by every orchestrator at session start.
- **`<MEM>/<domain>/experiences.jsonl`** — run records upserted per stage by `stage-done`
  as each run progresses to sign-off or escalation.

```mermaid
flowchart LR
    SEED["repo memory/<br/><sub>seed</sub>"] -- installer --> MEMK
    subgraph MEM["&lt;MEM&gt;/&lt;domain&gt;/ · shared by every working directory"]
        MEMK["knowledge.md<br/><sub>distilled lessons</sub>"]
        MEMX["experiences.jsonl<br/><sub>run records</sub>"]
    end
    MEMK -- read at session start --> ORCH["Domain orchestrator"]
    ORCH -- stage-done upserts --> MEMX
    MEMX -- analog-memory-keeper --> MEMK
    MEMX -- qor_trends.py --> QOR["QoR trends"]
```

Distil accumulated records back into `knowledge.md` with the `analog-memory-keeper` skill, and track
QoR metrics across runs with `tools/qor_trends.py`. See
**[docs/memory_system.md](docs/memory_system.md)** for the overview and
**[memory/README.md](memory/README.md)** for the full record schema and per-domain fields.

---

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). New domain rules, QoR metrics, loop-back
rules, and tool coverage are all welcome. CI (`validate.yml`) must pass before merge.

## License

MIT — see [LICENSE](LICENSE).
