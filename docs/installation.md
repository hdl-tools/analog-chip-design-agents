# Installation

All 16 plugins are fully implemented. Pick the path that matches your setup —
most users want **Option A** (npm) or **Option B** (install script).

## Requirements

| What | Needed for |
|---|---|
| Node.js ≥ 18 | the npm installer (Option A) only |
| Python 3.8+ | **running the agents** on every target: `wrap-tool`, `stage-done`, the memory keeper and the MCP adapters are Python. The install scripts (Option B) also need it at install time. |
| `jsonschema` (pip) | optional; CI and the test suite use it to validate `design_state.json` against the schema |
| Your EDA tools | whatever the flow calls (ngspice/Xyce/Spectre, Calibre/KLayout/Magic, …) |

The npm installer itself needs no Python, but the agents call the Python helpers
at run time, so install Python 3 before the first design run.

## Option A — npm (recommended, no clone)

If you have Node.js (≥18), run a single command — no `git clone` and no Python
required. With no flags the installer **detects which AI coding agents you have
installed** (Claude Code, OpenAI Codex, OpenCode, Gemini, GitHub Copilot), shows
what it found and where each would write, and installs to them after a
confirmation:

```bash
npx analog-chip-design-agents            # detect installed agents + confirm
npx analog-chip-design-agents --yes      # detect + install, no prompt (CI-friendly)
```

Detection treats an agent as installed if its CLI is on `PATH` **or** its config
directory exists (e.g. `~/.claude`, `~/.codex`, `~/.config/opencode`,
`~/.gemini`). For Claude Code it copies every plugin into your plugin cache and
enables them in `settings.json`; for the others it generates the matching context
files (see Option D). All five targets are installed natively in Node (no Python
at install time; see [Requirements](#requirements) for run time).

To target a specific agent (or all of them) explicitly and skip detection:

```bash
npx analog-chip-design-agents --ide claude     # or codex | opencode | gemini | copilot | all
npx analog-chip-design-agents --ide gemini --global
```

Re-run any of these to pick up future updates. Works identically on macOS, Linux,
and Windows (a single Node process copies plugins sequentially, so there is no
concurrent-write contention on the cache directory).

## Option B — Install script

Clone the repo and run one script. Like the npm installer, running it with no
flags **auto-detects your installed agents** and installs to them after a
confirmation (add `--yes` / `-y` on `install.sh`, or `-Yes` on `install.ps1`, to
skip the prompt). The shell scripts require `python3`; for a Python-free install
use the npm path (Option A).

```bash
bash install.sh          # macOS / Linux / Git Bash
```

```powershell
.\install.ps1            # Windows / PowerShell
```

## Option C — Marketplace (selective install)

If you only need specific domains, install them from inside Claude Code:

```text
/plugin marketplace add github:chuanseng-ng/analog-chip-design-agents
/plugin install analog-design-circuit@analog-chip-design-agents
/plugin install analog-design-simulation@analog-chip-design-agents
```

## Option D — Other AI assistants (Copilot / Gemini / OpenCode / Codex CLI)

These targets are auto-detected by Options A and B, but you can also install one
explicitly. The npm installer and the shell scripts both support every target
natively; run from your analog design project directory with `--ide`:

```bash
npx analog-chip-design-agents --ide copilot    # .github/instructions/ in your project
npx analog-chip-design-agents --ide gemini     # GEMINI.md (or ~/GEMINI.md with --global)
npx analog-chip-design-agents --ide opencode   # opencode.json (or ~/.config/opencode/opencode.json with --global)
npx analog-chip-design-agents --ide codex      # AGENTS.md (or $CODEX_HOME/AGENTS.md, default ~/.codex, with --global)
```

In auto-detect mode, project-scoped targets (Copilot, and Gemini/OpenCode/Codex
without `--global`) are skipped when the current directory is your home directory
or this checkout: `cd` into your design project first, or pass `--ide` explicitly.
A target file that the installer did not generate (for example your own
`AGENTS.md` or `GEMINI.md`) is saved as `<file>.bak-<timestamp>` before it is
replaced; an existing `opencode.json` or `settings.json` is merged, never
overwritten, and a copy is kept as `<file>.bak`. Use `/mode analog-<domain>` in
OpenCode to pick a domain.

Domain knowledge is loaded from the plugin SKILLs at install time — `plugins/`
stays the single source of truth, and the `ides/` templates supply each
assistant's header/glob configuration. Re-run to pick up updates.

## Option E — ChipAgents

`install.sh` registers this checkout as a Claude-format ChipAgents marketplace and
installs all 16 plugins through the ChipAgents plugin CLI (not auto-detected by the
npm installer yet):

```bash
bash install.sh --ide chipagents --yes   # then /reload in an open session
```

Re-running it updates the installed copies from the checkout. Agents and skills that
share a role with `digital-chip-design-agents` carry an `analog-` prefix
(`analog-infrastructure-orchestrator`, `analog-pipeline-orchestrator`,
`analog-infrastructure`, `analog-memory-keeper`, `analog-pipeline-orchestration`), so
both suites can be installed side by side; CI rejects new name collisions. The install also
seeds the central memory root (`memory_root.py --init`); installed agents resolve
`memory_root.py` from the installed `analog-memory-keeper` skill directory, and the
`design_state.schema.json` validator ships in the `analog-pipeline-orchestration` skill
directory.

## Runtime helpers (`wrap-tool`, `stage-done`)

Every agent runs its EDA tools through `wrap-tool` and records each stage with
`stage-done` (both in `plugins/infrastructure/tools/`). All installers put them on
your `PATH`:

- Linux / macOS / Git Bash: symlinks in `$ANALOG_AGENTS_BIN` (default `~/.local/bin`).
- Windows: `wrap-tool.cmd` and `stage-done.cmd` shims in the same directory.

If the installer warns that the directory is not on `PATH`, add it. An existing
file of the same name that does not belong to this suite is reported before it is
replaced. The installers also seed the central memory root
(`memory_root.py --init`); see [memory_system.md](memory_system.md).

## QoR trends

Track analog/RF QoR across runs from the per-domain memory logs:

```bash
python3 tools/qor_trends.py --design my_ldo            # trend + regression alerts
python3 tools/qor_trends.py --design my_lna --group-by pdk --format csv
```

A regression alert fires when a metric moves the wrong way by more than
`--threshold-pct` (default 5 %) or, for dB-valued metrics (`*_db`, `*_dbm`,
`*_dbc`, `*_dbc_hz`, `*_dbfs`), by more than `--threshold-db` (default 0.5 dB).
