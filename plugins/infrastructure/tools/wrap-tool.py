#!/usr/bin/env python3
"""wrap-tool.py — run any EDA tool locally or as one blocking scheduler job; print a JSON summary.

usage: wrap-tool.py [--farm] [--profile P] [--class C] [--stage S] [--report FILE] [--log-dir D]
                    -- <cmd> [args...]

Parsing is data, not code: the profile (default: lower-cased basename of <cmd>, else `generic`)
comes from tool-profiles.json next to this file, with WRAP_TOOL_PROFILES=<file> merged on top.

--farm (or FARM=1; implied when compute.required is true and local_fallback is not)
submits the command as one blocking job per pipeline_config.compute in
${DESIGN_STATE:-./design_state.json}: scheduler lsf|slurm|sge|none, queues{<class>|default},
job_group, job_shell, required, local_fallback. The job runs in the current directory and must
see it (shared filesystem). Exit code = tool exit code; 1 = tool not found (local);
125 = submit failed and local runs are not allowed. Logs go to --log-dir, $WRAP_LOG_DIR or
./wrap-logs; `job` in the JSON is one `jobs[]` ledger entry.
"""
import argparse, datetime, json, os, re, shlex, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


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


def compute_cfg():
    try:
        state = json.load(open(os.environ.get("DESIGN_STATE", "design_state.json")))
        return (state.get("pipeline_config") or {}).get("compute") or {}
    except (OSError, ValueError):
        return {}


def run_local(cmd, log):
    with open(log, "w") as f:
        try:
            return subprocess.call(cmd, stdout=f, stderr=subprocess.STDOUT)
        except OSError as e:
            f.write(f"cannot run {cmd[0]}: {e}\n")
            return 127


def submit_cmd(c, cls, script, log):
    q = c.get("queues") or {}
    queue = q.get(cls) or q.get("default")
    run = shlex.split(c["job_shell"]) + [script] if c.get("job_shell") else [script]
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


def run_farm(cmd, log, cls, stage):
    c = compute_cfg()
    required, fallback = bool(c.get("required")), bool(c.get("local_fallback"))
    script = log[:-4] + ".job.sh"
    Path(script).write_text("#!/usr/bin/env bash\n"
                            f"cd {shlex.quote(os.getcwd())}\n{shlex.join(cmd)} >{shlex.quote(log)} 2>&1\n")
    os.chmod(script, 0o755)
    sub, queue = submit_cmd(c, cls, script, log)
    submitted = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    jid, out = None, ""
    if sub is None:
        rc, out = 1, f"no scheduler configured (compute.scheduler={c.get('scheduler')!r})"
    elif shutil.which(sub[0]):
        p = subprocess.run(sub, capture_output=True, text=True)
        rc, out = p.returncode, p.stdout + p.stderr
        m = re.search(r"Job <(\d+)>|batch job (\d+)|job (\d+)", out)
        jid = next(g for g in m.groups() if g) if m else None
    else:
        rc, out = 127, f"submit command not found: {sub[0]}"
    Path(log + ".submit").write_text(out)
    state = "done" if rc == 0 else "exit"
    if jid is None and (sub is None or rc != 0):
        state = "submit_failed"
        if required and not fallback:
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
        s["measures"] = {m.group(1): float(m.group(2)) for m in re.finditer(prof["measures"], text)}
    fail = rc != 0
    if prof.get("nonconv"):
        s["convergence"] = not re.search(prof["nonconv"], text)
        fail |= not s["convergence"]
    for k, rx in (prof.get("bools") or {}).items():
        s[k] = bool(re.search(rx, text))
    for k, rx in (prof.get("ints") or {}).items():
        found = re.findall(rx, text)
        s[k] = int(found[-1]) if found else None
    cf = prof.get("counts_from") or {}
    s["error_count"] = s.get(cf.get("error_count")) if s.get(cf.get("error_count")) is not None else len(errors)
    s["warning_count"] = s.get(cf.get("warning_count")) if s.get(cf.get("warning_count")) is not None else len(warnings)
    fail |= (s["error_count"] > 0
             or any(s.get(k) for k in prof.get("fail_if_true", []))
             or any(not s.get(k) for k in prof.get("fail_if_false", []))
             or any((s.get(k) or 0) > 0 for k in prof.get("fail_if_nonzero", []))
             or any(s.get(k) is None for k in prof.get("require", [])))
    warn = s["warning_count"] > 0 or any(s.get(k) == 0 for k in prof.get("warn_if_zero", []))
    return ("FAIL" if fail else "WARN" if warn else "PASS"), s, errors, warnings


def main():
    ap = argparse.ArgumentParser(usage=__doc__.split("\n\n")[1])
    ap.add_argument("--farm", action="store_true", default=os.environ.get("FARM") == "1")
    for opt in ("profile", "class", "stage", "report", "log-dir"):
        ap.add_argument("--" + opt)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        ap.error("missing -- <cmd> [args...]")
    tool = Path(cmd[0]).name
    pname, prof = resolve(load_profiles(), (a.profile or tool).lower(), cmd[1:])
    out = {"tool": tool, "profile": pname, "exit_code": 1, "status": "FAIL", "summary": {},
           "errors": [], "warnings": [], "raw_log": "", "job": None}
    c = compute_cfg()
    if c.get("required") and not c.get("local_fallback"):
        a.farm = True
    if not a.farm and shutil.which(cmd[0]) is None:
        out["errors"] = [f"tool not found: {cmd[0]}"]
        print(json.dumps(out, indent=2))
        return 1
    d = Path(a.log_dir or os.environ.get("WRAP_LOG_DIR") or "wrap-logs")
    d.mkdir(parents=True, exist_ok=True)
    fd, log = tempfile.mkstemp(prefix=f"{tool}-", suffix=".log", dir=d)
    os.close(fd)
    log = str(Path(log).resolve())
    stage = a.stage or os.environ.get("WRAP_STAGE")
    if a.farm:
        rc, out["job"] = run_farm(cmd, log, getattr(a, "class") or prof.get("class", "default"), stage)
    else:
        rc = run_local(cmd, log)
    text = Path(log).read_text(errors="replace")
    if a.report and os.path.isfile(a.report):
        text += "\n" + Path(a.report).read_text(errors="replace")
    out["status"], out["summary"], errs, warns = summarise(prof, text, rc)
    out.update(exit_code=rc, errors=errs[:10], warnings=warns[:10], raw_log=log)
    print(json.dumps(out, indent=2))
    return rc


if __name__ == "__main__":
    sys.exit(main())
