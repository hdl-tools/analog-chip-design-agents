"""MCP adapter tests with fake tools: bad requests must not kill the server, timeouts must
kill the simulator, and the ngspice session must never return one call's output to another."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from test_wrappers import TOOLS, _exe


class Server:
    def __init__(self, argv, env):
        self.p = subprocess.Popen([sys.executable, *argv], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, env=env)
        self.n = 0

    def call(self, method, params=None):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method,
                                       "params": params or {}}) + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())

    def tool(self, name, **args):
        return self.call("tools/call", {"name": name, "arguments": args})

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=10)


def _env(d: Path, **kw):
    return dict(os.environ, PATH=f"{d}{os.pathsep}{os.environ['PATH']}", **kw)


def test_adapter_survives_bad_requests_and_writes_a_title_line(tmp_path):
    seen = tmp_path / "deck"
    _exe(tmp_path, "ngspice", f'cp "$2" {seen}\necho "vout = 1"\n')
    s = Server([str(TOOLS / "mcp-adapter.py"), "--wrapper", str(TOOLS / "wrap-ngspice.sh"),
                "--tool", "ngspice"], _env(tmp_path))
    try:
        assert s.tool("ngspice", args="-r out.raw")["error"]["code"] == -32602
        assert s.tool("ngspice", control=None, args=None)["result"]  # nulls are treated as absent
        assert s.call("ping")["result"] == {}
        r = s.tool("ngspice", control=".control\nrun\n.endc\n")
        out = json.loads(r["result"]["content"][0]["text"])
        assert out["summary"]["measures"]["vout"] == 1.0, out
        assert seen.read_text().splitlines()[1] == ".control", "first deck line became the title"
    finally:
        s.close()


def test_adapter_timeout_kills_the_simulator(tmp_path):
    done = tmp_path / "finished"
    _exe(tmp_path, "ngspice", f"sleep 3\ntouch {done}\n")
    s = Server([str(TOOLS / "mcp-adapter.py"), "--wrapper", str(TOOLS / "wrap-ngspice.sh"),
                "--tool", "ngspice"], _env(tmp_path, TOOL_TIMEOUT_S="1"))
    try:
        r = s.tool("ngspice", args=["-b", "x.cir"])
        assert "timed out" in r["result"]["content"][0]["text"]
        time.sleep(3)
        assert not done.exists(), "the simulator kept running after the timeout"
    finally:
        s.close()


FAKE_INTERACTIVE = """# minimal ngspice -p: echo X prints X, 'slow' sleeps, 'quit' exits, else echoes the command
while IFS= read -r line; do
  case $line in
    quit) exit 0 ;;
    "echo "*) echo "${line#echo }" ;;
    slow) sleep 2; echo "slow result" ;;
    *) echo "out: $line" ;;
  esac
done
"""


def test_session_output_never_crosses_calls(tmp_path):
    _exe(tmp_path, "ngspice", FAKE_INTERACTIVE)
    s = Server([str(TOOLS / "mcp-session-adapter.py")], _env(tmp_path, TOOL_TIMEOUT_S="1"))
    text = lambda r: r["result"]["content"][0]["text"]  # noqa: E731
    try:
        assert text(s.tool("load_netlist", path="my deck.cir")) == 'out: source "my deck.cir"'
        assert "timed out" in text(s.tool("run_command", command="slow"))
        time.sleep(2)
        assert text(s.tool("run_command", command="op")) == "out: op", "stale output leaked"
        assert text(s.tool("close")) == "session closed"
        assert text(s.tool("run_command", command="tran")) == "out: tran", "no restart after close"
        assert s.tool("load_netlist")["result"]["isError"]
    finally:
        s.close()


def test_mcp_adapter_and_shell_wrappers_emit_summary_json_for_stage_done(tmp_path):
    """MCP adapter + wrap-*.sh runs must emit a summary_json file accepted by stage-done --evidence."""
    from test_wrappers import _stage_done

    _exe(tmp_path, "ngspice", 'echo "pm_deg = 64.5 at= 1.0e7"\n')
    log_dir = tmp_path / "wrap-logs"
    s = Server([str(TOOLS / "mcp-adapter.py"), "--wrapper", str(TOOLS / "wrap-ngspice.sh"),
                "--tool", "ngspice"], _env(tmp_path, WRAP_LOG_DIR=str(log_dir)))
    try:
        r = s.tool("ngspice", args=["-b", "tb.cir"])
        out = json.loads(r["result"]["content"][0]["text"])
    finally:
        s.close()

    assert out["status"] == "PASS", out
    summary_json = out.get("summary_json")
    assert summary_json and Path(summary_json).is_file(), out
    assert Path(summary_json).parent == log_dir

    mem = tmp_path / "mem"
    mem.mkdir()
    (tmp_path / "design_state.json").write_text(json.dumps({"format_version": "1.0"}))
    res, sd_out = _stage_done([
        "--agent", "circuit-simulation-orchestrator", "--stage", "sim_signoff",
        "--decision", "proceed", "--metrics", '{"pm_deg": 64.5}',
        "--evidence", summary_json,
    ], tmp_path, mem)
    assert res.returncode == 0, sd_out

