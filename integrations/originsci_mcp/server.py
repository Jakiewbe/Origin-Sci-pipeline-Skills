#!/usr/bin/env python3
"""OriginSci MCP adapter (optional standalone component).

Exposes 10 loopback tools over MCP stdio by invoking the existing OriginSci CLI
(`skills/origin-sci-pipeline/scripts/run_pipeline.py`) as short-lived child processes.
The adapter never touches OriginPro COM directly; the CLI subprocess does, with the configured
scientific Python interpreter. Protocol bytes go to stdout only; diagnostics go to stderr and to
`<ORIGINSCI_MCP_WORKSPACE_ROOT>/_mcp_logs/calls.jsonl`.

Tools (10):
  Plotting (from-scratch & template):
    list_plot_catalog, inspect_data, scaffold_plot_config, validate_plot_config, render_plot
  Interactive .opju editing (copy-first revisions):
    inspect_project, preview_graph, plan_edit, apply_edit, undo_edit

Environment:
  ORIGINSCI_MCP_INPUT_ROOT      one or more ';'-separated authorized input directories (read-only inputs)
  ORIGINSCI_MCP_WORKSPACE_ROOT  directory that owns all plot jobs & edit workspaces (created if missing)
  ORIGINSCI_PYTHON              interpreter that has originpro/OriginPro COM (default: this interpreter)
  ORIGINSCI_MCP_LOCK_WAIT_S     optional seconds to wait for the single native-operation lock (default 0 = fail busy)
"""
from __future__ import annotations

import contextlib
import atexit
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterator, List, Optional, Tuple

from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ConfigDict, Field

try:  # mcp 2.x
    from mcp.server.mcpserver import Image, MCPServer
except Exception as exc:  # pragma: no cover - import-time environment error
    print(f"[originsci-mcp] fatal: mcp >= 2.3 (MCPServer) is required: {exc}", file=sys.stderr)
    raise

SERVER_NAME = "originsci"
SERVER_VERSION = "0.2.0"
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
RUN_PIPELINE = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts" / "run_pipeline.py"
PRESET_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "presets"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_REV_RE = re.compile(r"^r[0-9]{1,6}$")
_PLAN_RE = re.compile(r"^pl-[0-9a-f]{16}$")
_MODE_RE = re.compile(r"^[A-Za-z0-9_:-]{1,64}$")
_BUILTIN_PRESET_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_BUILTIN_STYLE_ALIASES: FrozenSet[str] = frozenset({
    "style_publication_minimal",
    "publication_minimal",
    "minimal",
    "times",
    "tnr",
    "style_arial_clean",
    "arial_clean",
    "style_arial",
    "arial",
    "style_academic_acs_nature",
    "academic_acs_nature",
    "acs_nature",
    "style_acs_single_column",
    "acs_single_column",
})

_MAX_CHANGES_BYTES = 65536
_MAX_CONFIG_BYTES = 262144
_PATH_KEYS_DROP = {
    "workspace_path",
    "preview_path",
    "plan_path",
    "workspace_file_hint",
    "output_dir",
    "config_path",
    "config_file",
    "resolved_output_dir",
    "user_files_dir",
    "user_search_roots",
    "system_search_roots",
}
_FORBIDDEN_CONFIG_KEYS = frozenset({
    "origin_extension",
    "writeback",
    "delivery",
    "visual_critic",
    "_source_dir",
    "_source_path",
    "_config_dir",
    "_normalized",
})
_MAX_STYLE_JSON_DEPTH = 6
_WIN_ABS_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
_CONFIG_SCALAR_PATH_KEYS = frozenset({
    "source_opju",
    "source_image",
    "image_path",
    "path",
    "base_theme",
    "input_file",
    "matrix_file",
    "file_path",
    "file",
    "isotherm_file",
    "psd_file",
    "reference_image",
    "template_file",
    "theme_file",
    "palette_file",
    "paper_style",
    "preset_file",
    "csv_file",
    "excel_file",
    "data_file",
    "opju",
    "legacy_path",
})
_CONFIG_LIST_PATH_KEYS = frozenset({"files", "replicates", "sources", "opju_files"})
_CONFIG_MIXED_LIST_PATH_KEYS = frozenset({"curves", "series", "datasets"})
_ALLOWED_PROJECT_EXTS: FrozenSet[str] = frozenset({".opju", ".opj"})
_ALLOWED_INSPECT_DATA_EXTS: FrozenSet[str] = frozenset({
    ".csv",
    ".tsv",
    ".txt",
    ".dat",
    ".xlsx",
    ".xls",
    ".xlsm",
    ".xy",
    ".mpt",
    ".dta",
    ".spc",
    ".jdx",
    ".dx",
    ".jcamp",
    ".ndax",
    ".nda",
    ".asc",
    ".rasx",
    ".raw",
    ".xrdml",
    ".bin",
    ".s1p",
    ".s2p",
    ".json",
    ".jsonl",
    ".otpu",
    ".otp",
    ".oth",
    ".pal",
    ".opu",
})
_ALLOWED_CONFIG_ASSET_EXTS: FrozenSet[str] = _ALLOWED_INSPECT_DATA_EXTS | frozenset({
    ".opju",
    ".opj",
    ".tif",
    ".tiff",
    ".png",
    ".jpg",
    ".jpeg",
    ".bmp",
    ".webp",
    ".svg",
})


class ChangeItem(BaseModel):
    """Single property modification with optimistic-lock `expected` check."""

    model_config = ConfigDict(extra="allow")

    property: str = Field(
        description=(
            "Target property name (e.g. line_color, line_width_pt, line_style, symbol_color, symbol_size_pt, "
            "position_preset, anchor_page_pct, font_size_pt, limits, title_text, title_font_size_pt)."
        )
    )
    expected: Any = Field(
        description="Current value observed from inspect_project or current_refs (required optimistic lock check)."
    )
    value: Any = Field(description="Desired new value.")


class CopyFromSpec(BaseModel):
    """Selective style copy source specification (data, axis limits, and title_text are excluded)."""

    model_config = ConfigDict(extra="allow")

    source_ref: str = Field(description="Source object ref from inspect_project or current_refs.")
    source_workspace_id: Optional[str] = Field(
        default=None, description="Optional source workspace_id for cross-project style copy."
    )
    source_revision: Optional[str] = Field(
        default=None, description="Optional source revision id (defaults to revision encoded in source_ref)."
    )
    properties: Optional[List[str]] = Field(
        default=None, description="Optional explicit list of compatible style properties to copy."
    )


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


def _plots_root(ws_root: Path) -> Path:
    _assert_no_symlink_components(ws_root, "workspace root")
    p = ws_root / "_plots"
    if _is_symlink_or_junction(p):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "_plots directory is a symlink or junction")
    p.mkdir(parents=True, exist_ok=True)
    try:
        p.resolve().relative_to(ws_root.resolve())
    except ValueError as exc:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "_plots escapes the workspace root") from exc
    return p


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


def _verify_real_under_root(real: Path, root_real: Path) -> bool:
    try:
        rel_parts = real.relative_to(root_real).parts
    except ValueError:
        return False
    cur = root_real
    for seg in rel_parts:
        cur = cur / seg
        try:
            if _is_symlink_or_junction(cur):
                return False
        except OSError:
            return False
    return True


def _assert_under_input_roots(raw_path: str) -> Path:
    """Re-verify an absolute source path recorded in workspace.json still resides under an authorized root or plot job."""
    s = str(raw_path or "").strip()
    if not s or "\x00" in s:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "workspace source path is missing or malformed")
    cand = Path(s)
    _assert_no_symlink_components(cand, "workspace source path")
    try:
        real = cand.resolve(strict=True)
    except OSError as exc:
        raise McpToolError("ERR_SOURCE_NOT_FOUND", f"workspace source project is unavailable: {exc}") from exc
    if not real.is_file() or real.suffix.lower() not in _ALLOWED_PROJECT_EXTS:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "workspace source path is not an authorized .opju/.opj file")
    for root in _input_roots():
        if _verify_real_under_root(real, root.resolve()):
            return real
    # Also allow sources produced inside ws_root/_plots/<valid_job_id>/*.opju (plot -> edit handoff)
    try:
        ws_root = _workspace_root()
        plots_real = (ws_root / "_plots").resolve()
        if plots_real.is_dir() and _verify_real_under_root(real, plots_real):
            rel_parts = real.relative_to(plots_real).parts
            if len(rel_parts) >= 2 and _ID_RE.fullmatch(rel_parts[0]) and not rel_parts[0].endswith("."):
                return real
    except McpToolError:
        pass
    raise McpToolError(
        "ERR_PATH_OUTSIDE_ROOT",
        "workspace source project is outside the currently authorized ORIGINSCI_MCP_INPUT_ROOT directories",
    )


def _resolve_input_file(rel: str, *, allowed_exts: FrozenSet[str], label: str = "path") -> Path:
    s = str(rel or "").strip()
    if not s:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} must be a non-empty relative path under an authorized input root")
    if "\x00" in s:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "null byte in path")
    if os.path.isabs(s) or Path(s).drive or s.startswith(("/", "\\")):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "absolute paths are not accepted; pass a path relative to an authorized input root")
    norm = s.replace("\\", "/")
    segs = norm.split("/")
    if any(seg in ("", ".", "..") for seg in segs):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "path traversal segments are not allowed")
    if Path(norm).suffix.lower() not in allowed_exts:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"unsupported file extension for {label}: {Path(norm).suffix}")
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
    raise McpToolError("ERR_SOURCE_NOT_FOUND", f"file not found under authorized input roots: {rel}")


def _resolve_input_project(rel: str) -> Path:
    return _resolve_input_file(rel, allowed_exts=_ALLOWED_PROJECT_EXTS, label="project_path")


def _cli_python() -> str:
    raw = os.environ.get("ORIGINSCI_PYTHON") or os.environ.get("SCIORIGIN_PYTHON") or sys.executable
    p = os.path.expandvars(str(raw))
    if not Path(p).is_file():
        raise McpToolError("ERR_MCP_NOT_CONFIGURED", f"CLI python interpreter not found: {p}")
    return p


class _PersistentCliWorker:
    """One bounded NDJSON CLI worker. The worker owns the shared Origin session."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._lock = threading.Lock()

    def _close_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.write(b'{"op":"shutdown"}\n')
                proc.stdin.flush()
        except Exception:
            pass
        try:
            proc.wait(timeout=15.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _ensure_locked(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._close_locked()
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["ORIGINSCI_MCP_CALL"] = "1"
        env["ORIGINSCI_MCP_WORKER_CHILD"] = "1"
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        self._proc = subprocess.Popen(
            [_cli_python(), "-B", str(RUN_PIPELINE), "mcp-worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(REPO_ROOT),
            env=env,
        )
        return self._proc

    def request(self, args: List[str], *, timeout_s: float = 900.0) -> Dict[str, Any]:
        import queue

        with self._lock:
            proc = self._ensure_locked()
            request_id = uuid.uuid4().hex
            try:
                if proc.stdin is None or proc.stdout is None:
                    raise OSError("worker pipes unavailable")
                proc.stdin.write((json.dumps({"id": request_id, "args": args}, ensure_ascii=False) + "\n").encode("utf-8"))
                proc.stdin.flush()
                result_q: "queue.Queue[bytes]" = queue.Queue(maxsize=1)

                def _read() -> None:
                    try:
                        result_q.put(proc.stdout.readline(), block=False)
                    except Exception:
                        result_q.put(b"", block=False)

                threading.Thread(target=_read, daemon=True).start()
                try:
                    raw = result_q.get(timeout=timeout_s)
                except queue.Empty:
                    raise TimeoutError("persistent worker timed out")
                if not raw:
                    raise RuntimeError("persistent worker exited")
                obj = json.loads(raw.decode("utf-8"))
                if not isinstance(obj, dict) or obj.get("id") != request_id or not isinstance(obj.get("result"), dict):
                    raise ValueError("persistent worker protocol error")
                out = dict(obj["result"])
                if "cli_exit_code" in obj and "cli_exit_code" not in out:
                    out["cli_exit_code"] = obj["cli_exit_code"]
                return out
            except Exception as exc:
                self._close_locked()
                return {"status": "error", "error_code": "ERR_MCP_WORKER", "detail": str(exc)[:240]}

    def close(self) -> None:
        with self._lock:
            self._close_locked()


_PERSISTENT_WORKER = _PersistentCliWorker()
atexit.register(_PERSISTENT_WORKER.close)


@contextlib.contextmanager
def _native_lock(ws_root: Path) -> Iterator[None]:
    """Inter-process single-flight lock shared by OriginPro COM-native / mutating tool invocations."""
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


def _run_cli(args: List[str], *, timeout_s: float = 900.0, use_persistent_worker: bool = False) -> Dict[str, Any]:
    if (
        use_persistent_worker
        and os.environ.get("ORIGINSCI_MCP_PERSISTENT_WORKER", "0") == "1"
        and os.environ.get("ORIGINSCI_MCP_WORKER_CHILD") != "1"
        and args
        and args[0] in {"run", "inspect-project", "apply-edit", "undo-edit"}
    ):
        return _PERSISTENT_WORKER.request([str(a) for a in args], timeout_s=timeout_s)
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


def _looks_like_abs_path(s: str) -> bool:
    """Return True only when `s` is a bounded single-line OS-native absolute path."""
    if not s or "\n" in s or len(s) >= 512:
        return False
    if os.name == "nt":
        return bool(_WIN_ABS_PATH_RE.match(s))
    return s.startswith("/")


def _safe_relativize_roots() -> Optional[Tuple[Path, List[Path]]]:
    try:
        ws_root = _workspace_root()
    except (McpToolError, OSError):
        return None
    try:
        roots = _input_roots()
    except (McpToolError, OSError):
        roots = []
    return (ws_root, roots)


def _relativize_str_path(val: str, *, ws_root: Path, input_roots: List[Path]) -> str:
    s = val.strip()
    if not s or not _looks_like_abs_path(s):
        return val
    try:
        p = Path(s).resolve()
    except OSError:
        return Path(s).name or "<redacted>"
    ws_real = ws_root.resolve()
    try:
        return p.relative_to(ws_real).as_posix()
    except ValueError:
        pass
    for root in input_roots:
        try:
            return p.relative_to(root.resolve()).as_posix()
        except ValueError:
            continue
    return p.name


def _scrub_host_paths_in_text(val: str, *, ws_root: Path, input_roots: List[Path]) -> str:
    """Redact any embedded host-absolute root paths inside arbitrary text strings."""
    if not val:
        return val
    candidates: List[Tuple[str, str]] = []
    ws_res = ws_root.resolve()
    candidates.append((str(ws_res), "<workspace>"))
    candidates.append((ws_res.as_posix(), "<workspace>"))
    for idx, root in enumerate(input_roots):
        rr = root.resolve()
        tag = f"<input_root:{idx}>" if len(input_roots) > 1 else "<input_root>"
        candidates.append((str(rr), tag))
        candidates.append((rr.as_posix(), tag))
    candidates.sort(key=lambda item: len(item[0]), reverse=True)
    flags = re.IGNORECASE if os.name == "nt" else 0
    out = val
    for raw_root, tag in candidates:
        if not raw_root:
            continue
        pat = re.compile(re.escape(raw_root) + r"(?=[\\/]|$|[\s'\"`:;,)\]])", flags)
        out = pat.sub(tag, out)
    return out


def _relativize_payload_paths(obj: Any, *, ws_root: Path, input_roots: List[Path]) -> Any:
    """Sanitize path keys and rewrite any host-absolute path strings under ws_root/input_roots to relative POSIX."""
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            if k in _PATH_KEYS_DROP:
                continue
            if k == "source" and isinstance(v, dict):
                out["source"] = {
                    kk: _relativize_payload_paths(vv, ws_root=ws_root, input_roots=input_roots)
                    for kk, vv in v.items()
                    if kk != "path"
                }
            elif k == "file" and isinstance(v, str):
                out[k] = _relativize_str_path(v, ws_root=ws_root, input_roots=input_roots)
            else:
                out[k] = _relativize_payload_paths(v, ws_root=ws_root, input_roots=input_roots)
        return out
    if isinstance(obj, list):
        return [_relativize_payload_paths(x, ws_root=ws_root, input_roots=input_roots) for x in obj]
    if isinstance(obj, str):
        if _looks_like_abs_path(obj.strip()):
            return _relativize_str_path(obj, ws_root=ws_root, input_roots=input_roots)
        return _scrub_host_paths_in_text(obj, ws_root=ws_root, input_roots=input_roots)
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


def _tool_result(
    payload: Dict[str, Any],
    *,
    tool: str,
    params: Dict[str, Any],
    t0: float,
    relativize_roots: Optional[Tuple[Path, List[Path]]] = None,
) -> CallToolResult:
    status = str(payload.get("status") or "error")
    ok = status in ("success", "ok", "valid")
    summary = {
        "status": status,
        "error_code": payload.get("error_code"),
        "revision": payload.get("revision"),
        "plan_id": payload.get("plan_id"),
        "request_id": payload.get("request_id"),
        "cli_exit_code": payload.get("cli_exit_code"),
    }
    _record_call(tool, params, summary, time.time() - t0)
    clean_payload = (
        _relativize_payload_paths(payload, ws_root=relativize_roots[0], input_roots=relativize_roots[1])
        if relativize_roots is not None
        else _sanitize(payload)
    )
    content = [TextContent(type="text", text=json.dumps(clean_payload, ensure_ascii=False))]
    return CallToolResult(content=content, is_error=not ok)


def _tool_error(code: str, detail: str, *, tool: str, params: Dict[str, Any], t0: float) -> CallToolResult:
    payload = {"status": "error", "error_code": code, "detail": detail}
    return _tool_result(payload, tool=tool, params=params, t0=t0, relativize_roots=_safe_relativize_roots())


def _build_compact_current_refs(ws_dir: Path, rev: str) -> Optional[Dict[str, Any]]:
    """Read committed manifest.json (<1 ms) and return compact refs for chaining next plan_edit without inspect_project."""
    manifest_p = ws_dir / "revisions" / rev / "manifest.json"
    if not manifest_p.is_file():
        return None
    try:
        manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    inv = manifest.get("inventory") if isinstance(manifest.get("inventory"), dict) else {}
    scope_tok = str(inv.get("scope_token") or "")
    prefix = f"{scope_tok}-{rev}" if scope_tok else rev
    pages: List[Dict[str, Any]] = []
    objects: List[Dict[str, Any]] = []
    legends: List[Dict[str, Any]] = []
    axes: List[Dict[str, Any]] = []
    for p in inv.get("pages") or []:
        if not isinstance(p, dict):
            continue
        p_idx = p.get("page_index")
        sname = p.get("short_name")
        pages.append({
            "ref": p.get("ref") or f"{prefix}-g{p_idx}",
            "short_name": sname,
            "long_name": p.get("long_name"),
        })
        for ly in p.get("layers") or []:
            if not isinstance(ly, dict):
                continue
            ly_num = ly.get("layer_num")
            leg = ly.get("legend") if isinstance(ly.get("legend"), dict) else None
            if leg is not None:
                legends.append({
                    "ref": leg.get("ref") or f"{prefix}-g{p_idx}-l{ly_num}-legend",
                    "page": sname,
                    "layer": ly_num,
                    "position_preset": leg.get("position_preset"),
                    "anchor_page_pct": leg.get("anchor_page_pct"),
                    "font_size_pt": leg.get("font_size_pt"),
                    "editable": bool(leg.get("editable")),
                })
            axis_objs = ly.get("axis_objects") if isinstance(ly.get("axis_objects"), dict) else {}
            for ax_name in ("x", "y"):
                ax = axis_objs.get(ax_name) if isinstance(axis_objs.get(ax_name), dict) else None
                if ax is None:
                    continue
                axes.append({
                    "ref": ax.get("ref") or f"{prefix}-g{p_idx}-l{ly_num}-axis-{ax_name}",
                    "page": sname,
                    "layer": ly_num,
                    "axis": ax_name,
                    "limits": ax.get("limits"),
                    "title_text": ax.get("title_raw_text"),
                    "title_plain_text": ax.get("title_plain_text"),
                    "title_font_size_pt": ax.get("title_font_size_pt"),
                    "editable": bool(ax.get("editable")),
                })
            for pl in ly.get("plots") or []:
                if not isinstance(pl, dict):
                    continue
                objects.append({
                    "ref": pl.get("ref") or f"{prefix}-g{p_idx}-l{ly_num}-p{pl.get('plot_num')}",
                    "page_short_name": sname,
                    "layer_num": ly_num,
                    "plot_num": pl.get("plot_num"),
                    "display_name": pl.get("y_long_name") or pl.get("dataset_name"),
                    "kind": pl.get("kind"),
                    "line_color": pl.get("line_color"),
                    "line_width_pt": pl.get("line_width_pt"),
                    "line_style": pl.get("line_style"),
                    "symbol_color": pl.get("symbol_color"),
                    "symbol_size_pt": pl.get("symbol_size_pt"),
                    "editable": bool(pl.get("editable")),
                })
    return {
        "revision": rev,
        "pages": pages,
        "objects": objects,
        "legends": legends,
        "axes": axes,
    }


def _is_builtin_preset_name(sv: str) -> bool:
    """Allow only bare identifiers matching a built-in alias or a bundled file inside PRESET_DIR."""
    if not sv or not _BUILTIN_PRESET_ID_RE.fullmatch(sv) or ".." in sv:
        return False
    if sv in _BUILTIN_STYLE_ALIASES:
        return True
    try:
        preset_root = PRESET_DIR.resolve()
        for cand_name in (sv, f"{sv}.json"):
            cand = PRESET_DIR / cand_name
            if not _is_symlink_or_junction(cand) and cand.is_file():
                real = cand.resolve(strict=True)
                if _verify_real_under_root(real, preset_root):
                    return True
    except OSError:
        return False
    return False


def _resolve_relative_to_base_inside_roots(raw: str, *, base_dir: Path, allowed_exts: FrozenSet[str], label: str) -> Path:
    """Resolve a path relative to `base_dir` (or input roots) strictly confined within `_input_roots()`."""
    s = str(raw or "").strip()
    if not s:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} must be a non-empty relative path")
    if "\x00" in s or os.path.isabs(s) or Path(s).drive or s.startswith(("/", "\\")):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"{label} must be a relative path under authorized input roots")
    norm = s.replace("\\", "/")
    segs = norm.split("/")
    if any(seg in ("", ".", "..") for seg in segs):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"{label} path traversal segments are not allowed")
    if Path(norm).suffix.lower() not in allowed_exts:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"unsupported file extension for {label}: {Path(norm).suffix}")
    cand = base_dir / Path(*segs)
    _assert_no_symlink_components(cand, label)
    try:
        real = cand.resolve(strict=True)
        for root in _input_roots():
            if _verify_real_under_root(real, root.resolve()) and real.is_file():
                return real
    except OSError:
        pass
    return _resolve_input_file(s, allowed_exts=allowed_exts, label=label)


def _sanitize_style_json_dict(
    obj: Dict[str, Any],
    *,
    base_dir: Optional[Path],
    job_dir: Path,
    label: str,
    visited: FrozenSet[str],
    depth: int,
) -> Dict[str, Any]:
    """Recursively validate and confine nested path/theme/paper_style references inside a style/theme JSON."""
    out: Dict[str, Any] = {}
    for raw_k, val in obj.items():
        k = str(raw_k)
        if k in _FORBIDDEN_CONFIG_KEYS:
            raise McpToolError(
                "ERR_FORBIDDEN_CONFIG_KEY",
                f"key '{k}' is forbidden in MCP mode (sandbox/copy-first policy)",
            )
        if k in ("base_theme", "style_preset", "preset_file", "theme", "theme_file"):
            if val is None:
                out[k] = None
            elif isinstance(val, str) and val.strip():
                sv = val.strip()
                if k != "theme_file" and _is_builtin_preset_name(sv):
                    out[k] = sv
                elif Path(sv.replace("\\", "/")).suffix.lower() == ".json":
                    out[k] = str(
                        _sanitize_style_or_paper_json_file(
                            sv,
                            base_dir=base_dir,
                            job_dir=job_dir,
                            label=f"{label}.{k}",
                            require_dict=(k != "preset_file"),
                            visited=visited,
                            depth=depth + 1,
                        )
                    )
                else:
                    out[k] = str(
                        _resolve_relative_to_base_inside_roots(
                            sv,
                            base_dir=base_dir,
                            allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS,
                            label=f"{label}.{k}",
                        )
                        if base_dir is not None
                        else _resolve_input_file(sv, allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS, label=f"{label}.{k}")
                    )
            elif k == "theme" and isinstance(val, dict):
                out[k] = _sanitize_style_json_dict(
                    val,
                    base_dir=base_dir,
                    job_dir=job_dir,
                    label=f"{label}.theme",
                    visited=visited,
                    depth=depth + 1,
                )
            else:
                raise McpToolError("ERR_INVALID_ARGUMENT", f"{label}.{k} must be a non-empty preset or relative path")
            continue

        if k == "paper_style":
            if val is None:
                out[k] = None
            elif isinstance(val, dict):
                out[k] = _sanitize_style_json_dict(
                    val,
                    base_dir=base_dir,
                    job_dir=job_dir,
                    label=f"{label}.paper_style",
                    visited=visited,
                    depth=depth + 1,
                )
            elif isinstance(val, str) and val.strip():
                sv = val.strip()
                if _is_builtin_preset_name(sv):
                    out[k] = sv
                else:
                    out[k] = str(
                        _sanitize_style_or_paper_json_file(
                            sv,
                            base_dir=base_dir,
                            job_dir=job_dir,
                            label=f"{label}.paper_style",
                            require_dict=True,
                            visited=visited,
                            depth=depth + 1,
                        )
                    )
            else:
                raise McpToolError("ERR_INVALID_ARGUMENT", f"{label}.paper_style must be a relative .json path, dict, or null")
            continue

        if k in ("palette_file", "template_file", "template"):
            if val is None:
                out[k] = None
            elif isinstance(val, str) and val.strip():
                sv = val.strip()
                out[k] = str(
                    _resolve_relative_to_base_inside_roots(
                        sv,
                        base_dir=base_dir,
                        allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS,
                        label=f"{label}.{k}",
                    )
                    if base_dir is not None
                    else _resolve_input_file(sv, allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS, label=f"{label}.{k}")
                )
            elif k == "template" and isinstance(val, dict):
                out[k] = _sanitize_style_json_dict(
                    val,
                    base_dir=base_dir,
                    job_dir=job_dir,
                    label=f"{label}.{k}",
                    visited=visited,
                    depth=depth + 1,
                )
            else:
                raise McpToolError("ERR_INVALID_ARGUMENT", f"{label}.{k} must be a relative path string")
            continue

        if isinstance(val, dict):
            out[k] = _sanitize_style_json_dict(
                val,
                base_dir=base_dir,
                job_dir=job_dir,
                label=f"{label}.{k}",
                visited=visited,
                depth=depth,
            )
        else:
            out[k] = val
    return out


def _sanitize_style_or_paper_json_file(
    raw_ref: str,
    *,
    base_dir: Optional[Path],
    job_dir: Path,
    label: str,
    require_dict: bool = True,
    visited: Optional[FrozenSet[str]] = None,
    depth: int = 0,
) -> Path:
    """Validate an authorized theme/paper_style JSON file recursively (UTF-8-SIG, cycle/depth bounded) and stage it."""
    if depth >= _MAX_STYLE_JSON_DEPTH:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} exceeds maximum theme nesting depth ({_MAX_STYLE_JSON_DEPTH})")
    resolved = (
        _resolve_relative_to_base_inside_roots(
            raw_ref,
            base_dir=base_dir,
            allowed_exts=frozenset({".json"}),
            label=label,
        )
        if base_dir is not None
        else _resolve_input_file(raw_ref, allowed_exts=frozenset({".json"}), label=label)
    )
    norm_key = os.path.normcase(str(resolved))
    seen = visited or frozenset()
    if norm_key in seen:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} contains a cyclic JSON reference: {resolved.name}")
    try:
        raw_bytes = resolved.read_bytes()
    except OSError as exc:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"cannot read {label}: {exc}") from exc
    if len(raw_bytes) > _MAX_CONFIG_BYTES:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} exceeds maximum size ({_MAX_CONFIG_BYTES} bytes)")
    try:
        obj = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} is not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        if require_dict:
            raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} must be a JSON object")
        return resolved
    sanitized_obj = _sanitize_style_json_dict(
        obj,
        base_dir=resolved.parent,
        job_dir=job_dir,
        label=label,
        visited=seen | {norm_key},
        depth=depth,
    )
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("._-") or "style"
    staged = job_dir / f"{safe_stem}_sanitized_{uuid.uuid4().hex[:8]}.json"
    staged.write_text(json.dumps(sanitized_obj, indent=2, ensure_ascii=False), encoding="utf-8")
    return staged


def _sanitize_plot_config_node(
    node: Any,
    *,
    job_dir: Path,
    parent_key: str = "",
    grandparent_key: str = "",
) -> Any:
    if isinstance(node, dict):
        out: Dict[str, Any] = {}
        for raw_k, val in node.items():
            k = str(raw_k)
            if k in _FORBIDDEN_CONFIG_KEYS:
                raise McpToolError(
                    "ERR_FORBIDDEN_CONFIG_KEY",
                    f"config key '{k}' is forbidden in MCP mode (sandbox/copy-first policy)",
                )
            if k == "output_dir" and parent_key == "":
                if isinstance(val, str) and val.strip():
                    s = val.strip()
                    if "\x00" in s or os.path.isabs(s) or Path(s).drive or ".." in s.replace("\\", "/").split("/"):
                        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "output_dir must not specify host or traversal paths")
                continue  # Always overridden by server-controlled job_dir

            if k in ("style_preset", "preset_file", "base_theme", "theme_file"):
                if isinstance(val, str) and val.strip():
                    sv = val.strip()
                    if k != "theme_file" and _is_builtin_preset_name(sv):
                        out[k] = sv
                    elif Path(sv.replace("\\", "/")).suffix.lower() == ".json":
                        out[k] = str(
                            _sanitize_style_or_paper_json_file(
                                sv,
                                base_dir=None,
                                job_dir=job_dir,
                                label=k,
                                require_dict=(k != "preset_file"),
                            )
                        )
                    else:
                        out[k] = str(_resolve_input_file(sv, allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS, label=k))
                elif val is None:
                    out[k] = None
                else:
                    raise McpToolError("ERR_INVALID_ARGUMENT", f"config.{k} must be a preset name or relative path")
                continue

            if k == "paper_style":
                if isinstance(val, dict):
                    out[k] = _sanitize_plot_config_node(val, job_dir=job_dir, parent_key=k, grandparent_key=parent_key)
                elif isinstance(val, str) and val.strip():
                    sv = val.strip()
                    if _is_builtin_preset_name(sv):
                        out[k] = sv
                    else:
                        out[k] = str(
                            _sanitize_style_or_paper_json_file(
                                sv,
                                base_dir=None,
                                job_dir=job_dir,
                                label="paper_style",
                                require_dict=True,
                            )
                        )
                elif val is None:
                    out[k] = None
                else:
                    raise McpToolError("ERR_INVALID_ARGUMENT", "config.paper_style must be a relative .json path, dict, or null")
                continue

            if k in ("template", "theme"):
                if isinstance(val, dict):
                    out[k] = _sanitize_plot_config_node(val, job_dir=job_dir, parent_key=k, grandparent_key=parent_key)
                elif isinstance(val, str) and val.strip():
                    sv = val.strip()
                    if k == "theme" and _is_builtin_preset_name(sv):
                        out[k] = sv
                    elif k == "theme" and Path(sv.replace("\\", "/")).suffix.lower() == ".json":
                        out[k] = str(
                            _sanitize_style_or_paper_json_file(
                                sv,
                                base_dir=None,
                                job_dir=job_dir,
                                label="theme",
                                require_dict=True,
                            )
                        )
                    else:
                        out[k] = str(_resolve_input_file(sv, allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS, label=k))
                elif val is None:
                    out[k] = None
                else:
                    raise McpToolError("ERR_INVALID_ARGUMENT", f"config.{k} must be a relative path string, object, or null")
                continue

            if k in _CONFIG_SCALAR_PATH_KEYS:
                if isinstance(val, str) and val.strip():
                    out[k] = str(_resolve_input_file(val, allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS, label=k))
                elif val is None:
                    out[k] = None
                else:
                    raise McpToolError("ERR_INVALID_ARGUMENT", f"config.{k} must be a relative path string or null")
                continue

            if k == "source" and (parent_key in ("data", "table") or grandparent_key == "data"):
                if isinstance(val, str) and val.strip():
                    out[k] = str(_resolve_input_file(val, allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS, label=f"{parent_key}.{k}"))
                elif val is None:
                    out[k] = None
                else:
                    raise McpToolError("ERR_INVALID_ARGUMENT", f"{parent_key}.{k} must be a relative path string")
                continue

            if k in _CONFIG_LIST_PATH_KEYS:
                if isinstance(val, list):
                    resolved_items: List[Any] = []
                    for idx, item in enumerate(val):
                        if not isinstance(item, str) or not item.strip():
                            raise McpToolError("ERR_INVALID_ARGUMENT", f"{k}[{idx}] must be a non-empty relative path string")
                        resolved_items.append(
                            str(_resolve_input_file(item, allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS, label=f"{k}[{idx}]"))
                        )
                    out[k] = resolved_items
                else:
                    raise McpToolError("ERR_INVALID_ARGUMENT", f"config.{k} must be a list of relative paths")
                continue

            if k in _CONFIG_MIXED_LIST_PATH_KEYS:
                if isinstance(val, list):
                    mixed_items: List[Any] = []
                    for idx, item in enumerate(val):
                        if isinstance(item, str):
                            sv = item.strip()
                            if not sv:
                                raise McpToolError("ERR_INVALID_ARGUMENT", f"{k}[{idx}] must be a non-empty relative path string")
                            mixed_items.append(
                                str(_resolve_input_file(sv, allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS, label=f"{k}[{idx}]"))
                            )
                        else:
                            mixed_items.append(
                                _sanitize_plot_config_node(item, job_dir=job_dir, parent_key=k, grandparent_key=parent_key)
                            )
                    out[k] = mixed_items
                else:
                    out[k] = _sanitize_plot_config_node(val, job_dir=job_dir, parent_key=k, grandparent_key=parent_key)
                continue

            out[k] = _sanitize_plot_config_node(val, job_dir=job_dir, parent_key=k, grandparent_key=parent_key)
        return out
    if isinstance(node, list):
        return [
            _sanitize_plot_config_node(it, job_dir=job_dir, parent_key=parent_key, grandparent_key=grandparent_key)
            for it in node
        ]
    return node


def _sanitize_plot_config(cfg: Any, *, job_dir: Path) -> Dict[str, Any]:
    if not isinstance(cfg, dict) or not cfg:
        raise McpToolError("ERR_INVALID_ARGUMENT", "config must be a non-empty JSON object")
    try:
        raw_bytes = len(json.dumps(cfg, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"config is not JSON-serialisable: {exc}") from exc
    if raw_bytes > _MAX_CONFIG_BYTES:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"config exceeds maximum size ({_MAX_CONFIG_BYTES} bytes)")
    sanitized = _sanitize_plot_config_node(cfg, job_dir=job_dir)
    sanitized["output_dir"] = str(job_dir)
    return sanitized


def _extract_primary_plot_preview(job_dir: Path, payload: Dict[str, Any]) -> Tuple[Optional[Path], List[str]]:
    """Locate primary rendered QA preview image inside job_dir (with traversal check)."""
    job_real = job_dir.resolve()
    candidates: List[Path] = []
    for fk in ("failed_qa_preview",):
        fv = payload.get(fk)
        if isinstance(fv, str) and fv.strip():
            candidates.append(Path(fv.strip()))
    for fp_item in payload.get("failed_qa_previews") or []:
        if isinstance(fp_item, str) and fp_item.strip():
            candidates.append(Path(fp_item.strip()))
    figs = payload.get("figures")
    if isinstance(figs, dict):
        qa = figs.get("qa_preview_jpg")
        if isinstance(qa, str) and qa.strip():
            candidates.append(Path(qa.strip()))
        for val in figs.values():
            if isinstance(val, str) and Path(val).suffix.lower() in (".jpg", ".jpeg", ".png"):
                candidates.append(Path(val))
            elif isinstance(val, dict):
                for sub_k in ("qa_preview_jpg", "jpg", "png", "tif"):
                    sv = val.get(sub_k)
                    if isinstance(sv, str) and Path(sv).suffix.lower() in (".jpg", ".jpeg", ".png"):
                        candidates.append(Path(sv))
    qa_dir = job_real / "_qa_previews"
    if qa_dir.is_dir():
        candidates.extend(sorted(qa_dir.glob("*_preview.jpg")))
        candidates.extend(sorted(qa_dir.glob("*.png")))

    valid_rels: List[str] = []
    seen: set[str] = set()
    primary: Optional[Path] = None
    for cand in candidates:
        p = cand if cand.is_absolute() else (job_real / cand)
        try:
            real = p.resolve(strict=True)
            rel = real.relative_to(job_real).as_posix()
        except (OSError, ValueError):
            continue
        if _is_symlink_or_junction(real) or not real.is_file():
            continue
        if rel not in seen:
            seen.add(rel)
            valid_rels.append(rel)
        if primary is None and real.suffix.lower() in (".jpg", ".jpeg", ".png"):
            primary = real
    return primary, valid_rels


def _resolve_opju_from_run_payload(job_dir: Path, payload: Dict[str, Any]) -> Optional[Path]:
    job_real = job_dir.resolve()
    raw_opju = payload.get("opju")
    candidates: List[Path] = []
    if isinstance(raw_opju, str) and raw_opju.strip():
        candidates.append(Path(raw_opju.strip()))
    candidates.extend(sorted(job_real.glob("*.opju")))
    candidates.extend(sorted(job_real.glob("*.opj")))
    for cand in candidates:
        p = cand if cand.is_absolute() else (job_real / cand)
        try:
            real = p.resolve(strict=True)
            if _verify_real_under_root(real, job_real) and real.is_file() and real.suffix.lower() in _ALLOWED_PROJECT_EXTS:
                return real
        except OSError:
            continue
    return None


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
        "OriginSci scientific plotting and interactive .opju editing (OriginPro). "
        "From-scratch plotting flow: list_plot_catalog -> inspect_data -> scaffold_plot_config -> "
        "validate_plot_config -> render_plot (returns plot_job_id, opju_rel, and optional visual preview). "
        "To refine a plotted figure, pass plot_job_id to inspect_project(plot_job_id=...)! "
        "Interactive .opju editing flow: inspect_project -> preview_graph -> plan_edit -> apply_edit -> undo_edit. "
        "apply_edit and undo_edit include `current_refs` with updated revision object refs and values, so you can "
        "chain the next plan_edit directly without calling inspect_project again. "
        "When multiple curves match a user description (e.g. 'red line'), list the matching candidates and ask "
        "the user to confirm instead of choosing one automatically. Originals are never overwritten."
    ),
)


# ---------------------------------------------------------------------------
# From-scratch & template plotting tools (5)
# ---------------------------------------------------------------------------


@server.tool(
    name="list_plot_catalog",
    description=(
        "List supported OriginSci chart_grammar/domain modes, style_presets, journal_specs, and optionally sanitized local "
        "Origin User Files templates/themes/palettes. Case-insensitive filtering via `query`. Runs offline without Origin."
    ),
)
def list_plot_catalog(query: str = "", include_templates: bool = False) -> CallToolResult:
    t0 = time.time()
    q = str(query or "").strip()
    params = {"query": q, "include_templates": bool(include_templates)}
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        modes_pay = _run_cli(["list-modes"])
        if modes_pay.get("status") not in ("ok", "success") and "grammar_modes" not in modes_pay:
            return _tool_result(modes_pay, tool="list_plot_catalog", params=params, t0=t0, relativize_roots=(ws_root, roots))

        q_low = q.lower()
        grammar = [m for m in (modes_pay.get("grammar_modes") or []) if not q_low or q_low in str(m).lower()]
        domain = [m for m in (modes_pay.get("domain_pipeline_modes") or []) if not q_low or q_low in str(m).lower()]
        aliases = [m for m in (modes_pay.get("subtype_aliases") or []) if not q_low or q_low in str(m).lower()]
        jspecs = list(modes_pay.get("journal_specs") or [])

        out: Dict[str, Any] = {
            "status": "ok",
            "query": q or None,
            "total_modes": modes_pay.get("total_modes"),
            "grammar_modes": grammar,
            "domain_pipeline_modes": domain,
            "subtype_aliases": aliases,
            "style_presets": [s for s in modes_pay.get("style_presets", []) if q_low in s.lower()],
            "journal_specs": jspecs,
            "cli_exit_code": modes_pay.get("cli_exit_code", 0),
        }
        if include_templates:
            targs = ["list-templates", "--limit", "100"]
            if q:
                targs.extend(["--query", q])
            tpay = _run_cli(targs)
            for cat in ("templates", "themes", "palettes", "projects"):
                items = []
                for it in (tpay.get(cat) or []):
                    if isinstance(it, dict):
                        items.append({
                            k: it.get(k)
                            for k in ("name", "stem", "ext", "rel_path", "scope", "size_bytes")
                            if k in it
                        })
                out[cat] = items
            if "matched_counts" in tpay:
                out["template_matched_counts"] = tpay.get("matched_counts")
        return _tool_result(out, tool="list_plot_catalog", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="list_plot_catalog", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="list_plot_catalog", params=params, t0=t0)


def _rewrite_starter_data_paths(cfg_obj: Any, rel_dp: str) -> None:
    """Rewrite table paths inside a proposed starter_config (or alternative) to the authorized relative `data_path`."""
    if not isinstance(cfg_obj, dict):
        return
    for panel in cfg_obj.get("panels") or []:
        if not isinstance(panel, dict):
            continue
        if isinstance(panel.get("data"), dict) and "source" in panel["data"]:
            panel["data"]["source"] = rel_dp
        for layer in panel.get("layers") or []:
            if isinstance(layer, dict) and "input_file" in layer:
                layer["input_file"] = rel_dp


@server.tool(
    name="inspect_data",
    description=(
        "Inspect a CSV, TSV, Excel, XY text, or instrument data file under an authorized input root (`data_path` "
        "relative path) without launching Origin. Set suggest=True for the upgraded `propose` recommendation "
        "(auto-paired error bars, incompatible-unit splitting, journal_spec, `assumptions`, `alternatives`, and portable `starter_config`)."
    ),
)
def inspect_data(data_path: str, suggest: bool = False) -> CallToolResult:
    t0 = time.time()
    dp = str(data_path or "").strip()
    params = {"data_path": dp, "suggest": suggest}
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        if dp and Path(dp.replace("\\", "/")).suffix.lower() in _ALLOWED_PROJECT_EXTS:
            raise McpToolError(
                "ERR_INVALID_ARGUMENT",
                "inspect_data does not accept .opju/.opj projects (they require OriginPro COM); use inspect_project instead",
            )
        src = _resolve_input_file(dp, allowed_exts=_ALLOWED_INSPECT_DATA_EXTS, label="data_path")
        payload = _run_cli(["inspect", str(src), "--skip-origin", *(["--suggest"] if suggest else [])])
        rel_dp = dp.replace("\\", "/")
        if suggest:
            rec = payload.get("chart_recommendation") or {}
            _rewrite_starter_data_paths(rec.get("starter_config"), rel_dp)
            for alt in rec.get("alternatives") or []:
                if isinstance(alt, dict) and isinstance(alt.get("starter_config"), dict):
                    _rewrite_starter_data_paths(alt["starter_config"], rel_dp)
        payload.setdefault("data_path", rel_dp)
        return _tool_result(payload, tool="inspect_data", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="inspect_data", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="inspect_data", params=params, t0=t0)


@server.tool(
    name="scaffold_plot_config",
    description=(
        "Generate a starter task config JSON dictionary for any OriginSci mode (default `chart_grammar` with "
        "`data_contract=True` emits a clean single-table CSV/Excel `data` + `export` config). If `data_path` is "
        "supplied (relative path under input root), injects it cleanly into the returned `config`. Runs offline."
    ),
)
def scaffold_plot_config(mode: str = "chart_grammar", data_path: str = "", data_contract: bool = True) -> CallToolResult:
    t0 = time.time()
    m = str(mode or "").strip()
    dp = str(data_path or "").strip()
    params = {"mode": m, "data_path": dp, "data_contract": bool(data_contract)}
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        if not m or not _MODE_RE.fullmatch(m):
            raise McpToolError("ERR_INVALID_ARGUMENT", "mode must be a valid OriginSci mode identifier")
        norm_dp: Optional[str] = None
        if dp:
            _resolve_input_file(dp, allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS, label="data_path")
            norm_dp = dp.replace("\\", "/")

        cli_args = ["init-template", m]
        if m == "chart_grammar" and data_contract:
            cli_args.append("--data-contract")
        raw_pay = _run_cli(cli_args)
        if raw_pay.get("status") == "error" or "mode" not in raw_pay:
            return _tool_result(raw_pay, tool="scaffold_plot_config", params=params, t0=t0, relativize_roots=(ws_root, roots))

        cfg = {k: v for k, v in raw_pay.items() if k not in ("cli_exit_code", "output_dir", "writeback", "delivery", "origin_extension")}
        if norm_dp:
            if isinstance(cfg.get("data"), dict):
                if "source" in cfg["data"]:
                    cfg["data"]["source"] = norm_dp
                elif "sheets" in cfg["data"] and isinstance(cfg["data"]["sheets"], list) and cfg["data"]["sheets"]:
                    s0 = cfg["data"]["sheets"][0]
                    if isinstance(s0, dict) and isinstance(s0.get("table"), dict):
                        s0["table"]["source"] = norm_dp
                else:
                    # update_existing style: data.<key>.source
                    for sub_v in cfg["data"].values():
                        if isinstance(sub_v, dict) and "source" in sub_v:
                            sub_v["source"] = norm_dp
                            break
            elif "input_file" in cfg:
                cfg["input_file"] = norm_dp
            elif "file_path" in cfg:
                cfg["file_path"] = norm_dp
            elif isinstance(cfg.get("series"), list) and cfg["series"] and isinstance(cfg["series"][0], dict) and "file" in cfg["series"][0]:
                cfg["series"][0]["file"] = norm_dp
            elif isinstance(cfg.get("curves"), list) and cfg["curves"] and isinstance(cfg["curves"][0], dict):
                if "file" in cfg["curves"][0]:
                    cfg["curves"][0]["file"] = norm_dp
                elif "path" in cfg["curves"][0]:
                    cfg["curves"][0]["path"] = norm_dp

        out = {"status": "ok", "mode": cfg.get("mode", m), "config": cfg}
        return _tool_result(out, tool="scaffold_plot_config", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="scaffold_plot_config", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="scaffold_plot_config", params=params, t0=t0)


@server.tool(
    name="validate_plot_config",
    description=(
        "Dry-run validate a plotting `config` dictionary against OriginSci data contracts, column names, journal "
        "layout specs, and schema checks without launching OriginPro. All input file paths in `config` must be "
        "relative paths under an authorized input root. `origin_extension`, `writeback`, and `delivery` are forbidden."
    ),
)
def validate_plot_config(config: Dict[str, Any], journal_spec: str = "") -> CallToolResult:
    t0 = time.time()
    js = str(journal_spec or "").strip()
    params = {"journal_spec": js, "mode": config.get("mode") if isinstance(config, dict) else None}
    val_dir: Optional[Path] = None
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        plots_root = _plots_root(ws_root)
        if js:
            js = _validate_id(js, "journal_spec")
        val_dir = plots_root / f"_val_{uuid.uuid4().hex[:10]}"
        val_dir.mkdir(parents=True, exist_ok=False)
        sanitized_cfg = _sanitize_plot_config(config, job_dir=val_dir)
        cfg_path = val_dir / "task_config.json"
        cfg_path.write_text(json.dumps(sanitized_cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        cli_args = ["validate", str(cfg_path)]
        if js:
            cli_args.extend(["--journal-spec", js])
        payload = _run_cli(cli_args)
        return _tool_result(payload, tool="validate_plot_config", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="validate_plot_config", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="validate_plot_config", params=params, t0=t0)
    finally:
        if val_dir is not None and val_dir.exists():
            shutil.rmtree(val_dir, ignore_errors=True)


@server.tool(
    name="render_plot",
    description=(
        "Execute a validated OriginSci plotting `config` in a fresh isolated job directory under workspace `_plots/` "
        "(copy-first, never overwrites existing jobs or source files). Renders native OriginPro .opju and publication "
        "TIFF/PDF (or offline preview if `skip_origin=True`), runs quality_audit, and attaches the rendered QA preview "
        "image when `include_preview=True`. Set auto_heal=0 to skip drafts. Returns visual_report and auto_heal_history with the plot job."
    ),
)
def render_plot(
    config: Dict[str, Any],
    job_id: str = "",
    journal_spec: str = "",
    skip_origin: bool = False,
    include_preview: bool = True,
    auto_heal: int = 2,
) -> CallToolResult:
    t0 = time.time()
    js = str(journal_spec or "").strip()
    jid_in = str(job_id or "").strip()
    params = {
        "job_id": jid_in,
        "journal_spec": js,
        "skip_origin": bool(skip_origin),
        "auto_heal": auto_heal,
        "include_preview": bool(include_preview),
        "mode": config.get("mode") if isinstance(config, dict) else None,
    }
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        plots_root = _plots_root(ws_root)
        if js:
            js = _validate_id(js, "journal_spec")
        if type(auto_heal) is not int or auto_heal < 0:
            raise McpToolError("ERR_INVALID_ARGUMENT", "auto_heal must be a non-negative integer")
        if jid_in:
            jid = _validate_id(jid_in, "job_id")
        else:
            raw_title = str(config.get("title") if isinstance(config, dict) else "") or "plot"
            slug = re.sub(r"[^A-Za-z0-9]+", "-", raw_title).strip("-")[:24] or "plot"
            jid = f"plot-{slug}-{uuid.uuid4().hex[:8]}"
        params["job_id"] = jid

        job_dir = plots_root / jid
        if _is_symlink_or_junction(job_dir):
            raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"plot job {jid!r} is a symlink or junction")
        try:
            job_dir.resolve().relative_to(plots_root.resolve())
        except ValueError as exc:
            raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"plot job {jid!r} escapes plots root") from exc

        try:
            job_dir.mkdir(parents=False, exist_ok=False)
        except FileExistsError:
            raise McpToolError("ERR_JOB_EXISTS", f"plot job {jid!r} already exists; use a new job_id or omit it") from None

        try:
            sanitized_cfg = _sanitize_plot_config(config, job_dir=job_dir)
            cfg_path = job_dir / "task_config.json"
            cfg_path.write_text(json.dumps(sanitized_cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise

        cli_args = ["run", str(cfg_path), "--auto-heal", str(auto_heal)]
        if js:
            cli_args.extend(["--journal-spec", js])
        if skip_origin:
            cli_args.append("--skip-origin")

        if skip_origin:
            payload = _run_cli(cli_args)
        else:
            with _native_lock(ws_root):
                payload = _run_cli(cli_args, use_persistent_worker=True)

        status = str(payload.get("status") or "error")
        opju_abs = _resolve_opju_from_run_payload(job_dir, payload)
        ws_real = ws_root.resolve()
        opju_rel = opju_abs.relative_to(ws_real).as_posix() if opju_abs is not None else None
        primary_prev, previews_rel = _extract_primary_plot_preview(job_dir, payload)

        # Normalize preview_rel list to workspace-relative paths
        previews_ws_rel = []
        job_rel_prefix = job_dir.resolve().relative_to(ws_real).as_posix()
        for rel in previews_rel:
            previews_ws_rel.append(f"{job_rel_prefix}/{rel}")

        img_ok = bool(include_preview and primary_prev is not None and primary_prev.is_file())
        manifest_rec = {
            "schema_version": 1,
            "plot_job_id": jid,
            "status": status,
            "execution_mode": payload.get("execution_mode"),
            "mode": payload.get("mode"),
            "opju_rel": opju_rel,
            "previews_rel": previews_ws_rel,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        (job_dir / "plot_manifest.json").write_text(json.dumps(manifest_rec, indent=2, ensure_ascii=False), encoding="utf-8")

        payload["plot_job_id"] = jid
        payload["opju_rel"] = opju_rel
        payload["previews_rel"] = previews_ws_rel
        payload["image_included"] = img_ok

        vr_obj = payload.get("visual_report")
        if not isinstance(vr_obj, dict) and isinstance(payload.get("quality_audit"), dict):
            vr_obj = payload["quality_audit"].get("visual_report")
        raw_digest = vr_obj.get("spatial_digest") if isinstance(vr_obj, dict) else None
        if isinstance(raw_digest, list):
            digest_text = "\n".join(str(line) for line in raw_digest if str(line).strip()).strip()
        elif isinstance(raw_digest, str):
            digest_text = raw_digest.strip()
        else:
            digest_text = ""
        if digest_text:
            payload["spatial_digest"] = digest_text[:1200]

        clean_payload = _relativize_payload_paths(payload, ws_root=ws_root, input_roots=roots)
        ok = status in ("success", "ok")
        summary = {
            "status": status,
            "error_code": payload.get("error_code"),
            "plot_job_id": jid,
            "execution_mode": payload.get("execution_mode"),
            "opju_rel": opju_rel,
            "image_included": img_ok,
            "has_spatial_digest": bool(clean_payload.get("spatial_digest")),
            "cli_exit_code": payload.get("cli_exit_code"),
        }
        _record_call("render_plot", params, summary, time.time() - t0)
        content: List[Any] = [TextContent(type="text", text=json.dumps(clean_payload, ensure_ascii=False))]
        clean_digest = str(clean_payload.get("spatial_digest") or "").strip()
        if clean_digest:
            content.append(TextContent(type="text", text=f"Spatial Digest:\n{clean_digest}"))
        if img_ok and primary_prev is not None:
            content.append(Image(path=str(primary_prev)).to_image_content())
        return CallToolResult(content=content, is_error=not ok)
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="render_plot", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="render_plot", params=params, t0=t0)


# ---------------------------------------------------------------------------
# Interactive .opju edit-workspace tools (5)
# ---------------------------------------------------------------------------


@server.tool(
    name="inspect_project",
    description=(
        "Copy-first inspect an Origin .opju/.opj project (`project_path` relative to an authorized input root, OR "
        "`plot_job_id` from a prior render_plot run) into an edit workspace, or re-read an existing `workspace_id`. "
        "Returns revision ids, graph pages, curves (`objects`), layer legends (`legends`), layer X/Y axes and titles "
        "(`axes`), data bindings, editable flags with rejection reasons, and preview references. Never edits the source."
    ),
)
def inspect_project(project_path: str = "", workspace_id: str = "", plot_job_id: str = "") -> CallToolResult:
    t0 = time.time()
    pp = str(project_path or "").strip()
    wid_in = str(workspace_id or "").strip()
    pjid = str(plot_job_id or "").strip()
    params = {"project_path": pp, "workspace_id": wid_in, "plot_job_id": pjid}
    try:
        ws_root = _workspace_root()
        if pp and pjid:
            raise McpToolError("ERR_INVALID_ARGUMENT", "provide either project_path or plot_job_id, not both")
        if not pp and not pjid and not wid_in:
            raise McpToolError(
                "ERR_INVALID_ARGUMENT",
                "provide project_path (relative to input root), plot_job_id (from render_plot), or an existing workspace_id",
            )

        if pp or pjid:
            if pjid:
                pjid = _validate_id(pjid, "plot_job_id")
                plots_root = _plots_root(ws_root)
                job_dir = plots_root / pjid
                mpath = job_dir / "plot_manifest.json"
                if not mpath.is_file():
                    raise McpToolError("ERR_JOB_NOT_FOUND", f"plot job {pjid!r} not found")
                try:
                    pmeta = json.loads(mpath.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise McpToolError("ERR_JOB_CORRUPT", f"cannot read plot_manifest.json: {exc}") from exc
                opju_rel = str(pmeta.get("opju_rel") or "").strip()
                if not opju_rel:
                    raise McpToolError("ERR_NO_OPJU_OUTPUT", f"plot job {pjid!r} produced no .opju file (was skip_origin=True?)")
                cand = (ws_root / opju_rel).resolve()
                _assert_no_symlink_components(ws_root / opju_rel, "plot job opju")
                if not _verify_real_under_root(cand, job_dir.resolve()):
                    raise McpToolError(
                        "ERR_PATH_OUTSIDE_ROOT",
                        f"plot_manifest opju_rel escapes plot job directory {pjid!r}",
                    )
                src = _assert_under_input_roots(str(cand))
                default_stem = pjid
            else:
                src = _resolve_input_project(pp)
                default_stem = Path(pp).stem

            if wid_in:
                wid = _validate_id(wid_in, "workspace_id")
            else:
                slug = re.sub(r"[^A-Za-z0-9]+", "-", default_stem).strip("-")[:24] or "project"
                wid = f"{slug}-{hashlib.sha256(str(src).encode('utf-8')).hexdigest()[:8]}"
            ws_dir = _workspace_dir(wid, ws_root)
            # Only acquire global native lock when r0 may not yet exist
            has_committed_r0 = False
            if (ws_dir / "workspace.json").is_file():
                try:
                    wm = json.loads((ws_dir / "workspace.json").read_text(encoding="utf-8"))
                    cur = wm.get("current_revision")
                    has_committed_r0 = bool(cur and cur in (wm.get("revisions") or {}))
                except (OSError, ValueError):
                    has_committed_r0 = False
            if has_committed_r0:
                payload = _run_cli(["inspect-project", str(src), "--workspace", str(ws_dir), "--workspace-id", wid])
            else:
                with _native_lock(ws_root):
                    payload = _run_cli(["inspect-project", str(src), "--workspace", str(ws_dir), "--workspace-id", wid], use_persistent_worker=True)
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
            cur = ws_meta.get("current_revision")
            has_committed = bool(cur and cur in (ws_meta.get("revisions") or {}))
            if has_committed:
                payload = _run_cli(["inspect-project", str(verified_src), "--workspace", str(ws_dir), "--workspace-id", wid])
            else:
                with _native_lock(ws_root):
                    payload = _run_cli(["inspect-project", str(verified_src), "--workspace", str(ws_dir), "--workspace-id", wid], use_persistent_worker=True)

        params["workspace_id"] = wid
        return _tool_result(payload, tool="inspect_project", params=params, t0=t0, relativize_roots=_safe_relativize_roots())
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="inspect_project", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="inspect_project", params=params, t0=t0)


@server.tool(
    name="preview_graph",
    description=(
        "Return the stored full-page thumbnail of one graph page of a workspace revision, together with its "
        "workspace-relative preview path. Runs lock-free over stored revision assets (never hits ERR_MCP_BUSY) "
        "and attaches an MCP image block."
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
        payload = _run_cli(
            ["preview-graph", "--workspace", str(ws_dir), "--revision", rev, "--page", pref]
        )
        if payload.get("status") != "success":
            return _tool_result(payload, tool="preview_graph", params=params, t0=t0, relativize_roots=_safe_relativize_roots())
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
        rel_roots = _safe_relativize_roots()
        clean_payload = (
            _relativize_payload_paths(payload, ws_root=rel_roots[0], input_roots=rel_roots[1])
            if rel_roots is not None
            else _sanitize(payload)
        )
        content: List[Any] = [TextContent(type="text", text=json.dumps(clean_payload, ensure_ascii=False))]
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
        "ref and return a bound plan without launching Origin or holding the native lock. Writes no project file. "
        "Each item in `changes` MUST contain ALL THREE keys: `property`, `expected` (current value from "
        "inspect_project or previous apply_edit/undo_edit `current_refs`), and `value` (desired new value). "
        "Supported direct properties: line_color (#RRGGBB, not #000000), line_width_pt (0.25..20), "
        "line_style (solid|dash|dot|dash_dot), symbol_color (#RRGGBB), symbol_size_pt (1..48); "
        "position_preset (top_right|top_left|bottom_right|bottom_left), anchor_page_pct ([x_pct, y_pct]), "
        "font_size_pt (4..72) on -legend; limits ([lo, hi]), title_text, title_font_size_pt (4..72) on -axis-x/-axis-y. "
        "Alternatively pass copy_from={source_ref, [source_workspace_id], [source_revision], [properties]}."
    ),
)
def plan_edit(
    workspace_id: str,
    base_revision: str,
    target_ref: str,
    changes: Optional[List[ChangeItem]] = None,
    copy_from: Optional[CopyFromSpec] = None,
) -> CallToolResult:
    t0 = time.time()
    changes_raw: Any = None
    if changes is not None:
        changes_raw = [c.model_dump() if isinstance(c, BaseModel) else c for c in changes]
    cf_raw: Any = None
    if copy_from is not None:
        cf_raw = copy_from.model_dump(exclude_unset=True) if isinstance(copy_from, BaseModel) else copy_from

    params = {
        "workspace_id": workspace_id,
        "base_revision": base_revision,
        "target_ref": target_ref,
        "changes": changes_raw,
        "copy_from": cf_raw,
    }
    try:
        ws_root = _workspace_root()
        wid = _validate_id(workspace_id, "workspace_id")
        rev = _validate_rev(base_revision, "base_revision")
        tref = str(target_ref or "").strip()
        if not tref:
            raise McpToolError("ERR_INVALID_ARGUMENT", "target_ref must be an object ref from inspect_project")
        if changes_raw is not None and cf_raw is not None:
            raise McpToolError("ERR_CONFLICTING_CHANGES", "provide either 'changes' or 'copy_from', not both")
        if changes_raw is None and cf_raw is None:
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
        if changes_raw is not None:
            if not isinstance(changes_raw, list) or not changes_raw:
                raise McpToolError("ERR_INVALID_CHANGES", "changes must be a non-empty array of {property, expected, value}")
            allowed_ch = {"property", "expected", "value"}
            for idx, item in enumerate(changes_raw):
                if not isinstance(item, dict):
                    raise McpToolError("ERR_INVALID_CHANGES", f"changes[{idx}] must be an object")
                unknown_ch = sorted(set(item.keys()) - allowed_ch)
                if unknown_ch:
                    raise McpToolError("ERR_UNKNOWN_FIELD", f"unknown field(s) in changes[{idx}]: {', '.join(unknown_ch)}")
            try:
                changes_json = json.dumps(changes_raw, ensure_ascii=False)
            except (TypeError, ValueError) as exc:
                raise McpToolError("ERR_INVALID_CHANGES", f"changes is not JSON-serialisable: {exc}") from exc
            if len(changes_json.encode("utf-8")) > _MAX_CHANGES_BYTES:
                raise McpToolError("ERR_INVALID_CHANGES", "changes payload is too large")
            cli_args.extend(["--changes", changes_json])
        else:
            if not isinstance(cf_raw, dict):
                raise McpToolError("ERR_INVALID_CHANGES", "copy_from must be an object with source_ref")
            allowed_cf = {"source_ref", "source_workspace_id", "source_revision", "properties"}
            unknown_cf = sorted(set(cf_raw.keys()) - allowed_cf)
            if unknown_cf:
                raise McpToolError("ERR_UNKNOWN_FIELD", f"unknown field(s) in copy_from: {', '.join(unknown_cf)}")
            src_ref = str(cf_raw.get("source_ref") or "").strip()
            if not src_ref:
                raise McpToolError("ERR_INVALID_ARGUMENT", "copy_from.source_ref must be an object ref from inspect_project")
            cli_args.extend(["--copy-from-ref", src_ref])
            if cf_raw.get("source_workspace_id") is not None:
                sw_raw = str(cf_raw.get("source_workspace_id") or "").strip()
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
            if cf_raw.get("source_revision") is not None:
                srev = _validate_rev(cf_raw.get("source_revision"), "source_revision")
                cli_args.extend(["--copy-from-revision", srev])
            if cf_raw.get("properties") is not None:
                cp_props = cf_raw.get("properties")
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

        payload = _run_cli(cli_args)
        return _tool_result(payload, tool="plan_edit", params=params, t0=t0, relativize_roots=_safe_relativize_roots())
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
        "reopen/audit results, the new revision id, and `current_refs` for the next edit without re-calling inspect_project."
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
                ["apply-edit", "--workspace", str(ws_dir), "--plan-id", pid, "--request-id", rid],
                use_persistent_worker=True,
            )
        if payload.get("status") == "success":
            cur_rev = str(payload.get("current_revision") or payload.get("revision") or "").strip()
            if cur_rev:
                crefs = _build_compact_current_refs(ws_dir, cur_rev)
                if crefs is not None:
                    payload["current_refs"] = crefs
        return _tool_result(payload, tool="apply_edit", params=params, t0=t0, relativize_roots=_safe_relativize_roots())
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="apply_edit", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="apply_edit", params=params, t0=t0)


@server.tool(
    name="undo_edit",
    description=(
        "Switch the workspace current revision back to the verified parent of expect_current_revision, keeping every "
        "revision file. Returns updated `current_refs` so subsequent edits can chain immediately without re-inspecting. "
        "Repeated calls with the same request_id replay the original undo and never step back twice."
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
                ["undo-edit", "--workspace", str(ws_dir), "--expect-current", rev, "--request-id", rid],
                use_persistent_worker=True,
            )
        if payload.get("status") == "success":
            cur_rev = str(payload.get("current_revision") or payload.get("revision") or "").strip()
            if cur_rev:
                crefs = _build_compact_current_refs(ws_dir, cur_rev)
                if crefs is not None:
                    payload["current_refs"] = crefs
        return _tool_result(payload, tool="undo_edit", params=params, t0=t0, relativize_roots=_safe_relativize_roots())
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
