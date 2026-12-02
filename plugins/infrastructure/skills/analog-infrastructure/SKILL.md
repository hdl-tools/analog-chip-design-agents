---
name: analog-infrastructure
description: >
  EDA tool detection, wrapper deployment, and MCP configuration for analog/mixed-signal +
  RF design environments. Use when setting up a workstation, verifying tool availability
  before a domain flow, or generating per-tool install scripts with TCL modulefiles.
version: 1.0.0
author: chuanseng-ng
license: MIT
allowed-tools: Read, Write, Bash
---

# Skill: Infrastructure Setup

## Invocation

- **If invoked by a user** presenting a setup task: immediately spawn the
  `analog-chip-design-agents:analog-infrastructure-orchestrator` agent and pass the full user
  request and any available context. Do not execute stages directly.
- **If invoked by the `analog-infrastructure-orchestrator` mid-flow**: do not spawn a new agent.
  Treat this file as read-only — return the requested stage rules or sign-off criteria.

## Purpose
Detect open-source and proprietary analog/RF EDA tools, generate installation scripts for
missing open-source tools, deploy output-filtering shell wrappers that emit compact JSON
instead of raw SPICE `.lis`/`.measure` and DRC/LVS logs, configure MCP server templates, and
validate the environment before any domain orchestrator begins work.

---

## Supported EDA Tools

### Open-Source
- **ngspice** (`ngspice`) — SPICE simulator; loads Verilog-A via OSDI
- **Xyce** (`Xyce`) — parallel SPICE; harmonic balance; large MC
- **gnucap** (`gnucap`) — general circuit analysis
- **Qucs-S** (`qucs-s`) — schematic + simulation front-end (RF capable)
- **xschem** (`xschem`) — analog schematic capture and netlisting
- **Magic** (`magic`) — layout editor, DRC, and extraction
- **Netgen** (`netgen`) — LVS
- **KLayout** (`klayout`) — layout viewer, DRC/LVS, GDS/OASIS
- **OpenVAF** (`openvaf`) — Verilog-A → OSDI compiler
- **ADMS** (`admsXml`) — legacy Verilog-A → C model compiler
- **openEMS** (`openEMS`) — FDTD electromagnetic solver
- **FastHenry** (`fasthenry`) / **FastCap** (`fastcap`) — inductance/capacitance field solvers
- **gmsh** (`gmsh`) — mesh generation for EM
- **scikit-rf** (Python package `skrf`) — S-parameter / network analysis
- **PySpice** (Python package `PySpice`) — scripted SPICE corner/Monte-Carlo control
- **cocotb** (Python package `cocotb`) — analog↔digital co-simulation control
- **Hdl21** (Python package `hdl21`) — programmatic analog hardware description
- **gdstk** (Python package `gdstk`) / **gdsfactory** — layout generation
- **Verilator** (`verilator`) / **Icarus Verilog** (`iverilog`) — digital + RNM co-sim
- **GTKWave** (`gtkwave`) — waveform viewer
- **open_pdks** — sky130 / gf180mcu / ihp-sg13g2 PDK installer
- **freepdk45 / asap7** — predictive academic PDKs (NCSU 45 nm / ASU-ARM 7 nm FinFET); installed from their own distributions, **not** via `open_pdks`; detect-only, non-manufacturable
- **uv** (`uv`) — fast Python package/project manager (required for PySpice/cocotb installs)

### Proprietary (detect only — never install)
- **Cadence Virtuoso** (`virtuoso`) — schematic/layout/ADE
- **Cadence Spectre / Spectre X / APS** (`spectre`) — analog/RF simulation
- **Cadence Xcelium AMS / AMS Designer** (`xrun`) — Verilog-AMS / mixed-signal
- **Cadence Quantus QRC** (`quantus`) — parasitic extraction
- **Cadence Pegasus** (`pegasus`) — DRC/LVS
- **Cadence Liberate** (`liberate`) — characterization
- **Synopsys HSPICE** (`hspice`) / **PrimeSim** (`primesim`) / **FineSim** (`finesim`) — SPICE
- **Synopsys Custom Compiler** (`custom_compiler`) — schematic/layout
- **Synopsys StarRC** (`StarXtract`) — extraction
- **Synopsys IC Validator** (`icv`) — DRC/LVS
- **Siemens Calibre** (`calibre`) — DRC/LVS/PEX/PERC
- **Siemens Symphony / AFS** (`afs`) — AMS / Analog FastSPICE
- **Siemens Solido** (`solido`) — variation / ML characterization
- **Keysight ADS** (`ads`) — RF circuit + EM
- **Ansys HFSS** (`hfss`) — 3D EM
- **Sonnet** (`sonnet`) — planar EM
- **ADICE** (`adice5` / `adice`) — SPICE simulator (batch `-b <use-file>`; may reject `-version`/`-h`)

---

## MCP Architecture — Two Tiers

### Tier 1: Batch MCP servers (short, self-contained runs)
| MCP config | Tool | Typical duration |
|------------|------|-----------------|
| `mcp-ngspice.json` | ngspice single analysis | seconds–minutes |
| `mcp-xyce.json` | Xyce single analysis / HB | minutes |
| `mcp-magic.json` | Magic DRC / extract | minutes |
| `mcp-klayout.json` | KLayout DRC/LVS | minutes |
| `mcp-netgen.json` | Netgen LVS | seconds–minutes |
| `mcp-openvaf.json` | OpenVAF Verilog-A compile | seconds |
| `mcp-openems.json` | openEMS short solve | minutes (set TOOL_TIMEOUT_S) |

The adapter is `mcp-adapter.py` in the installed wrapper directory (`wrapper_dir`, next to `wrap-tool.py`).

### Tier 2: Interactive session MCP servers (stateful, query-based)
| MCP config | Tool | Exposed tools |
|------------|------|---------------|
| `mcp-ngspice-session.json` | ngspice interactive control | `load_netlist`, `run_analysis`, `measure`, `alter_param`, `run_corner`, `close` |

The adapter is `mcp-session-adapter.py` in the installed wrapper directory (`wrapper_dir`).

### Full-flow / long EM solves — do NOT use MCP
Large Monte-Carlo sweeps and 3D EM solves run for tens of minutes to hours and write
structured output files. Launch via Bash and read the output files (`.mt*`, `.csv`,
Touchstone `.sNp`) directly. The same holds for proprietary tools and every farm job: they use
the generic wrapper (`wrap-tool.py [--farm] -- <cmd>`), not MCP.

### Execution Hierarchy (per domain agent)
1. **Tier 2 session MCP** — when iterating over an already-loaded netlist (corner/MC/ECO loops)
2. **Tier 1 batch MCP** — one-shot single-analysis invocations
3. **Wrapper script** — if MCP not configured; wrapper emits compact JSON
4. **Direct execution** — last resort; raw logs consume significant context

---

## Stage: compute_discovery

### Domain Rules
1. Keep any `pipeline_config.compute` already in `design_state.json` (user/site supplied);
   only fill missing fields.
2. Detect the scheduler client: `bsub`+`bjobs` → `lsf`, `sbatch`+`squeue` → `slurm`,
   `qsub`+`qstat` → `sge`, none → `none`.
3. `required` / `local_fallback`: take them from the user, the task or the design SPEC (a
   "every EDA run goes to the farm" rule means `required: true, local_fallback: false`);
   default `required: false, local_fallback: true`.
4. `queues`: a tool-class → queue map (`spice`, `rf_spice`, `pv`, `pex`, `em`, `default`) taken
   from the user/site. Listing queues (`bqueues -w`, `sinfo -s`, `qconf -sql`) is for reference
   only; never pick a queue by name heuristics. With `required: true` and no queue for a class
   and no `default`: FAIL and escalate.
5. `job_shell`: if the farm job shell is not bash (e.g. csh), set `job_shell: "bash"` so jobs
   run as `bash <script>`. Set `job_group` only when the user/site names one.
6. `job_setup`: the shell line the job runs before the tool when the farm host does not inherit
   the tool environment (e.g. `. /abs/run/setup/env.sh`); else null.
7. `submit`: null for a stock scheduler. When the site client rejects the built-in blocking
   flags (LSF `bsub -K`, Slurm `sbatch --wait`, SGE `qsub -sync y`), set the site's blocking
   submit argv, for example `["bsub", "-K", "2", "-q", "{queue}", "-o", "{log}", "-e", "{log}"]`
   (an RS/LSF variant whose `-K` takes a count). Placeholders: `{queue}` `{log}` `{job_group}`
   `{name}`; the job script is appended.
8. `wrapper`: `readlink -f "$(command -v wrap-tool)"`. `wrap-tool` is put on PATH by the suite's
   `install.sh`; if it is missing, FAIL and escalate (re-run `install.sh`). Never write a
   substitute wrapper or submit script. `stage-done` (stage/history/memory recorder) is linked
   next to it; verify `command -v stage-done`.
8a. `lint`: map each netlist/control-file extension to a syntax linter that the site or tool
   ships (an argv containing `{file}`), e.g. `{".use": ["sh", "/abs/check_use_syntax.sh", "{file}"],
   ".ckt": ["sh", "/abs/check_ckt_syntax.sh", "{file}"]}`; `{}` when none is found. `wrap-tool`
   lints matching file arguments locally before submitting and returns LINT_FAIL (exit 4)
   instead of spending a farm job on a syntax error.
9. Write exactly this object (keys and value types) to `design_state.json`
   `.pipeline_config.compute`, not to a top-level `compute`, before `tool_discovery`:
   ```json
   {"scheduler": "lsf", "required": true, "local_fallback": false,
    "queues": {"spice": "<q>", "rf_spice": "<q>", "pv": "<q>", "pex": "<q>", "layout": "<q>", "default": "<q>"},
    "job_shell": "bash", "job_group": null, "job_setup": null, "submit": null, "lint": {},
    "wrapper": "/abs/path/wrap-tool.py"}
   ```
   Queue keys are tool profile names (`adice`, `spectre`, `calibre`) or classes (`class` in
   `tool-profiles.json`); lookup order is `--class`, profile/tool name, class, `default`. Key a
   tool by name when its site queue differs from others in its class (adice vs spectre are both
   `spice`). When the command is a shell (`bash -c '...'`), pass `--profile <tool>` so the queue
   and parser match the tool inside.
10. Gate: `wrap-tool --check` must print `"ok": true`; then probe the farm with
    `wrap-tool --farm --stage compute_discovery -- hostname` (exit 0 and a non-null `job.id`).
    On errors fix the object per the messages (e.g. set `submit`) and re-check.

### QoR Metrics to Evaluate
- `scheduler`: detected scheduler (`none` allowed when `required` is false)
- `wrap-tool --check` ok; probe job round-trip OK with a job id (when a scheduler is set)

### Output Required
- `pipeline_config.compute` in `design_state.json`; `compute` object in `tool-status.json`

---

## Stage: tool_discovery

### Domain Rules
1. Run `which <command>` and `<command> --version` (or `-v`) for every open-source tool above.
   When `compute.required` is true, `which` stays local but all version probes run inside ONE
   scheduler job (one probe script for every tool; never one job per tool and never locally).
   A tool that rejects version flags (e.g. ADICE) is `FOUND` with `version: "unknown"`.
2. **Python interpreter detection** — run once at the start, before checking any Python packages.
   - **Step A — module system probe**: if `$MODULESHOME` is set or `modulecmd` exists, run `module avail 2>&1`, match `python`/`python3`, load the latest, resolve `PYTHON_EXEC` with `which python3`, set `python_env.type = "module"` and record `python_env.module_name`. Keep the module loaded for the whole run.
   - **Step B — PATH fallback**: `which python3` → `PYTHON_EXEC`; FAIL if empty (required for all wrappers). Classify `system` (`/usr/bin/python3`) vs `custom`.
   - **Step C — finalize**: set `PYTHON_BIN_DIR = dirname(PYTHON_EXEC)`; record `python_env { exec, type, bin_dir, module_name }`; add a `python3` entry to the `tools` array.
3. **Python packages** (`PySpice`, `cocotb`, `skrf`, `hdl21`, `gdstk`, `uv`): for `custom`/`module` Python use `"$PYTHON_EXEC" -m pip show <pkg>`; for `system` use the PATH tool. Report MISSING if absent.
4. For proprietary tools: check PATH with `which <primary-executable>` only (see executable names above); never install; record `PROPRIETARY_ONLY` if found, `MISSING` otherwise.
5. Record each tool as `FOUND`, `MISSING`, or `PROPRIETARY_ONLY`; capture the exact version for each `FOUND`.
6. Write results to `tool-status.json` before advancing.

### QoR Metrics to Evaluate
- `tools_detected`: count of FOUND tools (target ≥ 8 for a functional open-source analog flow)
- `tools_missing`: count of MISSING open-source tools
- `proprietary_found`: count of PROPRIETARY_ONLY tools detected

### Output Required
- `tool-status.json` with `python_env` object and a `tools` array of `{ tool, command, status, version, path }`

---

## Stage: module_discovery

### Domain Rules
1. Detect classic TCL Environment Modules (`$MODULESHOME` set or `modulecmd` in PATH); else set `module_system: "none"`, WARN, write empty `module-status.json`, advance.
2. Run `module avail 2>&1`; match entries against the tool→module map (case-insensitive substring), e.g. `spectre`→`cadence/spectre`, `hspice`→`synopsys/hspice`, `calibre`→`mentor/calibre`, `virtuoso`→`cadence/virtuoso`, `ngspice`→`ngspice`, `magic`→`magic`, `xschem`→`xschem`, `klayout`→`klayout`, `xyce`→`xyce`.
3. For each `FOUND` tool with a module available: upgrade status to `FOUND_PREFER_MODULE`; for `MISSING` with a module: `MISSING_LOAD_MODULE`. Add `module_names`/`versions_available`.
4. Generate `load-modules.sh` (default to latest version; comment alternatives). Never auto-run it; print: "Review and source `load-modules.sh`, then re-run the flow".

### QoR Metrics to Evaluate
- `module_system_detected`: bool
- `tools_found_via_modules`: count of `FOUND_PREFER_MODULE` + `MISSING_LOAD_MODULE`

### Output Required
- `module-status.json`, updated `tool-status.json`, `load-modules.sh` (when modules found)

---

## Stage: tool_installation

### Domain Rules
1. **Never auto-run installs** — only generate per-tool `install-<toolname>.sh` in `install-missing-tools/`.
2. If `python3` is missing: FAIL immediately and escalate (required for all wrappers).
3. Generate a script for every `MISSING` tool; skip `FOUND`/`FOUND_PREFER_MODULE`/`MISSING_LOAD_MODULE`/`PROPRIETARY_ONLY`.
4. Python-package scripts (`PySpice`, `cocotb`, `skrf`, `hdl21`, `gdstk`, `uv`) read `python_env.exec` and use `"$PYTHON_EXEC" -m pip install <pkg>`; never bare `pip` for custom/module Python.
5. Always generate a TCL classic modulefile per tool (no extension) under `$EDA_MODULEFILES_ROOT/<tool>/<version>` with at least `PATH` and `LD_LIBRARY_PATH`.

### Package Name Mapping (open-source)
| Tool | apt | brew | source / notes |
|---|---|---|---|
| `ngspice` | `ngspice` | `ngspice` | — |
| `Xyce` | build-from-source | — | https://github.com/Xyce/Xyce |
| `xschem` | `xschem` | build-from-source | https://github.com/StefanSchippers/xschem |
| `magic` | `magic` | — | http://opencircuitdesign.com/magic |
| `netgen` | `netgen-lvs` | — | http://opencircuitdesign.com/netgen |
| `klayout` | `klayout` | `klayout` | — |
| `openvaf` | build-from-source | — | https://github.com/pascalkuthe/OpenVAF |
| `openEMS` | `openems` | — | https://github.com/thliebig/openEMS-Project |
| `PySpice`/`cocotb`/`skrf`/`hdl21`/`gdstk` | `<PYTHON_EXEC> -m pip install <pkg>` | same | Python packages |
| `uv` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` | `uv` | prefer standalone installer |

### Output Required
- One `install-<toolname>.sh` per MISSING tool in `install-missing-tools/`

---

## Stage: wrapper_deployment

### Domain Rules
1. The wrappers ship with the suite; nothing is written here. Resolve the installed directory
   `T=$(dirname "$(readlink -f "$(command -v wrap-tool)")")` and check that `$T/wrap-tool.py`,
   `$T/tool-profiles.json`, the `wrap-<oss>.sh` local MCP back ends and the MCP adapters are
   present and executable; if not, FAIL and escalate (re-run `install.sh`). Every found tool is
   run through `wrap-tool`. Record `$T` as `wrapper_dir` in `tool-status.json`.
   For each found tool record the profile `wrap-tool.py` resolves (`--profile`, else the lower-cased command basename). A tool that resolves to `generic` gets a profile in a site file named by `WRAP_TOOL_PROFILES` (same fields as `tool-profiles.json`: `class`, `errors`, `warnings`, `nonconv`, `measures`, `ints`, `bools`, `fail_if_*`, `warn_if_zero`, `require`, `arg_profiles`, `extends`); write it under the run's infra dir and record its path in `tool-status.json`. Never write a per-tool wrapper script.
2. Every wrapper must emit JSON conforming to the schema below regardless of exit code, and must handle a missing tool gracefully (`status: "FAIL"`).
3. Never suppress the tool's original exit code.
4. `wrap-tool --farm [--stage S] [--profile P] [--class C] [--report F] -- <cmd> [args...]`
   (or `FARM=1`; implied when `compute.required` is true and `local_fallback` is not) submits
   the run as one blocking job per `pipeline_config.compute` (LSF `bsub -K`, Slurm
   `sbatch --wait`, SGE `qsub -sync y`; queue from the profile's `class`, `--class`
   overrides; logs go to `--log-dir`, `$WRAP_LOG_DIR` or `./wrap-logs`, which the job host must
   see). The JSON then carries a `job` entry for the `jobs` ledger; exit code 125 = submit
   failed with no local fallback (→ `resource_limit`). For sweeps run several wrappers in the
   background (see the orchestrator's Compute section).

### Wrapper JSON Output Schema
```json
{
  "tool": "<tool-name>",
  "profile": "<profile>",
  "exit_code": 0,
  "status": "PASS|FAIL|WARN",
  "summary": {},
  "errors": [],
  "warnings": [],
  "raw_log": "/tmp/<tool>-XXXXXX.log"
}
```
`summary` carries tool-specific metrics (e.g. ngspice/adice: measured specs + convergence; spectre: completion + error/warning counts; magic/klayout: DRC/LVS counts; calibre: mode, results, `rulechecks_executed` (WARN at 0 — deck switches unset), `lvs_result`; starrc/quantus: error/warning counts; openvaf: compile status; openEMS: S-param/passivity). Farm runs add `"job": {id, stage, tool, queue, submitted, state, rc, log}`.

### Output Required
- `wrapper_dir` and per-tool `profile` in `tool-status.json`; site profile file (if any) under the run's infra dir

---

## Stage: mcp_configuration

### Domain Rules
1. Emit MCP config snippets for the batch + session configs listed in the MCP Architecture section.
2. Batch configs use `"command": "python3"` with `mcp-adapter.py` (never point directly at the wrapper); session configs use `mcp-session-adapter.py --tool ngspice`.
3. Resolve absolute adapter/wrapper paths at runtime (`realpath`/`pwd`); never leave `/absolute/path/to/`.
4. Write snippet files to `plugins/infrastructure/mcp/`; do not modify `.claude/settings.json` automatically — instruct the user to paste the `mcpServers` block.
5. Proprietary tools have no MCP config by design (batch/farm runs use the wrapper tier); record them as `mcp: "n/a"`, not as waived. When only proprietary tools are found the stage still PASSes with the adapters present.

### Output Required
- Batch MCP configs in `plugins/infrastructure/mcp/` (`mcp-ngspice.json`, `mcp-xyce.json`, `mcp-magic.json`, `mcp-klayout.json`, `mcp-netgen.json`, `mcp-openvaf.json`, `mcp-openems.json`)
- Session MCP config (`mcp-ngspice-session.json`)
- Adapter scripts present in `wrapper_dir` (`mcp-adapter.py`, `mcp-session-adapter.py`)
- Printed snippets with resolved absolute paths

---

## Stage: environment_validation

### Domain Rules
1. **Python environment check first**: read `python_env`; if `type == module`, verify the module is still loaded; if `custom`/`system`, verify the path matches `python_env.exec` (WARN on mismatch).
2. Re-run tool checks using the same Python-aware detection as `tool_discovery`.
3. Verify wrapper scripts exist and are executable; verify MCP snippets + adapters are present.
4. Critical path: at least one SPICE simulator (ngspice, Xyce, Spectre, ADICE or HSPICE) and, for layout flows, one layout tool (Magic, KLayout, Virtuoso or Custom Compiler) plus one DRC/LVS tool (Magic/Netgen, KLayout, Calibre, Pegasus or IC Validator) must be `FOUND`, `FOUND_PREFER_MODULE` or `PROPRIETARY_ONLY`. FAIL only if a whole class has none. WARN when the PDK ships models for a simulator other than the detected ones (stages then need model or netlist conversion).
5. When `compute.required` is true, re-run probes per `tool_discovery` rule 1 (one scheduler job).
6. For `MISSING_LOAD_MODULE` critical tools: WARN and instruct to source `load-modules.sh`.
7. Print the final sign-off summary: tools detected, tools via modules, wrappers deployed, MCP servers configured.

### Sign-off Checklist
- [ ] `tool-status.json` written (includes `python_env`)
- [ ] `module-status.json` written (even if `"none"`)
- [ ] `install-<toolname>.sh` generated for all MISSING tools
- [ ] `load-modules.sh` generated if module-available tools found
- [ ] Wrappers deployed and executable
- [ ] `mcp-adapter.py` and `mcp-session-adapter.py` present
- [ ] MCP config snippets written with resolved absolute paths and printed
- [ ] Every critical-path class (SPICE; layout + DRC/LVS for layout flows) has a usable tool
- [ ] `pipeline_config.compute` written (scheduler, required, queues)

### Output Required
- Printed environment validation report
- `tool-manifest.json` with the final confirmed state

---

## Memory

Infrastructure memory is **opt-in** (default off) and environment-keyed — see the
infrastructure orchestrator's Infrastructure Memory section and
[`memory/README.md`](../../../../memory/README.md). When enabled
(`design_state.pipeline_config.track_infrastructure == true` or `--track-memory`), upsert a
record into `<MEM>/analog-infrastructure/experiences.jsonl` after `environment_validation` with a
`key_metrics.tool_versions` map. Distillation into `<MEM>/analog-infrastructure/knowledge.md` is
handled by the `analog-memory-keeper` skill.
