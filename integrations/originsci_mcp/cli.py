#!/usr/bin/env python3
"""Zero-friction CLI entrypoint for OriginSci MCP (`originsci-mcp`).

Subcommands:
  originsci-mcp [serve]   Start the OriginSci MCP stdio server (default when no subcommand is given)
  originsci-mcp init      Auto-discover OriginPro scientific Python, optionally persist local defaults,
                          and print ready-to-paste MCP client configs (Claude / Cursor / Codex / OpenCode / Antigravity)
  originsci-mcp doctor    Check MCP runtime, scientific Python (`originpro`), configured roots, and static Origin status
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from . import __version__
    from .env_config import (
        default_workspace_root,
        discover_scientific_python,
        load_saved_env_config,
        probe_python_runtime,
        resolve_repo_root,
        save_env_config,
        saved_env_config_path,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from __init__ import __version__  # type: ignore[no-redef]
    from env_config import (  # type: ignore[no-redef]
        default_workspace_root,
        discover_scientific_python,
        load_saved_env_config,
        probe_python_runtime,
        resolve_repo_root,
        save_env_config,
        saved_env_config_path,
    )


def _build_client_configs(
    *,
    fmt: str,
    input_roots: List[str],
    workspace_root: str,
    cli_python: Optional[str],
    repo_root: Path,
    client: str,
) -> Dict[str, Any]:
    env_block: Dict[str, str] = {
        "ORIGINSCI_MCP_INPUT_ROOT": ";".join(input_roots),
        "ORIGINSCI_MCP_WORKSPACE_ROOT": workspace_root,
    }
    if cli_python:
        env_block["ORIGINSCI_PYTHON"] = cli_python

    if fmt == "http":
        http_entry: Dict[str, Any] = {
            "url": "http://127.0.0.1:8765/mcp",
            "headers": {"Authorization": "Bearer <YOUR_ORIGINSCI_HTTP_TOKEN>"},
        }
        all_cfgs: Dict[str, Any] = {
            "claude_desktop": {"mcpServers": {"originsci": http_entry}},
            "cursor": {"mcpServers": {"originsci": http_entry}},
            "antigravity": {"mcpServers": {"originsci": http_entry}},
            "codex": {"mcp_servers": {"originsci": http_entry}},
            "opencode": {
                "mcp": {
                    "originsci": {
                        "type": "remote",
                        "url": "http://127.0.0.1:8765/mcp",
                        "headers": {"Authorization": "Bearer <YOUR_ORIGINSCI_HTTP_TOKEN>"},
                        "enabled": True,
                    }
                }
            },
        }
        if client == "all":
            return all_cfgs
        return {client: all_cfgs[client]}

    if fmt == "uvx":
        server_entry: Dict[str, Any] = {
            "command": "uvx",
            "args": ["--from", str(repo_root), "originsci-mcp", "serve"],
            "env": env_block,
        }
        opencode_cmd = ["uvx", "--from", str(repo_root), "originsci-mcp", "serve"]
    elif fmt == "console":
        server_entry = {
            "command": "originsci-mcp",
            "args": ["serve"],
            "env": env_block,
        }
        opencode_cmd = ["originsci-mcp", "serve"]
    else:
        server_py = str((repo_root / "integrations" / "originsci_mcp" / "server.py").resolve())
        server_entry = {
            "command": sys.executable,
            "args": ["-B", server_py],
            "env": env_block,
        }
        opencode_cmd = [sys.executable, "-B", server_py]

    all_cfgs: Dict[str, Any] = {
        "claude_desktop": {"mcpServers": {"originsci": server_entry}},
        "cursor": {"mcpServers": {"originsci": server_entry}},
        "antigravity": {"mcpServers": {"originsci": server_entry}},
        "codex": {"mcp_servers": {"originsci": server_entry}},
        "opencode": {
            "mcp": {
                "originsci": {
                    "type": "local",
                    "command": opencode_cmd,
                    "environment": env_block,
                    "enabled": True,
                }
            }
        },
    }
    if client == "all":
        return all_cfgs
    return {client: all_cfgs[client]}


def _cmd_init(args: argparse.Namespace) -> int:
    repo_root = resolve_repo_root(Path(__file__))
    raw_inputs = list(args.input_root or [])
    if not raw_inputs:
        raw_inputs = [str(Path.cwd().resolve())]
    resolved_inputs = [str(Path(os.path.expandvars(p)).resolve()) for p in raw_inputs]
    ws_root = str(Path(os.path.expandvars(args.workspace_root or str(default_workspace_root()))).resolve())

    if args.cli_python:
        tier, ver = probe_python_runtime(args.cli_python)
        disc = {
            "found": tier != "invalid",
            "has_originpro": tier == "originpro",
            "selected": {"path": str(Path(args.cli_python).resolve()), "tier": tier, "version": ver}
            if tier != "invalid"
            else None,
            "checked_count": 1,
        }
    else:
        disc = discover_scientific_python()

    sel_py = (disc.get("selected") or {}).get("path")
    saved_to: Optional[str] = None
    if args.save:
        saved_path = save_env_config(
            input_roots=resolved_inputs,
            workspace_root=ws_root,
            originsci_python=sel_py,
            persistent_worker=not bool(args.no_persistent_worker),
        )
        saved_to = str(saved_path)

    snippets = _build_client_configs(
        fmt=args.format,
        input_roots=resolved_inputs,
        workspace_root=ws_root,
        cli_python=sel_py,
        repo_root=repo_root,
        client=args.client,
    )

    out = {
        "status": "ok" if disc.get("found") else "warning",
        "version": __version__,
        "repo_root": str(repo_root),
        "input_roots": resolved_inputs,
        "workspace_root": ws_root,
        "scientific_python": disc,
        "saved_env_file": saved_to,
        "persistent_worker_default": not bool(args.no_persistent_worker),
        "client_configs": snippets,
        "note": (
            "Scientific Python with originpro detected."
            if disc.get("has_originpro")
            else "No Python with originpro found; offline --skip-origin preview still works, or pass --cli-python."
        ),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    repo_root = resolve_repo_root(Path(__file__))
    run_pipeline = repo_root / "skills" / "origin-sci-pipeline" / "scripts" / "run_pipeline.py"
    saved = load_saved_env_config()
    disc = discover_scientific_python()
    sel_py = (disc.get("selected") or {}).get("path")

    mcp_ok = False
    mcp_ver = None
    try:
        import importlib.metadata as _md

        mcp_ver = _md.version("mcp")
        mcp_ok = True
    except Exception:
        mcp_ok = False

    origin_doctor: Optional[Dict[str, Any]] = None
    if sel_py and run_pipeline.is_file():
        try:
            proc = subprocess.run(
                [sel_py, "-B", str(run_pipeline), "doctor"],
                capture_output=True,
                text=True,
                timeout=30.0,
                check=False,
            )
            if proc.stdout.strip():
                origin_doctor = json.loads(proc.stdout)
        except Exception as exc:
            origin_doctor = {"status": "error", "detail": str(exc)}

    out = {
        "status": "ok" if (mcp_ok and disc.get("found")) else "warning",
        "version": __version__,
        "mcp_python": sys.executable,
        "mcp_sdk_installed": mcp_ok,
        "mcp_sdk_version": mcp_ver,
        "repo_root": str(repo_root),
        "run_pipeline_found": run_pipeline.is_file(),
        "saved_env_file": str(saved_env_config_path()),
        "saved_env_present": bool(saved),
        "env_input_root": os.environ.get("ORIGINSCI_MCP_INPUT_ROOT") or ";".join(saved.get("input_roots") or []),
        "env_workspace_root": os.environ.get("ORIGINSCI_MCP_WORKSPACE_ROOT") or saved.get("workspace_root"),
        "persistent_worker_env": os.environ.get("ORIGINSCI_MCP_PERSISTENT_WORKER", "1 (default)"),
        "scientific_python": disc,
        "origin_doctor": {
            "status": origin_doctor.get("status") or ("ok" if origin_doctor.get("ready_for_native_run") else "partial"),
            "ready_for_native_run": origin_doctor.get("ready_for_native_run"),
            "recommended_execution_mode": origin_doctor.get("recommended_execution_mode"),
            "summary_zh": origin_doctor.get("summary_zh"),
            "summary_en": origin_doctor.get("summary_en"),
        }
        if isinstance(origin_doctor, dict)
        else None,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    if args.input_root:
        os.environ["ORIGINSCI_MCP_INPUT_ROOT"] = ";".join(args.input_root)
    if args.workspace_root:
        os.environ["ORIGINSCI_MCP_WORKSPACE_ROOT"] = args.workspace_root
    if args.cli_python:
        os.environ["ORIGINSCI_PYTHON"] = args.cli_python
    if args.no_persistent_worker:
        os.environ["ORIGINSCI_MCP_PERSISTENT_WORKER"] = "0"

    try:
        from . import server as mcp_server
    except ImportError:
        import server as mcp_server  # type: ignore[no-redef]

    mcp_server.main(
        transport=getattr(args, "transport", "stdio"),
        host=getattr(args, "host", "127.0.0.1"),
        port=int(getattr(args, "port", 8765)),
        auth_token=getattr(args, "auth_token", None),
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="originsci-mcp",
        description="OriginSci MCP adapter launcher (serve / init / doctor).",
    )
    p.add_argument("--version", action="version", version=f"originsci-mcp {__version__}")
    sub = p.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="Run the OriginSci MCP server over stdio (default) or streamable-http")
    p_serve.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio", help="MCP transport mode (default: stdio)")
    p_serve.add_argument("--host", default="127.0.0.1", help="Bind host for streamable-http (default: 127.0.0.1; non-loopback requires --auth-token)")
    p_serve.add_argument("--port", type=int, default=8765, help="Bind port for streamable-http (default: 8765)")
    p_serve.add_argument("--auth-token", dest="auth_token", default=None, help="Optional Bearer token for streamable-http (or set ORIGINSCI_MCP_HTTP_TOKEN)")
    p_serve.add_argument("--input-root", action="append", default=None, help="Authorized read-only input directory (repeatable)")
    p_serve.add_argument("--workspace-root", default=None, help="Workspace root directory for jobs, styles, and edits")
    p_serve.add_argument("--cli-python", default=None, help="Scientific Python interpreter with originpro")
    p_serve.add_argument("--no-persistent-worker", action="store_true", help="Disable default persistent Origin worker")

    p_init = sub.add_parser("init", help="Auto-discover OriginPro Python and emit MCP client configs")
    p_init.add_argument("--input-root", action="append", default=None, help="Authorized read-only input directory (repeatable; default CWD)")
    p_init.add_argument("--workspace-root", default=None, help="Workspace root directory (default %%LOCALAPPDATA%%\\OriginSci\\mcp_workspace)")
    p_init.add_argument("--cli-python", default=None, help="Explicit scientific Python path (skips auto-discovery)")
    p_init.add_argument("--client", choices=["all", "claude_desktop", "cursor", "codex", "opencode", "antigravity"], default="all")
    p_init.add_argument("--format", choices=["python", "uvx", "console", "http"], default="python", help="Launcher command style in emitted JSON")
    p_init.add_argument("--save", action="store_true", help="Persist discovered defaults to %%LOCALAPPDATA%%\\OriginSci\\mcp_env.json")
    p_init.add_argument("--no-persistent-worker", action="store_true", help="Save persistent_worker=false in mcp_env.json")

    sub.add_parser("doctor", help="Check MCP SDK, discovered scientific Python, roots, and static Origin status")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not raw_argv or (raw_argv[0].startswith("-") and raw_argv[0] not in ("-h", "--help", "--version")):
        raw_argv = ["serve", *raw_argv]
    args = build_parser().parse_args(raw_argv)
    if args.command == "init":
        return _cmd_init(args)
    if args.command == "doctor":
        return _cmd_doctor(args)
    return _cmd_serve(args)


if __name__ == "__main__":
    raise SystemExit(main())
