#!/usr/bin/env bash
# wrap-magic.sh — run Magic (DRC/extract) and emit a compact JSON summary
set -euo pipefail
TOOL="magic"

if ! command -v "$TOOL" &>/dev/null; then
  python3 - <<'PYEOF'
import json
print(json.dumps({"tool":"magic","exit_code":1,"status":"FAIL","summary":{},"errors":["tool not found: magic"],"warnings":[],"raw_log":""}))
PYEOF
  exit 1
fi

LOG_DIR="${WRAP_LOG_DIR:-${TMPDIR:-/tmp}}"
mkdir -p "$LOG_DIR"
LOG=$(mktemp "$LOG_DIR/magic.XXXXXX")
set +e
"$TOOL" "$@" >"$LOG" 2>&1
EXIT_CODE=$?
set -e

python3 - "$LOG" "$EXIT_CODE" <<'PYEOF'
import json, os, re, sys
log_path, exit_code = os.path.abspath(sys.argv[1]), int(sys.argv[2])
with open(log_path, encoding='utf-8', errors='replace') as f:
    text = f.read()
# DRC count lines ("Total DRC errors found: 12", "12 DRC errors", "Cell top has 12 error tiles")
# drive drc_violations; they are not tool errors in their own right.
COUNT = [r'total\s+DRC\s+errors?(?:\s+found)?\s*[:=]\s*(\d+)', r'(\d+)\s+DRC\s+(?:errors?|violations?)',
         r'has\s+(\d+)\s+error\s+tiles?']
counts = [int(x) for rx in COUNT for x in re.findall(rx, text, re.I)]
drc = max(counts) if counts else None
is_count = lambda l: any(re.search(rx, l, re.I) for rx in COUNT)
errors   = [l.strip() for l in text.splitlines() if re.search(r'\berror\b', l, re.I) and not is_count(l)]
warnings = [l.strip() for l in text.splitlines() if re.search(r'\bwarning\b', l, re.I)]
if drc is None and re.search(r'\bdrc\b', text, re.I):
    warnings.append("DRC ran but no DRC error count was found")
summary = {"drc_violations": drc, "error_count": len(errors), "warning_count": len(warnings)}
status = "FAIL" if exit_code != 0 or errors or (drc and drc > 0) else ("WARN" if warnings else "PASS")
summary_json = log_path + ".json"
payload = {"tool": "magic", "profile": "magic", "exit_code": exit_code, "status": status,
           "summary": summary, "errors": errors[:10], "warnings": warnings[:10],
           "raw_log": log_path, "summary_json": summary_json}
text_out = json.dumps(payload, indent=2)
with open(summary_json, "w", encoding="utf-8") as sf:
    sf.write(text_out)
print(text_out)
PYEOF
exit $EXIT_CODE
