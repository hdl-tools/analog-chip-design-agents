---
name: circuit-simulation
description: >
  Analog circuit simulation — testbench setup, DC operating point, AC, transient, noise,
  stability, PVT corners, and Monte-Carlo yield analysis, ending in electrical-spec
  sign-off. Use when verifying an analog block's specs across corners, debugging
  convergence, or closing Monte-Carlo yield on a SPICE netlist.
version: 1.2.0
author: hdl-tools
license: MIT
allowed-tools: Read, Write, Bash
---

# Skill: Circuit Simulation

## Invocation

- **If invoked by a user** presenting a simulation/spec-closure task: immediately spawn the
  `analog-chip-design-agents:circuit-simulation-orchestrator` agent and pass the full user
  request and any available context. Do not execute stages directly.
- **If invoked by the `circuit-simulation-orchestrator` mid-flow**: do not spawn a new
  agent. Treat this file as read-only — return the requested stage rules, sign-off criteria,
  or loop-back guidance.

## Pre-run Context

Before executing or advising on **any** stage, read the following if they exist:

1. `<MEM>/sim/knowledge.md` — known convergence fixes, successful solver options, corner
   pitfalls, PDK model quirks.
2. `<MEM>/sim/run_state.md` — current run identity for resume-after-interruption.

## Purpose

Verify an analog block's electrical specifications across the full PVT + mismatch space and
close Monte-Carlo yield. Eight stages with explicit QoR gates. On a spec violation that the
testbench cannot resolve, this domain opens a `fix_request` routed to circuit-design by the
analog-pipeline-orchestrator.

---

## Supported EDA Tools

### Open-Source
- **ngspice** (`ngspice`) — DC/AC/tran/noise; `.measure`, `.dc`, `.ac`, `.noise`, `.tran`
- **Xyce** (`Xyce`) — parallel SPICE for large netlists and big Monte-Carlo sweeps
- **gnucap** (`gnucap`) — general circuit analysis
- **Qucs-S** (`qucs-s`) — simulation front-end driving ngspice/Xyce
- **PySpice** (`python -m PySpice`) — scripted corner/Monte-Carlo orchestration and post-processing
- **Repo AMS utilities** — `tools/ams_stability.py` (Tian bidirectional loop-gain probe `.subckt tian_probe` & stability metric extractor) and `tools/ams_converter.py` (IEEE 1241/1658 coherent planner, FFT, INL/DNL, Clopper-Pearson MC yield bounds)

### Proprietary (detect-only — never installed)
- **Cadence Spectre / Spectre X / APS** (`spectre`) — industry analog simulator
- **Synopsys HSPICE** (`hspice`) / **PrimeSim** (`primesim`) / **FineSim** (`finesim`)
- **Siemens AFS (Analog FastSPICE)** (`afs`) / **Eldo** (`eldo`)
- **Silvaco SmartSpice** / **Empyrean ALPS / NanoSpice**
- **ADICE** — load the `adice-reference` skill (when installed) for invocation, corner,
  op-point and tolerance syntax; the rules below call out where it differs from SPICE

---

## Stage: testbench_setup

### Domain Rules
1. Build a reusable testbench: stimulus sources, loads, supply, and `.param`-driven corner/temperature hooks.
2. Include the PDK model library with corner-selectable statements (tt/ss/ff/sf/fs) using the target simulator's own library/section mechanism (SPICE `.lib <file> <section>`, Spectre `include ... section=`, ADICE `lib` + corner per `adice-reference`) — do not assume `.lib` syntax carries across simulators.
3. Define `.measure` statements for every spec (gain, GBW, PM, noise, offset, settling, power) — never read specs by eye.
4. Use realistic load and source impedance from the block spec; document assumptions.
5. Keep one testbench per analysis where solver settings differ (e.g. tran vs noise).
6. Apply `design_state.constraints.parasitic_margin`: add `node_cap_f` on every high-speed / high-impedance node (or check speed specs at `speed_derate`); record a WARN when the key is absent.
7. Closed-loop blocks (`constraints.closed_loop` set): the testbench divider / feedback must support **every** N in `closed_loop.n_values`; no N may be skipped at transistor level.
8. Run each job in its own run directory (some simulators write side files into the working directory), and fix solver tolerances and verify the post-processing script on one job **before** launching a sweep.

### QoR Metrics to Evaluate
- All specs covered by a `.measure` (no manual reads)
- Testbench netlists cleanly (no missing models/params)

### Output Required
- Testbench netlist(s) with parameterised corner hooks
- `.measure` block covering every spec

---

## Stage: dc_op

### Domain Rules
1. Solve the DC operating point; confirm every device is in its intended region. If the simulator's op-point report has no region field (e.g. ADICE), derive it from |Vds| − |Vdsat|.
2. Check node voltages against expected bias; flag devices within 50 mV of triode.
3. Verify bias-current mirrors match expected ratios.
4. On non-convergence: apply `.nodeset`/`.ic`, raise `gmin`/`gmin steps`, enable source stepping before declaring failure.

### QoR Metrics to Evaluate
- All amplifying devices in saturation (Vds − Vdsat ≥ 50 mV)
- Bias currents within ±5% of target
- Convergence achieved

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| DC non-convergence | `.nodeset` key nodes; `gmin stepping`; `source stepping` |
| Device in triode | Feed back to circuit-design (re-bias) |

### Output Required
- DC operating-point report (per-device region, Id, Vds, Vgs)

---

## Stage: ac_analysis

### Domain Rules
1. Run `.ac` over a decade range spanning DC to ≥ 10× expected GBW.
2. Measure DC gain, GBW (unity-gain frequency), phase margin, and gain margin.
3. For feedback blocks, break the loop with **Tian's bidirectional probe** (Spectre `stb` / `iprobe`, or ngspice `tools/ams_stability.py emit-subckt` + `analyze`), which preserves DC bias, loading impedance, and bidirectional Miller/resistive reverse transmission without orientation ambiguity. For fully-differential stages, verify **both** the differential loop and every **CMFB loop** independently. Check for multiple unity-gain crossings or conditional stability (Nyquist encirclement of $-1 + j0$, plus large-signal transient step verification whenever phase dips below $-180^\circ$ before UGF). For sampled / PLL loops use PSS+PAC (or the simulator's equivalent) when available; otherwise build L(s) from transistor-extracted Kvco, Icp and loop-filter Z(s) and include **every** pole (bias-mirror / V2I poles inside the VCO, loop-filter poles) — record which method was used.
4. Check PSRR/CMRR with the appropriate small-signal injection.
5. Sweep the loop over every operating condition the SPEC allows, not only the nominal one. For a
   regulator (LDO) that means the full load-current range including minimum / zero load (the
   output pole moves with load) and the output capacitor's full range of capacitance and ESR (the
   ESR zero moves with it), plus dropout voltage at max load; report PM and GM at each combination and take the worst.
6. For LC or crystal oscillators, run a small-signal negative-resistance AC check across the tuning/crystal band at the worst PVT corner (typically SS/hot/Vmin) and verify $|-R_{\text{neg}}| \ge 3\text{--}5\times R_{\text{tank,loss}}$ for guaranteed startup margin.

### QoR Metrics to Evaluate
- DC gain ≥ `design_state.constraints.specs.dc_gain_db`
- GBW ≥ `design_state.constraints.specs.gbw_hz`
- Phase margin ≥ `design_state.constraints.specs.phase_margin_deg` (default: 60) on both main and CMFB loops
- Gain margin ≥ `specs.gain_margin_db` when specified; always report GM, and a loop with no
  phase crossover (GM undefined) is reported as such, not as infinite margin
- PM/GM met at the worst load / output-cap / ESR combination the SPEC allows
- PSRR/CMRR ≥ `specs.psrr_db` / `specs.cmrr_db` (when specified)

### Output Required
- AC report (gain, GBW, PM, GM, CMFB PM/GM, PSRR, CMRR)

---

## Stage: transient

### Domain Rules
1. Run large- and small-signal transient: slew, settling, overshoot, step response (including large-signal step stability when a loop is conditionally stable or slew-limited).
2. Measure settling time to the spec's error band; measure slew rate on both edges.
3. Use tight `reltol`/`abstol` for settling measurements; verify timestep does not alias.
4. Start-up, power sequencing, POR and brown-out are verified at `power_up`, across supply ramps and corners (including warm-start with residual node charge and non-monotonic ramps for bandgaps/self-biased references); here only confirm the block is in its operating state before measuring.
5. Ripple / small-error measurements (e.g. control-voltage ripple, f error): set tight tolerances (e.g. `reltol` ≤ 1e-4, `chgtol` ≤ 1e-18 or the simulator's equivalent) — default tolerances can inflate numerical ripple ~2×. Confirm by tightening once more; the metric must change < 10%.
6. Closed-loop (`constraints.closed_loop` set): run lock transients for every N in `n_values` and measure lock time (to `lock_window_ppm`), ripple, f error and power from `.measure`. Drive reference and feedback clocks with a realistic edge (≥ 50 ps, or through the real driver/divider): a sub-ps ideal edge spikes the loop-filter ground and inflates ripple. Ripple is peak-to-peak of the control voltage after lock, unfiltered unless the spec names a bandwidth.
7. **Block-specific transient checks:**
   - **LDO:** fast load-current step (min ↔ max load) and line-voltage step — measure undershoot, overshoot, and recovery time within the regulation band.
   - **Comparators:** overdrive-recovery + binary-search dynamic offset test, metastability delay vs tiny overdrive (extract regeneration $\tau_{\text{reg}}$), and input kickback peak/settling into the realistic driving impedance.
   - **Switched-capacitor stages:** clock-feedthrough / charge-injection pedestal vs input common-mode and amplitude, and verifying settling to $< 0.5\text{ LSB}$ within the active clock phase.

### QoR Metrics to Evaluate
- Settling time ≤ `design_state.constraints.specs.settling_ns` (when specified)
- Slew rate meets spec; overshoot/undershoot within bound
- No unexpected oscillation/ringing (large-signal step stable)

### Output Required
- Transient report (slew, settling, overshoot, and block-specific transient checks)

---

## Stage: noise_analysis

### Domain Rules
1. Run `.noise` to get input-referred noise density and integrated noise over the band of interest.
2. Identify dominant noise contributors (device + flicker vs thermal); report top contributors.
3. For sampled systems (switched-cap, ADCs, clocked comparators), fold noise correctly (kT/C, aliasing) via PSS+Pnoise (time-average / sampled jitter mode) or transient-noise CDF fitting (`erf` curve for comparator input-referred noise) — document the bandwidth and method used; check sampling aperture jitter against $\text{SNR}_{\text{jitter}} = -20\log_{10}(2\pi f_{\text{in}} \sigma_{t_j})$.
4. For oscillators/PLLs, integrate SSB phase noise $\mathcal{L}(f)$ over the SPEC offset band $[f_1, f_2]$ to report RMS phase jitter: $\sigma_t = \frac{1}{2\pi f_0}\sqrt{2\int_{f_1}^{f_2} 10^{\mathcal{L}(f)/10}\,df}$.

### QoR Metrics to Evaluate
- Input-referred noise ≤ `design_state.constraints.specs.input_noise_nv_rthz` (when specified)
- Integrated noise / RMS jitter / SNR meets the block spec

### Output Required
- Noise report (density, integrated noise or RMS jitter, top contributors)

---

## Stage: corner_analysis

### Domain Rules
1. Sweep all process corners in `design_state.constraints.corners.process` × temperature (`corners.temp_c`) × supply (`corners.voltage_pct`). Where the SPEC gave none, use the default set in [§Default sign-off corner set and Monte Carlo policy](../../../meta/skills/analog-pipeline-orchestration/SKILL.md): TT/SS/FF/SF/FS × −40/27/125 °C × supply −10/0/+10 %. Never fall back to a nominal-only sweep.
2. Re-run AC/tran/noise `.measure` at every corner; collect the worst case per spec.
3. Flag the limiting corner for each spec (e.g. PM worst at SS/125C/Vmin).
4. A spec failing at any corner that the testbench cannot fix is a **`spec_violation`** → open a `fix_request`.
5. Closed-loop blocks: run the closed-loop transient + PM check for every N in `constraints.closed_loop.n_values` × every corner at transistor level and write one `sim.closed_loop[]` row per (corner, N): `{corner, n, lock_time_s, ripple_v, f_err_ppm, pm_deg, pm_deg_source, power_w, pass}`.
   PM at transistor level, one of (set `pm_deg_source` to the method; `analytic` is refused by `stage-done sim_signoff`):
   - `loop_gain_ac`: lock first (transient to steady state, save the op point / vtune), then break the loop at the VCO control node with a large L (1 kH) feed / large C (1 F) AC-inject pair, replace PFD+CP by its small-signal gain `Icp/2π` (a VCCS on the phase-error node, since the PFD is not linearisable by AC), keep the transistor-level VCO (Kvco from the op point), loop filter and divider-as-1/N; PM = 180° + ∠L at |L| = 1. This continuous-time view is valid only while the loop bandwidth is well below the reference (≲ f_ref/10); above that it overstates PM, so use `pss_pac`.
   - `pss_pac`: with a periodic-steady-state simulator (e.g. Spectre/APS PSS + PAC or PXF, or the equivalent HB small-signal analysis), find the locked PSS and take the loop gain around it with the PFD, charge pump and divider at transistor level, so the sampling delay is included; PM = 180° + ∠L at |L| = 1. Preferred whenever the tool supports it.
   - `step_fit`: from the lock transient, apply a small reference phase or frequency step after lock and fit the vtune (or output phase) response to the loop's own linear model: for a type-II charge-pump PLL, L(s) = Icp·Kvco·Z_LF(s)/(2π·N·s) (Kvco in rad/s/V; with Kvco in Hz/V drop the 2π) with the actual loop-filter zero and poles (including the ripple pole of a 3rd-order filter), fitting Icp·Kvco (and, if needed, one extra parasitic pole). Report PM from the fitted L(s). The plain 2nd-order formula (Mp → ζ = −ln Mp/√(π²+ln²Mp), PM ≈ atan(2ζ/√(√(1+4ζ⁴)−2ζ²))) ignores the loop-filter zero, which raises overshoot, and the ripple pole, so use it only as a cross-check, never as the reported PM.
   A loop-model PM fed with measured Kvco/Icp is `analytic`.
6. Submit corners as batched jobs (see the orchestrator's §Compute), one job per corner group or a job array.

### QoR Metrics to Evaluate
- Every spec passes at **all** corners (worst-case margin ≥ 0)
- Limiting corner identified per spec
- Closed loop: every (corner, N) row in `sim.closed_loop` has `pass: true`

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| PM fails at slow/hot corner | fix_request → circuit-design (re-compensate) |
| Gain low at fast/cold | fix_request → circuit-design (re-bias / cascode) |

### Output Required
- Corner matrix (spec × corner, worst-case highlighted)

---

## Stage: power_up

Applies to every block with a self-biased reference or bias generator, a regulator, an
oscillator or PLL, a POR or brown-out detector, more than one supply, or a `constraints.power_up`
entry. For any other block, record the stage as not applicable, with the reason.

### Domain Rules
1. **Start from zero.** Begin every run with all supplies, nodes and states at 0 V (`uic` / `.ic`
   all nodes 0, or the simulator's equivalent). Never start from a DC operating point: the DC
   solver finds the intended state and hides a start-up failure.
2. **Ramps.** Ramp each supply 0 → `vdd` at the SPEC's ramp times. Where the SPEC is silent, use a
   fast (1 µs) and a slow (10 ms) linear ramp, and say so in the report. Run every ramp at every
   corner of `corner_analysis`.
3. **Sequences** (blocks with more than one supply): every power-up and power-down order in
   `constraints.power_up.sequences`. Where the SPEC is silent, every order for up to 3 supplies,
   and for more, each supply first and each supply last. For each order, check:
   - no supply back-powers another through ESD diodes, wells or IO;
   - no crowbar or latch-up current while a domain is off;
   - outputs and enables are in their defined safe state while any supply is below its minimum.
4. **Start-up.** Every self-biased circuit leaves its degenerate (zero-current) state at every
   corner and ramp. Measure `startup_time_s` from the last supply reaching its minimum to every
   output within its settling band, and the peak inrush current. A start-up that depends on a
   fast ramp, or on a leakage path the model does not guarantee, is a failure.
5. **POR.** Measure the rising (assert-release) and falling (assert) thresholds, the hysteresis,
   and the reset pulse width or delay at every corner and ramp. On the slow ramp the reset must
   still be released exactly once, with no chatter. Check a power cycle that drops only to an
   intermediate voltage (below the falling threshold, not to 0 V) and returns: the POR must
   re-assert and release again.
6. **Brown-out.** Dip the supply below the brown-out threshold for longer than the filter time:
   it must trip. Dip it for shorter than the filter time, or to just above the threshold: it
   must not trip. Recovery must re-run the POR sequence where the SPEC says so.
7. **Abs-max.** No device sees more than its voltage rating during any ramp, sequence or overshoot
   (the reliability SOA check reuses these transients).
8. Limits come from the SPEC (`constraints.power_up`). A POR or brown-out block whose SPEC gives
   no thresholds is a `spec_gap`; do not invent them. A miss is a **`functional`**
   (start-up, sequencing) or **`spec_violation`** (threshold, delay, time) `fix_request` → circuit-design.
9. Write one `sim.power_up[]` row per (corner, ramp, sequence):
   `{corner, ramp_s, sequence, started, startup_time_s, inrush_peak_a, por_vth_rise_v,
   por_vth_fall_v, por_delay_s, bod_trip_v, back_power, pass}` (fields that do not apply are null).

### QoR Metrics to Evaluate
- Every (corner, ramp, sequence) row has `started: true` and `pass: true`
- Start-up time, POR thresholds, hysteresis and delay, and brown-out trip within `constraints.power_up`
- No back-powering, crowbar current or abs-max violation in any sequence

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| Reference stays at zero current on the slow ramp | fix_request → circuit-design (start-up device / kick path) |
| Started only because the run began from `.op` | Re-run from 0 V with `uic`; the earlier result is invalid |
| POR never releases or chatters on the slow ramp | fix_request → circuit-design (hysteresis / comparator offset) |
| POR not re-armed after a partial power cycle | fix_request → circuit-design (discharge path for the POR timing node) |
| Current into an off domain through an ESD diode or well | fix_request → circuit-design, and flag to custom-layout / ams-integration |

### Output Required
- Power-up report: start-up per corner and ramp, sequence matrix, POR / brown-out thresholds, inrush
- `sim.power_up[]` rows

---

## Stage: converter_characterization

Applies when `constraints.converter` is set (an ADC or DAC block). For any other block, record the
stage as not applicable. Definitions follow IEEE 1241 (ADC) and IEEE 1658 (DAC). LSB =
full scale / 2^`resolution_bits`.

### Domain Rules — static linearity (INL / DNL)
1. **ADC:** code-density (histogram) test. Either use a slow ramp slightly beyond full scale with
   ≥ 16 hits per code on average, or a sine slightly beyond full scale with the arcsine
   correction. From the code transition levels, report DNL per code, missing codes (DNL ≤ −1 LSB,
   or a code with 0 hits), and INL. Use the INL definition the SPEC names (endpoint or best-fit);
   where it names none, report both and gate on endpoint, the more conservative one.
2. **DAC:** step every code, or for ≥ 12 bits every code of each segment boundary and every
   major-carry transition plus a uniform sample, and measure the settled output. Report INL, DNL
   and monotonicity (DNL > −1 LSB everywhere), plus offset and gain error.
3. Static linearity is set by mismatch, so a nominal sweep is not a sign-off. Run **mismatch-only**
   Monte Carlo at the worst PVT corner (or process + mismatch centered on `tt` across V/T extremes —
   never stack global-process MC onto `ss`/`ff`), at the sample count and pass rule of
   `constraints.yield`, on max |INL|, max |DNL| and missing codes. Because `max |INL|` and `max |DNL|`
   are strictly non-negative extreme-value (non-Gaussian) distributions, check empirical quantiles /
   binomial yield bounds rather than relying solely on $\mu + k\sigma$. When a full transistor-level
   code sweep per sample does not fit the compute budget, extract the error sources at transistor
   level (capacitor / current-source / resistor mismatch, comparator offset and noise) and apply
   them to a behavioural model of the converter. Report both sample counts, as in `monte_carlo`.

### Domain Rules — dynamic performance (SNR / SNDR / ENOB / SFDR / THD)
4. **Coherent sampling:** f_in = (M / N)·f_s with M odd and coprime to N and N a power of 2
   (default N = 4096, or 8192 at ≥ 14 bits); use `tools/ams_converter.py plan-coherent` to pick M and `tools/ams_converter.py fft` / `inl-dnl` to compute IEEE 1241/1658 metrics. With no coherent setup, use a 4-term Blackman-Harris
   window (`--window bh4`) and sum the leakage bins. Discard the pipeline latency and start-up samples before the
   record.
5. **Stimulus:** amplitude from the SPEC, default −1 dBFS. Input frequencies are one low f_in and
   one near f_s/2 (Nyquist converters), or across the signal band (oversampled; `bw_hz`, `osr`).
   Drive with an ideal source unless the SPEC includes the driver, and add clock jitter where the
   SPEC gives it.
6. **Noise must be on:** run with transient noise enabled (thermal and flicker) at the simulator's
   noise bandwidth ≥ f_s/2. Without it SNR shows quantisation only and is optimistic.
   *(Tool caveat: Spectre/APS/AFS/HSPICE support automatic transistor transient noise; **ngspice**
   does not inject automatic device thermal/flicker noise in `.tran` — in ngspice-only flows,
   either add explicit `trnoise` sources for dominant noise contributors or combine noiseless `.tran`
   distortion with `.noise`/Pnoise-derived integrated thermal+flicker noise and state the method.)*
   Check the testbench first with an ideal N-bit quantiser: it must give 6.02·N + 1.76 dB within
   0.5 dB, which proves the tolerances, timestep and FFT.
7. **Report:** SNR, SNDR and THD (harmonics 2 to 10, aliased bins included) in dB, SFDR in dBc,
   and ENOB = (SNDR − 1.76) / 6.02. State whether ENOB is referred to full scale (SNDR corrected by
   the input level below full scale) or to the input level, and gate the way the SPEC defines it.
8. **DAC dynamic:** the output spectrum at the specified update rate and output load: SFDR, THD and
   SNDR in the Nyquist band, plus glitch energy (major carry) and settling time to ½ LSB.
9. **Sigma-delta:** in-band SQNR / SNDR, idle tones (DC input sweep across full scale, small steps),
   and the maximum stable amplitude (the modulator must recover from overload).
10. Gate every dynamic metric at every corner of `corner_analysis` (at least the low and the
    near-Nyquist f_in). Run Monte Carlo at the worst corner for SNDR and SFDR when mismatch sets
    them (calibration off, unless the SPEC signs off with calibration on).

### Domain Rules — results and routing
11. Write `sim.converter`:
    `{static: {inl_lsb, dnl_lsb, inl_definition, missing_codes, monotonic, offset_lsb,
    gain_error_pct, mc_samples}, dynamic: [{corner, fin_hz, amp_dbfs, snr_db, sndr_db, sfdr_dbc,
    thd_db, enob, pass}]}`.
    `inl_lsb` and `dnl_lsb` are the worst |value| (MC: empirical quantile / yield bound). `stage-done` refuses
    `sim_signoff` while these are missing, any row fails, or a value breaks `constraints.converter`.
12. A miss is a `spec_violation` `fix_request` → circuit-design. Name the dominant error: the
    mismatch source for INL/DNL, the noise contributor for SNR, and the harmonic and its source
    (sampling switch, comparator kickback, reference settling) for SFDR/THD.

### QoR Metrics to Evaluate
- `|INL|` ≤ `inl_lsb_max`, `|DNL|` ≤ `dnl_lsb_max`, no missing codes / monotonic when specified
- ENOB ≥ `enob_min`, SNDR ≥ `sndr_db_min`, SNR ≥ `snr_db_min`, SFDR ≥ `sfdr_dbc_min`, THD ≤ `thd_db_max` at every corner and input frequency
- Ideal-quantiser check passed (testbench credible)

### Common Issues & Fixes
| Issue | Fix |
|-------|-----|
| SNR equals the ideal 6.02·N + 1.76 dB | Transient noise was off; re-run with noise on |
| Spectral leakage skirts around the fundamental | Not coherent: fix M/N, or window and sum the leakage bins |
| SFDR set by HD2 / HD3 at high f_in | fix_request → circuit-design (bootstrapped switch / sampling linearity) |
| DNL spikes at major carries | Mismatch of the MSB elements; fix_request → circuit-design (sizing / segmentation / calibration) |
| Code-density counts too low per code | Slow the ramp / lengthen the record (≥ 16 hits per code) |

### Output Required
- Converter report: INL/DNL plots and worst values (with MC), missing codes / monotonicity,
  FFT plots and the SNR / SNDR / SFDR / THD / ENOB table per corner and f_in, ideal-quantiser check
- `sim.converter`

---

## Stage: monte_carlo

### Domain Rules
1. Run **mismatch-only** Monte Carlo at the worst PVT corner of each spec found in `corner_analysis` (`constraints.yield.mc_corners`, default `"worst"`), and/or **global process + local mismatch** MC centered on nominal process (`tt`) across the limiting V/T extremes — never stack global-process MC onto `ss`/`ff`/`sf`/`fs` corners (that double-counts global process variation). Run at least `design_state.constraints.yield.mc_samples` samples per corner (default 200). Specs that share a worst corner share one run. See [§Default sign-off corner set and Monte Carlo policy](../../../meta/skills/analog-pipeline-orchestration/SKILL.md).
2. Compute mean, sigma, Cpk, skewness/kurtosis, empirical quantiles, and exact Clopper-Pearson binomial lower yield bounds (`tools/ams_converter.py yield-bounds`) for offset, gain, PM, and other sensitive specs.
3. Apply the pass rule per spec at its worst corner, with k = `constraints.yield.target_sigma` (default 3): for Gaussian metrics, a min limit passes when mean − k·σ ≥ limit, a max limit when mean + k·σ ≤ limit, a two-sided spec checks both; for non-Gaussian / skewed / extreme-value metrics (e.g. `max |INL|`, lock time, slew), verify empirical quantile / binomial yield bounds rather than assuming normality. A typ-only figure is reported, not gated. Report the yield sigma (the smallest signed margin in σ) and the limiting spec.
4. A yield miss the testbench cannot resolve is a **`yield`** failure → open a `fix_request`.
5. When one sample is a long run (e.g. a closed-loop lock transient) and `mc_samples` does not fit the compute budget, run the largest affordable transistor-level MC on the closed-loop metrics, cover the rest with a model-based MC fed by transistor-extracted parameters, and report both sample counts and the resulting confidence; never cut `mc_samples` silently.
6. Process corners are not Monte-Carlo: a yield sigma read off ss/ff treated as ±3σ is a corner bound. Record `mc_method` (`transistor_mc`, `model_mc` or `corner_bound`) and the sample count next to `mc_yield_sigma`; `corner_bound` does not close yield. Re-run MC whenever the netlist it sampled changes.

### QoR Metrics to Evaluate
- Every gated spec passes mean ∓ k·σ (or quantile yield bound for non-Gaussian metrics) at its worst corner, k = `design_state.constraints.yield.target_sigma` (default: 3), with ≥ `mc_samples` samples (default: 200) per worst corner
- Offset/mismatch within `specs.offset_mv_max`

### Output Required
- Monte-Carlo report (histograms, mean/sigma/Cpk, empirical quantiles, estimated yield)

---

## Stage: sim_signoff

### Sign-off Pass Criteria (all must pass)
| Check | Criterion |
|-------|-----------|
| All AC specs | pass at all corners |
| All transient specs | pass at all corners |
| Noise | within spec |
| Closed loop (when `constraints.closed_loop` set) | every (corner, N) in `sim.closed_loop` passes lock time, ripple, PM, power |
| Converter (when `constraints.converter` set) | `sim.converter` static INL/DNL within limits under Monte Carlo; every dynamic row passes SNR / SNDR / ENOB / SFDR / THD at every corner and f_in (`stage-done` gate) |
| Power-up (blocks the `power_up` stage applies to) | every (corner, ramp, sequence) row in `sim.power_up` has `pass: true`; POR / brown-out thresholds within `constraints.power_up` (`stage-done` gate) |
| Parasitic margin | specs met with `constraints.parasitic_margin` applied |
| Monte-Carlo yield | every gated spec passes mean ∓ `target_sigma`·σ at its worst corner, ≥ `mc_samples` samples per corner |
| Convergence | clean across all runs |

### Failure Escalation
- Spec miss across corners → open `fix_request` (`failure_class: spec_violation`) → circuit-design
- Yield miss → open `fix_request` (`failure_class: yield`) → circuit-design
- Persistent non-convergence → `failure_class: convergence`, retry with clean testbench/options; if still failing, escalate

### Output Required
- Sign-off report (all analyses, all corners, MC yield)
- Spec-compliance table (target vs worst-case)
- `fix_request` entries for any unresolved violations

---

## Constraint Validation

See [`plugins/meta/skills/analog-pipeline-orchestration/SKILL.md`](../../../meta/skills/analog-pipeline-orchestration/SKILL.md) §Constraints Schema for the authoritative schema and stage-entry validation rule.

**Required at entry (`testbench_setup`) — hard-fail if missing:**
- `constraints.supply.vdd_v`
- at least one non-null entry in `constraints.specs` (or `constraints.rf_specs`)

**Optional (schema defaults apply when absent):**
- `constraints.specs.phase_margin_deg` (default: 60)
- `constraints.corners.process` (default: `["tt","ss","ff","sf","fs"]`), `constraints.corners.temp_c` (default: `[-40, 27, 125]`), `constraints.corners.voltage_pct` (default: `[-10, 0, 10]`)
- `constraints.yield.target_sigma` (default: 3), `constraints.yield.mc_samples` (default: 200 per worst corner), `constraints.yield.mc_corners` (default: `"worst"`)
- These defaults are the pipeline's default corner set and Monte Carlo policy; apply them with a WARN in the history `reason`
- `constraints.closed_loop`, `constraints.parasitic_margin` — gate on them when set
- `constraints.converter` (ADC/DAC type, resolution, f_s, full scale, limits); when set, `converter_characterization` runs and `sim_signoff` is gated on it
- `constraints.power_up` (ramp times, sequences, start-up time, POR / brown-out limits); ramps default to 1 µs and 10 ms and sequences to every order when absent; a POR / brown-out block without thresholds is a `spec_gap`

Skip constraint validation entirely when invoked in fix-request-servicing/re-validation mode.

---

## Memory

### Run state and experience record (written by `stage-done`)
Every `stage-done --domain sim` call writes `<MEM>/sim/run_state.md` and upserts this run's
single line in `<MEM>/sim/experiences.jsonl` (keyed by a `run_id` it allocates on the
first stage of the pipeline session). Do not write either file by hand. Pass measured
`key_metrics` with `--metrics` on the stage that produced them (`worst_pm_deg`, `worst_gain_db`, `mc_yield_sigma`, `failing_corners`, `convergence_failures`); `signoff_achieved`
becomes `true` only when the sign-off stage is recorded with `--decision proceed`.

### Optional: claude-mem index
If `mcp__plugin_ecc_memory__add_observations` is available, emit each convergence/spec fix as
an observation to entity `analog-design-sim-fixes`. Skip silently if absent.
