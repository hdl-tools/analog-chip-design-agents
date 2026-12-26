#!/usr/bin/env bash
# wrap-ngspice.sh — run ngspice in batch mode and emit a compact JSON summary
set -euo pipefail
TOOL="ngspice"

if ! command -v "$TOOL" &>/dev/null; then
  python3 - <<'PYEOF'
import json
print(json.dumps({"tool":"ngspice","exit_code":1,"status":"FAIL","summary":{},"errors":["tool not found: ngspice"],"warnings":[],"raw_log":""}))
PYEOF
  exit 1
fi

LOG_DIR="${WRAP_LOG_DIR:-${TMPDIR:-/tmp}}"
mkdir -p "$LOG_DIR"
LOG=$(mktemp "$LOG_DIR/ngspice.XXXXXX")
set +e
"$TOOL" "$@" >"$LOG" 2>&1
EXIT_CODE=$?
set -e

python3 - "$LOG" "$EXIT_CODE" <<'PYEOF'
import json, os, re, sys
log_path, exit_code = os.path.abspath(sys.argv[1]), int(sys.argv[2])
with open(log_path, encoding='utf-8', errors='replace') as f:
    text = f.read()

errors   = [l.strip() for l in text.splitlines()
            if not re.match(r'^\s*Circuit:', l, re.I)
            and re.search(r'\b(error(?!\s*=)|fatal|aborted)\b', l, re.I)]
warnings = [l.strip() for l in text.splitlines()
            if not re.match(r'^\s*Circuit:', l, re.I)
            and re.search(r'\bwarning\b', l, re.I)]
nonconv  = bool(re.search(r'(no convergence|singular matrix|iteration limit)', text, re.I))

# Capture ngspice .measure results:  "<name> = <value>"
measures = {}
for m in re.finditer(r'^\s*([a-zA-Z_]\w*)\s*=\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)(?=[\s,;]|$)', text, re.M):
    measures[m.group(1)] = float(m.group(2))

summary = {"measures": measures, "convergence": (not nonconv),
           "error_count": len(errors), "warning_count": len(warnings)}
status = "FAIL" if exit_code != 0 or errors or nonconv else ("WARN" if warnings else "PASS")
summary_json = log_path + ".json"
payload = {"tool": "ngspice", "profile": "ngspice", "exit_code": exit_code, "status": status,
           "summary": summary, "errors": errors[:10], "warnings": warnings[:10],
           "raw_log": log_path, "summary_json": summary_json}
text_out = json.dumps(payload, indent=2)
with open(summary_json, "w", encoding="utf-8") as sf:
    sf.write(text_out)
print(text_out)
PYEOF
exit $EXIT_CODE
