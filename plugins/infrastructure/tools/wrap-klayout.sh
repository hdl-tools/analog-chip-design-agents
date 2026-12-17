#!/usr/bin/env bash
# wrap-klayout.sh — run KLayout (DRC/LVS, batch) and emit a compact JSON summary
set -euo pipefail
TOOL="klayout"

if ! command -v "$TOOL" &>/dev/null; then
  python3 - <<'PYEOF'
import json
print(json.dumps({"tool":"klayout","exit_code":1,"status":"FAIL","summary":{},"errors":["tool not found: klayout"],"warnings":[],"raw_log":""}))
PYEOF
  exit 1
fi

LOG=$(mktemp "${TMPDIR:-/tmp}/klayout.XXXXXX")
set +e
"$TOOL" "$@" >"$LOG" 2>&1
EXIT_CODE=$?
set -e

python3 - "$LOG" "$EXIT_CODE" <<'PYEOF'
import json, re, sys
log_path, exit_code = sys.argv[1], int(sys.argv[2])
with open(log_path, encoding='utf-8', errors='replace') as f:
    text = f.read()
errors   = [l.strip() for l in text.splitlines() if re.search(r'\berror\b', l, re.I)]
warnings = [l.strip() for l in text.splitlines() if re.search(r'\bwarning\b', l, re.I)]
viol_m = re.search(r'(\d+)\s+(?:DRC\s+)?violations?', text, re.I)
viol = int(viol_m.group(1)) if viol_m else None
# KLayout LVS prints "Congratulations! Netlists match." or "ERROR : Netlists don't match";
# only an explicit verdict counts, and a mismatch always fails.
lvs_bad = re.search(r"netlists?\s+(?:don'?t|do\s+not|does\s+not)\s+match|\bmismatch", text, re.I)
lvs_good = re.search(r"netlists?\s+match\b", text, re.I)
lvs_match = False if lvs_bad else (True if lvs_good else None)
lvs_run = bool(re.search(r'\bLVS\b', text, re.I))
summary = {"violations": viol, "lvs_match": lvs_match,
           "error_count": len(errors), "warning_count": len(warnings)}
if lvs_run and lvs_match is None:
    warnings.append("LVS ran but no 'Netlists match' verdict was found")
status = ("FAIL" if exit_code != 0 or errors or (viol and viol > 0) or lvs_match is False
          else ("WARN" if warnings else "PASS"))
print(json.dumps({"tool":"klayout","exit_code":exit_code,"status":status,"summary":summary,
                  "errors":errors[:10],"warnings":warnings[:10],"raw_log":log_path}, indent=2))
PYEOF
exit $EXIT_CODE
