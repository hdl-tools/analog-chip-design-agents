#!/usr/bin/env bash
# wrap-openvaf.sh — compile a Verilog-A model to OSDI and emit a compact JSON summary
set -euo pipefail
TOOL="openvaf"

if ! command -v "$TOOL" &>/dev/null; then
  python3 - <<'PYEOF'
import json
print(json.dumps({"tool":"openvaf","exit_code":1,"status":"FAIL","summary":{},"errors":["tool not found: openvaf"],"warnings":[],"raw_log":""}))
PYEOF
  exit 1
fi

LOG_DIR="${WRAP_LOG_DIR:-${TMPDIR:-/tmp}}"
mkdir -p "$LOG_DIR"
LOG=$(mktemp "$LOG_DIR/openvaf.XXXXXX")
set +e
"$TOOL" "$@" >"$LOG" 2>&1
EXIT_CODE=$?
set -e

python3 - "$LOG" "$EXIT_CODE" <<'PYEOF'
import json, os, re, sys
log_path, exit_code = os.path.abspath(sys.argv[1]), int(sys.argv[2])
with open(log_path, encoding='utf-8', errors='replace') as f:
    text = f.read()
errors   = [l.strip() for l in text.splitlines() if re.search(r'\berror\b', l, re.I)]
warnings = [l.strip() for l in text.splitlines() if re.search(r'\bwarning\b', l, re.I)]
osdi_m = re.search(r'(\S+\.osdi)', text)
summary = {"osdi_output": osdi_m.group(1) if osdi_m else None,
           "compiled": exit_code == 0 and not errors,
           "error_count": len(errors), "warning_count": len(warnings)}
status = "FAIL" if exit_code != 0 or errors else ("WARN" if warnings else "PASS")
summary_json = log_path + ".json"
payload = {"tool": "openvaf", "profile": "openvaf", "exit_code": exit_code, "status": status,
           "summary": summary, "errors": errors[:10], "warnings": warnings[:10],
           "raw_log": log_path, "summary_json": summary_json}
text_out = json.dumps(payload, indent=2)
with open(summary_json, "w", encoding="utf-8") as sf:
    sf.write(text_out)
print(text_out)
PYEOF
exit $EXIT_CODE
