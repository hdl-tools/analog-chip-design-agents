# Changelog

## [Unreleased]

### Added (AMS/RF utilities, worked examples, and real-tool smoke tests)

- **Reusable pure-stdlib AMS/RF utilities under `tools/`.**
  - `tools/ams_stability.py` — exact orientation-invariant Tian bidirectional loop-gain formula, `.subckt tian_probe` emitter, ngspice `wrdata` parser, DC gain / UGF / symmetric leading & lagging PM / arbitrary odd-180° GM extraction, and positive-feedback / truncated-sweep guards.
  - `tools/ams_converter.py` — IEEE 1241/1658 coherent `M/N` planner, radix-2 FFT (`rect`/`hann`/`bh4`) with aliased harmonics 2..H (SNR, SNDR, ENOB, SFDR, THD), DAC & ADC ramp/sine histogram endpoint/best-fit INL/DNL, and Monte Carlo Gaussian $C_{pk}$ + exact Clopper-Pearson binomial lower yield bounds.
  - `tools/rf_sparam.py` — Touchstone `.s2p` (`RI`/`MA`/`DB`) full-band Rollett $K$/$|\Delta|$, Edwards-Sinsky $\mu$/$\mu'$ (including unilateral $|S_{11}|, |S_{22}| \le 1$ guards), exact $I - S^H S$ passivity eigenvalues, reciprocity, and differential inductor $L$/peak $Q$/SRF extraction.
  - `tools/gmid_lut.py` — `gm/Id` lookup-table 1D/bilinear transistor sizing, Pelgrom differential-pair & current-mirror mismatch calculators, and canonical ngspice characterization deck emitter.
- **Worked example scenarios.** Added `examples/designs/sar_adc_enob/` (multi-supply `constraints.supplies[]` + 12-bit `constraints.converter` SFDR/ENOB fix loop) and `examples/designs/ldo_reliability_em/` (`failure_class: reliability` → `custom-layout` → `reliability-orchestrator` EM/via-array fix loop), validated end-to-end in `tests/test_e2e.py`.
- **Expanded `ngspice-smoke` CI job.** In addition to `divider.sp`, `validate.yml` now runs and enforces three real-`ngspice` AMS/RF flows: two-stage Miller op-amp Tian stability → `tools/ams_stability.py` → `stage-done.py --evidence` (`opamp_tian.sp`), coherent ADC sampler nonlinearity → `tools/ams_converter.py fft` (`adc_sampler_fft.sp`), and 2-port spiral inductor S-parameter extraction → `tools/rf_sparam.py --inductor` (`inductor_sparam.sp`).
- **Python packaging metadata.** Added `pyproject.toml` (`pytest` & `jsonschema` dev extras).

### Changed (sign-off gates, tool profiles, methodology, and QoR trends)

- **Hardened `stage-done.py` sign-off gates.** Direction-aware metric checks across both `design_state` and `--metrics`, magnitude checks for signed offset/INL/DNL, strict KLayout DRC vs LVS evidence, multi-corner worst-case aggregation, failure-status refusal, and complete upstream sign-off invalidation.
- **Expanded `tool-profiles.json` and shell wrappers.** Fixed SPICE/Spectre measure and `Circuit:` title-line error regexes, split Calibre DRC/LVS/PEX/PERC profiles, added 18+ AMS/RF/PV/EM/characterization tool profiles, moved `f10 -b` to profile-driven `ensure_args`, and updated all seven `wrap-*.sh` scripts to emit `profile` and `summary_json`.
- **Methodology, schema, and QoR trends.** Stopped double-counting global-process Monte Carlo on `ss`/`ff` corners and added non-Gaussian quantile / Clopper-Pearson guidance; resolved the `analog-architecture` fix-request servicing deadlock; aligned `speed_derate` (`1.5`); corrected open-source tooling claims (SV-RNM, XSPICE `d_cosim`, ngspice transient noise, MCP adapters); added `constraints.supplies[]` and `reliability`/`matching` failure classes to both byte-identical `design_state.schema.json` copies; deepened 9 AMS/RF domain skills (Tian/CMFB/Nyquist, bandgap/comparator/SC/oscillator/LDO, LDE `sa`/`sb`/`sca`/`scb`/`scc`, LVS `VIRTUAL CONNECT` & `m`/`nf`, RLCK & package/bondwire models, via-array & AC RMS/peak EM, open-PDK aging/SHE/PERC boundary, UPF/IBIS/DFT-ATB views); and extended `tools/qor_trends.py` for converter, stability, RF, power-up, matching, and chip-PV metrics.

### Added (CI)

- **ngspice smoke job.** `validate.yml` gains an `ngspice-smoke` job that installs ngspice and
  runs `tests/test_tool_smoke.py`, so the real wrap-ngspice.sh path (divider deck → JSON,
  `vmid` = 0.5 V) runs on every push and PR. The job fails if that test is skipped. The
  `tests` job still runs without ngspice, which keeps the missing-tool fallback covered.

### Changed (README)

- **Diagrams and infographic in the README.** An at-a-glance infographic
  (`docs/assets/at-a-glance-{light,dark}.svg`, picked by colour scheme) and Mermaid
  diagrams of the pipeline with its fix_request loop-backs, the install flow, how a plugin
  works, the `stage-done` sign-off gate, the fix_request lifecycle and the memory flow.

## [1.2.0] — 2026-12-18 — independent review: sign-off gates, tooling, installers, docs

### Changed (version)

- **Version 1.2.0 everywhere.** `package.json`, the marketplace metadata, all 16 plugin
  manifests and skill front matter, the plugin and skill templates, the MCP adapters' default
  `serverInfo` version and the bug-report placeholder now say 1.2.0. They had said 1.0.0
  although `v1.1.0` was already released.

### Added (power-up and chip DRC/ERC gates)

- **`stage-done` power-up gate.** `sim_signoff` needs `sim.power_up` rows when
  `constraints.power_up` is set. `tapeout_signoff` needs `post_layout.power_up` rows when
  `sim.power_up` has any. Every row must have `started: true` and `pass: true`, report no
  back-powering, and keep `startup_time_s` / `inrush_peak_a` within `startup_time_max_s` /
  `inrush_max_a`.
- **`stage-done` chip PV gate.** `integration_signoff` needs `ams_integration.chip_pv` with
  `chip_drc_violations`, `chip_erc_violations` and `chip_antenna_violations` = 0 and
  `chip_density_pass: true`. When `constraints.power_up` is set it also needs
  `ams_integration.power_up_pass: true`. 16 tests pin both gates.

### Changed (default corners and Monte Carlo)

- **Default sign-off corner set.** When the SPEC gives no corners, simulation and post-layout
  sign-off sweep TT/SS/FF/SF/FS × −40/27/125 °C × supply ±10 % instead of the nominal corner.
  `corners.process` is no longer a hard-fail constraint.
- **RC corner pairing.** Post-layout pairs SS-hot with Cworst/RCworst, FF-cold with
  Cbest/RCbest and every other point with typical; extraction writes one netlist per RC corner
  (`pex.netlists_by_rc`) and lists any the PDK lacks (`pex.rc_corners_missing`).
- **Monte Carlo policy.** At least 200 samples at each spec's worst corner (default
  `mc_samples` was 1000 with no corner rule); a spec passes when mean − 3σ (min limit) or
  mean + 3σ (max limit) meets it.
- The SPEC wins key by key; `spec_capture` tags `constraints.corners` / `yield` with
  `source: spec | default | mixed`. The schema (both copies) describes the new keys.

### Added (tape-out gate)

- **`pipeline_config.required_signoffs[]`.** `stage-done` refuses `tapeout_signoff --decision
  proceed` unless the latest history entry of every listed stage is a `proceed`, with evidence
  where the stage needs it. A later `escalate` re-opens a stage. When the key is absent, tape-out
  uses the full analog flow (`architecture_signoff`, `design_review`, `sim_signoff`,
  `layout_check`, `pv_signoff`, `pex_signoff`, `reliability_signoff`). `pipeline_complete`
  applies the same check, including `tapeout_signoff`, when the list is set. The pipeline writes
  the list at intake; shortening it needs the user's approval.

### Added (chip-level DRC/ERC)

- **`chip_drc_erc` stage** in ams-integration, between `power_intent_check` and
  `integration_signoff`. It runs full-chip DRC (block boundaries, top routing, IO and seal ring,
  chip fill) and full-chip ERC across power domains (floating wells, wrong well/substrate ties,
  cross-domain gates without level shifter or isolation, thin-oxide overvoltage, ESD discharge
  paths, supply shorts) with the PDK's chip deck. It also closes every block's
  `waived_to_chip_fill` density waiver.
- **Physical-verification §Chip scope** holds those rules. Integration sign-off now needs
  `chip_drc_violations`, `chip_erc_violations` and `chip_antenna_violations` = 0 and
  `chip_density_pass`, recorded in `ams_integration.chip_pv`, with fix routing by cause.

### Added (ADC/DAC flow)

- **`converter_characterization` stage** in circuit-simulation (ADC/DAC blocks,
  `constraints.converter` set), between `power_up` and `monte_carlo`.
  - Static: INL/DNL by code density (ADC, ramp or arcsine-corrected sine, ≥ 16 hits per code) or
    code sweep (DAC), plus missing codes and monotonicity. It runs under Monte Carlo, because
    mismatch sets linearity.
  - Dynamic: SNR, SNDR, ENOB, SFDR and THD from a coherent FFT with transient noise on, at every
    corner, for a low and a near-Nyquist input. An ideal-quantiser check proves the testbench
    first. DAC glitch and settling, and sigma-delta idle tones and stability, are covered too.
  - Post-layout re-runs it on the extracted netlist.
- **`stage-done` converter gate.** With `constraints.converter` set, `sim_signoff` and
  `tapeout_signoff` are refused unless `sim.converter` / `post_layout.converter` hold numeric
  INL/DNL and at least one dynamic row, every row passes, and every value is inside the limits.
  14 tests pin it.
- analog-architecture captures `constraints.converter` (never deriving a missing limit). The
  schema (both copies) and docs describe it.

### Added (power-up flow)

- **`power_up` stage** in circuit-simulation, between `corner_analysis` and `monte_carlo`. It
  covers blocks with a self-biased reference, a regulator, an oscillator/PLL, a POR or brown-out
  detector, more than one supply, or `constraints.power_up` set. Every run starts from 0 V,
  never a DC operating point, at every corner × supply ramp (SPEC ramps, else 1 µs and 10 ms) ×
  allowed supply sequence. It checks start-up out of the zero-current state, start-up time and
  inrush, POR thresholds, hysteresis and delay (including the slow ramp and a partial power
  cycle), brown-out trip and filter, back-powering and abs-max. Results are one `sim.power_up[]`
  row each, and they gate `sim_signoff`.
- Post-layout re-runs it on the extracted netlist (`post_layout.power_up[]`). ams-integration
  checks chip power-up sequencing (reset order, isolation, no back-powering, brown-out recovery;
  `power_up_pass`). analog-architecture captures `constraints.power_up`, which the schema (both
  copies) now describes. A POR or brown-out block with no thresholds is a `spec_gap`.

### Fixed (sign-off)

- **Spec limits are the user's (G62).** `stage-done` freezes `constraints` at `spec_capture`
  and refuses any later `proceed` after a `*max*` limit was raised or a `*min*` lowered, unless a
  user-approved `pending_approval` (each approval is consumed once) re-freezes it.
- **Every simulated figure has a measuring stage (G56).** `architecture_signoff` needs
  `requires_simulation_recipes.<k>.stage` (or `pre_layout_only`) for each `requires_simulation`
  figure, and a numeric `[min, max]` for every contract key.
- **F10 runs batch only (G58).** `wrap-tool` inserts `-b` for `f10`, so no GUI windows open.
- Architecture ripple budget keeps the PFD reset-pulse floor (G57); per-block sub-budgets are
  re-allocated within the spec before escalating (G61); pipeline child prompts repeat the
  environment and PATH (G63).

- **Evidence-backed sign-off.** A `*_signoff` stage recorded with `--decision proceed` (all but
  `architecture_signoff`) needs `--evidence <summary_json>` from `wrap-tool`. `stage-done`
  re-parses each run's raw log and refuses a run that did not PASS, a missing log, a farm job
  that never ran, and `--metrics` values the run did not measure. History entries now carry
  `metrics` and `evidence`.
- **Wrapper verdicts.** KLayout LVS fails on "netlists don't match"; Magic DRC counts
  violations; netgen (new `tool-profiles.json` profile) fails on mismatch, property errors or no
  verdict and accepts "match with N symmetries"; Calibre with zero rule checks executed fails;
  SPICE measures accept only well-formed numbers (`FAILED` is not 0). A FAIL with exit code 0 is
  a failure everywhere.
- **`stage-done` hardening.** Requires `--confidence`; validates `--decision`,
  `--failure-class` and the inputs it gates on; derives `retry_strategy` from the schema map
  (a conflicting `--retry` is an error); refuses a corrupt `design_state.json` instead of
  starting over; serialises concurrent calls with a lock; writes atomically, keeping the file
  mode. `pipeline_complete` / `pipeline_signoff` refuse while any fix_request is not
  `verified` / `abandoned`.
- **One writer for history and memory.** Agents and skills no longer append `history[]` or write
  `run_state.md` / `experiences.jsonl` themselves; `stage-done` does both, so a stage is
  recorded once and a run has one memory line. Re-validating domains report PASS/FAIL; only the
  pipeline moves a fix_request `fixed → verified`.
- **Farm runs.** A job that ran is never re-run locally or reported as `submit_failed`; its exit
  code comes from a marker the job writes.

### Fixed (tooling)

- **MCP adapters.** Validate arguments (JSON-RPC -32602), keep serving after a failed request,
  kill the whole process tree on timeout, run `.sh` wrappers through bash. The ngspice session
  adapter uses a unique completion marker per command, restarts a dead process and times out.
- **`qor_trends.py`** uses an absolute dB threshold (`--threshold-db`, default 0.5 dB) for
  dB-valued metrics; skips malformed records. **`distill.py`** tolerates wrong-typed fields.

### Fixed (installers and release)

- **Shared generators** (`ides/install_targets.py`) for `install.sh` and `install.ps1`. Foreign
  `AGENTS.md` / `GEMINI.md` / instructions files are backed up before replacement; `opencode.json`
  and `settings.json` are merged (never the top-level OpenCode `model`) and a broken JSON file is
  left untouched. Copilot gets one file per skill (infrastructure's two skills no longer
  overwrite each other). Gemini imports are relative.
- **Paths.** Codex global target is `$CODEX_HOME/AGENTS.md`; OpenCode global target is
  `~/.config/opencode/opencode.json`.
- **`install.sh`** runs on macOS bash 3.2; **`install.ps1`** writes `wrap-tool.cmd` /
  `stage-done.cmd` shims and seeds the memory root; the npm installer writes Windows shims too.
- **Auto-detect** no longer writes project files into `$HOME` or the checkout; a missing
  `~/.claude` only stops an explicit `--ide claude`.
- **Release** tarball ships `ides/`, `memory/`, `bin/` and `package.json`; any semver prerelease
  publishes to npm `next`. The npm package excludes `__pycache__` and runtime memory files.

### Docs

- Requirements (Python at run time), runtime helpers, central memory location, the full
  `design_state.json` key list, history/evidence fields, CI naming rules and local `pytest`.

## [1.2.0] — 2026-12-18 — chipagents-pll-gaps: ChipAgents install + name collisions

### Changed

- **Sign-off gate ordering (G34, G35).** `stage-done` refuses a sign-off recorded out of
  order, gates circuit `topology_selection` on the architecture contract, and refuses
  `device_sizing` until `topology_selection` is recorded.
- **Closed-loop re-budget and PM evidence are enforced (G36-G43).** `stage-done` now orders the gates
  by recency: after any re-budget, a new `architecture_signoff` must come before
  `topology_selection`, and that must come after the latest sign-off before `device_sizing`.
  `sim_signoff` is refused while any `requires_simulation` figure is null or has
  `<k>_source: analytic` in `sim.closed_loop`. The circuit-simulation skill now has
  transistor-level PLL PM recipes (`loop_gain_ac` and `step_fit`). The architecture skill
  budgets Kvco at each lock point and forbids widening a contract without approval. The
  pipeline refuses to mark a fix_request `fixed` without the servicer's `stage-done` entries
  and an independent re-validation, and writes `pipeline.in_flight` before each dispatch.
- **Renamed agents/skills that collided with `digital-chip-design-agents`.** Hosts that
  link agents by file name and skills by directory name (ChipAgents) silently let one
  suite shadow the other. Renamed `infrastructure-orchestrator` →
  `analog-infrastructure-orchestrator`, `pipeline-orchestrator` →
  `analog-pipeline-orchestrator`, and skills `infrastructure`, `memory-keeper`,
  `pipeline-orchestration` → `analog-*`. CI now checks name = file/dir name and rejects
  names used by the digital suite.

### Fixed (PLL run, G44-G55)

- **Measurable figures only (G44).** Architecture lists a `requires_simulation` figure only if every checking stage can measure it; forced-input figures (VCO range needs a vctl sweep) name a recipe or are marked `pre_layout_only`.
- **LVS-clean CDL (G48, G50).** Circuit-design writes no `params:` on `.SUBCKT`, uses deck device names from `pdk.lvs_device_map`, and keeps every port (trim/test pins). Generator defects route to circuit-design.
- **Pipeline cannot exit with open work (G49).** `stage-done --stage pipeline_complete` is refused while a fix_request is open/claimed/fixed and nothing is escalated.
- **Verified means signed off (G51).** Verifying a fix_request re-runs the owning stage's sign-off so its `signoff` flag is recomputed.
- **PEX coverage gate (G52).** Sign-off needs 100% signal-net back-annotation (`pex.annotation_coverage_pct`); hand-editing SPEF is forbidden; missing site flow escalates.
- **Downstream invalidation (G53).** A post-layout netlist change re-runs layout → PV → PEX → post-layout without a second approval.
- **Layout stays pre-DRC (G54).** Custom-layout runs only a quick geometry check and a CDL/layout pin-list check; DRC/LVS/PEX belong to the PV/PEX orchestrators.
- **Post-PEX re-trim (G55).** Post-layout sign-off searches trim codes on the extracted netlist per corner before declaring a miss.

### Fixed (r2 dispatch 1, G21-G23)

- **Contract gate on sizing (R3 Kvco violation).** `stage-done` refuses `device_sizing`/`design_review --decision proceed` unless `--metrics` reports every `architecture.loop_budget.contract` key within its range, so an out-of-contract Kvco can no longer pass silently.
- **Architecture sign-off gate (G33).** The architecture agent's sign-off list now requires `loop_budget.contract`, `requires_simulation` and an acquisition slew `t_slew_s` within the lock time. `stage-done` refuses `architecture_signoff --decision proceed` on a closed-loop design until they hold.
- **Queues keyed by tool name (G32).** `wrap-tool` looks a queue up by `--class`, then the profile/tool name and its `extends` chain (`adice5` → `adice`), then the class, then `default`. adice and spectre share class `spice` but need different site queues.
- **`stage-done` records each stage (G13, G25, G29).** It is a new tool linked next to `wrap-tool`. One call per stage does three things:
  - appends the history entry;
  - hashes the files the stage produced under `artifacts{}`;
  - upserts the memory record (`experiences.jsonl`, `run_state.md`).
  `--used` refuses to record a stage whose input changed since its owner recorded it, and `--verify` checks files on demand. All 16 agents must call it. The pipeline treats a dispatch with no records as not done, and verifies the fix_request's netlists before re-validation.
- **No design reuse from outside the run (G26).** Agents work only from SPEC.md, the design state and the run directory. A reused external design must be named by the spec or the user, and is recorded in `provenance.external_sources`. Trial variants go under `candidates/`.
- **Contract loop-back to architecture (G27).**
  - The loop budget writes `loop_budget.contract` ranges and `requires_simulation`, and budgets the acquisition slew.
  - Circuit-design and simulation open `route_to: analog-architecture` when a measured Kvco or Icp leaves its range, and the pipeline routes those to the architecture orchestrator.
  - PM sign-off must come from a simulated PM.
- **Lint before submit (G28).** `compute.lint` maps a file extension to a linter argv. `wrap-tool` lints matching file arguments, including those inside `bash -c`, and returns LINT_FAIL (exit 4) without submitting. The infrastructure stage discovers the site linters.
- **ChipAgents dropped every analog agent profile (G24).** ChipAgents takes
  `model: small|medium|large`; `install.sh --ide chipagents` now maps the Claude aliases
  (haiku/sonnet/opus) in the installed copies, so all 16 orchestrators load again.

- **Wrapper not found after install (G21).** `install.sh` / `install.mjs` link
  `wrap-tool` into `${ANALOG_AGENTS_BIN:-~/.local/bin}`; all orchestrators call `wrap-tool`
  (absolute path in `compute.wrapper`) instead of a repo-relative path, and must escalate
  rather than write their own wrapper. The wrapper finds `design_state.json` in a parent dir.
- **`compute` written off-schema (G22).** `compute_discovery` gives the exact object, and
  passes only on `wrap-tool --check` ok plus a probe job with a job id.
- **Site scheduler flags (G23).** `compute.submit` (argv template) replaces the built-in
  submit flags, e.g. LSF `bsub -K`; `compute.job_setup` runs before the tool in the job;
  `Job ID: <n>`-style submit output is parsed.

### Added

- **`install.sh --ide chipagents`.** Registers the checkout as a ChipAgents marketplace
  and installs/updates all plugins via the ChipAgents plugin CLI
  ([`installation.md`](installation.md) Option E).
- **Generic EDA wrapper.** `plugins/infrastructure/tools/wrap-tool.py -- <cmd>` runs any tool
  locally or (`--farm`, implied when `compute.required`) as one blocking LSF / Slurm / SGE job
  from `pipeline_config.compute`, and prints the compact JSON with a `job` ledger entry.
  Parsing is data: `tool-profiles.json` (ADICE, Spectre, Calibre DRC/LVS/PEX with WARN at 0
  rulechecks, StarRC, Quantus, ngspice, Xyce, generic), extendable per site with
  `WRAP_TOOL_PROFILES`. Proprietary tools use it only (no MCP config). New infrastructure stage
  `compute_discovery` writes `pipeline_config.compute`; with `required: true` version probes run
  in one scheduler job. Shared `## Compute` section in all 16 orchestrators (CI test).
- **Schema shipped in a plugin.** `design_state.schema.json` now lives in
  `plugins/meta/skills/analog-pipeline-orchestration/`; `docs/design_state.schema.json` is an
  identical copy (CI identity check). New keys: `pipeline_config.compute`,
  `pipeline_config.max_hygiene_iterations`, `hygiene_iteration_count`, `jobs[]`,
  `constraints.closed_loop` / `parasitic_margin` / `ground_domains` /
  `manufacturing_grid_um`, `sim.closed_loop`, `post_layout.closed_loop`,
  `physical_verification.density_disposition`, fix_request `fix_class` and status `verified`.
- **Tests.** `tests/test_wrappers.py` (fake tools + fake `bsub`), `tests/test_schema.py`,
  `tests/test_memory_root.py`.

### Changed (infrastructure, phase 2)

- **SPICE critical path.** `environment_validation` accepts any of ngspice, Xyce, Spectre,
  ADICE or HSPICE (and proprietary layout/PV tools for layout flows); none is individually
  mandatory. [`pdk_support.md`](pdk_support.md) adds a "foundry PDK via site setup" tier.
- **Memory root.** No fallback to a repo or workspace `memory/` (the resolver exits non-zero
  instead); installed agents run `memory_root.py` from the installed `analog-memory-keeper`
  skill directory. Domains whose names the digital suite also uses are stored as
  `analog-architecture/` and `analog-infrastructure/` (seed dirs unchanged; old dirs in the
  central analog root are renamed on first resolution). `distill.py` domain names follow.

## [1.1.0] — 2026-06-09 — central memory root

No changelog entry was written at release time; this one is rebuilt from the commits
between `v1.0.3` and `v1.1.0`.

- **Machine-level memory root.** Agent memory moves out of the working directory into a
  central root shared by every project; the repo's `memory/` becomes the seed the installers
  copy in.
- **Explicit memory root honoured verbatim.** A root given explicitly is used as given and
  not auto-created.
- **Docs.** A two-tier memory system overview (`docs/memory_system.md`), linked from the
  README.

## [1.0.3] — 2026-06-07 — feat/predictive-pdks: add freepdk45 + asap7

### Added

- **Predictive / academic PDK tier (`freepdk45`, `asap7`).** Added a distinct tier
  in [`docs/pdk_support.md`](pdk_support.md) for `freepdk45` (NCSU 45 nm planar bulk)
  and `asap7` (ASU/ARM 7 nm FinFET): predictive, educational, **non-manufacturable**,
  not distributed via `open_pdks`, and not silicon-proven (limited corner/statistical
  data). The two names are wired by name through the `## Supported Tools` sections of
  the circuit-design, custom-layout, physical-verification, and infrastructure SKILLs
  (plus the infrastructure orchestrator), the `constraints.pdk` comment in
  [`design_state_schema.md`](design_state_schema.md), and per-domain
  `memory/<domain>/knowledge.md` quirk notes (FinFET quantized-fin sizing, multi-Vt,
  multi-patterning DRC, predictive PEX/EM/reliability caveats). Neither is an RF/EM
  target — `ihp-sg13g2` remains the open RF/SiGe PDK. `design_state.schema.json` needs
  no change (`pdk` is a free-form string).

## [1.0.3] — 2026-06-07 — feat/agent-auto-detect: detect the AI agent platform and install natively

### Added

- **Auto-detection of installed AI coding agents.** Running the installer with no
  `--ide` flag now detects which of the five supported agents (Claude Code, OpenAI
  Codex, OpenCode, Gemini, GitHub Copilot) are present, prints what it found and
  where each would write, and installs to them after a confirmation prompt. An
  agent counts as installed if its CLI is on `PATH` **or** its config directory
  exists (`~/.claude`, `~/.codex`, `~/.config/opencode`, `~/.gemini`); Copilot is
  project-scoped and detected via the `gh` / `copilot` CLI. New `bin/detect.mjs`
  is the single source of truth for the detection signatures (mirrored natively in
  `install.sh` / `install.ps1`).
- **`--yes` / `-y` (sh, mjs) and `-Yes` (ps1)** to skip the confirmation prompt;
  detection also auto-proceeds in non-interactive shells (CI, pipes).

### Changed

- **`bin/install.mjs` now installs all five targets natively in Node — no Python
  dependency.** Ported from digital-chip-design-agents: the Copilot / Gemini /
  OpenCode / Codex generators run at install time from the `plugins/` SKILLs.
  Gemini and OpenCode embed runtime file references, so under `npx` the referenced
  payload is copied to a durable `~/.analog-chip-design-agents/payload/<version>/`
  so references survive package-dir reclamation. Explicit `--ide` (including
  `all`) bypasses detection.
- **`install.sh` / `install.ps1` rewritten to parity** with the npm installer:
  detection-by-default, `--ide`/`-IDE` (`claude|copilot|gemini|opencode|codex|all`),
  `--global`, `--yes`/`-y` (`-Yes`), and per-IDE native generation. They still
  require `python3` (the Claude block reads plugin versions and merges
  `settings.json`); the fully Python-free path is the npm installer. The previous
  Claude-only `claude plugin install` marketplace wrapper (and its `--list` /
  positional-plugin args) is removed.
- **`ides/` is now install-time templates, not committed exports.** The Copilot
  header + `applyto-map.json`, `gemini-header.md`, `opencode-base.json`, and Codex
  header drive install-time generation. Removed `tools/export_ides.py`, its CI
  freshness gate in `validate.yml`, its pytest suite, and the committed
  `ides/gemini/GEMINI.md` / `ides/opencode/AGENTS.md` mirrors — `plugins/` remains
  the single source of truth.
- **`README.md`** documents auto-detection, the `--yes` flag, per-IDE explicit
  install, and that the npm path installs every supported target with no Python.

## [1.0.2] — 2026-06-06 — npm trusted publishing

Rebuilt from the commits between `v1.0.1` and `v1.0.2`.

- **npm publishing through OIDC trusted publishing.** The release workflow publishes without
  a stored npm token.

## [1.0.1] — 2026-06-06 — npm package and release workflow

Rebuilt from the commits between `v1.0.0` and `v1.0.1`.

- **npm package.** `npx analog-chip-design-agents` installs the suite; pushing a tag builds
  and publishes a release.
- **Pinned actions.** Every GitHub Action in the workflows is pinned to a commit SHA.
- **Hardening.** setup-node input fixed, tag handling hardened, `--ide` guarded.
- **Docs.** PLAN, FUTURE_WORK and the README updated to match the finished implementation.

## [1.0.0] — 2026-06-06 — Repo quality: schema, tests & end-to-end harness

### Added

- **Machine-readable `design_state.json` schema.** `docs/design_state.schema.json` (JSON Schema
  2020-12) encodes the enums, required fields, and the `failure_class → retry_strategy` map. CI now
  validates the example fixtures against it via `jsonschema`, replacing ~115 lines of hand-rolled,
  drift-prone enum checks in `validate.yml`. A negative fixture under
  `plugins/meta/skills/pipeline-orchestration/examples/invalid/` proves the schema rejects bad input.
- **End-to-end validation harness** (closes the deferred item in [`FUTURE_WORK.md`](FUTURE_WORK.md)).
  `tests/e2e/run_pipeline.py` is a dependency-free replica of the meta dispatch rules that drives
  `design_state.json` through `open → claimed → fixed`, honouring `route_to`/`created_by` routing,
  the cross-domain iteration cap, the checkpoint gate, and the sign-off criteria. Two reference
  designs under `examples/designs/` (`ldo_pm`, `lna_nf`) serve as worked examples; `tests/test_e2e.py`
  asserts sign-off, cap escalation, checkpoint gating, intake halt, and schema-validity of emitted
  state.
- **Python tool test suite.** `tests/` adds pytest coverage for the previously untested
  `tools/qor_trends.py`, `tools/export_ides.py`, and the memory-keeper `distill.py`, run by a new
  `tests` CI job.
- **CI: `ides/` freshness gate.** `validate.yml` now runs `tools/export_ides.py --check` so the
  generated multi-IDE exports cannot silently drift from the `plugins/` SKILLs. Push/PR branch
  triggers were aligned (dropped the stale `master`).
- **Real tool path: ngspice smoke test.** A PDK-independent deck
  (`examples/designs/ldo_pm/smoke/divider.sp`) runs through
  `plugins/infrastructure/tools/wrap-ngspice.sh` in `tests/test_tool_smoke.py` (skipped where the
  binary is absent), promoting ngspice from detect-only to *smoke*. New coverage matrix at
  [`pdk_support.md`](pdk_support.md) makes the detect-only vs run-in-loop boundary explicit
  (partially addresses the deferred *deeper tool / PDK coverage* item).

## [1.0.0] — 2026-06-06 — Phase 7: RF/EM cross-domain integration

### Added

- **RF wired into the meta cross-domain `fix_request` loop.** `rf-design` is no longer a
  terminal/branch consumer — it is now a cross-domain **producer**. After its stage-local caps
  (`topology_matching` for a spec/stability miss, `harmonic_balance` for non-convergence) are
  exhausted and the block still misses spec, the `rf-design-orchestrator` **opens** a `fix_request`
  (`created_by: rf-design-orchestrator`, `failure_class: spec_violation`, `retry_strategy: refine`)
  routed to `circuit-design` (device-level rework) or `em-modeling` (an on-chip passive is the
  limiter — low Q / under-spec SRF). User escalation is now reserved for a genuine `spec_gap` or a
  cross-domain-cap hit.
- **`em-modeling` as a cross-domain servicer.** `em-modeling` now **services** rf-design-raised
  `fix_request`s (`route_to: em-modeling`): claims the entry (`open→claimed`), re-solves the passive
  toward a higher-Q / higher-SRF target, republishes the `em` block (Touchstone + fitted lumped
  model), and closes it (`status: fixed`) with a `circuit_response` (`files_changed` = the
  republished Touchstone / fitted-model artifacts). It still never *opens* a `fix_request` itself.
- **Meta wiring.** `plugins/meta` (pipeline-orchestration skill + pipeline-orchestrator agent) add
  `rf-design-orchestrator` to the `created_by` enum and `em-modeling` to the `route_to` enum; the
  participants table, ownership rules, and dispatch pattern add em-modeling as a servicer and
  rf-design as the re-validation target (re-validation is selected by `created_by`). Spawn forms add
  `analog-design-em:em-modeling-orchestrator` (servicer) and `analog-design-rf:rf-design-orchestrator`
  (re-validation).
- **Schema + fixture.** `docs/design_state_schema.md` rewrites the RF emphasis tier from
  "terminal/deferred" to the now-wired cross-domain routing. The CI fixture
  `plugins/meta/skills/pipeline-orchestration/examples/design_state.fix_request.json` gains a
  representative RF→em-modeling fix_request (NF limited by inductor Q, serviced by an EM re-solve and
  re-validated by RF).

### Notes

- Reuses the existing `failure_class: spec_violation → retry_strategy: refine` mapping — no new
  failure-class enum, so `validate.yml` (`VALID_FR_FAILURE` / `RETRY_STRATEGY_MAP`) is unchanged.
- Closes the sole RF/EM enhancement deferred from Phase 5 (see [`FUTURE_WORK.md`](FUTURE_WORK.md)).
  The remaining deferred items are the end-to-end validation harness and deeper tool/PDK coverage.
- `ides/` regenerated from the updated RF/EM SKILLs via `tools/export_ides.py`.

## [1.0.0] — 2026-06-06 — Phase 6: integration & polish

### Added

- **`analog-design-ams-integration` — mixed-signal top integration (implemented).** The last
  skeleton domain is filled in. Six stages (`ip_qualification → top_assembly →
  boundary_connect_rules → chip_level_ams_sim → power_intent_check → integration_signoff`) qualify
  signed-off analog/RF/digital IP, assemble the mixed-signal top (netlist + IO/ESD ring + supply
  network), define explicit top-level connect/level-shifter rules, run chip-level AMS co-sim, and
  check power intent through a human-approval sign-off (chip tape-out gate). Full per-stage Domain
  Rules, QoR gates, Common-Issues tables, constraint validation, and memory wiring. **Wired into
  the meta cross-domain loop:** opens fix_requests routed to `custom-layout` (top-LVS/connectivity,
  `failure_class: connectivity`), `circuit-design` (block functional/spec miss, `functional`/
  `spec_violation`), or `behavioral-modeling` (connect-module/RNM divergence, `functional`); the
  pipeline-orchestrator re-validates via the ams-integration orchestrator. Writes the new
  `ams_integration` block (`top_netlist`, `top_lvs_errors`, `ams_sim_pass`, `connect_rule_errors`,
  `functional_coverage_pct`, `power_intent_pass`, `esd_ring_complete`, `island_isolation_pass`).
- **Meta wiring.** `plugins/meta` (skill + pipeline-orchestrator agent) add
  `ams-integration-orchestrator` as a fix_request producer and a re-validation dispatch target.
  `docs/design_state_schema.md` adds the `ams_integration` block and describes its downstream
  cross-domain routing. `memory/ams-integration/knowledge.md` seeded with known patterns
  (`distill.py` already registered the domain + its `top_lvs_errors`/`ams_sim_pass`/
  `connect_rule_errors` metrics).
- **Distribution.** `install.sh` / `install.ps1` — one-step installers that register the
  marketplace and install every plugin read from `.claude-plugin/marketplace.json` (supports a
  `--list` flag and an explicit plugin subset).
- **Multi-IDE export.** `ides/` (Copilot / Gemini / OpenCode / Codex) generated from the plugin
  SKILLs by `tools/export_ides.py` (with a `--check` mode for CI); `plugins/` stays the source of
  truth.
- **Tooling.** `tools/qor_trends.py` — trends analog/RF QoR metrics (`dc_gain_db`,
  `phase_margin_deg`, `nf_db`, `power_mw`, `mc_yield_sigma`, `ir_drop_pct`, the ams-integration
  metrics, …) across runs from the per-domain `experiences.jsonl`, with regression alerts and
  `--group-by pdk|tool|domain`.
- **Release CI.** `.github/workflows/release.yml` — on a `v*` tag (or manual dispatch), reuses
  `validate.yml` as a gate, packages the marketplace (tar.gz + zip), and publishes a GitHub Release
  with auto-generated notes.

### Notes

- Wiring **RF/EM** into the meta fix_request loop remains a separate deferred enhancement
  (see [`FUTURE_WORK.md`](FUTURE_WORK.md)); only `ams-integration` gains meta wiring in this phase.
- All 16 plugins are now fully implemented — Phase 6 completes the roadmap.

## [1.0.0] — 2026-06-06 — Phase 5: RF & EM

### Added

- **`analog-design-rf` — RF/mmWave design (implemented).** Seven stages (`rf_spec →
  topology_matching → sparameter_analysis → harmonic_balance → noise_linearity →
  loadpull_optimization → rf_signoff`) closing an LNA/mixer/VCO/PLL/PA block against the
  `rf_specs` table across corners — S-parameter + Rollett `K`-factor stability, harmonic balance,
  Pnoise/PAC noise & IP3, and load-pull for PAE/EVM. **Terminal/branch consumer:** loop-backs are
  stage-local (spec/stability → `topology_matching`, ×2; convergence → `harmonic_balance`, ×2); it
  does **not** open cross-domain fix_requests. Reads the `em` block (Touchstone + fitted lumped
  model) as a **fixed passive data dependency**; when a passive is the limiter it escalates to the
  user recommending an EM re-solve. Writes the expanded `rf` block (`nf_db`, `gain_db`, `iip3_dbm`,
  `phase_noise_dbc_hz`, `p1db_dbm`, `pae_pct`, `evm_pct`, `k_factor`, `s11_db`).
- **`analog-design-em` — EM modeling (implemented).** Seven stages (`em_setup →
  geometry_definition → meshing → em_solve → sparameter_extraction → model_fitting → em_signoff`)
  solving an on-chip passive/antenna, extracting a **passive** (hard-gated) Touchstone S-matrix, and
  fitting a lumped equivalent for circuit-level RF sim. Terminal/branch producer: loop-backs are
  stage-local (passivity/fit → `meshing`/`geometry_definition`, ×2); a fundamental geometry/stackup
  gap escalates. Publishes the new `em` block (`touchstone`, `fitted_model`, `q_factor`, `srf_ghz`,
  `fit_error_pct`, `passivity_pass`) that rf-design consumes.
- **Memory seeds.** `memory/{rf,em}/knowledge.md` seeded with known patterns; `distill.py` already
  registered both domains and their metrics.
- **Schema docs.** `docs/design_state_schema.md` per-domain merged fields now carry the fuller `rf`
  block and the new `em` block, with a flow note describing the `em → rf` data dependency and the
  terminal-consumer status of the RF emphasis tier.

### Notes

- RF/EM are deliberately **not** wired into the meta `fix_request` loop (no `route_to`/`created_by`/
  `failure_class` enum changes) — mirroring the `architecture` and `characterization` precedent.
  The alternative (automating RF↔circuit-design and em↔rf re-solves via fix_requests) is recorded
  as a deferred enhancement in [`FUTURE_WORK.md`](FUTURE_WORK.md).
- The remaining 1 domain (Phase 6: `ams-integration`) stays **skeleton** SKILL/orchestrator.

## [1.0.0] — 2026-06-06 — Phase 4: sign-off depth

### Added

- **`analog-design-reliability` — reliability (implemented).** Six stages (`em_analysis →
  ir_drop → esd_check → latchup_check → aging_analysis → reliability_signoff`) with EM
  current-density margin, power-grid IR-drop, ESD path coverage, latch-up tap/guard-ring checks,
  and HCI/NBTI aging on the extracted netlist. **Opens** fix_requests → custom-layout (EM/IR,
  `failure_class: drc_lvs`) or circuit-design (ESD/aging, `failure_class: spec_violation`). Writes
  the `reliability` block (`em_margin_pct`, `ir_drop_pct`, `esd_violations`).
- **`analog-design-characterization` — characterization (implemented).** Seven stages
  (`char_setup → timing_char → power_char → noise_char → liberty_generation → model_validation →
  char_signoff`) characterizing timing/power/noise across PVT corners, emitting validated Liberty
  (`.lib`) + behavioral models with model-vs-SPICE and monotonicity gates. Terminal consumer:
  loop-backs are stage-local (`model_validation → char_setup`, ×2); a fundamental gap escalates to
  the user rather than opening a cross-domain fix_request. Writes the `char` block (`lib`,
  `lib_arcs`, `char_error_pct`, `corners_covered`).
- **Memory seeds.** `memory/{reliability,characterization}/knowledge.md` seeded with known
  patterns; `distill.py` already registered both domains and their metrics.
- **Schema docs.** `docs/design_state_schema.md` per-domain merged fields now carry the fuller
  `reliability` and `char` blocks, and the flow note extends through the sign-off-depth tier.

### Notes

- The remaining 3 domains (Phases 5–6: `rf`, `em`, `ams-integration`) stay **skeleton**
  SKILL/orchestrators. *(Phase 5 since implemented `rf` and `em`; only `ams-integration` remains.)*

## [1.0.0] — 2026-06-06 — Phase 3: physical-design tier

### Added

- **`analog-design-layout` — custom layout (implemented).** Six stages (`layout_floorplan →
  device_generation → analog_placement → analog_routing → layout_finishing → layout_check`)
  with common-centroid/interdigitation matching, symmetric placement, shielded routing, and
  pre-DRC checks. **Services** fix_requests routed to custom-layout (DRC/LVS repair, parasitic
  reduction). Writes the `layout` block.
- **`analog-design-physical-verification` — physical verification (implemented).** Five stages
  (`drc → lvs → antenna_erc → density_dfm → pv_signoff`) with Magic/KLayout DRC, Netgen LVS,
  antenna/ERC, and density checks. **Opens** fix_requests → custom-layout
  (`failure_class: drc_lvs`/`connectivity`, `route_to: custom-layout`). Writes the
  `physical_verification` block.
- **`analog-design-extraction` — parasitic extraction (implemented).** Five stages
  (`extraction_setup → rc_extraction → coupling_extraction → netlist_back_annotation →
  pex_signoff`) building the back-annotated PEX netlist; the `pex_signoff` checkpoint; flags
  large parasitic degradation to custom-layout. Writes the `pex` block.
- **`analog-design-post-layout` — post-layout sign-off (implemented).** Five stages
  (`pex_netlist_assembly → post_layout_corner_sim → spec_reverification → margin_analysis →
  tapeout_signoff`) re-closing specs on the extracted netlist; the `tapeout_signoff`
  human-approval checkpoint. **Opens** fix_requests → custom-layout (parasitic) or
  circuit-design (fundamental). Writes the `post_layout` block.
- **Meta fix_request routing (enhanced).** Added `custom-layout` to the `route_to` enum and
  `drc_lvs`/`connectivity` to the fix_request `failure_class` enum (and to `VALID_FR_FAILURE`
  in CI); added `custom-layout-orchestrator` as a servicer plus physical-verification/
  parasitic-extraction producers to the participants/dispatch wiring, closing the
  DRC/LVS→layout and parasitic→layout repair loops.
- **Memory seeds.** `memory/{layout,physical-verification,extraction,post-layout}/knowledge.md`
  seeded with known patterns; `distill.py` already registered the four domains and metrics.
- **Schema docs.** `docs/design_state_schema.md` per-domain merged fields now carry the fuller
  `layout`/`pex`/`post_layout` blocks and a new `physical_verification` block.

### Notes

- The remaining 5 domains (Phases 4–6) stay **skeleton** SKILL/orchestrators.

## [1.0.0] — 2026-06-06 — Phase 2: architecture, modeling & AMS verification

### Added

- **`analog-design-architecture` — analog architecture (implemented).** Five stages
  (`spec_capture → signal_chain_budgeting → topology_partitioning → behavioral_feasibility →
  architecture_signoff`) with Friis noise / IIP3-cascade budgeting rules, per-block power/area
  allocation, QoR gates keyed to `constraints.specs`/`rf_specs`/`area_um2`, the
  `architecture_signoff` checkpoint, and memory wiring. As the upstream domain it writes the
  `architecture` block to `design_state.json`; circuit-design reads `architecture.blocks[].specs`
  as its per-block spec source.
- **`analog-design-modeling` — behavioral / AMS modeling (implemented).** Six stages
  (`model_planning → va_authoring → model_compilation → connect_rule_setup → model_validation →
  model_signoff`) with Verilog-A/OSDI (OpenVAF) authoring + convergence rules, connect-module
  setup, model-vs-SPICE accuracy/speed-up/RNM-coverage gates, fix-request-servicing mode (it
  services model faults routed from AMS verification), and memory wiring.
- **`analog-design-ams-verification` — AMS verification (implemented).** Six stages
  (`ams_testbench → connect_module_setup → analog_digital_cosim → rnm_regression →
  coverage_closure → ams_signoff`) with cocotb co-sim, RNM regression, functional-coverage
  closure, and the fix-request-opening flow. Opens `fix_request`s with an optional `route_to`
  hint routed to behavioral-modeling (model fault) or circuit-design (circuit fault).
- **Meta fix_request routing (enhanced).** Added the optional `route_to` field to the
  `fix_request` schema and taught the pipeline-orchestrator to dispatch the chosen servicer
  (circuit-design by default, behavioral-modeling when indicated), closing the AMS→modeling
  repair loop. Existing fixtures unchanged (the field is optional; legacy routing preserved).
- **Memory seeds.** `memory/architecture/knowledge.md`, `memory/modeling/knowledge.md`, and
  `memory/ams-verification/knowledge.md` seeded with known patterns; `distill.py` already
  registered the three domains and their metric fields.
- **Schema docs.** `docs/design_state_schema.md` per-domain merged fields now include the
  `architecture`, `modeling`, and `ams` blocks.

### Notes

- The remaining 9 domains (Phases 3–6) stay **skeleton** SKILL/orchestrators.

## [1.0.0] — 2026-06-06 — Phase 1: core analog spine

### Added

- **`analog-design-meta` — pipeline orchestration (implemented).** Authoritative
  `design_state.json` schema at `format_version "1.0"`: the analog/RF `constraints` schema
  (supply, `specs`, `rf_specs`, PVT + mismatch `corners`, `yield`), the analog `fix_request`
  schema (`spec_violation | convergence | functional | yield`, `suspected_circuit`,
  `circuit_response`), failure-classification → retry-strategy mapping, per-stage `history[]`,
  iteration cap, and approval checkpoints. Ships the `pipeline-orchestrator` agent and two
  worked fixtures (`examples/design_state.fix_request.json`, `examples/design_state.checkpoint.json`).
- **`analog-design-circuit` — circuit (schematic) design (implemented).** Six stages
  (topology_selection → device_sizing → biasing → schematic_capture → pre_layout_erc →
  design_review) with gm/Id sizing rules, QoR gates, common-issue tables, fix-request-servicing
  mode, constraint validation, the `schematic_signoff` checkpoint, and memory wiring.
- **`analog-design-simulation` — circuit simulation (implemented).** Eight stages
  (testbench_setup → dc_op → ac/transient/noise → corner_analysis → monte_carlo → sim_signoff),
  opening `fix_request`s (spec_violation / yield) routed to circuit-design, with corner/MC
  closure rules and memory wiring.
- **`analog-design-infrastructure` — infrastructure + memory-keeper (implemented).**
  Six-stage tool detection/install/wrapper/MCP/validation flow for analog/RF tools; the
  `memory-keeper` skill plus `distill.py` (registers all 16 domains incl. `infrastructure`);
  output-filtering wrappers (`wrap-ngspice/xyce/magic/klayout/netgen/openvaf/openems.sh`); MCP
  batch adapter + interactive ngspice **session** adapter; and 8 MCP config snippets.
- **Memory system**: `memory/README.md`, seeded `knowledge.md` for `circuit`, `sim`,
  `infrastructure`, `meta`, and `memory/designs/.gitkeep`.
- **CI** (`validate.yml`): added `design_state.json` fixture validation (analog `fix_request`
  + checkpoint schemas, history `failure_class`→`retry_strategy` mapping) and the
  infrastructure-memory integration check (`knowledge.md` + `distill.py` registration).

### Notes
- The other 12 domains remain Phase 0 skeletons until their implementation phase (PLAN.md §12).
- Provisional §13 defaults from Phase 0 are unchanged (prefix `analog-design-`, 16 plugins, MIT, sky130-primary).

## [1.0.0] — 2026-06-06 — Phase 0: skeleton & conventions

### Added

- **Repository plan** (`PLAN.md`): full roadmap for an analog/mixed-signal + RF
  Claude Code marketplace mirroring `digital-chip-design-agents` — 16 plugins
  (14 design domains + `infrastructure` + `meta`), per-domain stages/QoR/loop-backs,
  open-source and proprietary tool coverage, the analog `design_state.json` schema,
  and a 6-phase implementation roadmap.
- **Marketplace registry** (`.claude-plugin/marketplace.json`): all 16 plugins
  registered under the `analog-design-<domain>` prefix, marketplace name
  `analog-chip-design-agents`, version `0.1.0`.
- **16 plugin skeletons** (`plugins/<domain>/`): each with a `.claude-plugin/plugin.json`
  manifest, a skeleton `SKILL.md` (frontmatter, purpose, supported open-source +
  proprietary tools, stage sequence, QoR metrics, output requirements), and a
  skeleton orchestrator agent (stage sequence, loop-back rules, sign-off criteria).
  Detailed per-stage Domain Rules and memory/`design_state.json` wiring are deferred
  to each domain's implementation phase.
  - `infrastructure` additionally registers the `memory-keeper` skill.
- **CI** (`.github/workflows/validate.yml`): validates every `plugin.json`,
  `marketplace.json` path resolution, SKILL.md required sections, orchestrator
  frontmatter + required sections, and count consistency (agents == marketplace == 16,
  skills ≥ 16). Extended in later phases for `design_state.json` fixtures, IDE configs,
  and memory integration.
- **Shared state schema** (`docs/design_state_schema.md`): the analog/RF
  `design_state.json` constraints schema (electrical + RF specs, PVT + mismatch
  corners, yield) and per-domain merged fields.
- **Templates** (`templates/`): `SKILL.template.md`, `orchestrator.template.md`,
  and `plugin.template.json` for adding/implementing plugins.
- **Project docs**: `README.md` (marketplace overview + plugin table + phase status),
  `CONTRIBUTING.md` (standards, local validation, PR checklist).

### Notes — decisions adopted from PLAN.md §13

These provisional defaults were used to scaffold Phase 0 and can be revisited before
the domains are fleshed out:

- Plugin prefix: `analog-design-<domain>`.
- Plugin count: **16** (kept `post-layout` sign-off as a standalone plugin).
- License: MIT; same author/homepage/repository convention as the reference repo.
- Default open PDKs targeted: sky130 (primary), gf180mcu, ihp-sg13g2 (RF/SiGe);
  proprietary foundry PDKs are detect-only.
