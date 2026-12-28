"""
Controlled L3 `origin_extension` security sandbox and host LabTalk reconstructor.

Enforces:
- Explicit CLI opt-in (`--allow-origin-extension`), `--skip-origin` exclusion, and
  `update_existing` `writeback.enabled=true` mutual exclusion.
- Config-directory containment walking every path component before resolution to block
  `..`, symlinks/NTFS junctions, core skill directory files, and `source_opju` aliases.
- Read-once <=64 KiB UTF-8 payload verification with mandatory lowercase 64-hex SHA-256 match.
- Shared 17-property style allowlist for both LabTalk (`.ogs`/`.lt`, max 128 statements)
  and isolated `python -I -S -B` hooks (`customize(context) -> list[dict]`, minimal env,
  audit-hook write/network/process block, bounded stdout/stderr, strict timeout).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import chart_grammar
import origin_theme


_EXT_ALLOWED_KEYS = frozenset({"schema_version", "kind", "path", "sha256", "stage", "graphs"})
_EXT_MAX_BYTES = 65536
_EXT_MAX_STATEMENTS = 128
_EXT_DEFAULT_TIMEOUT_SEC = 10.0
_EXT_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_SHA256_LOWER_RE = re.compile(r"^[0-9a-f]{64}$")
_EXT_LABTALK_LINE_RE = re.compile(
    r"^\s*(layer\.(?:(?:x|x2|y|y2)\.[A-Za-z][A-Za-z0-9_.]*|[A-Za-z][A-Za-z0-9_]*))\s*=\s*"
    r"([+-]?(?:\d+(?:\.\d+)?|\.\d+)|#[0-9A-Fa-f]{6})\s*;?\s*$"
)
_EXT_AXIS_PREFIXES = ("layer.x.", "layer.x2.", "layer.y.", "layer.y2.")

_EXT_AXIS_PROPERTY_RULES: Dict[str, Dict[str, Any]] = {
    "thickness": {"kind": "float", "min": 0.25, "max": 12.0},
    "showAxes": {"kind": "int_set", "allowed": {0, 1, 2, 3}},
    "ticks": {"kind": "int_set", "allowed": {0, 1, 2, 3, 4, 5}},
    "minorTicks": {"kind": "int_range", "min": 0, "max": 19},
    "showMinorTicks": {"kind": "int_set", "allowed": {0, 1}},
    "showLabels": {"kind": "int_set", "allowed": {0, 1, 2, 3}},
    "color": {"kind": "color"},
    "grid.show": {"kind": "int_set", "allowed": {0, 1}},
    "grid.minorShow": {"kind": "int_set", "allowed": {0, 1}},
    "grid.majorStyle": {"kind": "int_range", "min": 0, "max": 8},
    "grid.majorWidth": {"kind": "float", "min": 0.25, "max": 6.0},
    "label.rotate": {"kind": "float", "min": -90.0, "max": 90.0},
    "label.pt": {"kind": "float", "min": 4.0, "max": 48.0},
    "label.bold": {"kind": "int_set", "allowed": {0, 1}},
    "label.color": {"kind": "color"},
}

_EXT_LAYER_PROPERTY_RULES: Dict[str, Dict[str, Any]] = {
    "layer.frame": {"kind": "int_set", "allowed": {0, 1}},
    "layer.color": {"kind": "color"},
}

_EXT_PYTHON_RUNNER_SRC = r"""
import importlib.abc
import io
import json
import os
import sys
import types

_BLOCKED_TOP = set({
    "originpro",
    "OriginExt",
    "win32com",
    "pythoncom",
    "comtypes",
    "ctypes",
    "socket",
    "subprocess",
    "http",
    "urllib",
    "multiprocessing",
    "webbrowser",
    "ftplib",
    "smtplib",
    "ssl",
    "shutil",
    "winreg",
    "msvcrt",
    "_winapi",
    "runpy",
    "pty",
})

_POST_BOOTSTRAP_BLOCKED = frozenset({"os", "nt", "posix", "pathlib"})

class _ExtensionImportBlocker(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        top = str(fullname or "").split(".", 1)[0]
        if top in _BLOCKED_TOP:
            raise ImportError(f"Blocked module {fullname!r} inside isolated origin_extension sandbox")
        return None

sys.meta_path.insert(0, _ExtensionImportBlocker())

_BLOCKED_OS_ATTRS = (
    "system",
    "popen",
    "startfile",
    "spawnl",
    "spawnle",
    "spawnv",
    "spawnve",
    "execl",
    "execle",
    "execlp",
    "execlpe",
    "execv",
    "execve",
    "execvp",
    "execvpe",
    "remove",
    "unlink",
    "rmdir",
    "removedirs",
    "rename",
    "renames",
    "replace",
    "mkdir",
    "makedirs",
    "chmod",
    "symlink",
    "link",
    "truncate",
    "kill",
)

_BLOCKED_AUDIT_EXACT = frozenset({
    "os.system",
    "os.startfile",
    "os.spawn",
    "os.exec",
    "os.popen",
    "os.posix_spawn",
    "os.remove",
    "os.unlink",
    "os.rmdir",
    "os.rename",
    "os.replace",
    "os.mkdir",
    "os.chmod",
    "os.chown",
    "os.symlink",
    "os.link",
    "os.truncate",
    "os.kill",
    "os.putenv",
    "os.unsetenv",
})

_BLOCKED_AUDIT_PREFIXES = (
    "subprocess.",
    "socket.",
    "ctypes.",
    "winreg.",
    "shutil.",
    "webbrowser.",
    "ftplib.",
    "smtplib.",
    "urllib.",
    "http.",
)

_WRITE_OPEN_FLAGS = (
    getattr(os, "O_WRONLY", 1)
    | getattr(os, "O_RDWR", 2)
    | getattr(os, "O_CREAT", 0)
    | getattr(os, "O_TRUNC", 0)
    | getattr(os, "O_APPEND", 0)
)

def _harden_os_and_audit():
    _BLOCKED_TOP.update(_POST_BOOTSTRAP_BLOCKED)

    for attr in _BLOCKED_OS_ATTRS:
        if hasattr(os, attr):
            def _blocked(*_a, _name=attr, **_kw):
                raise PermissionError(f"Blocked os.{_name} inside isolated origin_extension sandbox")
            try:
                setattr(os, attr, _blocked)
            except Exception:
                pass

    for _mod_name in list(sys.modules.keys()):
        if _mod_name.split(".", 1)[0] in _BLOCKED_TOP:
            sys.modules.pop(_mod_name, None)

    def _audit_guard(event, args):
        if event in _BLOCKED_AUDIT_EXACT or event.startswith(_BLOCKED_AUDIT_PREFIXES):
            raise PermissionError(f"Blocked audit event {event!r} inside isolated origin_extension sandbox")
        if event == "open" and len(args) >= 3:
            mode = args[1]
            flags = args[2]
            if isinstance(mode, str) and any(ch in mode for ch in ("w", "a", "x", "+")):
                raise PermissionError("Blocked write file open inside isolated origin_extension sandbox")
            if isinstance(flags, int) and (flags & _WRITE_OPEN_FLAGS):
                raise PermissionError("Blocked write file flags inside isolated origin_extension sandbox")

    sys.addaudithook(_audit_guard)

def _main():
    hook_path = sys.argv[1]
    raw_in = sys.stdin.buffer.read().decode("utf-8")
    ctx = json.loads(raw_in) if raw_in.strip() else {}
    with open(hook_path, "r", encoding="utf-8") as fh:
        hook_src = fh.read()
    code_obj = compile(hook_src, hook_path, "exec")
    real_stdout = sys.stdout
    buf = io.StringIO()
    sys.stdout = buf
    try:
        mod = types.ModuleType("sciorigin_user_ext")
        mod.__file__ = hook_path
        _harden_os_and_audit()
        exec(code_obj, mod.__dict__)
        fn = getattr(mod, "customize", None)
        if not callable(fn):
            raise RuntimeError("Python extension must define callable customize(context)")
        result = fn(ctx)
    finally:
        sys.stdout = real_stdout
    payload = json.dumps(result, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(payload)
    sys.stdout.buffer.flush()

if __name__ == "__main__":
    _main()
"""


class OriginExtensionError(ValueError):
    """Typed, auditable error raised when L3 `origin_extension` validation or execution fails."""

    def __init__(
        self,
        code: str,
        detail: str,
        *,
        receipt: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = str(code)
        self.error_code = self.code
        self.detail = str(detail)
        self.receipt: Dict[str, Any] = dict(receipt) if isinstance(receipt, dict) else {
            "schema_version": 1,
            "kind": None,
            "path": None,
            "sha256": None,
            "stage": "before_export",
            "graphs": "primary",
            "status": "rejected",
            "applied_count": 0,
            "error_code": self.code,
            "details": [self.detail],
        }


def _make_extension_receipt(
    *,
    kind: Any = None,
    path: Any = None,
    sha256: Any = None,
    stage: Any = "before_export",
    graphs: Any = "primary",
    status: str = "rejected",
    applied_count: int = 0,
    error_code: Optional[str] = None,
    details: Optional[List[str]] = None,
) -> Dict[str, Any]:
    return {
        "schema_version": 1,
        "kind": str(kind) if kind is not None else None,
        "path": str(path) if path is not None else None,
        "sha256": str(sha256) if sha256 is not None else None,
        "stage": str(stage) if stage is not None else "before_export",
        "graphs": str(graphs) if graphs is not None else "primary",
        "status": str(status),
        "applied_count": int(applied_count),
        "error_code": str(error_code) if error_code is not None else None,
        "details": list(details) if details else [],
    }


def _is_symlink_or_reparse(p: Path) -> bool:
    try:
        if p.is_symlink():
            return True
        st = os.lstat(p)
        attrs = getattr(st, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        return bool(attrs & reparse_flag)
    except OSError:
        return False


def validate_origin_extension_property(
    prop: str,
    raw_value: Any,
    *,
    receipt_base: Optional[Dict[str, Any]] = None,
) -> Tuple[str, int | float, str]:
    """
    Validate a single L3 `origin_extension` property assignment against the 17-property style
    allowlist and reconstruct a safe canonical LabTalk assignment statement.
    """
    def _reject(msg: str) -> None:
        rec = dict(receipt_base or _make_extension_receipt())
        rec["status"] = "rejected"
        rec["error_code"] = "ERR_EXTENSION_COMMAND"
        rec["details"] = [msg]
        raise OriginExtensionError("ERR_EXTENSION_COMMAND", msg, receipt=rec)

    if not isinstance(prop, str) or not prop.strip():
        _reject(f"Extension property must be a non-empty string, got {prop!r}.")
    p_clean = prop.strip()

    rule: Optional[Dict[str, Any]] = None
    if p_clean in _EXT_LAYER_PROPERTY_RULES:
        rule = _EXT_LAYER_PROPERTY_RULES[p_clean]
    else:
        for pref in _EXT_AXIS_PREFIXES:
            if p_clean.startswith(pref):
                sub = p_clean[len(pref):]
                rule = _EXT_AXIS_PROPERTY_RULES.get(sub)
                break
    if rule is None:
        _reject(f"Property {p_clean!r} is not in the L3 origin_extension allowlist.")

    r_kind = rule["kind"]
    if isinstance(raw_value, bool):
        _reject(f"Property {p_clean!r} does not accept boolean value {raw_value!r}.")

    if r_kind == "float":
        try:
            fv = float(raw_value)
        except (TypeError, ValueError):
            _reject(f"Property {p_clean!r} requires a finite float, got {raw_value!r}.")
        if not math.isfinite(fv) or fv < float(rule["min"]) or fv > float(rule["max"]):
            _reject(
                f"Property {p_clean!r} value {fv!r} outside allowed range [{rule['min']}, {rule['max']}]."
            )
        return p_clean, fv, f"{p_clean} = {fv:g};"

    if r_kind in ("int_set", "int_range"):
        if isinstance(raw_value, str):
            if not re.match(r"^[+-]?\d+$", raw_value.strip()):
                _reject(f"Property {p_clean!r} requires an integer literal, got {raw_value!r}.")
            iv = int(raw_value.strip())
        elif isinstance(raw_value, int):
            iv = int(raw_value)
        elif isinstance(raw_value, float) and math.isfinite(raw_value) and raw_value.is_integer():
            iv = int(raw_value)
        else:
            _reject(f"Property {p_clean!r} requires an integer value, got {raw_value!r}.")
        if r_kind == "int_set":
            if iv not in rule["allowed"]:
                _reject(f"Property {p_clean!r} value {iv} not in allowed set {sorted(rule['allowed'])}.")
        else:
            if iv < int(rule["min"]) or iv > int(rule["max"]):
                _reject(
                    f"Property {p_clean!r} value {iv} outside allowed range [{rule['min']}, {rule['max']}]."
                )
        return p_clean, iv, f"{p_clean} = {iv};"

    if r_kind == "color":
        if isinstance(raw_value, str) and _EXT_HEX_COLOR_RE.match(raw_value.strip()):
            c_int = int(origin_theme.hex_to_origin_rgb_int(raw_value.strip()))
            return p_clean, c_int, f"{p_clean} = {c_int};"
        if isinstance(raw_value, str) and re.match(r"^\d+$", raw_value.strip()):
            cv = int(raw_value.strip())
        elif isinstance(raw_value, int):
            cv = int(raw_value)
        else:
            _reject(f"Color property {p_clean!r} requires int in [0, 16777215] or #RRGGBB, got {raw_value!r}.")
        if cv < 0 or cv > 16777215:
            _reject(f"Color property {p_clean!r} int {cv} outside [0, 16777215].")
        return p_clean, cv, f"{p_clean} = {cv};"

    _reject(f"Unsupported allowlist rule kind {r_kind!r} for {p_clean!r}.")
    raise AssertionError("unreachable")


def parse_origin_extension_labtalk(
    source_text: str,
    *,
    receipt_base: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Parse and host-reconstruct an allowlisted L3 LabTalk extension script (max 128 statements)."""
    patches: List[Dict[str, Any]] = []
    text_clean = source_text.lstrip("\ufeff")
    for line_no, raw_line in enumerate(text_clean.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        code_part = stripped.split("//", 1)[0].strip()
        if not code_part:
            continue
        m = _EXT_LABTALK_LINE_RE.match(code_part)
        if not m:
            m_uff = re.search(r"\b(template_saveas|window_saveas|changeUFF)\b", code_part, re.IGNORECASE)
            if m_uff:
                msg = (
                    f"Disallowed global Origin UFF/template mutation command {m_uff.group(1)!r} at line {line_no}: "
                    "mutating user_templates.xml or User Files Folder from extensions is forbidden."
                )
            else:
                msg = f"Disallowed LabTalk syntax at line {line_no}: {code_part!r}."
            rec = dict(receipt_base or _make_extension_receipt(kind="labtalk"))
            rec["status"] = "rejected"
            rec["error_code"] = "ERR_EXTENSION_COMMAND"
            rec["details"] = [msg]
            raise OriginExtensionError("ERR_EXTENSION_COMMAND", msg, receipt=rec)
        prop_raw, val_raw = m.group(1), m.group(2)
        canonical_prop, norm_val, lt_stmt = validate_origin_extension_property(
            prop_raw, val_raw, receipt_base=receipt_base
        )
        patches.append(
            {
                "graph": "*",
                "layer": None,
                "property": canonical_prop,
                "value": norm_val,
                "lt_statement": lt_stmt,
            }
        )
        if len(patches) > _EXT_MAX_STATEMENTS:
            msg = f"LabTalk extension exceeds maximum {_EXT_MAX_STATEMENTS} statements."
            rec = dict(receipt_base or _make_extension_receipt(kind="labtalk"))
            rec["status"] = "rejected"
            rec["error_code"] = "ERR_EXTENSION_COMMAND"
            rec["details"] = [msg]
            raise OriginExtensionError("ERR_EXTENSION_COMMAND", msg, receipt=rec)
    return patches


def run_python_extension_hook(
    source_text: str,
    context: Dict[str, Any],
    *,
    timeout_sec: float = _EXT_DEFAULT_TIMEOUT_SEC,
    receipt_base: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Execute an L3 Python extension hook (`customize(context) -> list[dict]`) inside an isolated
    `python -I -S -B` child subprocess (empty temp cwd, minimal env, no COM/network, timeout,
    64 KiB stdout cap) and validate every returned patch against the shared 17-property allowlist.
    """
    def _fail(code: str, msg: str, *, status: str = "failed") -> None:
        rec = dict(receipt_base or _make_extension_receipt(kind="python"))
        rec["status"] = status
        rec["error_code"] = code
        rec["details"] = [msg]
        raise OriginExtensionError(code, msg, receipt=rec)

    if not isinstance(context, dict):
        _fail("ERR_EXTENSION_EXECUTION", f"Extension context must be a dict, got {type(context).__name__}.")

    with tempfile.TemporaryDirectory(prefix="sciorigin_ext_") as tmp_str:
        tmp_dir = Path(tmp_str)
        runner_py = tmp_dir / "_runner.py"
        hook_py = tmp_dir / "_user_hook.py"
        runner_py.write_text(_EXT_PYTHON_RUNNER_SRC, encoding="utf-8")
        hook_py.write_text(source_text.lstrip("\ufeff"), encoding="utf-8")

        minimal_env: Dict[str, str] = {
            "TEMP": str(tmp_dir),
            "TMP": str(tmp_dir),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        if os.environ.get("SYSTEMROOT"):
            minimal_env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        elif os.name == "nt":
            minimal_env["SYSTEMROOT"] = r"C:\Windows"

        ctx_bytes = json.dumps(context, ensure_ascii=False).encode("utf-8")
        stdout_buf = bytearray()
        stderr_buf = bytearray()
        stdout_overflow = [False]
        stderr_limit = 16384
        stderr_kill_limit = 262144

        def _read_bounded(
            stream: Any,
            buf_out: bytearray,
            cap_bytes: int,
            overflow_flag: Optional[List[bool]] = None,
            kill_cb: Optional[Callable[[], None]] = None,
            kill_cap: Optional[int] = None,
        ) -> None:
            total_seen = 0
            try:
                while True:
                    chunk = stream.read(4096)
                    if not chunk:
                        break
                    total_seen += len(chunk)
                    rem = (cap_bytes + 1) - len(buf_out)
                    if rem > 0:
                        buf_out.extend(chunk[:rem])
                    if overflow_flag is not None and len(buf_out) > cap_bytes:
                        overflow_flag[0] = True
                        if kill_cb is not None:
                            kill_cb()
                        break
                    if kill_cap is not None and total_seen > kill_cap:
                        if kill_cb is not None:
                            kill_cb()
                        break
            except Exception:
                pass
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        try:
            proc = subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", str(runner_py), str(hook_py)],
                cwd=str(tmp_dir),
                env=minimal_env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                close_fds=True,
            )
        except OSError as exc:
            _fail(
                "ERR_EXTENSION_ISOLATION_UNAVAILABLE",
                f"Failed to launch isolated Python extension subprocess: {exc}",
                status="failed",
            )

        def _kill_child() -> None:
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass

        t_out = threading.Thread(
            target=_read_bounded,
            args=(proc.stdout, stdout_buf, _EXT_MAX_BYTES, stdout_overflow, _kill_child, None),
            daemon=True,
        )
        t_err = threading.Thread(
            target=_read_bounded,
            args=(proc.stderr, stderr_buf, stderr_limit, None, _kill_child, stderr_kill_limit),
            daemon=True,
        )
        t_out.start()
        t_err.start()
        timed_out = False
        try:
            if proc.stdin is not None:
                try:
                    proc.stdin.write(ctx_bytes)
                    proc.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass
            try:
                proc.wait(timeout=float(timeout_sec))
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_child()
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        finally:
            if proc.poll() is None:
                _kill_child()
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)

        if timed_out:
            _fail(
                "ERR_EXTENSION_TIMEOUT",
                f"Isolated Python extension timed out after {float(timeout_sec):g}s.",
                status="failed",
            )

    if stdout_overflow[0] or len(stdout_buf) > _EXT_MAX_BYTES:
        _fail(
            "ERR_EXTENSION_EXECUTION",
            f"Python extension stdout exceeded {_EXT_MAX_BYTES} B cap (terminated incrementally).",
            status="failed",
        )
    if proc.returncode != 0:
        err_snip = bytes(stderr_buf).decode("utf-8", errors="replace").strip()[-400:]
        _fail(
            "ERR_EXTENSION_EXECUTION",
            f"Python extension exited with code {proc.returncode}: {err_snip or 'no stderr'}",
            status="failed",
        )
    try:
        raw_out = json.loads(bytes(stdout_buf).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        _fail("ERR_EXTENSION_EXECUTION", f"Python extension emitted invalid JSON: {exc}", status="failed")

    if not isinstance(raw_out, list):
        _fail(
            "ERR_EXTENSION_COMMAND",
            f"customize(context) must return a list of patch dicts, got {type(raw_out).__name__}.",
            status="rejected",
        )
    if len(raw_out) > _EXT_MAX_STATEMENTS:
        _fail(
            "ERR_EXTENSION_COMMAND",
            f"customize(context) returned {len(raw_out)} patches (max {_EXT_MAX_STATEMENTS}).",
            status="rejected",
        )

    allowed_graphs: Dict[str, Optional[set[int]]] = {}
    primary_graph_name: Optional[str] = None
    for g_idx, g_entry in enumerate(context.get("graphs") or []):
        if isinstance(g_entry, dict) and g_entry.get("name"):
            g_name = str(g_entry["name"])
            raw_lys = g_entry.get("layers")
            allowed_graphs[g_name] = (
                {int(x) for x in raw_lys if isinstance(x, int) and not isinstance(x, bool)}
                if isinstance(raw_lys, (list, tuple))
                else None
            )
            if primary_graph_name is None and (str(g_entry.get("role") or "").lower() == "primary" or g_idx == 0):
                primary_graph_name = g_name

    allowed_patch_keys = frozenset({"graph", "layer", "property", "value"})
    validated: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_out):
        if not isinstance(item, dict):
            _fail(
                "ERR_EXTENSION_COMMAND",
                f"Patch[{idx}] must be a dict, got {type(item).__name__}.",
                status="rejected",
            )
        extra_k = sorted(k for k in item.keys() if k not in allowed_patch_keys)
        if extra_k:
            _fail(
                "ERR_EXTENSION_COMMAND",
                f"Patch[{idx}] contains disallowed key(s): {extra_k}.",
                status="rejected",
            )
        if "property" not in item or "value" not in item:
            _fail(
                "ERR_EXTENSION_COMMAND",
                f"Patch[{idx}] must include 'property' and 'value'.",
                status="rejected",
            )
        g_target = item.get("graph", "*")
        if not isinstance(g_target, str) or not g_target.strip():
            _fail(
                "ERR_EXTENSION_COMMAND",
                f"Patch[{idx}].graph must be '*', 'primary', 'all', or a target graph name string.",
                status="rejected",
            )
        g_target = g_target.strip()
        g_low = g_target.lower()
        if g_low in ("*", "all"):
            g_resolved = "*"
        elif g_low == "primary":
            g_resolved = primary_graph_name or "primary"
        else:
            if allowed_graphs and g_target not in allowed_graphs:
                _fail(
                    "ERR_EXTENSION_COMMAND",
                    f"Patch[{idx}].graph {g_target!r} is not in allowed target graphs {sorted(allowed_graphs)}.",
                    status="rejected",
                )
            g_resolved = g_target

        ly_target = item.get("layer", None)
        if ly_target is not None:
            if isinstance(ly_target, bool) or not isinstance(ly_target, int) or ly_target < 1:
                _fail(
                    "ERR_EXTENSION_COMMAND",
                    f"Patch[{idx}].layer must be None or a positive 1-based integer, got {ly_target!r}.",
                    status="rejected",
                )
            if g_resolved in allowed_graphs and allowed_graphs[g_resolved] is not None:
                if ly_target not in allowed_graphs[g_resolved]:
                    _fail(
                        "ERR_EXTENSION_COMMAND",
                        f"Patch[{idx}].layer={ly_target} not in non-overlay layers {sorted(allowed_graphs[g_resolved])} for graph {g_resolved!r}.",
                        status="rejected",
                    )

        canonical_prop, norm_val, lt_stmt = validate_origin_extension_property(
            item["property"], item["value"], receipt_base=receipt_base
        )
        validated.append(
            {
                "graph": g_resolved,
                "layer": ly_target,
                "property": canonical_prop,
                "value": norm_val,
                "lt_statement": lt_stmt,
            }
        )
    return validated


def parse_and_prepare_origin_extension(
    raw_ext: Any,
    *,
    mode: str = "chart_grammar",
    base_dir: Optional[str | Path] = None,
    config_dir: Optional[str | Path] = None,
    allow_origin_extension: bool = False,
    skip_origin: bool = False,
    writeback_enabled: bool = False,
    source_opju: Optional[str | Path] = None,
    timeout_sec: float = _EXT_DEFAULT_TIMEOUT_SEC,
) -> Optional[Dict[str, Any]]:
    """
    Validate and prepare a controlled L3 `origin_extension` block (`labtalk` or isolated `python`).
    Enforces opt-in flag, `--skip-origin` exclusion, `update_existing` writeback mutual exclusion,
    config-dir path containment (blocking `..`, symlinks/junctions, core-skill-dir & `source_opju`
    aliases), read-once <=64 KiB UTF-8 + mandatory SHA-256 verification, and 17-property allowlist.
    """
    if raw_ext is None:
        return None
    eff_base_dir = Path(config_dir if config_dir is not None else (base_dir if base_dir is not None else Path.cwd()))

    def _reject(code: str, msg: str, *, base: Optional[Dict[str, Any]] = None) -> None:
        rec = dict(base or _make_extension_receipt())
        rec["status"] = "rejected"
        rec["error_code"] = code
        rec["details"] = [msg]
        raise OriginExtensionError(code, msg, receipt=rec)

    if not isinstance(raw_ext, dict):
        _reject("ERR_EXTENSION_SCHEMA", f"origin_extension must be a JSON object, got {type(raw_ext).__name__}.")

    supported_ext_mode = (
        mode in ("render_template", "update_existing")
        or chart_grammar.resolve_grammar_mode_alias(mode) is not None
    )

    raw_kind = raw_ext.get("kind")
    raw_path = raw_ext.get("path")
    raw_sha = raw_ext.get("sha256")
    raw_stage = raw_ext.get("stage", "before_export")
    raw_graphs = raw_ext.get("graphs", "primary")
    receipt_base = _make_extension_receipt(
        kind=raw_kind,
        path=raw_path,
        sha256=raw_sha,
        stage=raw_stage,
        graphs=raw_graphs,
        status="rejected",
    )

    if not supported_ext_mode:
        _reject(
            "ERR_EXTENSION_SCHEMA",
            f"origin_extension is only supported on chart grammar, render_template, and update_existing modes (got {mode!r}).",
            base=receipt_base,
        )

    unknown_k = sorted(k for k in raw_ext.keys() if k not in _EXT_ALLOWED_KEYS)
    if unknown_k:
        _reject("ERR_EXTENSION_SCHEMA", f"Unknown key(s) in origin_extension: {unknown_k}.", base=receipt_base)

    sv = raw_ext.get("schema_version", 1)
    if isinstance(sv, bool) or sv != 1:
        _reject("ERR_EXTENSION_SCHEMA", f"origin_extension.schema_version must be 1, got {sv!r}.", base=receipt_base)

    kind = str(raw_kind or "").strip().lower()
    if kind not in ("labtalk", "python"):
        _reject("ERR_EXTENSION_SCHEMA", f"origin_extension.kind must be 'labtalk' or 'python', got {raw_kind!r}.", base=receipt_base)
    receipt_base["kind"] = kind

    stage = str(raw_stage or "before_export").strip().lower()
    if stage != "before_export":
        _reject("ERR_EXTENSION_SCHEMA", f"origin_extension.stage must be 'before_export', got {raw_stage!r}.", base=receipt_base)
    receipt_base["stage"] = stage

    graphs_sel = str(raw_graphs or "primary").strip().lower()
    if graphs_sel not in ("primary", "all"):
        _reject("ERR_EXTENSION_SCHEMA", f"origin_extension.graphs must be 'primary' or 'all', got {raw_graphs!r}.", base=receipt_base)
    receipt_base["graphs"] = graphs_sel

    if allow_origin_extension is not True:
        _reject(
            "ERR_EXTENSION_OPT_IN_REQUIRED",
            "origin_extension requires explicit CLI opt-in flag --allow-origin-extension (or allow_origin_extension=True).",
            base=receipt_base,
        )

    if skip_origin is True:
        _reject(
            "ERR_EXTENSION_ORIGIN_REQUIRED",
            "origin_extension cannot run with --skip-origin; an active OriginPro session is required.",
            base=receipt_base,
        )

    if mode == "update_existing" and writeback_enabled is True:
        _reject(
            "ERR_EXTENSION_WRITEBACK_CONFLICT",
            "origin_extension is mutually exclusive with update_existing writeback.enabled=true.",
            base=receipt_base,
        )

    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        _reject("ERR_EXTENSION_PATH", "origin_extension.path must be a non-empty file path string.", base=receipt_base)

    path_str = raw_path.strip()
    receipt_base["path"] = path_str
    raw_p = Path(path_str)
    if ".." in raw_p.parts:
        _reject("ERR_EXTENSION_PATH", f"Path traversal ('..') is forbidden in origin_extension.path: {path_str!r}.", base=receipt_base)

    base_resolved = eff_base_dir.resolve()
    skill_resolved = SKILL_ROOT.resolve()
    joined = raw_p if raw_p.is_absolute() else (eff_base_dir / raw_p)

    # Walk EVERY intermediate component from config_dir to target and block symlinks/junctions
    # (for BOTH relative and absolute paths, without dereferencing junctions first).
    if raw_p.is_absolute():
        walk_pair: Optional[Tuple[Path, Tuple[str, ...]]] = None
        for root_cand in (eff_base_dir, base_resolved):
            try:
                rel_p = joined.relative_to(root_cand)
                walk_pair = (root_cand, rel_p.parts)
                break
            except ValueError:
                if os.name == "nt":
                    j_parts = joined.parts
                    r_parts = root_cand.parts
                    if len(j_parts) >= len(r_parts) and all(
                        os.path.normcase(a) == os.path.normcase(b)
                        for a, b in zip(j_parts[: len(r_parts)], r_parts)
                    ):
                        walk_pair = (root_cand, j_parts[len(r_parts) :])
                        break
        if walk_pair is None:
            _reject(
                "ERR_EXTENSION_PATH",
                f"Absolute origin_extension.path {path_str!r} escapes config directory {base_resolved}.",
                base=receipt_base,
            )
        cur_walk, walk_parts = walk_pair
        for part in walk_parts:
            cur_walk = cur_walk / part
            if _is_symlink_or_reparse(cur_walk):
                _reject(
                    "ERR_EXTENSION_PATH",
                    f"Symlink/junction forbidden in origin_extension.path component: {cur_walk}.",
                    base=receipt_base,
                )
    else:
        cur = eff_base_dir
        for part in raw_p.parts:
            cur = cur / part
            if _is_symlink_or_reparse(cur):
                _reject(
                    "ERR_EXTENSION_PATH",
                    f"Symlink/junction forbidden in origin_extension.path component: {cur}.",
                    base=receipt_base,
                )

    try:
        resolved = joined.resolve(strict=True)
    except OSError as exc:
        _reject("ERR_EXTENSION_PATH", f"origin_extension.path not found or unreadable ({path_str!r}): {exc}", base=receipt_base)

    if not resolved.is_relative_to(base_resolved):
        _reject("ERR_EXTENSION_PATH", f"origin_extension.path {resolved} escapes config directory {base_resolved}.", base=receipt_base)

    if resolved.is_relative_to(skill_resolved):
        _reject("ERR_EXTENSION_PATH", f"origin_extension.path {resolved} must not reside inside core skill directory {skill_resolved}.", base=receipt_base)

    if source_opju is not None:
        try:
            src_resolved = Path(source_opju).resolve()
            if resolved == src_resolved or (src_resolved.exists() and os.path.samefile(resolved, src_resolved)):
                _reject("ERR_EXTENSION_PATH", f"origin_extension.path {resolved} aliases source_opju {src_resolved}.", base=receipt_base)
        except OSError:
            pass

    if not resolved.is_file() or _is_symlink_or_reparse(resolved):
        _reject("ERR_EXTENSION_PATH", f"origin_extension.path must be a regular non-symlink file: {resolved}.", base=receipt_base)

    suf = resolved.suffix.lower()
    expected_sufs = (".ogs", ".lt") if kind == "labtalk" else (".py",)
    if suf not in expected_sufs:
        _reject(
            "ERR_EXTENSION_PATH",
            f"origin_extension kind={kind!r} requires suffix in {expected_sufs}, got {suf!r}.",
            base=receipt_base,
        )

    # Read file bytes ONCE (prevents TOCTOU drift between hash check and execution)
    try:
        st_info = resolved.stat()
        if st_info.st_size > _EXT_MAX_BYTES:
            _reject(
                "ERR_EXTENSION_PATH",
                f"origin_extension file size ({st_info.st_size} B) exceeds {_EXT_MAX_BYTES} B (64 KiB) limit.",
                base=receipt_base,
            )
        raw_bytes = resolved.read_bytes()
    except OSError as exc:
        _reject("ERR_EXTENSION_PATH", f"Unable to read origin_extension file {resolved}: {exc}", base=receipt_base)

    if len(raw_bytes) > _EXT_MAX_BYTES:
        _reject(
            "ERR_EXTENSION_PATH",
            f"origin_extension file size ({len(raw_bytes)} B) exceeds {_EXT_MAX_BYTES} B (64 KiB) limit.",
            base=receipt_base,
        )

    try:
        source_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        _reject("ERR_EXTENSION_PATH", f"origin_extension file must be valid UTF-8: {exc}", base=receipt_base)

    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if not isinstance(raw_sha, str) or not _SHA256_LOWER_RE.match(raw_sha):
        _reject(
            "ERR_EXTENSION_HASH",
            "origin_extension.sha256 must be a 64-character lowercase hexadecimal SHA-256 digest.",
            base=receipt_base,
        )
    if actual_sha != raw_sha:
        _reject(
            "ERR_EXTENSION_HASH",
            f"origin_extension SHA-256 mismatch: expected {raw_sha}, got {actual_sha}.",
            base=receipt_base,
        )
    receipt_base["sha256"] = actual_sha

    if kind == "labtalk":
        patches = parse_origin_extension_labtalk(source_text, receipt_base=receipt_base)

        def _resolve_lt(_context: Dict[str, Any]) -> List[Dict[str, Any]]:
            return [dict(p) for p in patches]

        resolve_fn: Callable[[Dict[str, Any]], List[Dict[str, Any]]] = _resolve_lt
    else:
        patches = []
        frozen_src = source_text
        frozen_base = dict(receipt_base)
        frozen_timeout = float(timeout_sec)

        def _resolve_py(context: Dict[str, Any]) -> List[Dict[str, Any]]:
            return run_python_extension_hook(
                frozen_src,
                context,
                timeout_sec=frozen_timeout,
                receipt_base=frozen_base,
            )

        resolve_fn = _resolve_py

    return {
        "schema_version": 1,
        "kind": kind,
        "path": path_str,
        "resolved_path": str(resolved),
        "sha256": actual_sha,
        "stage": stage,
        "graphs": graphs_sel,
        "patches": patches,
        "resolve_patches": resolve_fn,
    }


__all__ = [
    "OriginExtensionError",
    "validate_origin_extension_property",
    "parse_origin_extension_labtalk",
    "run_python_extension_hook",
    "parse_and_prepare_origin_extension",
]
