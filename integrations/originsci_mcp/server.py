#!/usr/bin/env python3
"""OriginSci MCP adapter (optional standalone component, v0.4.0).

Exposes 18 loopback tools over MCP stdio/streamable-http by invoking the existing OriginSci CLI
(`skills/origin-sci-pipeline/scripts/run_pipeline.py`) via a lazily spawned persistent
Origin worker (default ON, auto-restarts on fault, stderr logged to `_mcp_logs/worker.log`)
or short-lived child processes. The adapter never touches OriginPro COM directly.

Tools (18):
  Plotting, batch, compose & auditing (13):
    list_plot_catalog, inspect_data, propose_plot, scaffold_plot_config,
    validate_plot_config, render_plot, render_batch, extract_style,
    audit_opju, audit_paper, export_ppt, export_compose, sync_layout
  Interactive .opju editing (5):
    inspect_project, preview_graph, plan_edit, apply_edit, undo_edit

Environment:
  ORIGINSCI_MCP_INPUT_ROOT      one or more ';'-separated authorized input directories (read-only inputs)
  ORIGINSCI_MCP_WORKSPACE_ROOT  directory that owns all plot jobs, extracted styles & edit workspaces
  ORIGINSCI_PYTHON              interpreter that has originpro/OriginPro COM (falls back to mcp_env.json)
  ORIGINSCI_MCP_LOCK_WAIT_S     optional seconds to wait for the single native-operation lock (default 0 = fail busy)
  ORIGINSCI_MCP_PERSISTENT_WORKER  "1" (default) to lazily reuse one Origin worker; "0" to force short-lived child
"""
from __future__ import annotations

import atexit
import contextlib
import copy
import hashlib
import hmac
import json
import os
import re
import shutil
import stat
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

try:
    from . import env_config as _env_cfg
except ImportError:
    if str(Path(__file__).resolve().parent) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    import env_config as _env_cfg  # type: ignore[no-redef]

SERVER_NAME = "originsci"
SERVER_VERSION = "0.4.0"
HERE = Path(__file__).resolve().parent
REPO_ROOT = _env_cfg.resolve_repo_root(Path(__file__))
RUN_PIPELINE = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts" / "run_pipeline.py"
PRESET_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "presets"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_JOURNAL_SPEC_RAW_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_JOURNAL_SPEC_UNSAFE_RE = re.compile(r"(?:\.\.|[\\;|`$<>]|^[A-Za-z]:|:(?! ))")
_JOURNAL_SPEC_IEEE_CVF_RE = re.compile(r"ieee/cvf", re.I)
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
    "_mcp_staged_sha256s",
    "_mcp_verified_json_cache",
    "_data_file_hydrated_key",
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
_DATA_FILE_HYDRATE_KEYS: FrozenSet[str] = frozenset({
    "matrix_x", "matrix_y", "matrix_z", "matrix_c",
    "x_grid", "y_grid", "z_grid", "color_matrix", "slice_labels",
    "top_series", "right_series", "series", "groups", "points",
    "categories", "before", "after", "x_before", "x_after", "values", "deltas",
    "x", "y", "y_obs", "y_pred", "residuals", "bands",
    "left_series", "right_y_series", "left_y", "right_y", "inset", "insets", "panels", "layers",
    "stacks", "models", "matrix", "row_labels", "col_labels", "x_labels", "y_labels",
    "curves", "curves_left", "curves_right",
    "size", "sizes", "color_value", "c", "labels", "label_offsets", "pareto_frontier", "items",
    "y_fit", "y_lo", "y_hi", "y_low", "y_high", "y_err", "x_err", "z", "z_matrix", "guides",
    "vectors", "u", "v", "genes", "log2fc", "fdr", "p_values", "pvalue", "pvalues",
    "pathways", "steps", "step_labels", "integrals", "tracks", "horizons", "risk_times",
    "x_breaks", "y_breaks", "component_labels", "side_panel",
})
_ALLOWED_PROJECT_EXTS: FrozenSet[str] = frozenset({".opju", ".opj"})
_ALLOWED_STYLE_SOURCE_EXTS: FrozenSet[str] = frozenset({".otpu", ".otp", ".oth", ".pal", ".opu", ".opju", ".opj"})
_OFFLINE_STYLE_SOURCE_EXTS: FrozenSet[str] = frozenset({".pal", ".opu"})
_PERSISTENT_WORKER_CMDS: FrozenSet[str] = frozenset({
    "run",
    "run-batch",
    "inspect-project",
    "apply-edit",
    "undo-edit",
    "audit-opju",
    "extract-style",
    "export-ppt",
    "export-compose",
    "sync-layout",
})
_PERSISTENT_RETRY_READONLY_CMDS: FrozenSet[str] = frozenset({"inspect-project", "audit-opju"})
_STATIC_CACHEABLE_CMDS: FrozenSet[str] = frozenset({"list-modes", "init-template"})
_STATIC_CLI_CACHE: Dict[Tuple[str, ...], Dict[str, Any]] = {}
_STATIC_CACHE_LOCK = threading.Lock()
_MAX_BATCH_CONFIGS = 16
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
            "fill_color, border_color, border_width_pt, position_preset, anchor_page_pct, font_size_pt, "
            "limits, title_text, title_font_size_pt)."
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
    if "ORIGINSCI_MCP_INPUT_ROOT" in os.environ:
        raw = os.environ.get("ORIGINSCI_MCP_INPUT_ROOT", "").strip()
        parts = [p.strip() for p in re.split(r"[;]", raw) if p.strip()]
    else:
        saved = _env_cfg.load_saved_env_config()
        saved_roots = saved.get("input_roots")
        parts = [str(p).strip() for p in saved_roots if str(p).strip()] if isinstance(saved_roots, list) else []
    if not parts:
        raise McpToolError(
            "ERR_MCP_NOT_CONFIGURED",
            "ORIGINSCI_MCP_INPUT_ROOT is not set; run 'originsci-mcp init --input-root <data_dir> --workspace-root <ws_dir> --save-env' or set ORIGINSCI_MCP_INPUT_ROOT",
        )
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
    if "ORIGINSCI_MCP_WORKSPACE_ROOT" in os.environ:
        raw = os.environ.get("ORIGINSCI_MCP_WORKSPACE_ROOT", "").strip()
    else:
        saved = _env_cfg.load_saved_env_config()
        raw = str(saved.get("workspace_root") or "").strip()
    if not raw:
        raise McpToolError(
            "ERR_MCP_NOT_CONFIGURED",
            "ORIGINSCI_MCP_WORKSPACE_ROOT is not set; run 'originsci-mcp init --input-root <data_dir> --workspace-root <ws_dir> --save-env' or set ORIGINSCI_MCP_WORKSPACE_ROOT",
        )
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


def _styles_root(ws_root: Path) -> Path:
    _assert_no_symlink_components(ws_root, "workspace root")
    p = ws_root / "_styles"
    if _is_symlink_or_junction(p):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "_styles directory is a symlink or junction")
    p.mkdir(parents=True, exist_ok=True)
    try:
        p.resolve().relative_to(ws_root.resolve())
    except ValueError as exc:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "_styles escapes the workspace root") from exc
    return p


def _exports_root(ws_root: Path) -> Path:
    _assert_no_symlink_components(ws_root, "workspace root")
    p = ws_root / "_exports"
    if _is_symlink_or_junction(p):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "_exports directory is a symlink or junction")
    p.mkdir(parents=True, exist_ok=True)
    try:
        p.resolve().relative_to(ws_root.resolve())
    except ValueError as exc:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "_exports escapes the workspace root") from exc
    return p


def _validate_id(raw: Any, label: str, *, allow_trailing_dot: bool = False) -> str:
    s = raw.strip() if isinstance(raw, str) else ""
    if not isinstance(raw, str) or not _ID_RE.fullmatch(s) or (not allow_trailing_dot and s.endswith(".")):
        suffix = "" if allow_trailing_dot else " without trailing '.'"
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} must be 1..64 chars of [A-Za-z0-9._-]{suffix}")
    return s


def _validate_journal_spec(raw: Any, label: str = "journal_spec") -> str:
    if not isinstance(raw, str) or _JOURNAL_SPEC_RAW_CTRL_RE.search(raw):
        raise McpToolError(
            "ERR_INVALID_ARGUMENT",
            f"{label} must be a 1..128 char journal name, alias, built-in preset, publisher:<id>, or sf_* spec ID without path or control characters",
        )
    s = raw.strip()
    if not s or len(s) > 128:
        raise McpToolError(
            "ERR_INVALID_ARGUMENT",
            f"{label} must be a 1..128 char journal name, alias, built-in preset, publisher:<id>, or sf_* spec ID without path or control characters",
        )
    if s.lower().startswith("publisher:"):
        rest = s[10:]
        if not rest or rest != rest.lstrip() or _JOURNAL_SPEC_UNSAFE_RE.search(rest) or "/" in rest:
            raise McpToolError(
                "ERR_INVALID_ARGUMENT",
                f"{label} must be a 1..128 char journal name, alias, built-in preset, publisher:<id>, or sf_* spec ID without path or control characters",
            )
        return s
    if (
        _JOURNAL_SPEC_UNSAFE_RE.search(s)
        or ("/" in s and "/" in _JOURNAL_SPEC_IEEE_CVF_RE.sub("", s))
    ):
        raise McpToolError(
            "ERR_INVALID_ARGUMENT",
            f"{label} must be a 1..128 char journal name, alias, built-in preset, publisher:<id>, or sf_* spec ID without path or control characters",
        )
    return s


def _validate_optional_journal_spec(raw: Any, label: str = "journal_spec") -> str:
    if raw is None or raw == "":
        return ""
    if isinstance(raw, str) and not _JOURNAL_SPEC_RAW_CTRL_RE.search(raw) and raw.strip() == "":
        return ""
    return _validate_journal_spec(raw, label)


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


def _normalize_safe_rel_segments(rel: str, *, label: str) -> Tuple[str, List[str]]:
    """Normalize a caller-supplied relative path: strip benign leading './' while forbidding '..', empty segments, and absolute paths."""
    s = str(rel or "").strip()
    if not s:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} must be a non-empty relative path under an authorized input root")
    if "\x00" in s:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "null byte in path")
    if os.path.isabs(s) or Path(s).drive or s.startswith(("/", "\\")):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "absolute paths are not accepted; pass a path relative to an authorized input root")
    norm = s.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    segs = norm.split("/")
    if not norm or any(seg in ("", ".", "..") for seg in segs):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", "path traversal segments are not allowed")
    return norm, segs


def _resolve_input_file(rel: str, *, allowed_exts: FrozenSet[str], label: str = "path") -> Path:
    norm, segs = _normalize_safe_rel_segments(rel, label=label)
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


def _resolve_input_target(rel: str, *, allowed_file_exts: FrozenSet[str], label: str = "target_path") -> Path:
    """Resolve a relative file OR directory strictly under authorized input roots (no symlinks/junctions)."""
    norm, segs = _normalize_safe_rel_segments(rel, label=label)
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
        if not _verify_real_under_root(real, root.resolve()):
            continue
        if real.is_dir():
            return real
        if real.is_file():
            if real.suffix.lower() not in allowed_file_exts:
                raise McpToolError("ERR_INVALID_ARGUMENT", f"unsupported file extension for {label}: {real.suffix}")
            return real
    raise McpToolError("ERR_SOURCE_NOT_FOUND", f"target not found under authorized input roots: {rel}")


def _resolve_workspace_style_json(rel: str, *, label: str) -> Optional[Path]:
    """Allow referencing extracted style JSONs stored under `ws_root/_styles/<style_id>/<file>.json`."""
    norm = str(rel or "").strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    segs = norm.split("/")
    if len(segs) != 3 or segs[0] != "_styles":
        return None
    if any(seg in ("", ".", "..") for seg in segs):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"{label} path traversal segments are not allowed")
    _validate_id(segs[1], "style_id")
    if Path(segs[2]).suffix.lower() != ".json":
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} must point to a .json file")
    ws_root = _workspace_root()
    sroot = _styles_root(ws_root)
    cand = sroot / segs[1] / segs[2]
    _assert_no_symlink_components(cand, label)
    try:
        real = cand.resolve(strict=True)
    except OSError as exc:
        raise McpToolError("ERR_SOURCE_NOT_FOUND", f"extracted style file not found: {rel}") from exc
    if not _verify_real_under_root(real, sroot.resolve()) or not real.is_file():
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"{label} escapes _styles root")
    return real


def _cli_python() -> str:
    raw = os.environ.get("ORIGINSCI_PYTHON") or os.environ.get("SCIORIGIN_PYTHON")
    if not raw:
        saved = _env_cfg.load_saved_env_config()
        saved_py = saved.get("originsci_python")
        if isinstance(saved_py, str) and saved_py.strip():
            raw = saved_py.strip()
    raw = raw or sys.executable
    p = os.path.expandvars(str(raw))
    if not Path(p).is_file():
        raise McpToolError("ERR_MCP_NOT_CONFIGURED", f"CLI python interpreter not found: {p}")
    return p


def _persistent_worker_enabled() -> bool:
    if "ORIGINSCI_MCP_PERSISTENT_WORKER" in os.environ:
        raw = str(os.environ.get("ORIGINSCI_MCP_PERSISTENT_WORKER", "")).strip().lower()
        return raw not in ("0", "false", "no", "off", "")
    saved = _env_cfg.load_saved_env_config()
    if "persistent_worker" in saved:
        return bool(saved["persistent_worker"])
    return True


_WORKER_LOG_MAX_BYTES = 1024 * 1024


class _PersistentCliWorker:
    """One lazily spawned bounded NDJSON CLI worker owning a shared Origin session with stderr log diagnostics."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._stderr_fh: Optional[Any] = None
        self._stderr_path: Optional[Path] = None
        self._allowed_roots_sig: Optional[str] = None
        self._lock = threading.Lock()

    def _close_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._allowed_roots_sig = None
        fh = self._stderr_fh
        self._stderr_fh = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.write(b'{"op":"shutdown"}\n')
                    proc.stdin.flush()
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=15.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass

    def _open_stderr_log_locked(self) -> Tuple[Any, Optional[Path]]:
        try:
            ws_root = _workspace_root()
            log_dir = ws_root / "_mcp_logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_p = log_dir / "worker.log"
            if log_p.is_file() and log_p.stat().st_size > _WORKER_LOG_MAX_BYTES:
                backup = log_dir / "worker.log.1"
                try:
                    os.replace(log_p, backup)
                except OSError:
                    pass
            fh = open(log_p, "ab")
            return fh, log_p
        except Exception:
            return subprocess.DEVNULL, None

    def _read_stderr_tail(self, log_p: Optional[Path], start_offset: int) -> str:
        if log_p is None or not log_p.is_file():
            return ""
        try:
            data = log_p.read_bytes()
            chunk = data[max(0, start_offset):][-1500:]
            txt = chunk.decode("utf-8", errors="replace").strip()
            if not txt:
                return ""
            roots_pair = _safe_relativize_roots()
            if roots_pair is not None:
                txt = _scrub_host_paths_in_text(txt, ws_root=roots_pair[0], input_roots=roots_pair[1])
            return txt
        except OSError:
            return ""

    def _ensure_locked(self) -> Tuple[subprocess.Popen[bytes], Optional[Path], int]:
        allowed_roots_env = os.pathsep.join(
            str(r.resolve()) for r in list(_input_roots()) + [_workspace_root().resolve()]
        )
        if self._proc is not None and self._proc.poll() is None and self._allowed_roots_sig == allowed_roots_env:
            offset = self._stderr_path.stat().st_size if (self._stderr_path and self._stderr_path.is_file()) else 0
            return self._proc, self._stderr_path, offset
        self._close_locked()
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["ORIGINSCI_MCP_CALL"] = "1"
        env["ORIGINSCI_MCP_WORKER_CHILD"] = "1"
        env["ORIGINSCI_MCP_ALLOWED_ROOTS"] = allowed_roots_env
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        stderr_target, log_p = self._open_stderr_log_locked()
        self._stderr_fh = stderr_target if stderr_target is not subprocess.DEVNULL else None
        self._stderr_path = log_p
        offset = log_p.stat().st_size if (log_p and log_p.is_file()) else 0
        self._proc = subprocess.Popen(
            [_cli_python(), "-B", str(RUN_PIPELINE), "mcp-worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr_target,
            cwd=str(REPO_ROOT),
            env=env,
        )
        self._allowed_roots_sig = allowed_roots_env
        return self._proc, log_p, offset

    def request(self, args: List[str], *, timeout_s: float = 900.0) -> Dict[str, Any]:
        import queue

        with self._lock:
            log_p: Optional[Path] = None
            offset = 0
            try:
                proc, log_p, offset = self._ensure_locked()
                request_id = uuid.uuid4().hex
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
                    raise TimeoutError(f"persistent worker timed out after {timeout_s}s")
                if not raw:
                    raise RuntimeError("persistent worker exited unexpectedly")
                obj = json.loads(raw.decode("utf-8"))
                if not isinstance(obj, dict) or obj.get("id") != request_id or not isinstance(obj.get("result"), dict):
                    raise ValueError("persistent worker protocol error")
                out = dict(obj["result"])
                if "cli_exit_code" in obj and "cli_exit_code" not in out:
                    out["cli_exit_code"] = obj["cli_exit_code"]
                return out
            except Exception as exc:
                self._close_locked()
                tail = self._read_stderr_tail(log_p, offset)
                detail = str(exc)[:240]
                if tail:
                    detail = f"{detail} | worker stderr: {tail[-400:]}"
                return {"status": "error", "error_code": "ERR_MCP_WORKER", "detail": detail}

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


def _run_cli(
    args: List[str],
    *,
    timeout_s: float = 900.0,
    use_persistent_worker: bool = False,
    stdin_text: Optional[str] = None,
) -> Dict[str, Any]:
    cache_key: Optional[Tuple[str, ...]] = None
    if (
        stdin_text is None
        and not use_persistent_worker
        and args
        and str(args[0]) in _STATIC_CACHEABLE_CMDS
    ):
        cache_key = (SERVER_VERSION, str(RUN_PIPELINE), *(str(a) for a in args))
        with _STATIC_CACHE_LOCK:
            hit = _STATIC_CLI_CACHE.get(cache_key)
        if hit is not None:
            return copy.deepcopy(hit)
    if (
        stdin_text is None
        and use_persistent_worker
        and _persistent_worker_enabled()
        and os.environ.get("ORIGINSCI_MCP_WORKER_CHILD") != "1"
        and args
        and args[0] in _PERSISTENT_WORKER_CMDS
    ):
        res = _PERSISTENT_WORKER.request([str(a) for a in args], timeout_s=timeout_s)
        if res.get("error_code") != "ERR_MCP_WORKER" or args[0] not in _PERSISTENT_RETRY_READONLY_CMDS:
            return res
        _log(f"persistent worker failed for read-only cmd {args[0]}; falling back to short-lived subprocess")
    cmd = [_cli_python(), "-B", str(RUN_PIPELINE)] + [str(a) for a in args]
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["ORIGINSCI_MCP_CALL"] = "1"
    env["ORIGINSCI_MCP_ALLOWED_ROOTS"] = os.pathsep.join(
        str(r.resolve()) for r in list(_input_roots()) + [_workspace_root().resolve()]
    )
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        proc = subprocess.run(
            cmd,
            input=(stdin_text.encode("utf-8") if stdin_text is not None else None),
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
    if cache_key is not None and proc.returncode == 0 and payload.get("status") != "error":
        with _STATIC_CACHE_LOCK:
            _STATIC_CLI_CACHE[cache_key] = copy.deepcopy(payload)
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
    ok = status in ("success", "ok", "valid", "review")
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
                    "fill_color": pl.get("fill_color"),
                    "border_color": pl.get("border_color"),
                    "border_width_pt": pl.get("border_width_pt"),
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
    norm, segs = _normalize_safe_rel_segments(raw, label=label)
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
    return _resolve_input_file(norm, allowed_exts=allowed_exts, label=label)


def _read_verified_input_bytes(
    resolved: Path,
    *,
    allowed_roots: Tuple[Path, ...],
    label: str,
    max_bytes: int = _MAX_CONFIG_BYTES,
) -> bytes:
    """Open an authorized input file via `O_NOFOLLOW`, verify the live handle stays inside `allowed_roots`, and read bounded bytes."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(resolved), flags)
    except OSError as exc:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"cannot read {label}: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} must be a regular file")
        if allowed_roots:
            _verify_open_fd_under_roots(fd, allowed_roots, label)
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(max_bytes + 1)
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > max_bytes:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} exceeds maximum size ({max_bytes} bytes)")
    return raw


def _sanitize_style_json_dict(
    obj: Dict[str, Any],
    *,
    base_dir: Optional[Path],
    job_dir: Path,
    label: str,
    visited: FrozenSet[str],
    depth: int,
    pending_writes: Optional[List[Tuple[Path, str]]] = None,
    inline_json_assets: bool = False,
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
                    san_sub = _sanitize_style_or_paper_json_file(
                        sv,
                        base_dir=base_dir,
                        job_dir=job_dir,
                        label=f"{label}.{k}",
                        require_dict=True,
                        visited=visited,
                        depth=depth + 1,
                        pending_writes=pending_writes,
                        inline_json_assets=inline_json_assets,
                    )
                    out[k] = san_sub if isinstance(san_sub, dict) else str(san_sub)
                elif k in ("preset_file", "style_preset", "base_theme"):
                    raise McpToolError(
                        "ERR_INVALID_ARGUMENT",
                        f"{label}.{k} must be a built-in preset name or a relative .json object file",
                    )
                else:
                    out[k] = str(
                        _resolve_relative_to_base_inside_roots(
                            sv,
                            base_dir=base_dir,
                            allowed_exts=_ALLOWED_STYLE_SOURCE_EXTS,
                            label=f"{label}.{k}",
                        )
                        if base_dir is not None
                        else _resolve_input_file(sv, allowed_exts=_ALLOWED_STYLE_SOURCE_EXTS, label=f"{label}.{k}")
                    )
            elif k == "theme" and isinstance(val, dict):
                out[k] = _sanitize_style_json_dict(
                    val,
                    base_dir=base_dir,
                    job_dir=job_dir,
                    label=f"{label}.theme",
                    visited=visited,
                    depth=depth + 1,
                    pending_writes=pending_writes,
                    inline_json_assets=inline_json_assets,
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
                    pending_writes=pending_writes,
                    inline_json_assets=inline_json_assets,
                )
            elif isinstance(val, str) and val.strip():
                sv = val.strip()
                if _is_builtin_preset_name(sv):
                    out[k] = sv
                else:
                    san_ps_sub = _sanitize_style_or_paper_json_file(
                        sv,
                        base_dir=base_dir,
                        job_dir=job_dir,
                        label=f"{label}.paper_style",
                        require_dict=True,
                        visited=visited,
                        depth=depth + 1,
                        pending_writes=pending_writes,
                        inline_json_assets=inline_json_assets,
                    )
                    out[k] = san_ps_sub if isinstance(san_ps_sub, dict) else str(san_ps_sub)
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
                    pending_writes=pending_writes,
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
                pending_writes=pending_writes,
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
    pending_writes: Optional[List[Tuple[Path, str]]] = None,
    inline_json_assets: bool = False,
) -> Path | Dict[str, Any]:
    """Validate an authorized theme/paper_style JSON file recursively (UTF-8-SIG, cycle/depth bounded) and stage or inline it."""
    if depth >= _MAX_STYLE_JSON_DEPTH:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} exceeds maximum theme nesting depth ({_MAX_STYLE_JSON_DEPTH})")
    ws_style = _resolve_workspace_style_json(raw_ref, label=label)
    if ws_style is not None:
        resolved = ws_style
        allowed_r = (_workspace_root().resolve(),)
    else:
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
        allowed_r = tuple(_input_roots())
    norm_key = os.path.normcase(str(resolved))
    seen = visited or frozenset()
    if norm_key in seen:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} contains a cyclic JSON reference: {resolved.name}")
    raw_bytes = _read_verified_input_bytes(resolved, allowed_roots=allowed_r, label=label, max_bytes=_MAX_CONFIG_BYTES)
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
        pending_writes=pending_writes,
        inline_json_assets=inline_json_assets,
    )
    if inline_json_assets:
        return sanitized_obj
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("._-") or "style"
    staged = job_dir / f"{safe_stem}_sanitized_{uuid.uuid4().hex[:8]}.json"
    serialized = json.dumps(sanitized_obj, indent=2, ensure_ascii=False)
    if pending_writes is not None:
        pending_writes.append((staged, serialized))
    else:
        _write_file_exclusive_only(staged, serialized, allowed_root=job_dir.resolve())
    return staged


def _sanitize_data_json_file(
    raw_ref: str,
    *,
    base_dir: Optional[Path],
    job_dir: Path,
    label: str,
    visited: Optional[FrozenSet[str]] = None,
    depth: int = 0,
    pending_writes: Optional[List[Tuple[Path, str]]] = None,
    inline_json_assets: bool = False,
) -> Path | Dict[str, Any]:
    """Recursively validate & confine EVERY nested path and forbidden key inside a `.json` `data_file`."""
    if depth >= _MAX_STYLE_JSON_DEPTH:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} exceeds maximum JSON nesting depth ({_MAX_STYLE_JSON_DEPTH})")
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
    raw_bytes = _read_verified_input_bytes(
        resolved,
        allowed_roots=tuple(_input_roots()),
        label=label,
        max_bytes=_MAX_CONFIG_BYTES,
    )
    try:
        obj = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} is not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise McpToolError("ERR_INVALID_ARGUMENT", f"{label} JSON root must be an object")
    sanitized_obj = _sanitize_plot_config_node(
        obj,
        job_dir=job_dir,
        parent_key="data_file",
        grandparent_key="",
        pending_writes=pending_writes,
        base_dir=resolved.parent,
        visited=seen | {norm_key},
        depth=depth + 1,
        inline_json_assets=inline_json_assets,
    )
    if inline_json_assets:
        return sanitized_obj
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("._-") or "data_file"
    staged = job_dir / f"{safe_stem}_sanitized_{uuid.uuid4().hex[:8]}.json"
    serialized = json.dumps(sanitized_obj, indent=2, ensure_ascii=False)
    if pending_writes is not None:
        pending_writes.append((staged, serialized))
    else:
        _write_file_exclusive_only(staged, serialized, allowed_root=job_dir.resolve())
    return staged


def _sanitize_plot_config_node(
    node: Any,
    *,
    job_dir: Path,
    parent_key: str = "",
    grandparent_key: str = "",
    pending_writes: Optional[List[Tuple[Path, str]]] = None,
    base_dir: Optional[Path] = None,
    visited: Optional[FrozenSet[str]] = None,
    depth: int = 0,
    inline_json_assets: bool = False,
) -> Any:
    def _resolve_asset(raw_s: str, lbl: str) -> Path:
        if base_dir is not None:
            return _resolve_relative_to_base_inside_roots(
                raw_s,
                base_dir=base_dir,
                allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS,
                label=lbl,
            )
        return _resolve_input_file(raw_s, allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS, label=lbl)

    if isinstance(node, dict):
        out: Dict[str, Any] = {}
        hydrated_from_data_file: Optional[Dict[str, Any]] = None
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
                        san_s = _sanitize_style_or_paper_json_file(
                            sv,
                            base_dir=base_dir,
                            job_dir=job_dir,
                            label=k,
                            require_dict=True,
                            visited=visited,
                            depth=depth,
                            pending_writes=pending_writes,
                            inline_json_assets=inline_json_assets,
                        )
                        if isinstance(san_s, dict):
                            if k == "theme_file":
                                out.setdefault("style_preset", san_s)
                            else:
                                out[k] = san_s
                        else:
                            out[k] = str(san_s)
                    elif k in ("preset_file", "style_preset", "base_theme"):
                        raise McpToolError(
                            "ERR_INVALID_ARGUMENT",
                            f"config.{k} must be a built-in preset name or a relative .json object file",
                        )
                    else:
                        out[k] = str(
                            _resolve_relative_to_base_inside_roots(
                                sv,
                                base_dir=base_dir,
                                allowed_exts=_ALLOWED_STYLE_SOURCE_EXTS,
                                label=k,
                            )
                            if base_dir is not None
                            else _resolve_input_file(sv, allowed_exts=_ALLOWED_STYLE_SOURCE_EXTS, label=k)
                        )
                elif val is None:
                    out[k] = None
                else:
                    raise McpToolError("ERR_INVALID_ARGUMENT", f"config.{k} must be a preset name or relative path")
                continue

            if k == "paper_style":
                if isinstance(val, dict):
                    out[k] = _sanitize_plot_config_node(
                        val,
                        job_dir=job_dir,
                        parent_key=k,
                        grandparent_key=parent_key,
                        pending_writes=pending_writes,
                        base_dir=base_dir,
                        visited=visited,
                        depth=depth,
                        inline_json_assets=inline_json_assets,
                    )
                elif isinstance(val, str) and val.strip():
                    sv = val.strip()
                    if _is_builtin_preset_name(sv):
                        out[k] = sv
                    else:
                        san_ps = _sanitize_style_or_paper_json_file(
                            sv,
                            base_dir=base_dir,
                            job_dir=job_dir,
                            label="paper_style",
                            require_dict=True,
                            visited=visited,
                            depth=depth,
                            pending_writes=pending_writes,
                            inline_json_assets=inline_json_assets,
                        )
                        out[k] = san_ps if isinstance(san_ps, dict) else str(san_ps)
                elif val is None:
                    out[k] = None
                else:
                    raise McpToolError("ERR_INVALID_ARGUMENT", "config.paper_style must be a relative .json path, dict, or null")
                continue

            if k in ("template", "theme"):
                if isinstance(val, dict):
                    out[k] = _sanitize_plot_config_node(
                        val,
                        job_dir=job_dir,
                        parent_key=k,
                        grandparent_key=parent_key,
                        pending_writes=pending_writes,
                        base_dir=base_dir,
                        visited=visited,
                        depth=depth,
                        inline_json_assets=inline_json_assets,
                    )
                elif isinstance(val, str) and val.strip():
                    sv = val.strip()
                    if k == "theme" and _is_builtin_preset_name(sv):
                        out[k] = sv
                    elif k == "theme" and Path(sv.replace("\\", "/")).suffix.lower() == ".json":
                        san_t = _sanitize_style_or_paper_json_file(
                            sv,
                            base_dir=base_dir,
                            job_dir=job_dir,
                            label="theme",
                            require_dict=True,
                            visited=visited,
                            depth=depth,
                            pending_writes=pending_writes,
                            inline_json_assets=inline_json_assets,
                        )
                        out[k] = san_t if isinstance(san_t, dict) else str(san_t)
                    elif k == "theme":
                        out[k] = str(
                            _resolve_relative_to_base_inside_roots(
                                sv,
                                base_dir=base_dir,
                                allowed_exts=_ALLOWED_STYLE_SOURCE_EXTS,
                                label=k,
                            )
                            if base_dir is not None
                            else _resolve_input_file(sv, allowed_exts=_ALLOWED_STYLE_SOURCE_EXTS, label=k)
                        )
                    else:
                        out[k] = str(_resolve_asset(sv, k))
                elif val is None:
                    out[k] = None
                else:
                    raise McpToolError("ERR_INVALID_ARGUMENT", f"config.{k} must be a relative path string, object, or null")
                continue

            if k == "data_file":
                if isinstance(val, str) and val.strip():
                    sv = val.strip()
                    if Path(sv.replace("\\", "/")).suffix.lower() == ".json":
                        san_df = _sanitize_data_json_file(
                            sv,
                            base_dir=base_dir,
                            job_dir=job_dir,
                            label="data_file",
                            visited=visited,
                            depth=depth,
                            pending_writes=pending_writes,
                            inline_json_assets=inline_json_assets,
                        )
                        if isinstance(san_df, dict):
                            hydrated_from_data_file = san_df
                        else:
                            out[k] = str(san_df)
                    else:
                        out[k] = str(_resolve_asset(sv, k))
                elif val is None:
                    out[k] = None
                else:
                    raise McpToolError("ERR_INVALID_ARGUMENT", "config.data_file must be a relative path string or null")
                continue

            if k in _CONFIG_SCALAR_PATH_KEYS:
                if isinstance(val, str) and val.strip():
                    out[k] = str(_resolve_asset(val, k))
                elif val is None:
                    out[k] = None
                else:
                    raise McpToolError("ERR_INVALID_ARGUMENT", f"config.{k} must be a relative path string or null")
                continue

            if k == "source" and (parent_key in ("data", "table") or grandparent_key == "data"):
                if isinstance(val, str) and val.strip():
                    out[k] = str(_resolve_asset(val, f"{parent_key}.{k}"))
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
                        resolved_items.append(str(_resolve_asset(item, f"{k}[{idx}]")))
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
                            mixed_items.append(str(_resolve_asset(sv, f"{k}[{idx}]")))
                        else:
                            mixed_items.append(
                                _sanitize_plot_config_node(
                                    item,
                                    job_dir=job_dir,
                                    parent_key=k,
                                    grandparent_key=parent_key,
                                    pending_writes=pending_writes,
                                    base_dir=base_dir,
                                    visited=visited,
                                    depth=depth,
                                    inline_json_assets=inline_json_assets,
                                )
                            )
                    out[k] = mixed_items
                else:
                    out[k] = _sanitize_plot_config_node(
                        val,
                        job_dir=job_dir,
                        parent_key=k,
                        grandparent_key=parent_key,
                        pending_writes=pending_writes,
                        base_dir=base_dir,
                        visited=visited,
                        depth=depth,
                        inline_json_assets=inline_json_assets,
                    )
                continue

            out[k] = _sanitize_plot_config_node(
                val,
                job_dir=job_dir,
                parent_key=k,
                grandparent_key=parent_key,
                pending_writes=pending_writes,
                base_dir=base_dir,
                visited=visited,
                depth=depth,
                inline_json_assets=inline_json_assets,
            )
        if hydrated_from_data_file is not None:
            for dk, dv in hydrated_from_data_file.items():
                if dk in _DATA_FILE_HYDRATE_KEYS and out.get(dk) is None:
                    out[dk] = dv
        return out
    if isinstance(node, list):
        return [
            _sanitize_plot_config_node(
                it,
                job_dir=job_dir,
                parent_key=parent_key,
                grandparent_key=grandparent_key,
                pending_writes=pending_writes,
                base_dir=base_dir,
                visited=visited,
                depth=depth,
                inline_json_assets=inline_json_assets,
            )
            for it in node
        ]
    return node


def _sanitize_plot_config(
    cfg: Any,
    *,
    job_dir: Path,
    pending_writes: Optional[List[Tuple[Path, str]]] = None,
    inline_json_assets: bool = False,
) -> Dict[str, Any]:
    if not isinstance(cfg, dict) or not cfg:
        raise McpToolError("ERR_INVALID_ARGUMENT", "config must be a non-empty JSON object")
    try:
        raw_bytes = len(json.dumps(cfg, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"config is not JSON-serialisable: {exc}") from exc
    if raw_bytes > _MAX_CONFIG_BYTES:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"config exceeds maximum size ({_MAX_CONFIG_BYTES} bytes)")
    sanitized = _sanitize_plot_config_node(
        cfg,
        job_dir=job_dir,
        pending_writes=pending_writes,
        inline_json_assets=inline_json_assets,
    )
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
    """Resolve delivered `.opju`/`.opj` strictly from an `origin_native` success payload (never directory globbing)."""
    if str(payload.get("execution_mode") or "").strip().lower() != "origin_native":
        return None
    if str(payload.get("status") or "").strip().lower() != "success":
        return None
    raw_opju = payload.get("opju")
    if not isinstance(raw_opju, str) or not raw_opju.strip():
        return None
    job_real = job_dir.resolve()
    cand = Path(raw_opju.strip())
    p = cand if cand.is_absolute() else (job_real / cand)
    try:
        if _is_symlink_or_junction(p):
            return None
        real = p.resolve(strict=True)
        if (
            _verify_real_under_root(real, job_real)
            and not _is_symlink_or_junction(real)
            and real.is_file()
            and real.suffix.lower() in _ALLOWED_PROJECT_EXTS
        ):
            return real
    except OSError:
        return None
    return None


def _verify_win_handle_under_roots(handle: int, allowed_roots: Tuple[Path, ...], label: str) -> None:
    """Verify an open Win32 kernel handle is NOT a reparse point and resolves strictly inside `allowed_roots`."""
    if not allowed_roots:
        return
    import ctypes
    from ctypes import wintypes

    k32 = _get_win32_k32()

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _FILETIME),
            ("ftLastAccessTime", _FILETIME),
            ("ftLastWriteTime", _FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    binfo = _BY_HANDLE_FILE_INFORMATION()
    if not k32.GetFileInformationByHandle(ctypes.c_void_p(handle), ctypes.byref(binfo)):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"cannot query kernel handle attributes for {label}")
    FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
    if int(binfo.dwFileAttributes) & FILE_ATTRIBUTE_REPARSE_POINT:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"{label} handle resolved to a forbidden symlink/junction")

    needed = int(k32.GetFinalPathNameByHandleW(ctypes.c_void_p(handle), None, 0, 0))
    if needed <= 0:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"cannot verify opened handle path for {label}")
    buf = ctypes.create_unicode_buffer(needed + 1)
    written = int(k32.GetFinalPathNameByHandleW(ctypes.c_void_p(handle), buf, needed + 1, 0))
    if written <= 0:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"cannot resolve opened handle path for {label}")
    raw_p = buf.value
    if raw_p.startswith("\\\\?\\UNC\\"):
        raw_p = "\\\\" + raw_p[8:]
    elif raw_p.startswith("\\\\?\\"):
        raw_p = raw_p[4:]
    final_p = Path(raw_p).resolve()
    if not any(_verify_real_under_root(final_p, r.resolve()) for r in allowed_roots):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"{label} opened handle escapes authorized directory")


@contextlib.contextmanager
def _pin_verified_parent_dir(parent_dir: Path, allowed_root: Path, label: str) -> Iterator[Optional[int]]:
    """Pin & verify every directory from `allowed_root` down to `parent_dir` against concurrent junction/symlink swap.
    - Windows: opens each directory in the chain with `FILE_LIST_DIRECTORY`, `FILE_SHARE_READ | FILE_SHARE_WRITE`
      (omitting `FILE_SHARE_DELETE` so no ancestor can be renamed/swapped), verifying non-reparse + final path inside `allowed_root`.
    - POSIX: walks step-by-step from `allowed_root` using `O_RDONLY | O_DIRECTORY | O_NOFOLLOW` and yields leaf `dir_fd`.
    """
    root_real = allowed_root.resolve()
    _assert_no_symlink_components(parent_dir, label)
    try:
        rel_parts = parent_dir.resolve().relative_to(root_real).parts
    except (OSError, ValueError) as exc:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"{label} parent escapes authorized root") from exc

    if os.name == "nt":
        import ctypes

        k32 = _get_win32_k32()
        invalid_h = ctypes.c_void_p(-1).value
        FILE_LIST_DIRECTORY = 0x0001
        FILE_SHARE_READ = 0x00000001
        FILE_SHARE_WRITE = 0x00000002
        OPEN_EXISTING = 3
        FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
        FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000

        handles: List[int] = []
        try:
            cur = root_real
            chain = [cur]
            for seg in rel_parts:
                cur = cur / seg
                chain.append(cur)
            for d_p in chain:
                h_d = k32.CreateFileW(
                    str(d_p),
                    FILE_LIST_DIRECTORY,
                    FILE_SHARE_READ | FILE_SHARE_WRITE,
                    None,
                    OPEN_EXISTING,
                    FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
                    None,
                )
                if h_d == invalid_h or not h_d:
                    raise McpToolError(
                        "ERR_PATH_OUTSIDE_ROOT",
                        f"cannot pin authorized parent directory for {label} (winerr={ctypes.get_last_error()})",
                    )
                handles.append(int(h_d))
                _verify_win_handle_under_roots(int(h_d), (root_real,), label)
            yield None
        finally:
            for h_d in reversed(handles):
                k32.CloseHandle(h_d)
        return

    open_dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        cur_fd = os.open(str(root_real), open_dir_flags)
    except OSError as exc:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"cannot pin authorized root for {label}: {exc}") from exc
    try:
        for seg in rel_parts:
            try:
                nxt_fd = os.open(seg, open_dir_flags, dir_fd=cur_fd)
            except OSError as exc:
                raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"cannot pin authorized parent directory for {label}: {exc}") from exc
            os.close(cur_fd)
            cur_fd = nxt_fd
        yield cur_fd
    finally:
        try:
            os.close(cur_fd)
        except OSError:
            pass


def _write_file_exclusive_only(path: Path, text: str, *, allowed_root: Path) -> None:
    """Create a regular file strictly via exclusive handle creation inside a pinned, root-verified parent directory."""
    raw = text.encode("utf-8")
    with _pin_verified_parent_dir(path.parent, allowed_root, path.name) as posix_dfd:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            k32 = _get_win32_k32()
            invalid_h = ctypes.c_void_p(-1).value
            GENERIC_READ = 0x80000000
            GENERIC_WRITE = 0x40000000
            FILE_SHARE_READ = 0x00000001
            FILE_SHARE_WRITE = 0x00000002
            CREATE_NEW = 1
            FILE_ATTRIBUTE_NORMAL = 0x00000080
            FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000

            h_w = k32.CreateFileW(
                str(path),
                GENERIC_READ | GENERIC_WRITE,
                FILE_SHARE_READ,
                None,
                CREATE_NEW,
                FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
            if h_w == invalid_h or not h_w:
                err = ctypes.get_last_error()
                if err in (80, 183):
                    raise McpToolError("ERR_TARGET_EXISTS_PROTECTED", f"refusing to overwrite existing file '{path.name}'")
                raise OSError(f"CreateFileW failed for {path.name} (winerr={err})")
            try:
                _verify_win_handle_under_roots(int(h_w), (allowed_root.resolve(),), path.name)
                mv = memoryview(raw)
                pos = 0
                while pos < len(mv):
                    part = bytes(mv[pos:])
                    nw = wintypes.DWORD(0)
                    if not k32.WriteFile(h_w, part, len(part), ctypes.byref(nw), None):
                        raise OSError(f"WriteFile failed for {path.name} (winerr={ctypes.get_last_error()})")
                    if nw.value <= 0:
                        raise OSError(f"short WriteFile for {path.name}")
                    pos += int(nw.value)
            except Exception:
                h_m_err = k32.ReOpenFile(h_w, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, 0)
                k32.CloseHandle(h_w)
                if h_m_err != invalid_h and h_m_err:
                    _win32_delete_pinned_handle(int(h_m_err))
                raise
            k32.CloseHandle(h_w)
            return

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path.name, flags, 0o600, dir_fd=posix_dfd)
        except FileExistsError as exc:
            raise McpToolError("ERR_TARGET_EXISTS_PROTECTED", f"refusing to overwrite existing file '{path.name}'") from exc
        try:
            mv = memoryview(raw)
            written = 0
            while written < len(mv):
                n = os.write(fd, mv[written:])
                if n <= 0:
                    raise OSError(f"short write while creating {path.name}")
                written += n
        finally:
            os.close(fd)


def _posix_safe_unlink_pinned(
    name: str,
    p_fd: int,
    d_fd: int,
    expected_dev_ino: Tuple[int, int],
    allowed_root: Optional[Path] = None,
) -> None:
    """Best-possible POSIX cleanup inside an exclusive `0o700` private dir: holds `flock(LOCK_EX)` on `d_fd`
    (serializing all cooperative processes), verifies strict `0o700` owner-only dir mode (`& 0o077 == 0`),
    `d_fd` containment under `allowed_root`, `st_nlink == 1`, and `(st_dev, st_ino)` match before `unlink(dir_fd)`.
    (POSIX kernels expose no atomic `funlink(fd)` syscall; Windows uses atomic handle disposition with zero unlink.)"""
    fcntl_mod: Any = None
    locked = False
    try:
        import fcntl as _fcntl  # type: ignore[import-not-found]

        fcntl_mod = _fcntl
    except ImportError:
        fcntl_mod = None
    try:
        if fcntl_mod is not None and hasattr(fcntl_mod, "flock"):
            fcntl_mod.flock(d_fd, fcntl_mod.LOCK_EX)
            locked = True
        st_open = os.fstat(p_fd)
        st_dir = os.fstat(d_fd)
        owner_ok = (
            hasattr(os, "getuid")
            and st_dir.st_uid == os.getuid()
            and (st_dir.st_mode & 0o077) == 0
        )
        if not owner_ok:
            return
        if allowed_root is not None:
            _verify_posix_open_fd_under_roots(d_fd, (allowed_root.resolve(),), f"posix_cleanup_dir:{name}")
        if (st_open.st_dev, st_open.st_ino) != expected_dev_ino:
            return
        if getattr(st_open, "st_nlink", 1) != 1:
            return
        st_ent = os.stat(name, dir_fd=d_fd, follow_symlinks=False)
        if (st_ent.st_dev, st_ent.st_ino) == expected_dev_ino:
            os.unlink(name, dir_fd=d_fd)
    finally:
        if locked and fcntl_mod is not None:
            try:
                fcntl_mod.flock(d_fd, fcntl_mod.LOCK_UN)
            except OSError:
                pass


class _OwnedPinnedFile:
    """Kernel-handle-pinned exclusive file object.
    - On Windows: created inside a pinned non-reparse parent chain via `CreateFileW(CREATE_NEW, FILE_SHARE_READ,
      FILE_FLAG_OPEN_REPARSE_POINT)`, verified under `allowed_root` via `GetFinalPathNameByHandleW` BEFORE writing,
      stepped down to a read-only `FILE_SHARE_READ` handle blocking concurrent write/rename/delete while readers
      read normally, re-verified by streaming SHA-256 directly through the final `FILE_SHARE_READ` handle, and deleted
      strictly by handle via `ReOpenFile(DELETE)` + `SetFileInformationByHandle(FileDispositionInfo)` (zero unlink).
    - On POSIX: created exclusively inside an owner-only (`0o700`) `O_NOFOLLOW` `dir_fd`, locked `0o400`, verified via
      `lseek`+read SHA-256, and cleaned up under `flock(LOCK_EX)` on `dir_fd` with strict `0o700` owner-dir, root
      containment, `st_nlink == 1`, and `(st_dev, st_ino)` checks.
    """

    def __init__(
        self,
        path: Path,
        *,
        win_handle: Optional[int] = None,
        posix_fd: Optional[int] = None,
        posix_dir_fd: Optional[int] = None,
        posix_dev_ino: Optional[Tuple[int, int]] = None,
        posix_allowed_root: Optional[Path] = None,
    ) -> None:
        self.path = path
        self._win_handle = win_handle
        self._posix_fd = posix_fd
        self._posix_dir_fd = posix_dir_fd
        self._posix_dev_ino = posix_dev_ino
        self._posix_allowed_root = posix_allowed_root
        self._closed = False

    def release_keep(self) -> None:
        """Close the pinning handle(s) while keeping the committed file on disk."""
        if self._closed:
            return
        self._closed = True
        if self._win_handle is not None:
            k32 = _get_win32_k32()
            k32.CloseHandle(self._win_handle)
            self._win_handle = None
        if self._posix_fd is not None:
            try:
                os.close(self._posix_fd)
            except OSError:
                pass
            self._posix_fd = None
        if self._posix_dir_fd is not None:
            try:
                os.close(self._posix_dir_fd)
            except OSError:
                pass
            self._posix_dir_fd = None

    def delete_and_close(self) -> None:
        """Atomically delete ONLY the exact file object we created (Windows: handle disposition; POSIX: owner dir_fd + inode verified)."""
        if self._closed:
            return
        self._closed = True
        if self._win_handle is not None:
            h_pin = self._win_handle
            self._win_handle = None
            _win32_delete_pinned_handle(h_pin)
            return
        p_fd = self._posix_fd
        d_fd = self._posix_dir_fd
        dev_ino = self._posix_dev_ino
        self._posix_fd = None
        self._posix_dir_fd = None
        try:
            if p_fd is not None and d_fd is not None and dev_ino is not None:
                try:
                    _posix_safe_unlink_pinned(
                        self.path.name,
                        p_fd,
                        d_fd,
                        dev_ino,
                        allowed_root=self._posix_allowed_root,
                    )
                except (OSError, McpToolError) as exc:
                    sys.stderr.write(f"[originsci-mcp] warn: posix pinned cleanup failed for {self.path.name}: {exc}\n")
        finally:
            if p_fd is not None:
                try:
                    os.close(p_fd)
                except OSError:
                    pass
            if d_fd is not None:
                try:
                    os.close(d_fd)
                except OSError:
                    pass


_WIN32_K32_CACHE: Any = None


def _get_win32_k32() -> Any:
    global _WIN32_K32_CACHE
    if _WIN32_K32_CACHE is None:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.ReOpenFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
        k32.ReOpenFile.restype = wintypes.HANDLE
        k32.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, wintypes.INT, wintypes.LPVOID, wintypes.DWORD]
        k32.SetFileInformationByHandle.restype = wintypes.BOOL
        k32.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
        k32.GetFileInformationByHandle.restype = wintypes.BOOL
        k32.GetFinalPathNameByHandleW.argtypes = [
            wintypes.HANDLE,
            wintypes.LPWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
        k32.WriteFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        k32.WriteFile.restype = wintypes.BOOL
        k32.SetFilePointerEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int64,
            ctypes.POINTER(ctypes.c_int64),
            wintypes.DWORD,
        ]
        k32.SetFilePointerEx.restype = wintypes.BOOL
        k32.ReadFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        k32.ReadFile.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        _WIN32_K32_CACHE = k32
    return _WIN32_K32_CACHE


def _win32_delete_pinned_handle(h_pin: int) -> None:
    import ctypes
    from ctypes import wintypes

    k32 = _get_win32_k32()
    invalid_h = ctypes.c_void_p(-1).value
    GENERIC_READ = 0x80000000
    DELETE = 0x00010000
    FILE_SHARE_READ = 0x00000001
    FILE_SHARE_DELETE = 0x00000004
    FileDispositionInfo = 4

    class _FILE_DISPOSITION_INFO(ctypes.Structure):
        _fields_ = [("DeleteFile", wintypes.BOOLEAN)]

    h_br = k32.ReOpenFile(h_pin, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE, 0)
    br_err = 0 if (h_br != invalid_h and h_br) else ctypes.get_last_error()
    k32.CloseHandle(h_pin)
    if h_br == invalid_h or not h_br:
        sys.stderr.write(f"[originsci-mcp] warn: handle-delete bridge reopen failed (winerr={br_err})\n")
        return
    h_del = k32.ReOpenFile(h_br, DELETE, FILE_SHARE_READ | FILE_SHARE_DELETE, 0)
    if h_del != invalid_h and h_del:
        info = _FILE_DISPOSITION_INFO(True)
        if not k32.SetFileInformationByHandle(h_del, FileDispositionInfo, ctypes.byref(info), ctypes.sizeof(info)):
            sys.stderr.write(
                f"[originsci-mcp] warn: handle-delete disposition failed (winerr={ctypes.get_last_error()})\n"
            )
        k32.CloseHandle(h_del)
    else:
        sys.stderr.write(
            f"[originsci-mcp] warn: handle-delete DELETE reopen failed (winerr={ctypes.get_last_error()})\n"
        )
    k32.CloseHandle(h_br)


def _create_pinned_exclusive_from_chunks(
    path: Path,
    chunks: Any,
    *,
    allowed_root: Path,
) -> Tuple[_OwnedPinnedFile, str]:
    """Create `path` exclusively inside a pinned `allowed_root` parent chain, stream `chunks`, lock read-only,
    re-verify the exact final SHA-256 directly through the locked handle (closing any step-down write window), and
    return the kernel-pinned handle + verified SHA-256."""
    h = hashlib.sha256()
    total_written = 0
    root_real = allowed_root.resolve()
    with _pin_verified_parent_dir(path.parent, root_real, path.name) as posix_dfd:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            k32 = _get_win32_k32()
            invalid_h = ctypes.c_void_p(-1).value
            GENERIC_READ = 0x80000000
            GENERIC_WRITE = 0x40000000
            FILE_SHARE_READ = 0x00000001
            FILE_SHARE_WRITE = 0x00000002
            CREATE_NEW = 1
            FILE_ATTRIBUTE_NORMAL = 0x00000080
            FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000

            h_w = k32.CreateFileW(
                str(path),
                GENERIC_READ | GENERIC_WRITE,
                FILE_SHARE_READ,
                None,
                CREATE_NEW,
                FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
            if h_w == invalid_h or not h_w:
                err = ctypes.get_last_error()
                if err in (80, 183):
                    raise FileExistsError(f"file already exists: {path.name}")
                raise OSError(f"CreateFileW failed for {path.name} (winerr={err})")
            h_m1 = 0
            h_pin = 0
            try:
                _verify_win_handle_under_roots(int(h_w), (root_real,), path.name)
                for chunk in chunks:
                    if not chunk:
                        continue
                    h.update(chunk)
                    total_written += len(chunk)
                    mv = memoryview(chunk)
                    pos = 0
                    while pos < len(mv):
                        part = bytes(mv[pos:])
                        nw = wintypes.DWORD(0)
                        if not k32.WriteFile(h_w, part, len(part), ctypes.byref(nw), None):
                            raise OSError(f"WriteFile failed for {path.name} (winerr={ctypes.get_last_error()})")
                        if nw.value <= 0:
                            raise OSError(f"short WriteFile for {path.name}")
                        pos += int(nw.value)
                expected_sha = h.hexdigest().lower()
                h_m1 = k32.ReOpenFile(h_w, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, 0)
                if h_m1 == invalid_h or not h_m1:
                    h_m1 = 0
                    raise OSError(f"ReOpenFile(step1) failed for {path.name} (winerr={ctypes.get_last_error()})")
                k32.CloseHandle(h_w)
                h_w = 0
                h_pin = k32.ReOpenFile(h_m1, GENERIC_READ, FILE_SHARE_READ, 0)
                if h_pin == invalid_h or not h_pin:
                    h_pin = 0
                    raise OSError(f"ReOpenFile(pin) failed for {path.name} (winerr={ctypes.get_last_error()})")
                k32.CloseHandle(h_m1)
                h_m1 = 0

                # Post-pin cryptographic verification directly on the immutable FILE_SHARE_READ handle:
                # Zero concurrent writers can exist once h_pin is open and h_m1 is closed; re-reading via h_pin
                # mathematically proves ZERO bytes changed during the step-down transition.
                _verify_win_handle_under_roots(int(h_pin), (root_real,), path.name)
                new_pos = ctypes.c_int64(0)
                if not k32.SetFilePointerEx(h_pin, 0, ctypes.byref(new_pos), 0):
                    raise OSError(f"SetFilePointerEx failed for {path.name} (winerr={ctypes.get_last_error()})")
                h_verify = hashlib.sha256()
                total_read = 0
                rbuf = ctypes.create_string_buffer(262144)
                n_read = wintypes.DWORD(0)
                while True:
                    if not k32.ReadFile(h_pin, rbuf, len(rbuf), ctypes.byref(n_read), None):
                        raise OSError(f"ReadFile verification failed for {path.name} (winerr={ctypes.get_last_error()})")
                    nr = int(n_read.value)
                    if nr == 0:
                        break
                    total_read += nr
                    h_verify.update(rbuf.raw[:nr])
                if total_read != total_written or not hmac.compare_digest(h_verify.hexdigest().lower(), expected_sha):
                    raise McpToolError(
                        "ERR_STAGED_FILE_TAMPERED",
                        f"Pinned file '{path.name}' was modified during handle step-down transition.",
                    )
                ret_pin = int(h_pin)
                h_pin = 0
                return _OwnedPinnedFile(path, win_handle=ret_pin), expected_sha
            except Exception:
                if h_pin:
                    _win32_delete_pinned_handle(int(h_pin))
                if h_m1:
                    _win32_delete_pinned_handle(int(h_m1))
                if h_w:
                    h_m_err = k32.ReOpenFile(h_w, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, 0)
                    k32.CloseHandle(h_w)
                    if h_m_err != invalid_h and h_m_err:
                        _win32_delete_pinned_handle(int(h_m_err))
                raise

        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path.name, flags, 0o600, dir_fd=posix_dfd)
        dup_dfd: Optional[int] = None
        try:
            for chunk in chunks:
                if not chunk:
                    continue
                h.update(chunk)
                total_written += len(chunk)
                mv = memoryview(chunk)
                written = 0
                while written < len(mv):
                    n = os.write(fd, mv[written:])
                    if n <= 0:
                        raise OSError(f"short write for {path.name}")
                    written += n
            expected_sha = h.hexdigest().lower()
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o400)
            os.lseek(fd, 0, os.SEEK_SET)
            h_verify_p = hashlib.sha256()
            total_read_p = 0
            while True:
                rb = os.read(fd, 262144)
                if not rb:
                    break
                total_read_p += len(rb)
                h_verify_p.update(rb)
            if total_read_p != total_written or not hmac.compare_digest(h_verify_p.hexdigest().lower(), expected_sha):
                raise McpToolError(
                    "ERR_STAGED_FILE_TAMPERED",
                    f"Pinned POSIX file '{path.name}' failed post-write digest verification.",
                )
            st_c = os.fstat(fd)
            assert posix_dfd is not None
            dup_dfd = os.dup(posix_dfd)
            ret_fd = fd
            fd = -1
            ret_dfd = dup_dfd
            dup_dfd = None
            return (
                _OwnedPinnedFile(
                    path,
                    posix_fd=ret_fd,
                    posix_dir_fd=ret_dfd,
                    posix_dev_ino=(st_c.st_dev, st_c.st_ino),
                    posix_allowed_root=allowed_root,
                ),
                expected_sha,
            )
        except Exception:
            if dup_dfd is not None:
                try:
                    os.close(dup_dfd)
                except OSError:
                    pass
            if fd >= 0:
                try:
                    if posix_dfd is not None:
                        st_o = os.fstat(fd)
                        _posix_safe_unlink_pinned(
                            path.name,
                            fd,
                            posix_dfd,
                            (st_o.st_dev, st_o.st_ino),
                            allowed_root=allowed_root,
                        )
                except (OSError, McpToolError):
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise


def _create_pinned_exclusive_text(path: Path, text: str, *, allowed_root: Path) -> _OwnedPinnedFile:
    pf, _ = _create_pinned_exclusive_from_chunks(path, (text.encode("utf-8"),), allowed_root=allowed_root)
    return pf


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
        "OriginSci scientific plotting, style extraction, paper auditing, and interactive .opju editing (OriginPro). "
        "Golden path for new data: propose_plot -> validate_plot_config -> render_plot (returns plot_job_id, opju_rel, "
        "spatial_digest, and QA preview). Reuse group templates via extract_style (returns _styles/<id>/*.json usable "
        "in render_plot). Triage legacy projects with audit_opju and audit cross-figure consistency with audit_paper. "
        "To refine a plotted figure, pass plot_job_id to inspect_project(plot_job_id=...)! "
        "Interactive .opju editing flow: inspect_project -> preview_graph -> plan_edit -> apply_edit -> undo_edit. "
        "apply_edit and undo_edit include `current_refs` with updated revision object refs and values, so you can "
        "chain the next plan_edit directly without calling inspect_project again. "
        "When multiple curves match a user description (e.g. 'red line'), list the matching candidates and ask "
        "the user to confirm instead of choosing one automatically. Originals are never overwritten."
    ),
)


# ---------------------------------------------------------------------------
# From-scratch plotting, style extraction & auditing tools (9)
# ---------------------------------------------------------------------------


@server.tool(
    name="list_plot_catalog",
    description=(
        "List supported OriginSci chart_grammar/domain modes, style_presets, journal_specs, and optionally sanitized local "
        "Origin User Files templates/themes/palettes (`include_templates=True`) or static OriginPro environment status "
        "(`include_doctor=True`). Case-insensitive filtering via `query`. Runs offline without launching Origin64.exe."
    ),
)
def list_plot_catalog(
    query: str = "",
    include_templates: bool = False,
    include_doctor: bool = False,
) -> CallToolResult:
    t0 = time.time()
    q = str(query or "").strip()
    params = {
        "query": q,
        "include_templates": bool(include_templates),
        "include_doctor": bool(include_doctor),
    }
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

        matching_journals: List[Dict[str, Any]] = []
        if q:
            try:
                scripts_dir = str(REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts")
                if scripts_dir not in sys.path:
                    sys.path.insert(0, scripts_dir)
                import scifigure_registry as _sf_reg  # type: ignore[import-not-found]

                sf_cat = PRESET_DIR / "scifigure_catalog.json"
                if sf_cat.is_file():
                    for r in _sf_reg.search_journals(q, limit=10, catalog_path=sf_cat):
                        matching_journals.append(
                            {
                                "slug": r["slug"],
                                "abbr": r["abbr"],
                                "name": r["name"],
                                "single_mm": r["single_mm"],
                                "double_mm": r["double_mm"],
                                "single_spec_id": f"sf_{r['slug']}_single",
                                "double_spec_id": f"sf_{r['slug']}_{'3col' if r['column_count'] == 3 else 'double'}",
                            }
                        )
            except Exception:
                pass

        out: Dict[str, Any] = {
            "status": "ok",
            "query": q or None,
            "total_modes": modes_pay.get("total_modes"),
            "grammar_modes": grammar,
            "domain_pipeline_modes": domain,
            "subtype_aliases": aliases,
            "style_presets": [s for s in modes_pay.get("style_presets", []) if q_low in s.lower()],
            "journal_specs": jspecs,
            "scifigure_catalog_journals": modes_pay.get("scifigure_catalog_journals", 0),
            "cli_exit_code": modes_pay.get("cli_exit_code", 0),
        }
        if matching_journals:
            out["matching_journals"] = matching_journals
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
        if include_doctor:
            dpay = _run_cli(["doctor"])
            out["doctor"] = {
                "status": dpay.get("status") or ("ok" if dpay.get("ready_for_native_run") else "partial"),
                "ready_for_native_run": dpay.get("ready_for_native_run"),
                "recommended_execution_mode": dpay.get("recommended_execution_mode"),
                "originpro_installed": dpay.get("originpro_installed"),
                "live_profile_cached": dpay.get("live_profile_cached"),
                "summary_zh": dpay.get("summary_zh"),
                "summary_en": dpay.get("summary_en"),
            }
        return _tool_result(out, tool="list_plot_catalog", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="list_plot_catalog", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="list_plot_catalog", params=params, t0=t0)


def _rewrite_starter_data_paths(cfg_obj: Any, rel_dp: str) -> None:
    """Rewrite table paths inside a proposed starter_config (or alternative) to the authorized relative `data_path`."""
    if not isinstance(cfg_obj, dict):
        return
    if "input_file" in cfg_obj and isinstance(cfg_obj.get("input_file"), str):
        cfg_obj["input_file"] = rel_dp
    if isinstance(cfg_obj.get("data"), dict) and "source" in cfg_obj["data"]:
        cfg_obj["data"]["source"] = rel_dp
    if isinstance(cfg_obj.get("dos"), dict) and isinstance(cfg_obj["dos"].get("input_file"), str):
        cfg_obj["dos"]["input_file"] = rel_dp
    for grp in cfg_obj.get("band_groups") or []:
        if isinstance(grp, dict) and isinstance(grp.get("file"), str):
            grp["file"] = rel_dp
    for panel in cfg_obj.get("panels") or []:
        if not isinstance(panel, dict):
            continue
        if isinstance(panel.get("data"), dict) and "source" in panel["data"]:
            panel["data"]["source"] = rel_dp
        for layer in panel.get("layers") or []:
            if isinstance(layer, dict) and "input_file" in layer:
                layer["input_file"] = rel_dp


@server.tool(
    name="propose_plot",
    description=(
        "Smart publication-ready starter config proposal from a CSV, TSV, or Excel table under an authorized input root "
        "(`data_path` relative path). Auto-pairs error-bar columns (`*_SD`/`*_SE`/`*_err`), splits incompatible physical "
        "units into dual-Y or 2 panels, infers discipline style_preset and journal_spec, and returns a portable "
        "`starter_config` ready for `validate_plot_config` / `render_plot`. Runs offline without Origin."
    ),
)
def propose_plot(
    data_path: str,
    journal_spec: str = "",
    style_preset: str = "",
    sheet: str = "0",
) -> CallToolResult:
    t0 = time.time()
    dp = str(data_path or "").strip()
    sp = str(style_preset or "").strip()
    sh = str(sheet if sheet is not None else "0").strip() or "0"
    params = {"data_path": dp, "journal_spec": journal_spec, "style_preset": sp, "sheet": sh}
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        if dp and Path(dp.replace("\\", "/")).suffix.lower() in _ALLOWED_PROJECT_EXTS:
            raise McpToolError(
                "ERR_INVALID_ARGUMENT",
                "propose_plot expects tabular CSV/TSV/Excel data, not .opju/.opj; use inspect_project or audit_opju",
            )
        src = _resolve_input_file(dp, allowed_exts=_ALLOWED_INSPECT_DATA_EXTS, label="data_path")
        js = _validate_optional_journal_spec(journal_spec, "journal_spec")
        params["journal_spec"] = js
        if sp:
            if not _is_builtin_preset_name(sp):
                raise McpToolError("ERR_INVALID_ARGUMENT", f"style_preset must be a valid built-in preset identifier: {sp!r}")
        if len(sh) > 128 or "\x00" in sh:
            raise McpToolError("ERR_INVALID_ARGUMENT", "sheet must be a bounded sheet name or 0-based index")
        cli_args = ["propose", str(src), "--sheet", sh]
        if js:
            cli_args.extend(["--journal-spec", js])
        if sp:
            cli_args.extend(["--style-preset", sp])
        payload = _run_cli(cli_args)
        rel_dp = dp.replace("\\", "/")
        while rel_dp.startswith("./"):
            rel_dp = rel_dp[2:]
        rec = payload.get("chart_recommendation") if isinstance(payload.get("chart_recommendation"), dict) else {}
        starter = rec.get("starter_config")
        if isinstance(starter, dict):
            starter.pop("output_dir", None)
            _rewrite_starter_data_paths(starter, rel_dp)
            payload["starter_config"] = starter
        for alt in rec.get("alternatives") or []:
            if isinstance(alt, dict) and isinstance(alt.get("starter_config"), dict):
                alt["starter_config"].pop("output_dir", None)
                _rewrite_starter_data_paths(alt["starter_config"], rel_dp)
        payload.setdefault("data_path", rel_dp)
        if "status" not in payload and isinstance(rec, dict) and starter is not None:
            payload["status"] = "ok"
        return _tool_result(payload, tool="propose_plot", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="propose_plot", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="propose_plot", params=params, t0=t0)


@server.tool(
    name="extract_style",
    description=(
        "Extract a portable `style_preset` JSON and `paper_style.json` (fonts, plot-area ratio, margins, stroke ratios, "
        "and palette) from 1..8 local Origin `.otpu`/`.otp`/`.oth`/`.pal`/`.opju` assets under authorized input roots. "
        "Outputs are written under workspace `_styles/<style_id>/` and returned as `_styles/...` relative paths that "
        "can be passed directly into `render_plot` / `validate_plot_config`."
    ),
)
def extract_style(
    source_paths: List[str],
    style_id: str = "",
    journal_spec: str = "",
    graph: str = "",
    skip_origin: bool = False,
) -> CallToolResult:
    t0 = time.time()
    raw_sources = list(source_paths) if isinstance(source_paths, list) else []
    sid_raw = str(style_id or "").strip()
    gr = str(graph or "").strip()
    params = {
        "source_paths": raw_sources,
        "style_id": sid_raw,
        "journal_spec": journal_spec,
        "graph": gr,
        "skip_origin": bool(skip_origin),
    }
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        sroot = _styles_root(ws_root)
        js = _validate_optional_journal_spec(journal_spec, "journal_spec")
        params["journal_spec"] = js
        if not raw_sources or len(raw_sources) > 8:
            raise McpToolError("ERR_INVALID_ARGUMENT", "source_paths must contain between 1 and 8 relative asset paths")
        resolved_sources: List[Path] = []
        for idx, raw_sp in enumerate(raw_sources):
            if not isinstance(raw_sp, str) or not raw_sp.strip():
                raise McpToolError("ERR_INVALID_ARGUMENT", f"source_paths[{idx}] must be a non-empty relative path")
            resolved_sources.append(
                _resolve_input_file(raw_sp, allowed_exts=_ALLOWED_STYLE_SOURCE_EXTS, label=f"source_paths[{idx}]")
            )
        if gr and (len(gr) > 128 or "\x00" in gr):
            raise McpToolError("ERR_INVALID_ARGUMENT", "graph selector must be a bounded graph name or 0-based index")
        sid = _validate_id(sid_raw, "style_id") if sid_raw else f"style_{uuid.uuid4().hex[:10]}"
        out_dir = sroot / sid
        if out_dir.exists():
            raise McpToolError("ERR_STYLE_EXISTS", f"style_id {sid!r} already exists; choose a new style_id")
        _assert_no_symlink_components(out_dir, "style output directory")
        out_dir.mkdir(parents=True, exist_ok=False)
        style_out = out_dir / "style_preset.json"
        paper_out = out_dir / "paper_style.json"

        needs_native = (not bool(skip_origin)) and any(
            p.suffix.lower() not in _OFFLINE_STYLE_SOURCE_EXTS for p in resolved_sources
        )
        cli_args = [
            "extract-style",
            *[str(p) for p in resolved_sources],
            "-o",
            str(style_out),
            "--paper-style-out",
            str(paper_out),
            "--preset-id",
            sid,
        ]
        if js:
            cli_args.extend(["--journal-spec", js])
        if gr:
            cli_args.extend(["--graph", gr])
        if skip_origin:
            cli_args.append("--skip-origin")

        if needs_native:
            with _native_lock(ws_root):
                payload = _run_cli(cli_args, use_persistent_worker=True)
        else:
            payload = _run_cli(cli_args, use_persistent_worker=False)

        if payload.get("status") not in ("success", "ok"):
            _cleanup_export_dir_safe(out_dir)
            return _tool_result(payload, tool="extract_style", params=params, t0=t0, relativize_roots=(ws_root, roots))

        payload["style_id"] = sid
        if style_out.is_file():
            payload["style_file_rel"] = f"_styles/{sid}/style_preset.json"
        if paper_out.is_file():
            payload["paper_style_rel"] = f"_styles/{sid}/paper_style.json"
        return _tool_result(payload, tool="extract_style", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="extract_style", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="extract_style", params=params, t0=t0)


@server.tool(
    name="audit_opju",
    description=(
        "Read-only triage & health audit across a legacy `.opju`/`.opj` file or directory tree under an authorized "
        "input root (`target_path` relative path). Classifies projects into `native_clean`, `manual_preserve`, "
        "`surgical_update`, `safe_redraw`, or `open_error` and checks 300 DPI RGB LZW TIFF exports. "
        "Set `skip_origin=True` for lock-free TIFF-only audit."
    ),
)
def audit_opju(target_path: str, skip_origin: bool = False, strict: bool = False) -> CallToolResult:
    t0 = time.time()
    tp = str(target_path or "").strip()
    params = {"target_path": tp, "skip_origin": bool(skip_origin), "strict": bool(strict)}
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        target = _resolve_input_target(tp, allowed_file_exts=_ALLOWED_PROJECT_EXTS, label="target_path")
        cli_args = ["audit-opju", str(target)]
        if skip_origin:
            cli_args.append("--skip-origin")
        if strict:
            cli_args.append("--strict")
        if skip_origin:
            payload = _run_cli(cli_args, use_persistent_worker=False)
        else:
            with _native_lock(ws_root):
                payload = _run_cli(cli_args, use_persistent_worker=True)
        return _tool_result(payload, tool="audit_opju", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="audit_opju", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="audit_opju", params=params, t0=t0)


def _preflight_audit_paper_manifest(manifest_path: Path) -> None:
    """Confine every relative file reference inside a paper_manifest.json strictly within authorized input roots."""
    try:
        raw_bytes = manifest_path.read_bytes()
    except OSError as exc:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"cannot read manifest: {exc}") from exc
    if len(raw_bytes) > _MAX_CONFIG_BYTES:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"manifest exceeds maximum size ({_MAX_CONFIG_BYTES} bytes)")
    try:
        doc = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise McpToolError("ERR_INVALID_ARGUMENT", f"manifest is not valid JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise McpToolError("ERR_INVALID_ARGUMENT", "manifest must be a JSON object")

    base_dir = manifest_path.parent
    ps = doc.get("paper_style")
    if isinstance(ps, str) and ps.strip() and not _is_builtin_preset_name(ps.strip()):
        _resolve_relative_to_base_inside_roots(
            ps.strip(),
            base_dir=base_dir,
            allowed_exts=frozenset({".json"}),
            label="manifest.paper_style",
        )
    sp = doc.get("style_preset")
    if isinstance(sp, str) and sp.strip() and not _is_builtin_preset_name(sp.strip()):
        _resolve_relative_to_base_inside_roots(
            sp.strip(),
            base_dir=base_dir,
            allowed_exts=frozenset({".json"}),
            label="manifest.style_preset",
        )

    figures = doc.get("figures")
    if not isinstance(figures, list):
        return
    for idx, entry in enumerate(figures):
        if not isinstance(entry, dict):
            continue
        src_val = entry.get("source")
        if isinstance(src_val, str) and src_val.strip():
            src_resolved = _resolve_relative_to_base_inside_roots(
                src_val.strip(),
                base_dir=base_dir,
                allowed_exts=frozenset({".json", ".opju", ".opj"}),
                label=f"manifest.figures[{idx}].source",
            )
            if src_resolved.suffix.lower() == ".json":
                try:
                    sub_cfg = json.loads(src_resolved.read_bytes().decode("utf-8-sig"))
                except (OSError, UnicodeDecodeError, ValueError):
                    sub_cfg = None
                if isinstance(sub_cfg, dict):
                    data_blk = sub_cfg.get("data")
                    if isinstance(data_blk, dict) and isinstance(data_blk.get("source"), str) and data_blk["source"].strip():
                        _resolve_relative_to_base_inside_roots(
                            data_blk["source"].strip(),
                            base_dir=src_resolved.parent,
                            allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS,
                            label=f"manifest.figures[{idx}].source.data.source",
                        )
                    for sub_k in ("paper_style", "style_preset", "input_file"):
                        sv = sub_cfg.get(sub_k)
                        if isinstance(sv, str) and sv.strip() and not _is_builtin_preset_name(sv.strip()):
                            _resolve_relative_to_base_inside_roots(
                                sv.strip(),
                                base_dir=src_resolved.parent,
                                allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS,
                                label=f"manifest.figures[{idx}].source.{sub_k}",
                            )
        snap_val = entry.get("snapshot")
        if isinstance(snap_val, str) and snap_val.strip():
            _resolve_relative_to_base_inside_roots(
                snap_val.strip(),
                base_dir=base_dir,
                allowed_exts=frozenset({".json"}),
                label=f"manifest.figures[{idx}].snapshot",
            )
        d_hashes = entry.get("data_sha256")
        if isinstance(d_hashes, dict):
            for data_ref in d_hashes.keys():
                if isinstance(data_ref, str) and data_ref.strip():
                    _resolve_relative_to_base_inside_roots(
                        data_ref.strip(),
                        base_dir=base_dir,
                        allowed_exts=_ALLOWED_CONFIG_ASSET_EXTS,
                        label=f"manifest.figures[{idx}].data_sha256",
                    )


@server.tool(
    name="audit_paper",
    description=(
        "Read-only cross-figure paper consistency audit (`paper_manifest.json` relative path under an authorized "
        "input root). Checks font family, axis/tick/legend sizes, column width, SHA-256 source/data drift, and "
        "canonical sample color/line/marker identity across all figures in a manuscript. Runs lock-free without Origin."
    ),
)
def audit_paper(manifest_path: str) -> CallToolResult:
    t0 = time.time()
    mp = str(manifest_path or "").strip()
    params = {"manifest_path": mp}
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        resolved = _resolve_input_file(mp, allowed_exts=frozenset({".json"}), label="manifest_path")
        _preflight_audit_paper_manifest(resolved)
        payload = _run_cli(["audit-paper", str(resolved)], use_persistent_worker=False)
        return _tool_result(payload, tool="audit_paper", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="audit_paper", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="audit_paper", params=params, t0=t0)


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
            elif cfg.get("mode") == "band_structure":
                cfg["input_file"] = norm_dp
                cfg["energy_reference"] = "as_provided"
                cfg["fermi_line"] = False
                for _demo_k in ("k", "bands", "k_path", "y_limits", "energy_limits", "energy_unit", "y_unit"):
                    cfg.pop(_demo_k, None)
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
    params = {"journal_spec": journal_spec, "mode": config.get("mode") if isinstance(config, dict) else None}
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        js = _validate_optional_journal_spec(journal_spec, "journal_spec")
        params["journal_spec"] = js
        # Stdin validation: inline sanitized JSON assets in memory and pass config over stdin (`validate -`),
        # writing ZERO temporary config or secondary asset files (`_val_*`) on BOTH Windows and POSIX
        # (only normal MCP workspace call logging applies).
        virtual_val_dir = ws_root / "_plots" / f"_val_{uuid.uuid4().hex[:10]}"
        sanitized_cfg = _sanitize_plot_config(config, job_dir=virtual_val_dir, inline_json_assets=True)
        cli_args = ["validate", "-"]
        if js:
            cli_args.extend(["--journal-spec", js])
        payload = _run_cli(cli_args, stdin_text=json.dumps(sanitized_cfg, ensure_ascii=False))
        return _tool_result(payload, tool="validate_plot_config", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="validate_plot_config", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="validate_plot_config", params=params, t0=t0)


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
    jid_in = str(job_id or "").strip()
    params = {
        "job_id": jid_in,
        "journal_spec": journal_spec,
        "skip_origin": bool(skip_origin),
        "auto_heal": auto_heal,
        "include_preview": bool(include_preview),
        "mode": config.get("mode") if isinstance(config, dict) else None,
    }
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        plots_root = _plots_root(ws_root)
        js = _validate_optional_journal_spec(journal_spec, "journal_spec")
        params["journal_spec"] = js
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

        # Phase 1: Validate & sanitize 100% in memory BEFORE creating job_dir or writing any file.
        pending_plot_files: List[Tuple[Path, str]] = []
        sanitized_cfg = _sanitize_plot_config(config, job_dir=job_dir, pending_writes=pending_plot_files)

        try:
            job_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
        except FileExistsError:
            raise McpToolError("ERR_JOB_EXISTS", f"plot job {jid!r} already exists; use a new job_id or omit it") from None

        plot_pins: List[_OwnedPinnedFile] = []
        plots_root_real = plots_root.resolve()
        staged_sha_map: Dict[str, str] = {}
        try:
            for p_dst, p_txt in pending_plot_files:
                pf_sub, sha_sub = _create_pinned_exclusive_from_chunks(
                    p_dst, (p_txt.encode("utf-8"),), allowed_root=plots_root_real
                )
                plot_pins.append(pf_sub)
                staged_sha_map[str(p_dst.resolve())] = sha_sub
            if staged_sha_map:
                sanitized_cfg["_mcp_staged_sha256s"] = staged_sha_map
            cfg_path = job_dir / "task_config.json"
            cfg_pf, cfg_sha = _create_pinned_exclusive_from_chunks(
                cfg_path,
                (json.dumps(sanitized_cfg, indent=2, ensure_ascii=False).encode("utf-8"),),
                allowed_root=plots_root_real,
            )
            plot_pins.append(cfg_pf)
        except Exception:
            for pf in reversed(plot_pins):
                pf.delete_and_close()
            try:
                job_dir.rmdir()
            except OSError:
                pass
            raise

        # Keep kernel read-only pins held across CLI consumption AND pass expected SHA-256 for CLI-side single-fd verification.
        try:
            cli_args = ["run", str(cfg_path), "--auto-heal", str(auto_heal), "--expected-config-sha256", cfg_sha]
            if js:
                cli_args.extend(["--journal-spec", js])
            if skip_origin:
                cli_args.append("--skip-origin")

            if skip_origin:
                payload = _run_cli(cli_args)
            else:
                with _native_lock(ws_root):
                    payload = _run_cli(cli_args, use_persistent_worker=True)
        finally:
            for pf in reversed(plot_pins):
                pf.release_keep()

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
        _write_file_exclusive_only(
            job_dir / "plot_manifest.json",
            json.dumps(manifest_rec, indent=2, ensure_ascii=False),
            allowed_root=plots_root_real,
        )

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


def _sha256_file_mcp(
    path: Path,
    *,
    allowed_roots: Tuple[Path, ...] = (),
    label: str = "file",
) -> str:
    """Streaming SHA-256 over an `O_NOFOLLOW` regular-file handle (optional root containment check)."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"{label} is not a regular file")
        if allowed_roots:
            _verify_open_fd_under_roots(fd, allowed_roots, label)
        h = hashlib.sha256()
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _verify_posix_open_fd_under_roots(fd: int, allowed_roots: Tuple[Path, ...], label: str) -> None:
    """Verify an open POSIX file descriptor resolves inside `allowed_roots` via `/proc/self/fd` or `fcntl.F_GETPATH`."""
    raw_p: Optional[str] = None
    proc_link = f"/proc/self/fd/{fd}"
    try:
        cand = os.readlink(proc_link)
        if cand.endswith(" (deleted)"):
            raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"{label} opened handle refers to a deleted file")
        raw_p = cand
    except OSError:
        raw_p = None
    if raw_p is None:
        try:
            import fcntl  # type: ignore[import-not-found]

            f_getpath = getattr(fcntl, "F_GETPATH", None)
            if f_getpath is not None:
                buf = fcntl.fcntl(fd, f_getpath, b"\x00" * 4096)
                raw_p = buf.split(b"\x00", 1)[0].decode("utf-8", errors="surrogateescape")
        except OSError:
            raw_p = None
    if not raw_p:
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"cannot verify opened POSIX fd containment for {label}")
    final_p = Path(raw_p).resolve()
    if not any(_verify_real_under_root(final_p, r.resolve()) for r in allowed_roots):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"{label} opened POSIX handle escapes authorized directory")


def _verify_open_fd_under_roots(fd: int, allowed_roots: Tuple[Path, ...], label: str) -> None:
    """Verify the actual open OS file handle resolves inside `allowed_roots` on BOTH Windows and POSIX."""
    if not allowed_roots:
        return
    if os.name == "nt":
        import msvcrt

        handle = int(msvcrt.get_osfhandle(fd))
        _verify_win_handle_under_roots(handle, allowed_roots, label)
        return
    _verify_posix_open_fd_under_roots(fd, allowed_roots, label)


def _stage_verified_opju_copy(
    src: Path,
    stage_dir: Path,
    *,
    expected_sha256: Optional[str] = None,
    allowed_roots: Tuple[Path, ...] = (),
    label: str = "source project",
    pins_out: Optional[List[_OwnedPinnedFile]] = None,
    stage_root: Optional[Path] = None,
) -> Tuple[Path, str]:
    """Single-pass symlink-checked + handle-verified copy + SHA-256 verification into a kernel-pinned staging file."""
    _assert_no_symlink_components(src, label)
    safe_lbl = re.sub(r"[^A-Za-z0-9_]+", "_", label).strip("_")[:24] or "src"
    staged_dst = stage_dir / f"{safe_lbl}_{uuid.uuid4().hex[:8]}{src.suffix.lower()}"
    in_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd_in = os.open(str(src), in_flags)
    except OSError as exc:
        raise McpToolError("ERR_SOURCE_NOT_FOUND", f"cannot open {label}: {exc}") from exc
    pinned: Optional[_OwnedPinnedFile] = None
    eff_stage_root = (stage_root if stage_root is not None else stage_dir.parent).resolve()
    try:
        st = os.fstat(fd_in)
        if not stat.S_ISREG(st.st_mode):
            raise McpToolError("ERR_SOURCE_NOT_FOUND", f"{label} is not a regular file")
        if allowed_roots:
            _verify_open_fd_under_roots(fd_in, allowed_roots, label)
        with os.fdopen(fd_in, "rb") as fin:
            fd_in = -1
            pinned, actual_sha = _create_pinned_exclusive_from_chunks(
                staged_dst,
                iter(lambda: fin.read(262144), b""),
                allowed_root=eff_stage_root,
            )
    except Exception:
        if fd_in >= 0:
            try:
                os.close(fd_in)
            except OSError:
                pass
        if pinned is not None:
            pinned.delete_and_close()
        raise
    if expected_sha256 is not None:
        exp_sha = str(expected_sha256).strip().lower()
        if not exp_sha or not hmac.compare_digest(actual_sha, exp_sha):
            pinned.delete_and_close()
            raise McpToolError(
                "ERR_REVISION_TAMPERED",
                f"{label} hash mismatch ({actual_sha[:12]} != {exp_sha[:12]})",
            )
    if pins_out is not None:
        pins_out.append(pinned)
    else:
        pinned.release_keep()
    return staged_dst, actual_sha


def _resolve_opju_source_arg(
    ws_root: Path,
    *,
    project_path: str = "",
    plot_job_id: str = "",
    workspace_id: str = "",
    revision: str = "",
    label_prefix: str = "",
    stage_dir: Optional[Path] = None,
    pins_out: Optional[List[_OwnedPinnedFile]] = None,
) -> Tuple[Path, str]:
    staged_src, stem, _sha = _resolve_opju_source_staged(
        ws_root,
        project_path=project_path,
        plot_job_id=plot_job_id,
        workspace_id=workspace_id,
        revision=revision,
        label_prefix=label_prefix,
        stage_dir=stage_dir,
        pins_out=pins_out,
    )
    return staged_src, stem


def _resolve_opju_source_staged(
    ws_root: Path,
    *,
    project_path: str = "",
    plot_job_id: str = "",
    workspace_id: str = "",
    revision: str = "",
    label_prefix: str = "",
    stage_dir: Optional[Path] = None,
    pins_out: Optional[List[_OwnedPinnedFile]] = None,
) -> Tuple[Path, str, Optional[str]]:
    """Resolve exactly one of `project_path`, `plot_job_id`, or `workspace_id` (+ optional `revision`) to a confined, ledger-verified `.opju/.opj`, optionally snapshotting via single-pass kernel-pinned copy+hash into `stage_dir`."""
    pp = str(project_path or "").strip()
    pjid = str(plot_job_id or "").strip()
    wid_in = str(workspace_id or "").strip()
    rev_in = str(revision or "").strip()
    pfx = f"{label_prefix}_" if label_prefix else ""
    sources_set = sum(1 for v in (pp, pjid, wid_in) if v)
    if sources_set != 1:
        raise McpToolError(
            "ERR_INVALID_ARGUMENT",
            f"provide exactly one of {pfx}project_path, {pfx}plot_job_id, or {pfx}workspace_id",
        )
    if pp:
        src = _resolve_input_project(pp)
        if stage_dir is not None:
            staged, actual_sha = _stage_verified_opju_copy(
                src, stage_dir, allowed_roots=tuple(_input_roots()), label=f"{pfx}project", pins_out=pins_out
            )
            return staged, Path(pp).stem, actual_sha
        return src, Path(pp).stem, None
    if pjid:
        pjid = _validate_id(pjid, f"{pfx}plot_job_id")
        job_dir = _plots_root(ws_root) / pjid
        _assert_no_symlink_components(job_dir, "plot job directory")
        mpath = job_dir / "plot_manifest.json"
        _assert_no_symlink_components(mpath, "plot manifest")
        if not mpath.is_file():
            raise McpToolError("ERR_JOB_NOT_FOUND", f"plot job {pjid!r} not found")
        try:
            pmeta = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise McpToolError("ERR_JOB_CORRUPT", f"plot job {pjid!r} manifest is unreadable: {exc}") from exc
        if not isinstance(pmeta, dict):
            raise McpToolError("ERR_JOB_CORRUPT", f"plot job {pjid!r} manifest must be a JSON object")
        opju_rel = str(pmeta.get("opju_rel") or "").strip()
        if not opju_rel:
            raise McpToolError("ERR_NO_OPJU_OUTPUT", f"plot job {pjid!r} produced no .opju file")
        if os.path.isabs(opju_rel) or Path(opju_rel).drive or ".." in opju_rel.replace("\\", "/").split("/"):
            raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"plot job {pjid!r} opju_rel is invalid")
        _assert_no_symlink_components(ws_root / opju_rel, "plot job opju")
        cand = (ws_root / opju_rel).resolve()
        if not _verify_real_under_root(cand, job_dir.resolve()):
            raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"plot job opju escapes {pjid!r}")
        if not cand.is_file():
            raise McpToolError("ERR_SOURCE_NOT_FOUND", f"plot job {pjid!r} .opju file is missing on disk")
        src = _assert_under_input_roots(str(cand))
        if stage_dir is not None:
            staged, actual_sha = _stage_verified_opju_copy(
                src, stage_dir, allowed_roots=(job_dir.resolve(),), label=f"{pfx}plot_job", pins_out=pins_out
            )
            return staged, pjid, actual_sha
        return src, pjid, None
    wid = _validate_id(wid_in, f"{pfx}workspace_id")
    ws_dir = _workspace_dir(wid, ws_root)
    _assert_no_symlink_components(ws_dir, "workspace directory")
    wjson = ws_dir / "workspace.json"
    _assert_no_symlink_components(wjson, "workspace metadata")
    if not wjson.is_file():
        raise McpToolError("ERR_WORKSPACE_MISSING", f"workspace {wid!r} does not exist")
    try:
        wmeta = json.loads(wjson.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise McpToolError("ERR_WORKSPACE_CORRUPT", f"workspace {wid!r} metadata is unreadable: {exc}") from exc
    if not isinstance(wmeta, dict) or not isinstance(wmeta.get("revisions"), dict):
        raise McpToolError("ERR_WORKSPACE_CORRUPT", f"workspace {wid!r} metadata is malformed")
    raw_rev = rev_in if rev_in else str(wmeta.get("current_revision") or "").strip()
    if not raw_rev:
        raise McpToolError("ERR_REVISION_MISSING", f"workspace {wid!r} has no current_revision")
    rev = _validate_rev(raw_rev, f"{pfx}revision")
    revs_map = wmeta["revisions"]
    if rev not in revs_map:
        raise McpToolError("ERR_REVISION_MISSING", f"revision {rev!r} not found in workspace {wid!r}")
    rec = revs_map[rev]
    if not isinstance(rec, dict):
        raise McpToolError("ERR_WORKSPACE_CORRUPT", f"revision {rev!r} entry in workspace {wid!r} is malformed")
    proj_rel = str(rec.get("project_rel") or "").strip()
    if not proj_rel or os.path.isabs(proj_rel) or Path(proj_rel).drive or ".." in proj_rel.replace("\\", "/").split("/"):
        raise McpToolError("ERR_WORKSPACE_CORRUPT", f"revision {rev!r} missing valid project_rel in workspace ledger")
    rev_dir = ws_dir / "revisions" / rev
    _assert_no_symlink_components(rev_dir, "revision directory")
    proj_raw = ws_dir / proj_rel
    _assert_no_symlink_components(proj_raw, "revision project")
    src = proj_raw.resolve()
    if not _verify_real_under_root(src, rev_dir.resolve()):
        raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"revision {rev!r} project escapes its revision directory")
    if src.suffix.lower() not in _ALLOWED_PROJECT_EXTS or not src.is_file():
        raise McpToolError("ERR_SOURCE_NOT_FOUND", f"verified project file missing for {wid}/{rev}")
    recorded_sha = str(rec.get("project_sha256") or "").strip().lower()
    if not recorded_sha:
        raise McpToolError("ERR_WORKSPACE_CORRUPT", f"revision {rev!r} ledger missing project_sha256")
    man_rel = str(rec.get("manifest_rel") or "").strip()
    man_sha = str(rec.get("manifest_sha256") or "").strip().lower()
    if not man_rel or not man_sha:
        raise McpToolError("ERR_WORKSPACE_CORRUPT", f"revision {rev!r} ledger missing manifest_rel or manifest_sha256")
    if os.path.isabs(man_rel) or Path(man_rel).drive or ".." in man_rel.replace("\\", "/").split("/"):
        raise McpToolError("ERR_WORKSPACE_CORRUPT", f"revision {rev!r} has invalid manifest_rel")
    man_raw = ws_dir / man_rel
    _assert_no_symlink_components(man_raw, "revision manifest")
    man_real = man_raw.resolve()
    if not _verify_real_under_root(man_real, rev_dir.resolve()) or not man_real.is_file():
        raise McpToolError("ERR_REVISION_MISSING", f"revision {rev!r} manifest missing or outside revision directory")
    if not hmac.compare_digest(_sha256_file_mcp(man_real).lower(), man_sha):
        raise McpToolError("ERR_REVISION_TAMPERED", f"revision {rev!r} manifest hash mismatch")
    if stage_dir is not None:
        staged, actual_sha = _stage_verified_opju_copy(
            src,
            stage_dir,
            expected_sha256=recorded_sha,
            allowed_roots=(rev_dir.resolve(),),
            label=f"{pfx}revision_{rev}",
            pins_out=pins_out,
        )
        return staged, f"{wid}_{rev}", actual_sha
    actual_sha = _sha256_file_mcp(src).lower()
    if not hmac.compare_digest(actual_sha, recorded_sha):
        raise McpToolError(
            "ERR_REVISION_TAMPERED",
            f"revision {rev!r} project hash mismatch ({actual_sha[:12]} != {recorded_sha[:12]})",
        )
    return src, f"{wid}_{rev}", actual_sha


@server.tool(
    name="render_batch",
    description=(
        "Execute up to 16 plotting `configs` in ONE shared OriginPro session (copy-first, each item isolated under "
        "workspace `_plots/<batch_id>/item_XX/`). Sanitizes every config before execution, supports `skip_origin=True` "
        "for offline batch previews, and returns explicit `total`, `succeeded`, `failed`, `not_run` counts and per-item outputs."
    ),
)
def render_batch(
    configs: List[Dict[str, Any]],
    batch_id: str = "",
    journal_spec: str = "",
    skip_origin: bool = False,
    auto_heal: int = 1,
    continue_on_error: bool = True,
) -> CallToolResult:
    t0 = time.time()
    bid_in = str(batch_id or "").strip()
    n_cfg = len(configs) if isinstance(configs, list) else -1
    params = {
        "batch_id": bid_in,
        "count": n_cfg,
        "journal_spec": journal_spec,
        "skip_origin": bool(skip_origin),
        "auto_heal": auto_heal,
        "continue_on_error": bool(continue_on_error),
    }
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        plots_root = _plots_root(ws_root)
        if not isinstance(configs, list) or len(configs) == 0:
            raise McpToolError("ERR_INVALID_ARGUMENT", "configs must be a non-empty list of config objects")
        if len(configs) > _MAX_BATCH_CONFIGS:
            raise McpToolError(
                "ERR_INVALID_ARGUMENT",
                f"configs length ({len(configs)}) exceeds maximum batch size ({_MAX_BATCH_CONFIGS})",
            )
        js = _validate_optional_journal_spec(journal_spec, "journal_spec")
        params["journal_spec"] = js
        if type(auto_heal) is not int or not (0 <= auto_heal <= 3):
            raise McpToolError("ERR_INVALID_ARGUMENT", "auto_heal must be an integer between 0 and 3")
        bid = _validate_id(bid_in, "batch_id") if bid_in else f"batch-{uuid.uuid4().hex[:10]}"
        params["batch_id"] = bid

        batch_dir = plots_root / bid
        if _is_symlink_or_junction(batch_dir):
            raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"batch {bid!r} is a symlink or junction")
        try:
            batch_dir.resolve().relative_to(plots_root.resolve())
        except ValueError as exc:
            raise McpToolError("ERR_PATH_OUTSIDE_ROOT", f"batch {bid!r} escapes plots root") from exc

        # Phase 1: Validate & sanitize ALL batch configs 100% in memory BEFORE creating any directory or file.
        prepared_items: List[Tuple[Path, Dict[str, Any], List[Tuple[Path, str]]]] = []
        for idx, raw_cfg in enumerate(configs):
            item_dir = batch_dir / f"item_{idx + 1:02d}"
            item_pending: List[Tuple[Path, str]] = []
            sanitized_cfg = _sanitize_plot_config(raw_cfg, job_dir=item_dir, pending_writes=item_pending)
            prepared_items.append((item_dir, sanitized_cfg, item_pending))

        try:
            batch_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
        except FileExistsError:
            raise McpToolError("ERR_JOB_EXISTS", f"batch {bid!r} already exists; use a new batch_id or omit it") from None

        cfg_paths: List[Path] = []
        cfg_sha_map: Dict[str, str] = {}
        batch_pins: List[_OwnedPinnedFile] = []
        item_dirs: List[Path] = []
        plots_root_real = plots_root.resolve()
        try:
            for item_dir, sanitized_cfg, item_pending in prepared_items:
                item_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
                item_dirs.append(item_dir)
                item_staged_shas: Dict[str, str] = {}
                for p_dst, p_txt in item_pending:
                    pf_sub, sha_sub = _create_pinned_exclusive_from_chunks(
                        p_dst, (p_txt.encode("utf-8"),), allowed_root=plots_root_real
                    )
                    batch_pins.append(pf_sub)
                    item_staged_shas[str(p_dst.resolve())] = sha_sub
                if item_staged_shas:
                    sanitized_cfg["_mcp_staged_sha256s"] = item_staged_shas
                cfg_p = item_dir / "task_config.json"
                cfg_pf, cfg_sha = _create_pinned_exclusive_from_chunks(
                    cfg_p,
                    (json.dumps(sanitized_cfg, indent=2, ensure_ascii=False).encode("utf-8"),),
                    allowed_root=plots_root_real,
                )
                batch_pins.append(cfg_pf)
                cfg_paths.append(cfg_p)
                cfg_sha_map[str(cfg_p.resolve())] = cfg_sha
        except Exception:
            # Kernel-handle deletion of ONLY exact files we created + empty-dir rmdir (zero path-based unlink TOCTOU).
            for pf in reversed(batch_pins):
                pf.delete_and_close()
            for created_dir in reversed(item_dirs):
                try:
                    created_dir.rmdir()
                except OSError:
                    pass
            try:
                batch_dir.rmdir()
            except OSError:
                pass
            raise

        # Keep kernel read-only pins held across CLI consumption AND pass per-config SHA-256 map for single-fd verification.
        try:
            cli_args = (
                ["run-batch"]
                + [str(p) for p in cfg_paths]
                + ["--auto-heal", str(auto_heal), "--expected-config-sha256s", json.dumps(cfg_sha_map, ensure_ascii=False)]
            )
            if js:
                cli_args.extend(["--journal-spec", js])
            if skip_origin:
                cli_args.append("--skip-origin")
            if continue_on_error:
                cli_args.append("--continue-on-error")

            if skip_origin:
                payload = _run_cli(cli_args)
            else:
                with _native_lock(ws_root):
                    payload = _run_cli(cli_args, use_persistent_worker=True)
        finally:
            for pf in reversed(batch_pins):
                pf.release_keep()

        ws_real = ws_root.resolve()
        raw_items = list(payload.get("items") or []) if isinstance(payload.get("items"), list) else []
        attempted = len(raw_items)
        succeeded = sum(1 for it in raw_items if isinstance(it, dict) and str(it.get("status") or "").lower() == "success")
        failed = attempted - succeeded
        not_run = max(0, len(cfg_paths) - attempted)

        cfg_to_idx = {str(p.resolve()): idx_c for idx_c, p in enumerate(cfg_paths)}
        enriched_items: List[Dict[str, Any]] = []
        for idx, it in enumerate(raw_items):
            if not isinstance(it, dict):
                continue
            it_out = dict(it)
            cfg_key = str(Path(str(it_out.get("config") or "")).resolve()) if it_out.get("config") else ""
            matched_idx = cfg_to_idx.get(cfg_key, -1) if cfg_key else -1
            if 0 <= matched_idx < len(item_dirs):
                idir = item_dirs[matched_idx]
                opju_abs = _resolve_opju_from_run_payload(idir, it_out)
                it_out["item_id"] = f"{bid}/item_{matched_idx + 1:02d}"
                it_out["opju_rel"] = opju_abs.relative_to(ws_real).as_posix() if opju_abs is not None else None
                _, prevs = _extract_primary_plot_preview(idir, it_out)
                pref = idir.resolve().relative_to(ws_real).as_posix()
                it_out["previews_rel"] = [f"{pref}/{rel}" for rel in prevs]
            enriched_items.append(it_out)

        payload["batch_id"] = bid
        payload["total"] = len(cfg_paths)
        payload["succeeded"] = succeeded
        payload["failed"] = failed
        payload["not_run"] = not_run
        payload["items"] = enriched_items

        manifest_rec = {
            "schema_version": 1,
            "batch_id": bid,
            "status": payload.get("status"),
            "execution_mode": payload.get("execution_mode"),
            "total": len(cfg_paths),
            "succeeded": succeeded,
            "failed": failed,
            "not_run": not_run,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        _write_file_exclusive_only(
            batch_dir / "batch_manifest.json",
            json.dumps(manifest_rec, indent=2, ensure_ascii=False),
            allowed_root=plots_root_real,
        )
        return _tool_result(payload, tool="render_batch", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="render_batch", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="render_batch", params=params, t0=t0)


_UNCOMMITTED_SYNC_ERROR_CODES = frozenset(
    {
        "ERR_MCP_CLI_SPAWN",
        "ERR_TARGET_EXISTS_PROTECTED",
        "ERR_SYNC_LAYOUT_TARGET_MODIFIED",
        "ERR_COMPOSE_SOURCE_MUTATED",
        "ERR_REVISION_TAMPERED",
        "ERR_TARGET_SYMLINK_FORBIDDEN",
        "ERR_COMPOSE_SOURCE_ALIAS",
        "ERR_SOURCE_NOT_FOUND",
        "ERR_LAYOUT_NOT_FOUND",
        "ERR_INVALID_ARGUMENT",
    }
)


def _cleanup_export_dir_safe(out_dir: Path) -> None:
    """Remove `out_dir` (and an empty `_qa_previews` subdir) ONLY if completely empty.
    Never unlinks any file (native ops clean their own staged temp files in their own finally blocks)."""
    if not out_dir.exists() or out_dir.is_symlink() or not out_dir.is_dir():
        return
    try:
        qa_dir = out_dir / "_qa_previews"
        if qa_dir.exists() and not qa_dir.is_symlink() and qa_dir.is_dir():
            try:
                qa_dir.rmdir()
            except OSError:
                pass
        out_dir.rmdir()
    except OSError:
        pass


@server.tool(
    name="export_compose",
    description=(
        "Read-only EMF-free WYSIWYG re-exporter for a live-linked OriginPro `compose_figure` `.opju` (preserves user "
        "GUI layout edits). Accepts `project_path`, `plot_job_id`, or `workspace_id` (+ optional `revision`), writes "
        "`.tif` or `.png` under workspace `_exports/<export_id>/`, and optionally attaches a QA preview image."
    ),
)
def export_compose(
    project_path: str = "",
    plot_job_id: str = "",
    workspace_id: str = "",
    revision: str = "",
    layout_name: str = "",
    format: str = "tif",
    dpi: int = 300,
    crop: str = "tight_in_page",
    trim_pad_px: int = 24,
    width_mm: Optional[float] = None,
    tag_size_pt: Optional[float] = None,
    layout_backend: str = "auto",
    include_preview: bool = True,
    export_id: str = "",
) -> CallToolResult:
    t0 = time.time()
    fmt = str(format or "tif").strip().lower().lstrip(".")
    crop_m = str(crop or "tight_in_page").strip().lower()
    backend = str(layout_backend or "auto").strip().lower()
    ln = str(layout_name or "").strip()
    eid_in = str(export_id or "").strip()
    params = {
        "project_path": str(project_path or "").strip(),
        "plot_job_id": str(plot_job_id or "").strip(),
        "workspace_id": str(workspace_id or "").strip(),
        "revision": str(revision or "").strip(),
        "layout_name": ln,
        "format": fmt,
        "dpi": dpi,
        "crop": crop_m,
        "trim_pad_px": trim_pad_px,
        "width_mm": width_mm,
        "tag_size_pt": tag_size_pt,
        "layout_backend": backend,
        "include_preview": bool(include_preview),
        "export_id": eid_in,
    }
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        eroot = _exports_root(ws_root)
        if fmt not in ("tif", "png"):
            raise McpToolError("ERR_INVALID_ARGUMENT", "format must be 'tif' or 'png'")
        if type(dpi) is not int or not (72 <= dpi <= 1200):
            raise McpToolError("ERR_INVALID_ARGUMENT", "dpi must be an integer between 72 and 1200")
        if crop_m not in ("tight_in_page", "page", "tight"):
            raise McpToolError("ERR_INVALID_ARGUMENT", "crop must be 'tight_in_page', 'page', or 'tight'")
        if type(trim_pad_px) is not int or not (0 <= trim_pad_px <= 400):
            raise McpToolError("ERR_INVALID_ARGUMENT", "trim_pad_px must be an integer between 0 and 400")
        if backend not in ("auto", "emf_free_direct", "native_expgraph"):
            raise McpToolError("ERR_INVALID_ARGUMENT", "layout_backend must be 'auto', 'emf_free_direct', or 'native_expgraph'")
        if ln and (len(ln) > 128 or "\x00" in ln):
            raise McpToolError("ERR_INVALID_ARGUMENT", "layout_name must be a bounded Origin LayoutPage name")
        if width_mm is not None and (isinstance(width_mm, bool) or not (20.0 <= float(width_mm) <= 600.0)):
            raise McpToolError("ERR_INVALID_ARGUMENT", "width_mm must be between 20 and 600 mm")
        if tag_size_pt is not None and (isinstance(tag_size_pt, bool) or not (4.0 <= float(tag_size_pt) <= 72.0)):
            raise McpToolError("ERR_INVALID_ARGUMENT", "tag_size_pt must be between 4 and 72 pt")

        eid = _validate_id(eid_in, "export_id") if eid_in else f"compose_{uuid.uuid4().hex[:10]}"
        out_dir = eroot / eid
        stage_dir = eroot / f".stage_compose_{uuid.uuid4().hex[:10]}"
        stage_dir_created = False
        stage_pins: List[_OwnedPinnedFile] = []
        out_dir_created = False
        out_img: Optional[Path] = None
        try:
            with _native_lock(ws_root):
                if out_dir.exists():
                    raise McpToolError("ERR_EXPORT_EXISTS", f"export_id {eid!r} already exists; choose a new export_id")
                _assert_no_symlink_components(out_dir, "export output directory")
                stage_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
                stage_dir_created = True
                src, stem, src_sha = _resolve_opju_source_staged(
                    ws_root,
                    project_path=project_path,
                    plot_job_id=plot_job_id,
                    workspace_id=workspace_id,
                    revision=revision,
                    stage_dir=stage_dir,
                    pins_out=stage_pins,
                )
                out_dir.mkdir(parents=False, exist_ok=False)
                out_dir_created = True
                safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")[:48] or "composed_figure"
                out_img = out_dir / f"{safe_stem}.{fmt}"

                cli_args = [
                    "export-compose",
                    str(src),
                    "-o",
                    str(out_img),
                    "--dpi",
                    str(dpi),
                    "--crop",
                    crop_m,
                    "--trim-pad-px",
                    str(trim_pad_px),
                    "--layout-backend",
                    backend,
                ]
                if src_sha:
                    cli_args.extend(["--expected-src-sha256", src_sha])
                if ln:
                    cli_args.extend(["--layout-name", ln])
                if width_mm is not None:
                    cli_args.extend(["--width-mm", str(float(width_mm))])
                if tag_size_pt is not None:
                    cli_args.extend(["--tag-size-pt", str(float(tag_size_pt))])
                if include_preview:
                    cli_args.append("--qa-preview")

                payload = _run_cli(cli_args, use_persistent_worker=True)
        except Exception:
            if out_dir_created:
                _cleanup_export_dir_safe(out_dir)
            raise
        finally:
            for pf in reversed(stage_pins):
                pf.delete_and_close()
            if stage_dir_created:
                try:
                    stage_dir.rmdir()
                except OSError:
                    pass

        assert out_img is not None

        if payload.get("status") != "success":
            _cleanup_export_dir_safe(out_dir)
            return _tool_result(payload, tool="export_compose", params=params, t0=t0, relativize_roots=(ws_root, roots))

        if str(payload.get("execution_mode") or "").strip().lower() != "origin_native":
            non_nat_ec = dict(payload)
            non_nat_ec["status"] = "error"
            non_nat_ec["error_code"] = "ERR_EXPORT_NOT_NATIVE"
            non_nat_ec["detail"] = "Refusing to accept export_compose success without execution_mode=='origin_native'."
            non_nat_ec["export_id"] = eid
            return _tool_result(non_nat_ec, tool="export_compose", params=params, t0=t0, relativize_roots=(ws_root, roots))
        if not (out_img.exists() and not _is_symlink_or_junction(out_img) and out_img.is_file() and out_img.stat().st_size > 0):
            miss_ec = dict(payload)
            miss_ec["status"] = "error"
            miss_ec["error_code"] = "ERR_EXPORT_MISSING_OUTPUT"
            miss_ec["detail"] = f"Expected export output '{out_img.name}' is missing or empty after CLI success."
            miss_ec["export_id"] = eid
            return _tool_result(miss_ec, tool="export_compose", params=params, t0=t0, relativize_roots=(ws_root, roots))
        exp_ec_sha = str(payload.get("output_sha256") or "").strip().lower()
        if not exp_ec_sha:
            nodig_ec = dict(payload)
            nodig_ec["status"] = "error"
            nodig_ec["error_code"] = "ERR_EXPORT_MISSING_DIGEST"
            nodig_ec["detail"] = f"Native export_compose receipt missing mandatory output_sha256 for '{out_img.name}'."
            nodig_ec["export_id"] = eid
            return _tool_result(nodig_ec, tool="export_compose", params=params, t0=t0, relativize_roots=(ws_root, roots))
        ec_sha_ok = False
        try:
            ec_sha_ok = hmac.compare_digest(
                _sha256_file_mcp(out_img, allowed_roots=(out_dir.resolve(),), label=out_img.name).lower(),
                exp_ec_sha,
            )
        except (OSError, McpToolError):
            ec_sha_ok = False
        if not ec_sha_ok:
            bad_ec = dict(payload)
            bad_ec["status"] = "error"
            bad_ec["error_code"] = "ERR_EXPORT_HASH_MISMATCH"
            bad_ec["detail"] = f"Export output '{out_img.name}' failed SHA-256 verification against native receipt."
            bad_ec["export_id"] = eid
            return _tool_result(bad_ec, tool="export_compose", params=params, t0=t0, relativize_roots=(ws_root, roots))

        ws_real = ws_root.resolve()
        payload["export_id"] = eid
        if out_img.is_file():
            payload["output_rel"] = out_img.resolve().relative_to(ws_real).as_posix()
        prev_path: Optional[Path] = None
        qa_raw = payload.get("qa_preview_jpg") or payload.get("qa_preview")
        if isinstance(qa_raw, str) and qa_raw.strip():
            cand_p = Path(qa_raw.strip()).resolve()
            if cand_p.is_file() and _verify_real_under_root(cand_p, out_dir.resolve()):
                prev_path = cand_p
                payload["qa_preview_rel"] = cand_p.relative_to(ws_real).as_posix()
        img_ok = bool(include_preview and prev_path is not None and prev_path.is_file())
        payload["image_included"] = img_ok
        clean_payload = _relativize_payload_paths(payload, ws_root=ws_root, input_roots=roots)
        _record_call(
            "export_compose",
            params,
            {"status": clean_payload.get("status"), "export_id": eid, "output_rel": clean_payload.get("output_rel"), "image_included": img_ok},
            time.time() - t0,
        )
        content: List[Any] = [TextContent(type="text", text=json.dumps(clean_payload, ensure_ascii=False))]
        if img_ok and prev_path is not None:
            content.append(Image(path=str(prev_path)).to_image_content())
        return CallToolResult(content=content, is_error=False)
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="export_compose", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="export_compose", params=params, t0=t0)


@server.tool(
    name="sync_layout",
    description=(
        "Copy-first 1:1 LayoutPage geometry & tag synchronizer from a hand-tuned reference compose `.opju` to a "
        "target compose `.opju`. Always writes a new synced `.opju` under workspace `_exports/<export_id>/` (never "
        "modifies reference or target). Optionally exports an EMF-free `.tif`."
    ),
)
def sync_layout(
    reference_project_path: str = "",
    reference_plot_job_id: str = "",
    reference_workspace_id: str = "",
    reference_revision: str = "",
    target_project_path: str = "",
    target_plot_job_id: str = "",
    target_workspace_id: str = "",
    target_revision: str = "",
    layout_name: str = "",
    sync_tags: bool = True,
    tag_size_pt: Optional[float] = None,
    panel_map: Optional[Dict[str, str]] = None,
    export_tif: bool = False,
    dpi: int = 300,
    crop: str = "tight_in_page",
    export_id: str = "",
) -> CallToolResult:
    t0 = time.time()
    ln = str(layout_name or "").strip()
    crop_m = str(crop or "tight_in_page").strip().lower()
    eid_in = str(export_id or "").strip()
    params = {
        "reference_project_path": str(reference_project_path or "").strip(),
        "reference_plot_job_id": str(reference_plot_job_id or "").strip(),
        "reference_workspace_id": str(reference_workspace_id or "").strip(),
        "target_project_path": str(target_project_path or "").strip(),
        "target_plot_job_id": str(target_plot_job_id or "").strip(),
        "target_workspace_id": str(target_workspace_id or "").strip(),
        "layout_name": ln,
        "sync_tags": bool(sync_tags),
        "tag_size_pt": tag_size_pt,
        "panel_map": panel_map,
        "export_tif": bool(export_tif),
        "dpi": dpi,
        "crop": crop_m,
        "export_id": eid_in,
    }
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        eroot = _exports_root(ws_root)
        if type(dpi) is not int or not (72 <= dpi <= 1200):
            raise McpToolError("ERR_INVALID_ARGUMENT", "dpi must be an integer between 72 and 1200")
        if crop_m not in ("tight_in_page", "page", "tight"):
            raise McpToolError("ERR_INVALID_ARGUMENT", "crop must be 'tight_in_page', 'page', or 'tight'")
        if ln and (len(ln) > 128 or "\x00" in ln):
            raise McpToolError("ERR_INVALID_ARGUMENT", "layout_name must be a bounded Origin LayoutPage name")
        if tag_size_pt is not None and (isinstance(tag_size_pt, bool) or not (4.0 <= float(tag_size_pt) <= 72.0)):
            raise McpToolError("ERR_INVALID_ARGUMENT", "tag_size_pt must be between 4 and 72 pt")

        clean_pmap: Optional[Dict[str, str]] = None
        if panel_map is not None:
            if not isinstance(panel_map, dict) or not panel_map or len(panel_map) > 64:
                raise McpToolError("ERR_INVALID_ARGUMENT", "panel_map must be a non-empty dict of 1..64 target->reference panel names")
            clean_pmap = {}
            seen_vals: set[str] = set()
            for pk, pv in panel_map.items():
                sk = str(pk or "").strip()
                sv = str(pv or "").strip()
                if not sk or not sv or len(sk) > 128 or len(sv) > 128 or "\x00" in sk or "\x00" in sv:
                    raise McpToolError("ERR_INVALID_ARGUMENT", "panel_map keys and values must be non-empty bounded panel names")
                if sk in clean_pmap:
                    raise McpToolError("ERR_INVALID_ARGUMENT", f"panel_map has duplicate target panel key {sk!r}")
                if sv in seen_vals:
                    raise McpToolError("ERR_INVALID_ARGUMENT", f"panel_map must be 1:1; duplicate reference panel {sv!r}")
                seen_vals.add(sv)
                clean_pmap[sk] = sv

        eid = _validate_id(eid_in, "export_id") if eid_in else f"sync_{uuid.uuid4().hex[:10]}"
        out_dir = eroot / eid
        stage_dir = eroot / f".stage_sync_{uuid.uuid4().hex[:10]}"
        stage_dir_created = False
        stage_pins: List[_OwnedPinnedFile] = []
        out_dir_created = False
        out_opju: Optional[Path] = None
        out_tif: Optional[Path] = None
        ws_real = ws_root.resolve()

        def _is_committed_file(p_cand: Optional[Path]) -> bool:
            return (
                p_cand is not None
                and p_cand.exists()
                and not _is_symlink_or_junction(p_cand)
                and p_cand.is_file()
                and p_cand.stat().st_size > 0
            )

        def _recover_committed_sync_payload(err_payload: Dict[str, Any]) -> Optional[CallToolResult]:
            # 1. Explicit native uncommitted receipt or pre-launch / protected-collision error -> NEVER claim committed!
            if err_payload.get("opju_committed") is False or err_payload.get("error_code") in _UNCOMMITTED_SYNC_ERROR_CODES:
                return None
            opju_present = _is_committed_file(out_opju)
            tif_present = bool(export_tif) and _is_committed_file(out_tif)

            # 2. Native ops explicitly claimed `opju_committed=True`: require origin_native + mandatory output_sha256 + streaming disk match!
            if err_payload.get("opju_committed") is True:
                if str(err_payload.get("execution_mode") or "").strip().lower() != "origin_native":
                    non_nat_err = dict(err_payload)
                    non_nat_err["status"] = "error"
                    non_nat_err["original_error_code"] = err_payload.get("error_code")
                    non_nat_err["error_code"] = "ERR_SYNC_LAYOUT_NOT_NATIVE"
                    non_nat_err["opju_committed"] = False
                    non_nat_err["tif_committed"] = False
                    non_nat_err["commit_status"] = "unverified_non_native"
                    non_nat_err["partial_success"] = False
                    non_nat_err["export_id"] = eid
                    non_nat_err.pop("output_opju_rel", None)
                    non_nat_err.pop("export_tif_rel", None)
                    return _tool_result(non_nat_err, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))
                if not opju_present or out_opju is None:
                    miss_pay = dict(err_payload)
                    miss_pay["status"] = "error"
                    miss_pay["original_error_code"] = err_payload.get("error_code")
                    miss_pay["error_code"] = "ERR_SYNC_LAYOUT_MISSING_OUTPUT"
                    miss_pay["opju_committed"] = False
                    miss_pay["tif_committed"] = False
                    miss_pay["commit_status"] = "missing_artifact"
                    miss_pay["partial_success"] = False
                    miss_pay["export_id"] = eid
                    miss_pay.pop("output_opju_rel", None)
                    miss_pay.pop("export_tif_rel", None)
                    return _tool_result(miss_pay, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))

                exp_sha_out = str(err_payload.get("output_sha256") or "").strip().lower()
                if not exp_sha_out:
                    nodig_pay = dict(err_payload)
                    nodig_pay["status"] = "error"
                    nodig_pay["original_error_code"] = err_payload.get("error_code")
                    nodig_pay["error_code"] = "ERR_SYNC_LAYOUT_MISSING_DIGEST"
                    nodig_pay["opju_committed"] = None
                    nodig_pay["tif_committed"] = None if tif_present else False
                    nodig_pay["commit_status"] = "unknown_artifact_present"
                    nodig_pay["partial_success"] = False
                    nodig_pay["export_id"] = eid
                    nodig_pay["preserved_output_dir"] = True
                    nodig_pay["output_opju_present"] = True
                    nodig_pay["existing_opju_rel"] = out_opju.resolve().relative_to(ws_real).as_posix()
                    nodig_pay.pop("output_opju_rel", None)
                    nodig_pay.pop("export_tif_rel", None)
                    if tif_present and out_tif is not None:
                        nodig_pay["export_tif_present"] = True
                        nodig_pay["existing_tif_rel"] = out_tif.resolve().relative_to(ws_real).as_posix()
                    return _tool_result(nodig_pay, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))

                sha_ok = False
                try:
                    sha_ok = hmac.compare_digest(
                        _sha256_file_mcp(out_opju, allowed_roots=(out_dir.resolve(),), label=out_opju.name).lower(),
                        exp_sha_out,
                    )
                except (OSError, McpToolError):
                    sha_ok = False
                if not sha_ok:
                    bad_pay = dict(err_payload)
                    bad_pay["status"] = "error"
                    bad_pay["original_error_code"] = err_payload.get("error_code")
                    bad_pay["error_code"] = "ERR_SYNC_LAYOUT_HASH_MISMATCH"
                    bad_pay["detail"] = (
                        f"Synced output '{out_opju.name}' failed SHA-256 verification against native commit receipt; "
                        "preserved untouched on disk without claiming commit."
                    )
                    bad_pay["opju_committed"] = False
                    bad_pay["tif_committed"] = False
                    bad_pay["commit_status"] = "hash_mismatch"
                    bad_pay["partial_success"] = False
                    bad_pay["export_id"] = eid
                    bad_pay["preserved_output_dir"] = True
                    bad_pay["existing_opju_rel"] = out_opju.resolve().relative_to(ws_real).as_posix()
                    bad_pay.pop("output_opju_rel", None)
                    bad_pay.pop("export_tif_rel", None)
                    if tif_present and out_tif is not None:
                        bad_pay["export_tif_present"] = True
                        bad_pay["existing_tif_rel"] = out_tif.resolve().relative_to(ws_real).as_posix()
                    return _tool_result(bad_pay, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))

                exp_tif_sha = str(err_payload.get("export_sha256") or "").strip().lower()
                if not exp_tif_sha and isinstance(err_payload.get("export"), dict):
                    exp_tif_sha = str(err_payload["export"].get("output_sha256") or "").strip().lower()
                tif_hash_ok = False
                if tif_present and out_tif is not None and exp_tif_sha:
                    try:
                        tif_hash_ok = hmac.compare_digest(
                            _sha256_file_mcp(out_tif, allowed_roots=(out_dir.resolve(),), label=out_tif.name).lower(),
                            exp_tif_sha,
                        )
                    except (OSError, McpToolError):
                        tif_hash_ok = False
                # Require explicit native `tif_committed is True` AND non-empty matching `export_sha256`!
                tif_committed_ok = (
                    tif_present
                    and err_payload.get("tif_committed") is True
                    and bool(exp_tif_sha)
                    and not bool(err_payload.get("export_failed"))
                    and err_payload.get("export_error_code") != "ERR_TARGET_EXISTS_PROTECTED"
                    and tif_hash_ok
                )
                rec_pay = dict(err_payload)
                rec_pay["opju_committed"] = True
                rec_pay["commit_status"] = "committed"
                rec_pay["export_id"] = eid
                rec_pay["output_opju_rel"] = out_opju.resolve().relative_to(ws_real).as_posix()
                if tif_committed_ok and out_tif is not None:
                    rec_pay["export_tif_rel"] = out_tif.resolve().relative_to(ws_real).as_posix()
                    rec_pay["tif_committed"] = True
                elif tif_present and out_tif is not None and not bool(err_payload.get("export_failed")) and err_payload.get("tif_committed") is not False:
                    rec_pay["tif_committed"] = False if (err_payload.get("tif_committed") is True and not tif_hash_ok) else None
                    rec_pay["export_tif_present"] = True
                    rec_pay["existing_tif_rel"] = out_tif.resolve().relative_to(ws_real).as_posix()
                    rec_pay.pop("export_tif_rel", None)
                else:
                    rec_pay["tif_committed"] = False
                    rec_pay.pop("export_tif_rel", None)
                    if tif_present and out_tif is not None:
                        rec_pay["export_tif_present"] = True
                rec_pay["partial_success"] = True
                return _tool_result(rec_pay, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))

            if not opju_present and not tif_present:
                return None

            # 3. Unstructured post-launch failure (worker crash / timeout / bad JSON) where file(s) exist on disk
            # without native provenance receipt: preserve files untouched and report commit_status="unknown_artifact_present"
            # (NEVER fabricate opju_committed=True / tif_committed=True / partial_success=True).
            unk_pay = dict(err_payload)
            unk_pay["opju_committed"] = None
            unk_pay["commit_status"] = "unknown_artifact_present"
            unk_pay["partial_success"] = False
            unk_pay["export_id"] = eid
            unk_pay["preserved_output_dir"] = True
            if opju_present and out_opju is not None:
                unk_pay["output_opju_present"] = True
                unk_pay["existing_opju_rel"] = out_opju.resolve().relative_to(ws_real).as_posix()
            if tif_present and out_tif is not None:
                unk_pay["tif_committed"] = None
                unk_pay["export_tif_present"] = True
                unk_pay["existing_tif_rel"] = out_tif.resolve().relative_to(ws_real).as_posix()
            return _tool_result(unk_pay, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))

        try:
            with _native_lock(ws_root):
                if out_dir.exists():
                    raise McpToolError("ERR_EXPORT_EXISTS", f"export_id {eid!r} already exists; choose a new export_id")
                _assert_no_symlink_components(out_dir, "export output directory")
                stage_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
                stage_dir_created = True
                ref_src, _, ref_sha = _resolve_opju_source_staged(
                    ws_root,
                    project_path=reference_project_path,
                    plot_job_id=reference_plot_job_id,
                    workspace_id=reference_workspace_id,
                    revision=reference_revision,
                    label_prefix="reference",
                    stage_dir=stage_dir,
                    pins_out=stage_pins,
                )
                tgt_src, tgt_stem, tgt_sha = _resolve_opju_source_staged(
                    ws_root,
                    project_path=target_project_path,
                    plot_job_id=target_plot_job_id,
                    workspace_id=target_workspace_id,
                    revision=target_revision,
                    label_prefix="target",
                    stage_dir=stage_dir,
                    pins_out=stage_pins,
                )
                out_dir.mkdir(parents=False, exist_ok=False)
                out_dir_created = True
                safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", tgt_stem).strip("._-")[:44] or "synced_layout"
                out_opju = out_dir / f"{safe_stem}_synced.opju"
                out_tif = out_dir / f"{safe_stem}_synced.tif"

                cli_args = [
                    "sync-layout",
                    "--from",
                    str(ref_src),
                    "--to",
                    str(tgt_src),
                    "-o",
                    str(out_opju),
                    "--dpi",
                    str(dpi),
                    "--crop",
                    crop_m,
                ]
                if ref_sha:
                    cli_args.extend(["--expected-from-sha256", ref_sha])
                if tgt_sha:
                    cli_args.extend(["--expected-to-sha256", tgt_sha])
                if ln:
                    cli_args.extend(["--layout-name", ln])
                if not sync_tags:
                    cli_args.append("--no-sync-tags")
                if tag_size_pt is not None:
                    cli_args.extend(["--tag-size-pt", str(float(tag_size_pt))])
                if clean_pmap is not None:
                    cli_args.extend(["--panel-map", json.dumps(clean_pmap, ensure_ascii=False)])
                if export_tif:
                    cli_args.extend(["--export-tif", str(out_tif)])

                payload = _run_cli(cli_args, use_persistent_worker=True)
        except McpToolError as exc:
            if out_dir_created:
                recovered = _recover_committed_sync_payload(
                    {
                        "status": "error",
                        "error_code": exc.code,
                        "detail": exc.detail,
                    }
                )
                if recovered is not None:
                    return recovered
                _cleanup_export_dir_safe(out_dir)
            raise
        except Exception as exc:
            if out_dir_created:
                recovered = _recover_committed_sync_payload(
                    {
                        "status": "error",
                        "error_code": "ERR_MCP_INTERNAL",
                        "detail": f"{type(exc).__name__}: {exc}",
                    }
                )
                if recovered is not None:
                    return recovered
                _cleanup_export_dir_safe(out_dir)
            raise
        finally:
            for pf in reversed(stage_pins):
                pf.delete_and_close()
            if stage_dir_created:
                try:
                    stage_dir.rmdir()
                except OSError:
                    pass

        assert out_opju is not None and out_tif is not None
        if payload.get("status") != "success":
            recovered = _recover_committed_sync_payload(payload)
            if recovered is not None:
                return recovered
            _cleanup_export_dir_safe(out_dir)
            return _tool_result(payload, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))

        # Unified final receipt verification on success path: require origin_native + mandatory OPJU/TIFF streaming digests!
        if str(payload.get("execution_mode") or "").strip().lower() != "origin_native":
            non_nat_ok = dict(payload)
            non_nat_ok["status"] = "error"
            non_nat_ok["error_code"] = "ERR_SYNC_LAYOUT_NOT_NATIVE"
            non_nat_ok["detail"] = "Refusing to accept sync_layout success without execution_mode=='origin_native'."
            non_nat_ok["opju_committed"] = False
            non_nat_ok["tif_committed"] = False
            non_nat_ok["commit_status"] = "unverified_non_native"
            non_nat_ok["partial_success"] = False
            non_nat_ok["export_id"] = eid
            non_nat_ok.pop("output_opju_rel", None)
            non_nat_ok.pop("export_tif_rel", None)
            return _tool_result(non_nat_ok, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))

        if payload.get("opju_committed") is not True or not _is_committed_file(out_opju):
            miss_ok = dict(payload)
            miss_ok["status"] = "error"
            miss_ok["error_code"] = (
                "ERR_SYNC_LAYOUT_UNCOMMITTED" if payload.get("opju_committed") is not True else "ERR_SYNC_LAYOUT_MISSING_OUTPUT"
            )
            miss_ok["detail"] = f"Synced output '{out_opju.name}' is missing or unconfirmed after CLI success."
            miss_ok["opju_committed"] = False
            miss_ok["tif_committed"] = False
            miss_ok["commit_status"] = "missing_artifact"
            miss_ok["partial_success"] = False
            miss_ok["export_id"] = eid
            miss_ok.pop("output_opju_rel", None)
            miss_ok.pop("export_tif_rel", None)
            return _tool_result(miss_ok, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))

        exp_sha_ok = str(payload.get("output_sha256") or "").strip().lower()
        if not exp_sha_ok:
            nodig_ok = dict(payload)
            nodig_ok["status"] = "error"
            nodig_ok["error_code"] = "ERR_SYNC_LAYOUT_MISSING_DIGEST"
            nodig_ok["detail"] = f"Native sync_layout receipt missing mandatory output_sha256 for '{out_opju.name}'."
            nodig_ok["opju_committed"] = False
            nodig_ok["tif_committed"] = False
            nodig_ok["commit_status"] = "missing_digest"
            nodig_ok["partial_success"] = False
            nodig_ok["export_id"] = eid
            nodig_ok["existing_opju_rel"] = out_opju.resolve().relative_to(ws_real).as_posix()
            nodig_ok.pop("output_opju_rel", None)
            nodig_ok.pop("export_tif_rel", None)
            return _tool_result(nodig_ok, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))

        ok_sha_match = False
        try:
            ok_sha_match = hmac.compare_digest(
                _sha256_file_mcp(out_opju, allowed_roots=(out_dir.resolve(),), label=out_opju.name).lower(),
                exp_sha_ok,
            )
        except (OSError, McpToolError):
            ok_sha_match = False
        if not ok_sha_match:
            bad_ok = dict(payload)
            bad_ok["status"] = "error"
            bad_ok["error_code"] = "ERR_SYNC_LAYOUT_HASH_MISMATCH"
            bad_ok["detail"] = f"Synced output '{out_opju.name}' failed SHA-256 verification against native receipt."
            bad_ok["opju_committed"] = False
            bad_ok["tif_committed"] = False
            bad_ok["commit_status"] = "hash_mismatch"
            bad_ok["partial_success"] = False
            bad_ok["export_id"] = eid
            bad_ok["existing_opju_rel"] = out_opju.resolve().relative_to(ws_real).as_posix()
            bad_ok.pop("output_opju_rel", None)
            bad_ok.pop("export_tif_rel", None)
            return _tool_result(bad_ok, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))

        payload["export_id"] = eid
        payload["opju_committed"] = True
        payload["commit_status"] = "committed"
        payload["output_opju_rel"] = out_opju.resolve().relative_to(ws_real).as_posix()
        if export_tif:
            # Never allow nested export.status=='success' to override an explicit `tif_committed is False` or missing `tif_committed is True`!
            tif_ok_receipt = (payload.get("tif_committed") is True) and not bool(payload.get("export_failed"))
            if not _is_committed_file(out_tif):
                miss_tif = dict(payload)
                miss_tif["status"] = "error"
                miss_tif["error_code"] = "ERR_SYNC_LAYOUT_MISSING_EXPORT"
                miss_tif["detail"] = (
                    f"Synced .opju verified, but requested TIFF '{out_tif.name}' is missing or empty on disk."
                )
                miss_tif["tif_committed"] = False
                miss_tif["partial_success"] = True
                miss_tif.pop("export_tif_rel", None)
                return _tool_result(miss_tif, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))
            if not tif_ok_receipt:
                unv_tif = dict(payload)
                unv_tif["status"] = "error"
                unv_tif["error_code"] = "ERR_SYNC_LAYOUT_EXPORT_UNVERIFIED"
                unv_tif["detail"] = (
                    f"Synced .opju verified, but TIFF '{out_tif.name}' lacks explicit native tif_committed=True confirmation."
                )
                unv_tif["tif_committed"] = False if payload.get("tif_committed") is False else None
                unv_tif["export_tif_present"] = True
                unv_tif["existing_tif_rel"] = out_tif.resolve().relative_to(ws_real).as_posix()
                unv_tif["partial_success"] = True
                unv_tif.pop("export_tif_rel", None)
                return _tool_result(unv_tif, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))
            exp_tif_sha_ok = str(payload.get("export_sha256") or "").strip().lower()
            if not exp_tif_sha_ok and isinstance(payload.get("export"), dict):
                exp_tif_sha_ok = str(payload["export"].get("output_sha256") or "").strip().lower()
            if not exp_tif_sha_ok:
                nodig_tif = dict(payload)
                nodig_tif["status"] = "error"
                nodig_tif["error_code"] = "ERR_SYNC_LAYOUT_EXPORT_MISSING_DIGEST"
                nodig_tif["detail"] = f"Synced .opju verified, but native TIFF receipt is missing mandatory export_sha256."
                nodig_tif["tif_committed"] = False
                nodig_tif["export_tif_present"] = True
                nodig_tif["existing_tif_rel"] = out_tif.resolve().relative_to(ws_real).as_posix()
                nodig_tif["partial_success"] = True
                nodig_tif.pop("export_tif_rel", None)
                return _tool_result(nodig_tif, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))
            tif_ok_sha = False
            try:
                tif_ok_sha = hmac.compare_digest(
                    _sha256_file_mcp(out_tif, allowed_roots=(out_dir.resolve(),), label=out_tif.name).lower(),
                    exp_tif_sha_ok,
                )
            except (OSError, McpToolError):
                tif_ok_sha = False
            if not tif_ok_sha:
                bad_tif = dict(payload)
                bad_tif["status"] = "error"
                bad_tif["error_code"] = "ERR_SYNC_LAYOUT_EXPORT_HASH_MISMATCH"
                bad_tif["detail"] = (
                    f"Synced .opju verified, but exported TIFF '{out_tif.name}' failed SHA-256 verification."
                )
                bad_tif["tif_committed"] = False
                bad_tif["export_tif_present"] = True
                bad_tif["existing_tif_rel"] = out_tif.resolve().relative_to(ws_real).as_posix()
                bad_tif["partial_success"] = True
                bad_tif.pop("export_tif_rel", None)
                return _tool_result(bad_tif, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))
            payload["tif_committed"] = True
            payload["export_tif_rel"] = out_tif.resolve().relative_to(ws_real).as_posix()
        return _tool_result(payload, tool="sync_layout", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="sync_layout", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="sync_layout", params=params, t0=t0)


# ---------------------------------------------------------------------------
# Interactive .opju edit-workspace tools (5)
@server.tool(
    name="export_ppt",
    description=(
        "Copy-first export OriginPro graph/layout pages into a Microsoft PowerPoint `.pptx` file as native editable "
        "OLE objects (double-click inside PowerPoint to edit in OriginPro). Accepts `project_path` (relative to input root), "
        "`plot_job_id` (from `render_plot`), or `workspace_id` (plus optional `revision`) from an edit workspace. "
        "Writes to workspace `_exports/<export_id>/` and never modifies the source project."
    ),
)
def export_ppt(
    project_path: str = "",
    plot_job_id: str = "",
    workspace_id: str = "",
    revision: str = "",
    pages: Optional[List[str]] = None,
    slide_size: str = "16:9",
    template_path: str = "",
    export_id: str = "",
    prefer_layout: bool = False,
    ppt_mode: str = "origin_ole",
) -> CallToolResult:
    t0 = time.time()
    pp = str(project_path or "").strip()
    pjid = str(plot_job_id or "").strip()
    wid_in = str(workspace_id or "").strip()
    rev_in = str(revision or "").strip()
    tpl_in = str(template_path or "").strip()
    eid_in = str(export_id or "").strip()
    ssz = str(slide_size or "16:9").strip()
    pref_lay = bool(prefer_layout)
    pmode = str(ppt_mode or "origin_ole").strip().lower()
    req_pages = [str(p).strip() for p in pages if str(p).strip()] if isinstance(pages, list) else []
    params = {
        "project_path": pp,
        "plot_job_id": pjid,
        "workspace_id": wid_in,
        "revision": rev_in,
        "pages": req_pages or None,
        "slide_size": ssz,
        "template_path": tpl_in,
        "export_id": eid_in,
        "prefer_layout": pref_lay,
        "ppt_mode": pmode,
    }
    try:
        ws_root = _workspace_root()
        roots = _input_roots()
        eroot = _exports_root(ws_root)
        sources_set = sum(1 for v in (pp, pjid, wid_in) if v)
        if sources_set != 1:
            raise McpToolError(
                "ERR_INVALID_ARGUMENT",
                "provide exactly one of project_path, plot_job_id, or workspace_id",
            )
        if ssz not in ("16:9", "4:3"):
            raise McpToolError("ERR_INVALID_ARGUMENT", "slide_size must be '16:9' or '4:3'")
        if pmode not in ("origin_ole", "image_300dpi"):
            raise McpToolError("ERR_INVALID_ARGUMENT", "ppt_mode must be 'origin_ole' or 'image_300dpi'")
        if len(req_pages) > 64 or any(len(p) > 128 or "," in p or "\x00" in p for p in req_pages):
            raise McpToolError("ERR_INVALID_ARGUMENT", "pages must contain bounded Origin page names without commas")

        eid = _validate_id(eid_in, "export_id") if eid_in else f"ppt_{uuid.uuid4().hex[:10]}"
        out_dir = eroot / eid
        stage_dir = eroot / f".stage_ppt_{uuid.uuid4().hex[:10]}"
        stage_dir_created = False
        stage_pins: List[_OwnedPinnedFile] = []
        out_dir_created = False
        out_pptx: Optional[Path] = None
        try:
            with _native_lock(ws_root):
                if out_dir.exists():
                    raise McpToolError("ERR_EXPORT_EXISTS", f"export_id {eid!r} already exists; choose a new export_id")
                _assert_no_symlink_components(out_dir, "export output directory")
                stage_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
                stage_dir_created = True
                src, stem, src_sha = _resolve_opju_source_staged(
                    ws_root,
                    project_path=pp,
                    plot_job_id=pjid,
                    workspace_id=wid_in,
                    revision=rev_in,
                    stage_dir=stage_dir,
                    pins_out=stage_pins,
                )
                tpl_resolved: Optional[Path] = None
                if tpl_in:
                    tpl_resolved = _resolve_input_file(
                        tpl_in,
                        allowed_exts=frozenset({".pptx", ".potx"}),
                        label="template_path",
                    )
                out_dir.mkdir(parents=False, exist_ok=False)
                out_dir_created = True
                safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")[:48] or "origin_figures"
                out_pptx = out_dir / f"{safe_stem}.pptx"

                cli_args = ["export-ppt", str(src), "-o", str(out_pptx), "--slide-size", ssz, "--ppt-mode", pmode]
                if src_sha:
                    cli_args.extend(["--expected-src-sha256", src_sha])
                if pref_lay:
                    cli_args.append("--prefer-layout")
                if req_pages:
                    cli_args.extend(["--pages", ",".join(req_pages)])
                if tpl_resolved is not None:
                    cli_args.extend(["--template-pptx", str(tpl_resolved)])

                payload = _run_cli(cli_args, use_persistent_worker=True)
        except Exception:
            if out_dir_created:
                _cleanup_export_dir_safe(out_dir)
            raise
        finally:
            for pf in reversed(stage_pins):
                pf.delete_and_close()
            if stage_dir_created:
                try:
                    stage_dir.rmdir()
                except OSError:
                    pass

        assert out_pptx is not None

        if payload.get("status") != "success":
            _cleanup_export_dir_safe(out_dir)
            return _tool_result(payload, tool="export_ppt", params=params, t0=t0, relativize_roots=(ws_root, roots))

        if str(payload.get("execution_mode") or "").strip().lower() != "origin_native":
            non_nat_ppt = dict(payload)
            non_nat_ppt["status"] = "error"
            non_nat_ppt["error_code"] = "ERR_EXPORT_NOT_NATIVE"
            non_nat_ppt["detail"] = "Refusing to accept export_ppt success without execution_mode=='origin_native'."
            non_nat_ppt["export_id"] = eid
            return _tool_result(non_nat_ppt, tool="export_ppt", params=params, t0=t0, relativize_roots=(ws_root, roots))

        if not (out_pptx.exists() and not _is_symlink_or_junction(out_pptx) and out_pptx.is_file() and out_pptx.stat().st_size > 0):
            miss_ppt = dict(payload)
            miss_ppt["status"] = "error"
            miss_ppt["error_code"] = "ERR_EXPORT_MISSING_OUTPUT"
            miss_ppt["detail"] = f"Expected PPTX output '{out_pptx.name}' is missing or empty after CLI success."
            miss_ppt["export_id"] = eid
            return _tool_result(miss_ppt, tool="export_ppt", params=params, t0=t0, relativize_roots=(ws_root, roots))

        exp_ppt_sha = str(payload.get("pptx_sha256") or "").strip().lower()
        if not exp_ppt_sha:
            nodig_ppt = dict(payload)
            nodig_ppt["status"] = "error"
            nodig_ppt["error_code"] = "ERR_EXPORT_MISSING_DIGEST"
            nodig_ppt["detail"] = f"Native export_ppt receipt missing mandatory pptx_sha256 for '{out_pptx.name}'."
            nodig_ppt["export_id"] = eid
            return _tool_result(nodig_ppt, tool="export_ppt", params=params, t0=t0, relativize_roots=(ws_root, roots))
        ppt_sha_ok = False
        try:
            ppt_sha_ok = hmac.compare_digest(
                _sha256_file_mcp(out_pptx, allowed_roots=(out_dir.resolve(),), label=out_pptx.name).lower(),
                exp_ppt_sha,
            )
        except (OSError, McpToolError):
            ppt_sha_ok = False
        if not ppt_sha_ok:
            bad_ppt = dict(payload)
            bad_ppt["status"] = "error"
            bad_ppt["error_code"] = "ERR_EXPORT_HASH_MISMATCH"
            bad_ppt["detail"] = f"Exported PPTX '{out_pptx.name}' failed SHA-256 verification against native receipt."
            bad_ppt["export_id"] = eid
            return _tool_result(bad_ppt, tool="export_ppt", params=params, t0=t0, relativize_roots=(ws_root, roots))

        payload["export_id"] = eid
        if out_pptx.is_file():
            payload["pptx_rel"] = f"_exports/{eid}/{out_pptx.name}"
        return _tool_result(payload, tool="export_ppt", params=params, t0=t0, relativize_roots=(ws_root, roots))
    except McpToolError as exc:
        return _tool_error(exc.code, exc.detail, tool="export_ppt", params=params, t0=t0)
    except Exception as exc:  # pragma: no cover - defensive
        return _tool_error("ERR_MCP_INTERNAL", f"{type(exc).__name__}: {exc}", tool="export_ppt", params=params, t0=t0)


# ---------------------------------------------------------------------------
# Interactive .opju editing tools (5)
# ---------------------------------------------------------------------------


@server.tool(
    name="inspect_project",
    description=(
        "Copy-first inspect an Origin .opju/.opj project (`project_path` relative to an authorized input root, OR "
        "`plot_job_id` from a prior render_plot run, OR `from_active_origin=True` to snapshot the saved currently-open "
        "OriginPro GUI window without modifying or closing it) into an edit workspace, or re-read an existing `workspace_id`. "
        "Returns revision ids, graph pages, curves (`objects`), layer legends (`legends`), layer X/Y axes and titles "
        "(`axes`), data bindings, editable flags with rejection reasons, and preview references. Never edits the source."
    ),
)
def inspect_project(
    project_path: str = "",
    workspace_id: str = "",
    plot_job_id: str = "",
    from_active_origin: bool = False,
) -> CallToolResult:
    t0 = time.time()
    pp = str(project_path or "").strip()
    wid_in = str(workspace_id or "").strip()
    pjid = str(plot_job_id or "").strip()
    from_active = bool(from_active_origin)
    params = {
        "project_path": pp,
        "workspace_id": wid_in,
        "plot_job_id": pjid,
        "from_active_origin": from_active,
    }
    try:
        ws_root = _workspace_root()
        src_modes = sum(1 for flag in (bool(pp), bool(pjid), from_active) if flag)
        if src_modes > 1:
            raise McpToolError(
                "ERR_INVALID_ARGUMENT",
                "provide at most one of project_path, plot_job_id, or from_active_origin=True",
            )
        if src_modes == 0 and not wid_in:
            raise McpToolError(
                "ERR_INVALID_ARGUMENT",
                "provide project_path (relative to input root), plot_job_id (from render_plot), "
                "from_active_origin=True, or an existing workspace_id",
            )

        if from_active:
            probe_code = (
                "import json, sys; sys.path.insert(0, sys.argv[1]); "
                "import origin_compat as oc; print(json.dumps(oc.inspect_active_origin_readonly(), ensure_ascii=False))"
            )
            try:
                probe_proc = subprocess.run(
                    [_cli_python(), "-B", "-c", probe_code, str(RUN_PIPELINE.parent)],
                    capture_output=True,
                    text=True,
                    timeout=30.0,
                    check=False,
                )
                probe_obj = json.loads((probe_proc.stdout or "").strip() or "{}")
            except Exception as exc:
                raise McpToolError("ERR_ACTIVE_ORIGIN_PROBE", f"failed to inspect active OriginPro window: {exc}") from exc
            if not isinstance(probe_obj, dict) or probe_obj.get("status") != "ok":
                return _tool_result(
                    probe_obj if isinstance(probe_obj, dict) and probe_obj else {
                        "status": "error",
                        "error_code": "ERR_ACTIVE_ORIGIN_NOT_FOUND",
                        "detail": "No saved active OriginPro project found.",
                    },
                    tool="inspect_project",
                    params=params,
                    t0=t0,
                    relativize_roots=_safe_relativize_roots(),
                )
            active_path_raw = str(probe_obj.get("project_path") or "").strip()
            allow_unscoped = str(os.environ.get("ORIGINSCI_MCP_ALLOW_ACTIVE_ORIGIN", "0")).strip().lower() in ("1", "true", "yes")
            if allow_unscoped:
                cand_a = Path(active_path_raw)
                _assert_no_symlink_components(cand_a, "active Origin project")
                src = cand_a.resolve(strict=True)
                if not src.is_file() or src.suffix.lower() not in _ALLOWED_PROJECT_EXTS:
                    raise McpToolError("ERR_SOURCE_NOT_FOUND", "active Origin project path is not a readable .opju/.opj file")
            else:
                src = _assert_under_input_roots(active_path_raw)
            default_stem = src.stem
            if wid_in:
                wid = _validate_id(wid_in, "workspace_id")
            else:
                slug = re.sub(r"[^A-Za-z0-9]+", "-", default_stem).strip("-")[:24] or "active"
                wid = f"{slug}-{hashlib.sha256(str(src).encode('utf-8')).hexdigest()[:8]}"
            ws_dir = _workspace_dir(wid, ws_root)
            with _native_lock(ws_root):
                payload = _run_cli(
                    ["inspect-project", str(src), "--workspace", str(ws_dir), "--workspace-id", wid],
                    use_persistent_worker=True,
                )
            if isinstance(payload, dict):
                payload["active_origin_snapshot"] = {
                    "from_active_origin": True,
                    "active_window": probe_obj.get("active_window"),
                    "modified": False,
                }
        elif pp or pjid:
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
def preview_graph(workspace_id: str, revision: str, page_ref: str, include_preview: bool = True) -> CallToolResult:
    t0 = time.time()
    params = {
        "workspace_id": workspace_id,
        "revision": revision,
        "page_ref": page_ref,
        "include_preview": bool(include_preview),
    }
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
        img_ok = bool(include_preview and prev_abs and Path(str(prev_abs)).is_file())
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


_LOOPBACK_HOSTS: FrozenSet[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def create_streamable_http_app(*, auth_token: Optional[str] = None) -> Any:
    """Build the Starlette ASGI app for Streamable HTTP (`/mcp`) with optional constant-time Bearer Token auth."""
    inner_app = server.streamable_http_app()
    expected = str(auth_token or "").strip()
    if not expected:
        return inner_app

    async def _bearer_auth_asgi(scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            headers = {
                (k.decode("latin-1").lower() if isinstance(k, bytes) else str(k).lower()): (
                    v.decode("latin-1") if isinstance(v, bytes) else str(v)
                )
                for k, v in (scope.get("headers") or ())
            }
            auth_hdr = headers.get("authorization", "").strip()
            provided = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
            if not provided or not hmac.compare_digest(provided, expected):
                body = json.dumps(
                    {
                        "status": "error",
                        "error_code": "ERR_MCP_UNAUTHORIZED",
                        "detail": "Missing or invalid Bearer token in Authorization header.",
                    }
                ).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"www-authenticate", b"Bearer"),
                            (b"content-length", str(len(body)).encode("ascii")),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await inner_app(scope, receive, send)

    return _bearer_auth_asgi


def main(
    *,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8765,
    auth_token: Optional[str] = None,
) -> None:
    if not RUN_PIPELINE.is_file():
        _log(f"fatal: CLI entrypoint not found: {RUN_PIPELINE}")
        raise SystemExit(2)
    eff_transport = str(transport or "stdio").strip().lower()
    if eff_transport == "streamable-http":
        eff_host = str(host or "127.0.0.1").strip()
        eff_port = int(port)
        eff_token = str(auth_token if auth_token is not None else os.environ.get("ORIGINSCI_MCP_HTTP_TOKEN", "")).strip()
        if eff_host not in _LOOPBACK_HOSTS and not eff_token:
            _log(
                f"fatal: ERR_MCP_HTTP_AUTH_REQUIRED: refusing to bind streamable-http on non-loopback host {eff_host!r} "
                "without --auth-token or ORIGINSCI_MCP_HTTP_TOKEN"
            )
            raise SystemExit(2)
        try:
            import uvicorn
        except Exception as exc:
            _log(f"fatal: uvicorn is required for streamable-http transport: {exc}")
            raise SystemExit(2)
        app = create_streamable_http_app(auth_token=eff_token or None)
        _log(
            f"starting {SERVER_NAME} {SERVER_VERSION} over streamable-http at http://{eff_host}:{eff_port}/mcp "
            f"(auth={'bearer' if eff_token else 'loopback-open'}, CLI: {RUN_PIPELINE})"
        )
        try:
            uvicorn.run(app, host=eff_host, port=eff_port, log_level="warning")
        finally:
            _PERSISTENT_WORKER.close()
        return

    _log(f"starting {SERVER_NAME} {SERVER_VERSION} over stdio (CLI: {RUN_PIPELINE})")
    try:
        server.run(transport="stdio")
    finally:
        _PERSISTENT_WORKER.close()


if __name__ == "__main__":
    main()
