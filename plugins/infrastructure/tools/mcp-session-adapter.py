#!/usr/bin/env python3
"""
mcp-session-adapter.py — Stateful MCP stdio server for an interactive ngspice session.

Implements MCP protocol 2024-11-05 over stdio (JSON-RPC 2.0). Keeps a single ngspice
process alive between calls so a netlist is loaded once and queried many times — ideal for
corner sweeps, parameter alters, and ECO loops without per-query reload overhead.

Usage:
    python3 mcp-session-adapter.py --tool ngspice [--version 1.2.0]

Environment:
    TOOL_TIMEOUT_S   Per-command timeout in seconds (default: 120)

Exposed tools:
    load_netlist   {"path": "<netlist>"}        — source a netlist into the live session
    run_analysis   {"command": "ac dec 10 1 1e9"} — run an analysis command
    measure        {"expr": "..."}              — run a `meas`/`print` and capture the value
    alter_param    {"device": "...", "value": "..."} — alter a device/param, then re-run
    run_command    {"command": "..."}           — raw ngspice command (escape hatch)
    close          {}                           — quit the session

All debug output goes to stderr. Each result is returned as compact text. This is a
pragmatic Phase-1 session server; richer typed queries are added in later phases.
"""

import sys
import json
import argparse
import os
import subprocess
import threading
import queue
import time

_MARKER = "__MCP_DONE__"


def _timeout():
    try:
        return float(os.environ.get("TOOL_TIMEOUT_S", "120"))
    except ValueError:
        return 120.0


class NgspiceSession:
    """One live ngspice process. Each command is followed by `echo <unique marker>`, and a
    call returns only the lines up to its own marker: output a timed-out earlier command
    prints late is discarded, never returned as the next call's result. Each process gets
    its own queue and reader, and a dead process is restarted on the next call."""

    def __init__(self, binary="ngspice"):
        self.binary = binary
        self.proc = None
        self.out_q = None
        self._reader = None
        self._seq = 0

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if self.alive():
            return
        if self.proc is not None:
            print("[session] ngspice had exited; restarting (netlist must be re-loaded)", file=sys.stderr)
        self.proc = subprocess.Popen(
            [self.binary, "-p"],  # interactive pipe mode
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1,
        )
        self.out_q = queue.Queue()  # fresh per process: no stale EOF sentinel from the last one
        self._reader = threading.Thread(target=self._read_loop, args=(self.proc, self.out_q), daemon=True)
        self._reader.start()
        print("[session] ngspice started", file=sys.stderr)

    @staticmethod
    def _read_loop(proc, q):
        for line in proc.stdout:
            q.put(line.rstrip("\n"))
        q.put(None)  # EOF sentinel for this process only

    def send(self, command, timeout=None):
        timeout = _timeout() if timeout is None else timeout
        self.start()
        self._seq += 1
        marker = f"{_MARKER}{os.getpid()}_{self._seq}"
        try:
            self.proc.stdin.write(command + "\n")
            self.proc.stdin.write(f"echo {marker}\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            return "[session] ngspice is not accepting input (it exited); call again to restart"
        lines = []
        deadline = time.time() + timeout
        while True:
            left = deadline - time.time()
            if left <= 0:
                lines.append(f"[session] timed out after {timeout:g}s (raise TOOL_TIMEOUT_S); "
                             "late output from this command will be discarded")
                break
            try:
                line = self.out_q.get(timeout=min(left, 1.0))
            except queue.Empty:
                continue
            if line is None:
                lines.append("[session] ngspice exited")
                break
            if marker in line:
                break
            if _MARKER in line:
                lines.clear()  # an earlier command's marker: everything so far was stale
                continue
            lines.append(line)
        return "\n".join(lines)

    def close(self):
        if self.proc is None:
            return
        try:
            self.proc.stdin.write("quit\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.proc = None
        print("[session] ngspice closed", file=sys.stderr)


SESSION = NgspiceSession(os.environ.get("NGSPICE_BIN", "ngspice"))

_TOOLS = {
    "load_netlist": {"path": {"type": "string"}},
    "run_analysis": {"command": {"type": "string"}},
    "measure": {"expr": {"type": "string"}},
    "alter_param": {"device": {"type": "string"}, "value": {"type": "string"}},
    "run_command": {"command": {"type": "string"}},
    "close": {},
}


def _send(msg):
    sys.stdout.write(json.dumps(msg, separators=(',', ':')) + '\n')
    sys.stdout.flush()


def _ok(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _err(rid, code, msg):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": msg}}


def _quote(path):
    return '"' + path.replace('"', '\\"') + '"'


def _dispatch(name, a):
    for k in _TOOLS[name]:
        if not isinstance(a.get(k), str):
            raise ValueError(f"`{k}` (string) is required")
    if name == "load_netlist":
        return SESSION.send(f'source {_quote(a["path"])}')
    if name == "run_analysis":
        return SESSION.send(a["command"])
    if name == "measure":
        return SESSION.send(a["expr"])
    if name == "alter_param":
        return SESSION.send(f'alter {a["device"]}={a["value"]}')
    if name == "run_command":
        return SESSION.send(a["command"])
    if name == "close":
        SESSION.close()
        return "session closed"
    raise KeyError(name)


def main():
    parser = argparse.ArgumentParser(description="Stateful MCP adapter for an interactive ngspice session")
    parser.add_argument("--tool", default="ngspice")
    parser.add_argument("--version", default="1.2.0")
    args = parser.parse_args()
    print(f"[session] starting {args.tool} session MCP server", file=sys.stderr)

    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError:
            print(f"[session] malformed JSON ignored: {raw[:100]}", file=sys.stderr)
            continue
        method = req.get("method", "")
        rid = req.get("id")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}
        if rid is None:
            continue

        if method == "initialize":
            _send(_ok(rid, {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                            "serverInfo": {"name": f"{args.tool}-session-mcp", "version": args.version}}))
        elif method == "ping":
            _send(_ok(rid, {}))
        elif method == "tools/list":
            tools = [{"name": n, "description": f"ngspice session: {n}",
                      "inputSchema": {"type": "object", "properties": p}} for n, p in _TOOLS.items()]
            _send(_ok(rid, {"tools": tools}))
        elif method == "tools/call":
            name = params.get("name", "")
            a = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if name not in _TOOLS:
                _send(_err(rid, -32602, f"Unknown tool '{name}'"))
                continue
            try:
                out = _dispatch(name, a)
                _send(_ok(rid, {"content": [{"type": "text", "text": out}], "isError": False}))
            except Exception as e:  # noqa: BLE001 — surface any session error to the client
                _send(_ok(rid, {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}))
        else:
            _send(_err(rid, -32601, f"Method not found: {method}"))

    SESSION.close()


if __name__ == "__main__":
    main()
