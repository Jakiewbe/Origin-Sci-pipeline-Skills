#!/usr/bin/env python3
"""OriginSci MCP adapter (optional standalone component).

Exposes five loopback tools over MCP stdio by invoking the existing OriginSci CLI
(`skills/origin-sci-pipeline/scripts/run_pipeline.py`) as short-lived child processes.
The adapter never touches OriginPro COM directly; the CLI subprocess does, with the configured
scientific Python interpreter. Protocol bytes go to stdout only; diagnostics go to stderr and to
`<ORIGINSCI_MCP_WORKSPACE_ROOT>/_mcp_logs/calls.jsonl`.

Tools: inspect_project, preview_graph, plan_edit, apply_edit, undo_edit.
Environment:
  ORIGINSCI_MCP_INPUT_ROOT      one or more ';'-separated authorized input directories (read-only source .opju)
  ORIGINSCI_MCP_WORKSPACE_ROOT  directory that owns all edit workspaces (created if missing)
  ORIGINSCI_PYTHON              interpreter that has originpro/OriginPro COM (default: this interpreter)
  ORIGINSCI_MCP_LOCK_WAIT_S     optional seconds to wait for the single native-operation lock (default 0 = fail busy)
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from mcp.types import CallToolResult, TextContent

try:  # mcp 2.x
    from mcp.server.mcpserver import Image, MCPServer
except Exception as exc:  # pragma: no cover - import-time environment error
    print(f"[originsci-mcp] fatal: mcp >= 2.3 (MCPServer) is required: {exc}", file=sys.stderr)
    raise

SERVER_NAME = "originsci"
SERVER_VERSION = "0.1.0"
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
RUN_PIPELINE = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts" / "run_pipeline.py"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_REV_RE = re.compile(r"^r[0-9]{1,6}$")
_PLAN_RE = re.compile(r"^pl-[0-9a-f]{16}$")
_MAX_CHANGES_BYTES = 65536
_PATH_KEYS_DROP = {"workspace_path", "preview_path", "plan_path", "workspace_file_hint"}


class McpToolError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def _log(msg: str) -> None:
    print(f"[originsci-mcp] {msg}", file=sys.stderr, flush=True)


def _is_symlink_or_junction(path_obj: Path) -> bool:
    """Detect POSIX/Windows symlinks AND Windows NTFS directory junctions without dereferencing."""
    s = str(path_obj)
    if os.path.islink(s):
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc):
        try:
            if bool(is_junc(s)):
                return True
        except OSError:
            pass
    try:
        st = os.lstat(s)
        rep_tag = int(getattr(st, "st_reparse_tag", 0) or 0)
        if rep_tag in (0xA0000003, 0xA000000C):  # IO_REPARSE_TAG_MOUNT_POINT / IO_REPARSE_TAG_SYMLINK
            return True
    except OSError:
        pass
    return False


def _assert_no_symlink_components(raw_path: Path, label: str) -> None:
    """Reject any symlink or NTFS junction along the lexically normalized path (without dereferencing)."""
    abs_p = Path(os.path.abspath(str(raw_path)))
    parts = abs_p.parts
    if not parts:
        return
    cur = Path(parts[0])
    for seg in parts[1:]:
        cur = cur / seg
        try:
            if _is_symlink_or_junction(cur):
                raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"{label} contains a symlink or junction: {cur}")
        except McpToolError:
            raise
        except OSError:
            pass


def _input_roots() -> List[Path]:
    raw = os.environ.get("ORIGINSCI_MCP_INPUT_ROOT", "").strip()
    if not raw:
        raise McpToolError("ERR_MCP_NOT_CONFIGURED", "ORIGINSCI_MCP_INPUT_ROOT is not set")
    parts = [p.strip() for p in re.split(r"[;]", raw) if p.strip()]
    roots: List[Path] = []
    for part in parts:
        raw_p = Path(os.path.expandvars(part))
        _assert_no_symlink_components(raw_p, "authorized input root")
        p = raw_p.resolve()
        if not p.is_dir():
            raise McpToolError("ERR_MCP_NOT_CONFIGURED", f"authorized input root is missing or not a directory: {part}")
        roots.append(p)
    if not roots:
        raise McpToolError("ERR_MCP_NOT_CONFIGURED", "ORIGINSCI_MCP_INPUT_ROOT has no usable directories")
    return roots


def _workspace_root() -> Path:
    raw = os.environ.get("ORIGINSCI_MCP_WORKSPACE_ROOT", "").strip()
    if not raw:
        raise McpToolError("ERR_MCP_NOT_CONFIGURED", "ORIGINSCI_MCP_WORKSPACE_ROOT is not set")
    raw_p = Path(os.path.expandvars(raw))
    _assert_no_symlink_components(raw_p, "workspace root")
    root = raw_p.resolve()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise McpToolError("ERR_MCP_NOT_CONFIGURED", f"cannot create workspace root: {exc}") from exc
    return root


def _validate_id(raw: Any, label: str, *, allow_trailing_dot: bool = False) -> str:
    s = raw.strip() if isinstance(raw, str) else ""
    if not isinstance(raw, str) or not _ID_RE.fullmatch(s) or (not allow_trailing_dot and s.endswith(".")):
        suffix = "" if allow_trailing_dot else " without trailing '.'"
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} must be 1..64 chars of [A-Za-z0-9._-]{suffix}")
    return s


def _validate_rev(raw: Any, label: str) -> str:
    if not isinstance(raw, str) or not _REV_RE.fullmatch(raw.strip()):
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} must look like 'r0'..'r999999'")
    return raw.strip()


def _workspace_dir(wid: str, ws_root: Path) -> Path:
    _assert_no_symlink_components(ws_root, "workspace root")
    p = ws_root / wid
    if _is_symlink_or_junction(p):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"workspace {wid!r} is a symlink or junction")
    try:
        p.resolve().relative_to(ws_root.resolve())
    except ValueError as exc:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"workspace {wid!r} escapes the workspace root") from exc
    return p


def _assert_under_input_roots(raw_path: str) -> Path:
    """Re-verify an absolute source path recorded in workspace.json still resides under an authorized input root."""
    s = str(raw_path or "").strip()
    if not s or "\x00" in s:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "workspace source path is missing or malformed")
    cand = Path(s)
    _assert_no_symlink_components(cand, "workspace source path")
    try:
        real = cand.resolve(strict=True)
    except OSError as exc:
        raise McpToolError("ERR_SOURCE_NOT_FOUND", f"workspace source project is unavailable: {exc}") from exc
    if not real.is_file() or real.suffix.lower() not in (".opju", ".opj"):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "workspace source path is not an authorized .opju/.opj file")
    for root in _input_roots():
        root_real = root.resolve()
        try:
            rel_parts = real.relative_to(root_real).parts
        except ValueError:
            continue
        cur = root_real
        symlink_hit = False
        for seg in rel_parts:
            cur = cur / seg
            try:
                if _is_symlink_or_junction(cur):
                    symlink_hit = True
                    break
            except OSError:
                symlink_hit = True
                break
        if not symlink_hit:
            return real
    raise McpToolError(
        "ERR_PATH_OUTSIDE_ROOT",
        "workspace source project is outside the currently authorized ORIGINSCI_MCP_INPUT_ROOT directories",
    )


def _resolve_input_project(rel: str) -> Path:
    s = str(rel or "").strip()
    if not s:
        raise McpToolError("ERR_INVALID_ARGUMENT", "project_path must be a non-empty relative path under an authorized input root")
    if "\x00" in s:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "null byte in path")
    if os.path.isabs(s) or Path(s).drive or s.startswith(("/", "\\")):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "absolute paths are not accepted; pass a path relative to an authorized input root")
    norm = s.replace("\\", "/")
    segs = norm.split("/")
    if any(seg in ("", ".", "..") for seg in segs):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "path traversal segments are not allowed")
    if Path(norm).suffix.lower() not in (".opju", ".opj"):
        raise McpToolError("ERR_INVALID_ARGUMENT", "only .opju/.opj project files are accepted")
    for root in _input_roots():
        cur = root
        symlink = False
        for seg in segs:
            cur = cur / seg
            try:
                if _is_symlink_or_junction(cur):
                    symlink = True
                    break
            except OSError:
                symlink = True
                break
        if symlink:
            continue
        try:
            real = cur.resolve(strict=True)
        except OSError:
            continue
        try:
            real.relative_to(root.resolve())
        except ValueError:
            continue
        if real.is_file():
            return real
    raise McpToolError("ERR_SOURCE_NOT_FOUND", f"project not found under authorized input roots: {rel}")


def _cli_python() -> str:
    raw = os.environ.get("ORIGINSCI_PYTHON") or os.environ.get("SCIORIGIN_PYTHON") or sys.executable
    p = os.path.expandvars(str(raw))
    if not Path(p).is_file():
        raise McpToolError("ERR_MCP_NOT_CONFIGURED", f"CLI python interpreter not found: {p}")
    return p


@contextlib.contextmanager
def _native_lock(ws_root: Path) -> Iterator[None]:
    """Inter-process single-flight lock shared by every mutating tool invocation."""
    wait_s = 0.0
    try:
        wait_s = max(0.0, float(os.environ.get("ORIGINSCI_MCP_LOCK_WAIT_S", "0") or "0"))
    except ValueError:
        wait_s = 0.0
    lock_path = ws_root / ".mcp_native_op.lock"
    fd: Optional[int] = None
    try:
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
        if os.fstat(fd).st_size < 1:
            os.write(fd, b"\0")
    except OSError as exc:
        raise McpToolError("ERR_MCP_BUSY", f"cannot open native operation lock: {exc}") from exc
    locked = False
    try:
        deadline = time.time() + wait_s
        while True:
            try:
                os.lseek(fd, 0, 0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:  # pragma: no cover - non-Windows fallback
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.time() >= deadline:
                    raise McpToolError(
                        "ERR_MCP_BUSY", "another native operation is in progress; retry after it completes"
                    ) from None
                time.sleep(0.05)
        yield
    finally:
        try:
            if locked:
                os.lseek(fd, 0, 0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except Exception:
            pass
        try:
            os.close(fd)
        except Exception:
            pass


def _run_cli(args: List[str], *, timeout_s: float = 900.0) -> Dict[str, Any]:
    cmd = [_cli_python(), "-B", str(RUN_PIPELINE)] + [str(a) for a in args]
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["ORIGINSCI_MCP_CALL"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=False,
            timeout=timeout_s,
            env=env,
            cwd=str(REPO_ROOT),
        )
    except subprocess.TimeoutExpired:
        return {"status": "error", "error_code": "ERR_MCP_TIMEOUT", "detail": f"CLI timed out after {timeout_s}s"}
    except OSError as exc:
        return {"status": "error", "error_code": "ERR_MCP_CLI_SPAWN", "detail": str(exc)}
    try:
        stdout_text = (proc.stdout or b"").decode("utf-8", errors="strict")
        stderr_text = (proc.stderr or b"").decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        return {"status": "error", "error_code": "ERR_MCP_CLI_ENCODING", "detail": f"CLI output was not valid UTF-8: {exc}"}
    if stderr_text.strip():
        _log(f"cli[{args[0]}] stderr: {stderr_text.strip()[:600]}")
    payload: Optional[Dict[str, Any]] = None
    if stdout_text.strip():
        try:
            obj = json.loads(stdout_text)
            if isinstance(obj, dict):
                payload = obj
        except ValueError:
            payload = None
    if payload is None:
        payload = {
            "status": "error",
            "error_code": "ERR_MCP_BAD_CLI_OUTPUT",
            "detail": f"CLI produced no JSON object (exit {proc.returncode}): {(stdout_text or stderr_text or '')[:400]}",
        }
    payload = dict(payload)
    payload.setdefault("cli_exit_code", proc.returncode)
    return payload


def _sanitize(obj: Any) -> Any:
    """Drop host-absolute paths from tool payloads; keep workspace-relative references."""
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            if k in _PATH_KEYS_DROP:
                continue
            if k == "source" and isinstance(v, dict):
                out["source"] = {kk: vv for kk, vv in v.items() if kk != "path"}
            else:
                out[k] = _sanitize(v)
        return out
    if isinstance(obj, list):
        return [_sanitize(x) for x in obj]
    return obj


def _record_call(tool: str, params: Dict[str, Any], summary: Dict[str, Any], elapsed_s: float) -> None:
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "tool": tool,
        "params": _sanitize(params),
        "summary": summary,
        "elapsed_s": round(elapsed_s, 3),
    }
    try:
        ws_root = _workspace_root()
        log_dir = ws_root / "_mcp_logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / "calls.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as exc:  # pragma: no cover - logging must never break tools
        _log(f"call log write failed: {exc}")
    _log(f"{tool} summary={json.dumps(summary, ensure_ascii=False)} elapsed={elapsed_s:.2f}s")


def _tool_result(payload: Dict[str, Any], *, tool: str, params: Dict[str, Any], t0: float) -> CallToolResult:
    status = str(payload.get("status") or "error")
    ok = status == "success"
    summary = {
        "status": status,
        "error_code": payload.get("error_code"),
        "revision": payload.get("revision"),
        "plan_id": payload.get("plan_id"),
        "request_id": payload.get("request_id"),
        "cli_exit_code": payload.get("cli_exit_code"),
    }
    _record_call(tool, params, summary, time.time() - t0)
    content = [TextContent(type="text", text=json.dumps(_sanitize(payload), ensure_ascii=False))]
    return CallToolResult(content=content, is_error=not ok)


def _tool_error(code: str, detail: str, *, tool: str, params: Dict[str, Any], t0: float) -> CallToolResult:
    payload = {"status": "error", "error_code": code, "detail": detail}
    return _tool_result(payload, tool=tool, params=params, t0=t0)


class StrictMCPServer(MCPServer):
    """Reject undeclared tool arguments instead of silently ignoring them (schema drift / injection guard)."""

    async def call_tool(self, name, arguments, context=None):  # type: ignore[override]
        args = arguments if isinstance(arguments, dict) else {}
        allowed: Optional[set] = None
        try:
            for t in await self.list_tools():
                if getattr(t, "name", None) == name:
                    schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {}
                    props = schema.get("properties") if isinstance(schema, dict) else None
                    if isinstance(props, dict):
                        allowed = set(props.keys())
                    break
        except Exception:
            allowed = None
        if allowed is not None:
            unknown = sorted(set(args.keys()) - allowed)
            if unknown:
                t0 = time.time()
                payload = {
                    "status": "error",
                    "error_code": "ERR_UNKNOWN_FIELD",
                    "detail": f"unknown argument(s) for {name}: {', '.join(unknown)}",
                }
                _record_call(name, {"unknown_fields": unknown}, payload, time.time() - t0)
                return CallToolResult(
                    content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
                    is_error=True,
                )
        return await super().call_tool(name, arguments, context)


server = StrictMCPServer(
    name=SERVER_NAME,
    version=SERVER_VERSION,
    instructions=(
        "OriginSci project editing (OriginPro). Typical flow: inspect_project -> preview_graph -> plan_edit -> "
        "apply_edit -> undo_edit. Object refs are workspace- and revision-scoped (e.g. w1a2b3c4d-r0-g2-l1-p2) and "
        "must come from inspect_project. When multiple curves match a user description (e.g. 'red line'), list the "
        "matching candidates and ask the user to confirm instead of choosing one automatically. "
        "All edits happen on workspace copies; the original project files are never modified."
    ),
)


@server.tool(
    name="inspect_project",
    description=(
        "Copy-first inspect an Origin .opju/.opj project (path relative to an authorized input root) into an edit "
        "workspace, or re-read an existing workspace. Returns revision ids, graph pages, curves (`objects`), layer "
        "legends (`legends`), layer X/Y axes and titles (`axes`), data bindings, editable flags with rejection "
        "reasons, and preview references. Only copies and reads; never edits the source."
    ),
)
def inspect_project(project_path: str = "", workspace_id: str = "") -> CallToolResult:
    t0 = time.time()
    params = {"project_path": str(project_path or ""), "workspace_id": str(workspace_id or "")}
    try:
        ws_root = _workspace_root()
        pp = str(project_path or "").strip()
        wid_in = str(workspace_id or "").strip()
        if not pp and not wid_in:
            raise McpToolError("ERR_INVALID_ARGUMENT", "provide project_path (relative to an authorized input root) or an existing workspace_id")
        if pp:
            src = _resolve_input_project(pp)
            if wid_in:
                wid = _validate_id(wid_in, "workspace_id")
            else:
                slug = re.sub(r"[^A-Za-z0-9]+", "-", Path(pp).stem).strip("-")[:24] or "project"
                wid = f"{slug}-{hashlib.sha256(str(src).encode('utf-8')).hexdigest()[:8]}"
            ws_dir = _workspace_dir(wid, ws_root)
            with _native_lock(ws_root):
                payload = _run_cli(["inspect-project", str(src), "--workspace", str(ws_dir), "--workspace-id", wid])
        else:
            wid = _validate_id(wid_in, "workspace_id")
            ws_dir = _workspace_dir(wid, ws_root)
            if not (ws_dir / "workspace.json").is_file():
                raise McpToolError("ERR_WORKSPACE_MISSING", f"workspace {wid!r} does not exist; call inspect_project with project_path first")
            try:
                ws_meta = json.loads((ws_dir / "workspace.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise McpToolError("ERR_WORKSPACE_CORRUPT", f"cannot read workspace.json: {exc}") from exc
            src_str = str((ws_meta.get("source") or {}).get("path") or "")
            if not src_str:
                raise McpToolError("ERR_WORKSPACE_CORRUPT", "workspace.json has no recorded source path")
            verified_src = _assert_under_input_roots(src_str)
            with _native_lock(ws_root):
                payload = _run_cli(["inspect-project", str(verified_src), "--workspace", str(ws_dir), "--workspace-id", wid])
        params["workspace_id"] = wid
        return _tool_result(payload, tool="inspect_project", params=params, t0=t0)
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="inspect_project", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="inspect_project", params=params, t0=t0)


@server.tool(
    name="preview_graph",
    description=(
        "Return the stored full-page thumbnail of one graph page of a workspace revision, together with its "
        "workspace-relative preview path. The image is attached as an MCP image block; clients without image "
        "support can ignore it and use preview_rel."
    ),
)
def preview_graph(workspace_id: str, revision: str, page_ref: str) -> CallToolResult:
    t0 = time.time()
    params = {"workspace_id": workspace_id, "revision": revision, "page_ref": page_ref}
    try:
        ws_root = _workspace_root()
        wid = _validate_id(workspace_id, "workspace_id")
        rev = _validate_rev(revision, "revision")
        pref = str(page_ref or "").strip()
        if not pref:
            raise McpToolError("ERR_INVALID_ARGUMENT", "page_ref must be a page ref like 'r0-g2' or a page short name")
        ws_dir = _workspace_dir(wid, ws_root)
        if not (ws_dir / "workspace.json").is_file():
            raise McpToolError("ERR_WORKSPACE_MISSING", f"workspace {wid!r} does not exist")
        with _native_lock(ws_root):
            payload = _run_cli(
                ["preview-graph", "--workspace", str(ws_dir), "--revision", rev, "--page", pref]
            )
        if payload.get("status") != "success":
            return _tool_result(payload, tool="preview_graph", params=params, t0=t0)
        prev_abs = payload.pop("preview_path", None)
        img_ok = bool(prev_abs and Path(str(prev_abs)).is_file())
        payload["image_included"] = img_ok
        if not img_ok:
            payload["note"] = "image not attached; preview_rel is relative to the workspace root"
        _record_call(
            "preview_graph",
            params,
            {
                "status": "success",
                "revision": payload.get("revision"),
                "page_ref": payload.get("page_ref"),
                "image_included": img_ok,
                "cli_exit_code": payload.get("cli_exit_code"),
            },
            time.time() - t0,
        )
        content: List[Any] = [TextContent(type="text", text=json.dumps(_sanitize(payload), ensure_ascii=False))]
        if img_ok:
            content.append(Image(path=str(prev_abs)).to_image_content())
        return CallToolResult(content=content, is_error=False)
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="preview_graph", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="preview_graph", params=params, t0=t0)


@server.tool(
    name="plan_edit",
    description=(
        "Validate a direct edit (`changes`) or selective style copy (`copy_from`) against a revision-scoped object "
        "ref and return a bound plan: target info, old/new values, predicted linked objects, source provenance, and "
        "rejection reasons. Writes no project file. Supported direct properties: line_color (#RRGGBB), line_width_pt "
        "(0.25..20 pt), line_style (solid|dash|dot|dash_dot), symbol_color (#RRGGBB), symbol_size_pt (1..48 pt) on "
        "plain 2D line/scatter/line_symbol curves; position_preset (top_right|top_left|bottom_right|bottom_left), "
        "anchor_page_pct ([x_pct, y_pct]), font_size_pt (4..72 pt) on single live 2D layer legends; and limits "
        "([lo, hi]), title_text, title_font_size_pt (4..72 pt) on unlinked 2D layer axes (-axis-x / -axis-y). "
        "Alternatively pass copy_from={source_ref, [source_workspace_id], [source_revision], [properties]} to copy "
        "compatible style properties across graphs or inspected workspaces (data, axis limits, and title_text are excluded)."
    ),
)
def plan_edit(
    workspace_id: str,
    base_revision: str,
    target_ref: str,
    changes: Optional[List[Dict[str, Any]]] = None,
    copy_from: Optional[Dict[str, Any]] = None,
) -> CallToolResult:
    t0 = time.time()
    params = {
        "workspace_id": workspace_id,
        "base_revision": base_revision,
        "target_ref": target_ref,
        "changes": changes,
        "copy_from": copy_from,
    }
    try:
        ws_root = _workspace_root()
        wid = _validate_id(workspace_id, "workspace_id")
        rev = _validate_rev(base_revision, "base_revision")
        tref = str(target_ref or "").strip()
        if not tref:
            raise McpToolError("ERR_INVALID_ARGUMENT", "target_ref must be an object ref from inspect_project")
        if changes is not None and copy_from is not None:
            raise McpToolError("ERR_CONFLICTING_CHANGES", "provide either 'changes' or 'copy_from', not both")
        if changes is None and copy_from is None:
            raise McpToolError("ERR_INVALID_CHANGES", "either 'changes' or 'copy_from' must be provided")
        ws_dir = _workspace_dir(wid, ws_root)
        if not (ws_dir / "workspace.json").is_file():
            raise McpToolError("ERR_WORKSPACE_MISSING", f"workspace {wid!r} does not exist")

        cli_args = [
            "plan-edit",
            "--workspace",
            str(ws_dir),
            "--base-revision",
            rev,
            "--target",
            tref,
        ]
        if changes is not None:
            if not isinstance(changes, list) or not changes:
                raise McpToolError("ERR_INVALID_CHANGES", "changes must be a non-empty array of {property, expected, value}")
            try:
                changes_json = json.dumps(changes, ensure_ascii=False)
            except (TypeError, ValueError) as exc:
                raise McpToolError("ERR_INVALID_CHANGES", f"changes is not JSON-serialisable: {exc}") from exc
            if len(changes_json.encode("utf-8")) > _MAX_CHANGES_BYTES:
                raise McpToolError("ERR_INVALID_CHANGES", "changes payload is too large")
            cli_args.extend(["--changes", changes_json])
        else:
            if not isinstance(copy_from, dict):
                raise McpToolError("ERR_INVALID_CHANGES", "copy_from must be an object with source_ref")
            allowed_cf = {"source_ref", "source_workspace_id", "source_revision", "properties"}
            unknown_cf = sorted(set(copy_from.keys()) - allowed_cf)
            if unknown_cf:
                raise McpToolError("ERR_UNKNOWN_FIELD", f"unknown field(s) in copy_from: {', '.join(unknown_cf)}")
            src_ref = str(copy_from.get("source_ref") or "").strip()
            if not src_ref:
                raise McpToolError("ERR_INVALID_ARGUMENT", "copy_from.source_ref must be an object ref from inspect_project")
            cli_args.extend(["--copy-from-ref", src_ref])
            if copy_from.get("source_workspace_id") is not None:
                sw_raw = str(copy_from.get("source_workspace_id") or "").strip()
                if not sw_raw:
                    raise McpToolError("ERR_INVALID_ARGUMENT", "copy_from.source_workspace_id cannot be empty when supplied")
                swid = _validate_id(sw_raw, "source_workspace_id")
                sw_dir = _workspace_dir(swid, ws_root)
                if not (sw_dir / "workspace.json").is_file():
                    raise McpToolError(
                        "ERR_WORKSPACE_MISSING",
                        f"source workspace {swid!r} does not exist; call inspect_project first",
                    )
                try:
                    sw_meta = json.loads((sw_dir / "workspace.json").read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise McpToolError("ERR_WORKSPACE_CORRUPT", f"cannot read source workspace.json: {exc}") from exc
                sw_src_str = str((sw_meta.get("source") or {}).get("path") or "")
                if not sw_src_str:
                    raise McpToolError("ERR_WORKSPACE_CORRUPT", "source workspace.json has no recorded source path")
                _assert_under_input_roots(sw_src_str)
                cli_args.extend(["--copy-from-workspace", str(sw_dir)])
            if copy_from.get("source_revision") is not None:
                srev = _validate_rev(copy_from.get("source_revision"), "source_revision")
                cli_args.extend(["--copy-from-revision", srev])
            if copy_from.get("properties") is not None:
                cp_props = copy_from.get("properties")
                if not isinstance(cp_props, list) or not cp_props:
                    raise McpToolError(
                        "ERR_INVALID_CHANGES",
                        "copy_from.properties must be a non-empty array of property names",
                    )
                try:
                    cp_json = json.dumps(cp_props, ensure_ascii=False)
                except (TypeError, ValueError) as exc:
                    raise McpToolError("ERR_INVALID_CHANGES", f"copy_from.properties is not JSON-serialisable: {exc}") from exc
                if len(cp_json.encode("utf-8")) > _MAX_CHANGES_BYTES:
                    raise McpToolError("ERR_INVALID_CHANGES", "copy_from.properties payload is too large")
                cli_args.extend(["--copy-properties", cp_json])

        with _native_lock(ws_root):
            payload = _run_cli(cli_args)
        return _tool_result(payload, tool="plan_edit", params=params, t0=t0)
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="plan_edit", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="plan_edit", params=params, t0=t0)


@server.tool(
    name="apply_edit",
    description=(
        "Apply a bound plan id on a fresh staged copy with OriginPro: re-validate base revision, source hash and "
        "target binding, edit only the target property, reopen the saved copy read-only, diff every page/layer/curve, "
        "audit and compare previews, then atomically commit a new revision and receipt. Returns after-previews, diff, "
        "reopen/audit results and the new revision id."
    ),
)
def apply_edit(workspace_id: str, plan_id: str, request_id: str) -> CallToolResult:
    t0 = time.time()
    params = {"workspace_id": workspace_id, "plan_id": plan_id, "request_id": request_id}
    try:
        ws_root = _workspace_root()
        wid = _validate_id(workspace_id, "workspace_id")
        pid = str(plan_id or "").strip()
        rid = _validate_id(request_id, "request_id", allow_trailing_dot=True)
        if not _PLAN_RE.fullmatch(pid):
            raise McpToolError("ERR_INVALID_PLAN", "plan_id must look like 'pl-<16 hex>'")
        ws_dir = _workspace_dir(wid, ws_root)
        if not (ws_dir / "workspace.json").is_file():
            raise McpToolError("ERR_WORKSPACE_MISSING", f"workspace {wid!r} does not exist")
        with _native_lock(ws_root):
            payload = _run_cli(
                ["apply-edit", "--workspace", str(ws_dir), "--plan-id", pid, "--request-id", rid]
            )
        return _tool_result(payload, tool="apply_edit", params=params, t0=t0)
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="apply_edit", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="apply_edit", params=params, t0=t0)


@server.tool(
    name="undo_edit",
    description=(
        "Switch the workspace current revision back to the verified parent of expect_current_revision, keeping every "
        "revision file. Repeated calls with the same request_id replay the original undo and never step back twice."
    ),
)
def undo_edit(workspace_id: str, expect_current_revision: str, request_id: str) -> CallToolResult:
    t0 = time.time()
    params = {
        "workspace_id": workspace_id,
        "expect_current_revision": expect_current_revision,
        "request_id": request_id,
    }
    try:
        ws_root = _workspace_root()
        wid = _validate_id(workspace_id, "workspace_id")
        rev = _validate_rev(expect_current_revision, "expect_current_revision")
        rid = _validate_id(request_id, "request_id", allow_trailing_dot=True)
        ws_dir = _workspace_dir(wid, ws_root)
        if not (ws_dir / "workspace.json").is_file():
            raise McpToolError("ERR_WORKSPACE_MISSING", f"workspace {wid!r} does not exist")
        with _native_lock(ws_root):
            payload = _run_cli(
                ["undo-edit", "--workspace", str(ws_dir), "--expect-current", rev, "--request-id", rid]
            )
        return _tool_result(payload, tool="undo_edit", params=params, t0=t0)
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="undo_edit", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="undo_edit", params=params, t0=t0)


def main() -> None:
    if not RUN_PIPELINE.is_file():
        _log(f"fatal: CLI entrypoint not found: {RUN_PIPELINE}")
        raise SystemExit(2)
    _log(f"starting {SERVER_NAME} {SERVER_VERSION} over stdio (CLI: {RUN_PIPELINE})")
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
