"""Phase 1 (v9.6) regression tests:
1. Win32 OriginModalWatchdog (owned-PID scoping, confirm delay, ERR_ORIGIN_MODAL_BLOCKED promotion, env toggle)
2. Hardened persistent mcp-worker fault self-termination
3. Packaging (pyproject.toml), env_config discovery/persistence, and originsci-mcp CLI (init/doctor)
4. MCP server v0.3.0 security & default-worker contract checks
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "origin-sci-pipeline" / "scripts"
MCP_DIR = ROOT / "integrations" / "originsci_mcp"
for _p in (str(SCRIPTS), str(MCP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import env_config as mcp_env_cfg
import cli as mcp_cli
import origin_builder as ob
import origin_compat as oc
import run_pipeline


def test_modal_watchdog_detects_owned_pid_and_never_touches_foreign_pids():
    terminated = []
    calls = {"n": 0}

    def fake_finder(pids):
        calls["n"] += 1
        assert list(pids) == [4242]
        return [
            {
                "hwnd": 1001,
                "pid": 4242,
                "class_name": "#32770",
                "title": "OriginPro License",
                "body_text": "Activation required",
            }
        ]

    def fake_term(pid):
        terminated.append(pid)
        return True

    oc.reset_session_compat_state()
    wd = oc.OriginModalWatchdog(
        [4242],
        poll_interval_s=0.02,
        confirm_s=0.05,
        terminate_on_block=True,
        enabled=True,
        dialog_finder=fake_finder,
        terminator=fake_term,
    )
    wd.start()
    try:
        deadline = time.monotonic() + 2.0
        while wd.blocked_error is None and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        wd.stop()

    assert wd.blocked_error is not None
    assert isinstance(wd.blocked_error, oc.OriginModalBlockedError)
    assert wd.blocked_error.code == "ERR_ORIGIN_MODAL_BLOCKED"
    assert wd.blocked_error.pid == 4242
    assert "OriginPro License" in str(wd.blocked_error)
    assert terminated == [4242]
    assert wd.terminated_pids == [4242]
    diags = oc.get_session_diagnostics()
    assert any((d.get("code") if isinstance(d, dict) else getattr(d, "code", None)) == "ERR_ORIGIN_MODAL_BLOCKED" for d in diags)


def test_modal_watchdog_ignores_transient_dialog_and_foreign_pid():
    terminated = []
    state = {"n": 0}

    def transient_finder(_pids):
        state["n"] += 1
        if state["n"] == 1:
            return [{"hwnd": 1, "pid": 9999, "class_name": "#32770", "title": "Brief", "body_text": ""}]
        return []

    wd = oc.OriginModalWatchdog(
        [4242],
        poll_interval_s=0.02,
        confirm_s=0.12,
        terminate_on_block=True,
        enabled=True,
        dialog_finder=transient_finder,
        terminator=lambda pid: terminated.append(pid) or True,
    )
    wd.start()
    time.sleep(0.18)
    wd.stop()
    assert wd.blocked_error is None
    assert terminated == []


def test_modal_watchdog_env_disable_and_safe_pid_enumeration(monkeypatch):
    monkeypatch.setenv("SCIORIGIN_MODAL_WATCHDOG", "0")
    called = []
    wd = oc.OriginModalWatchdog(
        [4242],
        poll_interval_s=0.02,
        confirm_s=0.01,
        dialog_finder=lambda pids: called.append(pids) or [{"hwnd": 1, "pid": 4242, "title": "X", "body_text": ""}],
        terminator=lambda _pid: True,
    )
    wd.start()
    time.sleep(0.06)
    wd.stop()
    assert called == []
    assert wd.blocked_error is None

    pids = oc.list_origin_process_pids()
    assert isinstance(pids, set)
    assert all(isinstance(p, int) and p > 0 for p in pids)


def test_origin_session_promotes_com_error_to_modal_blocked(monkeypatch):
    class FakeOp:
        __spec__ = None

        def __init__(self):
            import importlib.machinery

            self.__spec__ = importlib.machinery.ModuleSpec("originpro", None)
            self.exited = False
            self.lt_calls = []

        def set_show(self, _v):
            pass

        def new(self):
            pass

        def lt_exec(self, cmd):
            self.lt_calls.append(cmd)

        def exit(self):
            self.exited = True

    fake_op = FakeOp()
    pid_seq = iter([{100}, {100, 200}])

    monkeypatch.setattr(oc, "list_origin_process_pids", lambda: next(pid_seq))
    monkeypatch.setattr(oc, "detect_live_session_capabilities", lambda _op: None)

    class InstantBlockWatchdog:
        def __init__(self, pids, **_kw):
            assert set(pids) == {200}
            self.blocked_error = oc.OriginModalBlockedError("ERR_ORIGIN_MODAL_BLOCKED: License modal", pid=200)
            self.stopped = False

        def start(self):
            return self

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(oc, "OriginModalWatchdog", InstantBlockWatchdog)
    monkeypatch.setitem(sys.modules, "originpro", fake_op)

    with pytest.raises(oc.OriginModalBlockedError, match="License modal"):
        with ob.origin_session():
            raise RuntimeError("RPC server unavailable 0x800706BA")
    assert fake_op.exited is True
    assert "doc -s;" in fake_op.lt_calls


def test_mcp_worker_self_exits_after_unhealthy_or_modal_error(monkeypatch, capsys):
    @contextmanager
    def fake_session(**_kwargs):
        yield object()

    calls = []

    def fake_main():
        calls.append(list(sys.argv))
        if len(calls) == 1:
            raise oc.OriginModalBlockedError("ERR_ORIGIN_MODAL_BLOCKED: test popup", pid=777)
        print(json.dumps({"status": "success"}))

    monkeypatch.setattr(run_pipeline.origin_builder, "shared_origin_session", fake_session)
    monkeypatch.setattr(run_pipeline, "main", fake_main)
    monkeypatch.setenv("ORIGINSCI_MCP_WORKER_IDLE_S", "0.5")

    req_lines = (
        json.dumps({"id": "r1", "args": ["run", "a.json"]}) + "\n"
        + json.dumps({"id": "r2", "args": ["run", "b.json"]}) + "\n"
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(req_lines))
    run_pipeline._run_mcp_worker()
    captured = capsys.readouterr()
    out_lines = [json.loads(line) for line in captured.out.splitlines() if line.strip()]
    # Worker MUST emit ERR_ORIGIN_MODAL_BLOCKED for r1 and exit cleanly instead of serving r2 on a poisoned session.
    assert len(out_lines) == 1
    assert out_lines[0]["id"] == "r1"
    assert out_lines[0]["result"]["error_code"] == "ERR_ORIGIN_MODAL_BLOCKED"
    assert len(calls) == 1
    assert "ERR_ORIGIN_MODAL_BLOCKED" in captured.err


def test_mcp_worker_yields_idle_session_on_lock_contention(monkeypatch, capsys):
    import threading

    @contextmanager
    def fake_session(**_kwargs):
        yield object()

    monkeypatch.setattr(run_pipeline.origin_builder, "shared_origin_session", fake_session)
    monkeypatch.setenv("ORIGINSCI_MCP_WORKER_IDLE_S", "30.0")

    class BlockingStdin:
        def __iter__(self):
            time.sleep(2.0)
            return iter(())

    monkeypatch.setattr(sys, "stdin", BlockingStdin())

    def trigger_yield():
        time.sleep(0.15)
        ob.signal_origin_lock_yield()

    t = threading.Thread(target=trigger_yield, daemon=True)
    t.start()
    t0 = time.monotonic()
    run_pipeline._run_mcp_worker()
    elapsed = time.monotonic() - t0
    assert elapsed < 1.5
    assert "yielding idle Origin COM session" in capsys.readouterr().err


def test_env_config_persistence_and_cli_init_doctor(tmp_path, monkeypatch, capsys):
    env_file = tmp_path / "mcp_env.json"
    in_dir = tmp_path / "lab_data"
    ws_dir = tmp_path / "mcp_ws"
    in_dir.mkdir()
    monkeypatch.setenv("ORIGINSCI_MCP_ENV_FILE", str(env_file))
    monkeypatch.delenv("ORIGINSCI_MCP_NO_SAVED_ENV", raising=False)

    # 1. init --save writes mcp_env.json and prints valid multi-client snippets
    rc = mcp_cli.main([
        "init",
        "--input-root", str(in_dir),
        "--workspace-root", str(ws_dir),
        "--cli-python", sys.executable,
        "--format", "uvx",
        "--save",
    ])
    assert rc == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["saved_env_file"] == str(env_file)
    assert env_file.is_file()
    assert set(init_out["client_configs"].keys()) == {"claude_desktop", "cursor", "antigravity", "codex", "opencode"}
    assert init_out["client_configs"]["claude_desktop"]["mcpServers"]["originsci"]["command"] == "uvx"

    # 2. load_saved_env_config honors ORIGINSCI_MCP_NO_SAVED_ENV=1
    loaded = mcp_env_cfg.load_saved_env_config()
    assert loaded["workspace_root"] == str(ws_dir.resolve())
    assert loaded["persistent_worker"] is True

    monkeypatch.setenv("ORIGINSCI_MCP_NO_SAVED_ENV", "1")
    assert mcp_env_cfg.load_saved_env_config() == {}

    # 3. doctor runs cleanly even without mcp installed in the scientific interpreter
    monkeypatch.delenv("ORIGINSCI_MCP_NO_SAVED_ENV", raising=False)
    rc_doc = mcp_cli.main(["doctor"])
    assert rc_doc == 0
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_out["run_pipeline_found"] is True
    assert doc_out["saved_env_present"] is True
    assert doc_out["scientific_python"]["found"] is True


def test_pyproject_and_mcp_server_phase1_contracts():
    import tomllib

    pyproj = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproj["project"]["name"] == "originsci-mcp"
    assert pyproj["project"]["scripts"]["originsci-mcp"] == "originsci_mcp.cli:main"

    srv_src = (MCP_DIR / "server.py").read_text(encoding="utf-8")
    # Persistent worker defaults to enabled & logs stderr to worker.log instead of blind DEVNULL
    assert "def _persistent_worker_enabled()" in srv_src
    assert 'log_dir / "worker.log"' in srv_src
    # All 18 MCP tools exist (10 original + 4 Phase 1 + export_ppt + export_compose + sync_layout + render_batch)
    for tool_name in (
        'name="propose_plot"',
        'name="extract_style"',
        'name="audit_opju"',
        'name="audit_paper"',
        'name="export_ppt"',
        'name="export_compose"',
        'name="sync_layout"',
        'name="render_batch"',
    ):
        assert tool_name in srv_src
    assert srv_src.count("@server.tool(") == 18
