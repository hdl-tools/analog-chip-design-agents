#!/usr/bin/env python3
"""wrap-tool.py — run any EDA tool locally or as one blocking scheduler job; print a JSON summary.

usage: wrap-tool.py [--farm] [--profile P] [--class C] [--stage S] [--report FILE] [--log-dir D]
                    -- <cmd> [args...]
       wrap-tool.py --check      (validate pipeline_config.compute; prints the wrapper path)

Parsing is data, not code: the profile (default: lower-cased basename of <cmd>, else `generic`)
comes from tool-profiles.json next to this file, with WRAP_TOOL_PROFILES=<file> merged on top.

--farm (or FARM=1; implied when compute.required is true and local_fallback is not)
submits the command as one blocking job per pipeline_config.compute in
${DESIGN_STATE:-./design_state.json}: scheduler lsf|slurm|sge|none, queues{<class>|default},
job_group, job_shell, job_setup (shell line run in the job before the tool), submit (argv
template replacing the built-in submit flags; {queue} {log} {job_group} {name}), required,
local_fallback; queues are looked up by --class, then profile/tool name (adice, spectre),
then profile class (spice), then default; lint ({".ext": [argv with {file}]}: every existing file argument with that
extension, also inside a quoted `bash -c` string, is linted locally first; a non-zero linter exit
prints status LINT_FAIL, exit code 4, and nothing is submitted). The job runs in the current directory and must
see it (shared filesystem). Exit code = tool exit code; 1 = tool not found (local);
2 = wrap-tool internal error; 125 = the job never started and local runs are not allowed (a job
that ran and failed keeps its own exit code and is never re-run locally). Logs go to --log-dir,
$WRAP_LOG_DIR or ./wrap-logs; the JSON summary is also written next to the log
(`summary_json`: pass it to `stage-done --evidence`); `job` in the JSON is one `jobs[]` ledger
entry. A FAIL status with exit code 0 is still a failure: read `status`, not only `$?`.
"""
import argparse, datetime, json, os, re, shlex, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


SHELLS = {"bash", "sh", "csh", "tcsh", "zsh", "ksh"}


def load_profiles():
    profiles = json.loads((HERE / "tool-profiles.json").read_text())
    site = os.environ.get("WRAP_TOOL_PROFILES")
    if site:
        profiles.update(json.loads(Path(site).read_text()))
    return profiles


def resolve(profiles, name, args, seen=()):
    if name not in profiles or name.startswith("_"):
        name = "generic"
    prof = profiles[name]
    parent = prof.get("extends")
    if parent and parent not in seen:
        prof = {**resolve(profiles, parent, [], seen + (name,))[1],
                **{k: v for k, v in prof.items() if k != "extends"}}
    for arg, other in (prof.get("arg_profiles") or {}).items():
        if arg in args and other not in seen:
            return resolve(profiles, other, [], seen + (name,))
    return name, prof


def state_path():
    if os.environ.get("DESIGN_STATE"):
        return Path(os.environ["DESIGN_STATE"])
    for d in [Path.cwd(), *Path.cwd().parents]:
        if (d / "design_state.json").is_file():
            return d / "design_state.json"
    return Path("design_state.json")


class StateError(Exception):
    """design_state.json exists but is not a JSON object."""


def load_state(strict=False):
    """The design state, or {} when there is none. A file that exists but does not parse is
    {} for read-only callers and a StateError when strict (a writer must never replace it)."""
    p = state_path()
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        if strict:
            raise StateError(f"{p}: cannot read: {e}") from e
        return {}
    try:
        state = json.loads(text)
    except ValueError as e:
        if strict:
            raise StateError(f"{p}: not valid JSON ({e}); repair it, never overwrite it") from e
        return {}
    if not isinstance(state, dict):
        if strict:
            raise StateError(f"{p}: top level must be a JSON object")
        return {}
    return state


def compute_cfg():
    return (load_state().get("pipeline_config") or {}).get("compute") or {}


def check(state, profiles):
    """Validate pipeline_config.compute; return (errors, warnings)."""
    c = (state.get("pipeline_config") or {}).get("compute")
    if not isinstance(c, dict):
        hint = " (found a top-level `compute`; move it to pipeline_config.compute)" if "compute" in state else ""
        return ["no pipeline_config.compute in design_state.json" + hint], []
    err, warn = [], []
    sched = c.get("scheduler")
    if sched not in ("lsf", "slurm", "sge", "none"):
        err.append(f"scheduler must be lsf|slurm|sge|none, got {sched!r}")
    for k in ("required", "local_fallback"):
        if not isinstance(c.get(k), bool):
            err.append(f"{k} must be true or false, got {c.get(k)!r}")
    q = c.get("queues") or {}
    if not isinstance(q, dict) or not all(isinstance(v, str) for v in q.values()):
        err.append("queues must map a tool class to one queue name (string)")
        q = {}
    classes = sorted({p.get("class") for p in profiles.values() if isinstance(p, dict) and p.get("class")})
    unknown = sorted(set(q) - set(classes) - {"default"})
    unknown = [k for k in unknown if k not in profiles]
    if unknown:
        warn.append(f"queue keys {unknown} are neither tool profiles nor classes {classes}; they are used only via --class")
    if sched not in (None, "none") and not q.get("default"):
        miss = [k for k in classes if k != "default" and not q.get(k)]
        if miss:
            err.append(f"no queue for classes {miss} and no `default`")
    sub = c.get("submit")
    if sub is not None and not (isinstance(sub, list) and sub and all(isinstance(t, str) for t in sub)):
        err.append("submit must be a non-empty argv list of strings ({queue} {log} {job_group} {name})")
    if c.get("job_setup") is not None and not isinstance(c.get("job_setup"), str):
        err.append("job_setup must be a shell line (string) or null")
    for ext, argv in (c.get("lint") or {}).items():
        if not (ext.startswith(".") and isinstance(argv, list) and "{file}" in " ".join(map(str, argv))):
            err.append(f"lint[{ext!r}] must be an argv list containing {{file}}, keyed by '.ext'")
        elif not shutil.which(argv[0]):
            err.append(f"lint[{ext!r}]: {argv[0]} not on PATH")
    if c.get("required") and sched == "none":
        err.append("required is true but scheduler is none")
    client = (sub or [None])[0] or {"lsf": "bsub", "slurm": "sbatch", "sge": "qsub"}.get(sched)
    if client and not shutil.which(client):
        err.append(f"submit client not on PATH: {client}")
    return err, warn


def lint(c, cmd):
    """Run compute.lint on file arguments; return the failing (file, output) pairs."""
    rules = c.get("lint") or {}
    if not rules:
        return []
    files = []
    for arg in cmd:
        try:
            toks = shlex.split(arg) if " " in arg else [arg]
        except ValueError:
            toks = arg.split()
        for tok in toks:
            tok = tok.rstrip(";")
            if Path(tok).suffix in rules and Path(tok).is_file() and tok not in files:
                files.append(tok)
    bad = []
    for f in files:
        argv = [x.replace("{file}", f) for x in rules[Path(f).suffix]]
        try:
            p = subprocess.run(argv, capture_output=True, text=True)
        except OSError as e:
            bad.append((f, [f"linter {argv[0]} could not run: {e}"]))
            continue
        if p.returncode:
            bad.append((f, (p.stdout + p.stderr).strip().splitlines()[-10:]))
    return bad


def run_local(cmd, log):
    with open(log, "w") as f:
        try:
            return subprocess.call(cmd, stdout=f, stderr=subprocess.STDOUT)
        except OSError as e:
            f.write(f"cannot run {cmd[0]}: {e}\n")
            return 127


def submit_cmd(c, keys, script, log):
    q = c.get("queues") or {}
    queue = next((q[k] for k in [*keys, "default"] if k and q.get(k)), None)
    run = shlex.split(c["job_shell"]) + [script] if c.get("job_shell") else [script]
    if c.get("submit"):
        f = {"queue": queue or "", "log": log + ".sched", "job_group": c.get("job_group") or "",
             "name": Path(log).stem}
        return [t.format(**f) for t in c["submit"]] + run, queue
    sched = c.get("scheduler") or "none"
    if sched == "lsf":
        cmd = ["bsub", "-K", "-o", log + ".sched", "-e", log + ".sched"]
        cmd += ["-q", queue] if queue else []
        cmd += ["-g", c["job_group"]] if c.get("job_group") else []
        return cmd + run, queue
    if sched == "slurm":
        return (["sbatch", "--wait", "-o", log + ".sched"] + (["-p", queue] if queue else [])
                + ["--wrap", shlex.join(run)]), queue
    if sched == "sge":
        return (["qsub", "-sync", "y", "-j", "y", "-o", log + ".sched", "-b", "y"]
                + (["-q", queue] if queue else []) + run), queue
    return None, queue


def run_farm(cmd, log, keys, stage):
    c = compute_cfg()
    required, fallback = bool(c.get("required")), bool(c.get("local_fallback"))
    script = log[:-4] + ".job.sh"
    marker = Path(log + ".rc")  # written by the job itself: proof that the tool ran
    marker.unlink(missing_ok=True)
    setup = (c.get("job_setup") or "").strip()
    Path(script).write_text("#!/usr/bin/env bash\n"
                            f"cd {shlex.quote(os.getcwd())}\n" + (setup + "\n" if setup else "")
                            + f"{shlex.join(cmd)} >{shlex.quote(log)} 2>&1\n"
                            + f"rc=$?; echo $rc >{shlex.quote(str(marker))}; exit $rc\n")
    os.chmod(script, 0o755)
    sub, queue = submit_cmd(c, keys, script, log)
    submitted = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    jid, out = None, ""
    if sub is None:
        rc, out = 1, f"no scheduler configured (compute.scheduler={c.get('scheduler')!r})"
    elif shutil.which(sub[0]):
        p = subprocess.run(sub, capture_output=True, text=True)
        rc, out = p.returncode, p.stdout + p.stderr
        m = re.search(r"Job <(\d+)>|Job ID: (\d+)|batch job (\d+)|job (\d+)", out)
        jid = next(g for g in m.groups() if g) if m else None
    else:
        rc, out = 127, f"submit command not found: {sub[0]}"
    Path(log + ".submit").write_text(out)
    ran = marker.is_file()
    if ran:
        # The job ran: its own exit code wins over the submit client's (bsub -K / sbatch
        # --wait return the job's code, a site wrapper may not). Never re-run it locally.
        try:
            rc = int(marker.read_text().strip())
        except ValueError:
            pass
    state = "done" if rc == 0 else "exit"
    if not ran and (sub is None or rc != 0):
        # The tool never started: a real submit failure.
        state = "submit_failed"
        if required and not fallback:
            if not Path(log).stat().st_size:
                Path(log).write_text(out)
            rc = 125
        else:
            rc, state = run_local(cmd, log), "local_fallback"
    Path(log).touch()
    return rc, {"id": jid, "stage": stage, "tool": Path(cmd[0]).name, "queue": queue,
                "submitted": submitted, "state": state, "rc": rc, "log": log}


def summarise(prof, text, rc):
    lines = text.splitlines()
    grep = lambda rx: [l.strip() for l in lines if rx and re.search(rx, l)]
    errors, warnings = grep(prof.get("errors")), grep(prof.get("warnings"))
    s = {}
    if prof.get("measures"):
        s["measures"] = {}
        for m in re.finditer(prof["measures"], text):
            try:
                s["measures"][m.group(1)] = float(m.group(2))
            except (ValueError, IndexError):
                pass
    fail = rc != 0
    if prof.get("nonconv"):
        s["convergence"] = not re.search(prof["nonconv"], text)
        fail |= not s["convergence"]
    for k, rx in (prof.get("bools") or {}).items():
        s[k] = bool(re.search(rx, text))
    nz_keys = set(prof.get("fail_if_nonzero") or [])
    for k, rx in (prof.get("ints") or {}).items():
        found = [int(x if isinstance(x, str) else next(g for g in x if g))
                 for x in re.findall(rx, text)]
        s[k] = (max(found) if k in nz_keys else found[-1]) if found else None
    cf = prof.get("counts_from") or {}
    s["error_count"] = s.get(cf.get("error_count")) if s.get(cf.get("error_count")) is not None else len(errors)
    s["warning_count"] = s.get(cf.get("warning_count")) if s.get(cf.get("warning_count")) is not None else len(warnings)
    fail |= (s["error_count"] > 0
             or any(s.get(k) for k in prof.get("fail_if_true", []))
             or any(not s.get(k) for k in prof.get("fail_if_false", []))
             or any((s.get(k) or 0) > 0 for k in prof.get("fail_if_nonzero", []))
             or any(s.get(k) == 0 for k in prof.get("fail_if_zero", []))
             or any(s.get(k) is None for k in prof.get("require", [])))
    warn = s["warning_count"] > 0 or any(s.get(k) == 0 for k in prof.get("warn_if_zero", []))
    return ("FAIL" if fail else "WARN" if warn else "PASS"), s, errors, warnings


def main():
    try:
        return _main()
    except SystemExit:
        raise
    except Exception as e:  # always leave one JSON object on stdout for the agent
        print(json.dumps({"tool": None, "exit_code": 2, "status": "FAIL", "summary": {},
                          "errors": [f"wrap-tool internal error: {type(e).__name__}: {e}"],
                          "warnings": [], "raw_log": "", "job": None}, indent=2))
        return 2


def _main():
    ap = argparse.ArgumentParser(usage=__doc__.split("\n\n")[1])
    ap.add_argument("--farm", action="store_true", default=os.environ.get("FARM") == "1")
    ap.add_argument("--check", action="store_true")
    for opt in ("profile", "class", "stage", "report", "log-dir"):
        ap.add_argument("--" + opt)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    if a.check:
        errs, warns = check(load_state(), load_profiles())
        print(json.dumps({"ok": not errs, "errors": errs, "warnings": warns,
                          "wrapper": str(Path(__file__).resolve())}, indent=2))
        return 2 if errs else 0
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        ap.error("missing -- <cmd> [args...]")
    tool = Path(cmd[0]).name
    pname, prof = resolve(load_profiles(), (a.profile or tool).lower(), cmd[1:])
    for flag in reversed(prof.get("ensure_args") or []):
        if flag not in cmd[1:]:
            cmd.insert(1, flag)
    out = {"tool": tool, "profile": pname, "exit_code": 1, "status": "FAIL", "summary": {},
           "errors": [], "warnings": [], "raw_log": "", "job": None}
    c = compute_cfg()
    if c.get("required") and not c.get("local_fallback"):
        a.farm = True
    if not a.farm and shutil.which(cmd[0]) is None:
        out["errors"] = [f"tool not found: {cmd[0]}"]
        print(json.dumps(out, indent=2))
        return 1
    bad = lint(c, cmd)
    if bad:
        out.update(status="LINT_FAIL", exit_code=4,
                   errors=[f"{f}: {' | '.join(msg)}" for f, msg in bad][:10])
        print(json.dumps(out, indent=2))
        return 4
    d = Path(a.log_dir or os.environ.get("WRAP_LOG_DIR") or "wrap-logs")
    d.mkdir(parents=True, exist_ok=True)
    fd, log = tempfile.mkstemp(prefix=f"{tool}-", suffix=".log", dir=d)
    os.close(fd)
    log = str(Path(log).resolve())
    stage = a.stage or os.environ.get("WRAP_STAGE")
    if a.farm:
        keys, p, profiles = [getattr(a, "class"), tool.lower()], pname, load_profiles()
        while p and p not in keys[2:]:
            keys.append(p)
            p = profiles.get(p, {}).get("extends")
        keys.append(prof.get("class"))
        rc, out["job"] = run_farm(cmd, log, keys, stage)
    else:
        rc = run_local(cmd, log)
    text = Path(log).read_text(errors="replace")
    if a.report and os.path.isfile(a.report):
        text += "\n" + Path(a.report).read_text(errors="replace")
    out["status"], out["summary"], errs, warns = summarise(prof, text, rc)
    if pname == "generic" and tool in SHELLS:
        warns.insert(0, f"{tool} launcher parsed with the generic profile: the wrapped tool's errors are not "
                        "checked; pass --profile <tool> and keep its output on stdout")
        out["status"] = "WARN" if out["status"] == "PASS" else out["status"]
    out.update(exit_code=rc, errors=errs[:10], warnings=warns[:10], raw_log=log,
               summary_json=log[:-4] + ".json", report=os.path.abspath(a.report) if a.report else None)
    Path(out["summary_json"]).write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=2))
    return rc


if __name__ == "__main__":
    sys.exit(main())
