"""Minimal dependency-free MCP stdio protocol client (newline-delimited JSON-RPC 2.0, MCP 2025-06-18 transport).

Used by the protocol tests and as a standalone debugging tool:
    python tests/originsci_edit/mcp_stdio_client.py -- <server command...>
"""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Sequence


class McpRpcError(RuntimeError):
    def __init__(self, code: Any, message: str, data: Any = None) -> None:
        super().__init__(f"JSON-RPC error {code}: {message}")
        self.code = code
        self.message = message
        self.data = data


class StdioMcpClient:
    def __init__(self, cmd: Sequence[str], *, env: Optional[Dict[str, str]] = None, cwd: Optional[str] = None) -> None:
        self.proc = subprocess.Popen(
            list(cmd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=env,
        )
        self._messages: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self.stderr_lines: List[str] = []
        self._next_id = 0
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._err_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self._reader.start()
        self._err_reader.start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                # protocol violation: non-JSON on stdout; record as diagnostic
                self.stderr_lines.append("<non-json stdout> " + line[:300])
                continue
            if isinstance(msg, dict):
                self._messages.put(msg)

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            self.stderr_lines.append(raw.decode("utf-8", errors="replace").rstrip("\r\n"))

    def send(self, obj: Dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)

    def request(self, method: str, params: Optional[Dict[str, Any]] = None, *, timeout: float = 60.0) -> Dict[str, Any]:
        self._next_id += 1
        rid = self._next_id
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError(f"no response to {method!r} (id={rid}) within {timeout}s; stderr tail: {self.stderr_lines[-5:]}")
            try:
                incoming = self._messages.get(timeout=remaining)
            except queue.Empty:
                continue
            if "id" not in incoming:
                continue  # server notification
            if incoming.get("id") != rid:
                # server-initiated request: reply method-not-found so the server does not hang
                if "method" in incoming:
                    self.send({"jsonrpc": "2.0", "id": incoming["id"], "error": {"code": -32601, "message": "not supported by test client"}})
                continue
            if "error" in incoming:
                err = incoming["error"] or {}
                raise McpRpcError(err.get("code"), str(err.get("message") or ""), err.get("data"))
            result = incoming.get("result")
            return result if isinstance(result, dict) else {"value": result}

    def initialize(self, *, protocol_version: str = "2025-06-18", client_name: str = "originsci-protocol-test") -> Dict[str, Any]:
        res = self.request(
            "initialize",
            {
                "protocolVersion": protocol_version,
                "capabilities": {},
                "clientInfo": {"name": client_name, "version": "0.1.0"},
            },
            timeout=30.0,
        )
        self.notify("notifications/initialized")
        return res

    def list_tools(self) -> List[Dict[str, Any]]:
        res = self.request("tools/list", {}, timeout=30.0)
        tools = res.get("tools")
        return tools if isinstance(tools, list) else []

    def call_tool(self, name: str, arguments: Dict[str, Any], *, timeout: float = 600.0) -> Dict[str, Any]:
        return self.request("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)

    def close(self) -> None:
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                pass


def text_payload(result: Dict[str, Any]) -> Dict[str, Any]:
    """Extract the JSON payload from the first text content block of a tools/call result."""
    for block in result.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            try:
                obj = json.loads(block.get("text") or "")
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                pass
            return {"text": block.get("text")}
    return {}


if __name__ == "__main__":  # pragma: no cover - manual probe helper
    import sys

    args = sys.argv[1:]
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        print("usage: mcp_stdio_client.py -- <server command...>")
        raise SystemExit(2)
    client = StdioMcpClient(args)
    try:
        init = client.initialize()
        print("initialize:", json.dumps(init, ensure_ascii=False))
        print("tools:", json.dumps(client.list_tools(), ensure_ascii=False)[:1500])
    finally:
        client.close()
        print("stderr:", "\n".join(client.stderr_lines[-10:]))
