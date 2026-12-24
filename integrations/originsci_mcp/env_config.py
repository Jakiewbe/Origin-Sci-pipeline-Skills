"""Zero-MCP-dependency environment discovery and persisted local config for OriginSci MCP.

Keeps scientific Python (`originpro` + numpy/scipy/pandas) cleanly decoupled from the lightweight
MCP adapter runtime (`mcp>=2.3`). Persisted defaults live under `%LOCALAPPDATA%\\OriginSci\\mcp_env.json`
(or `~/.config/originsci/mcp_env.json` on non-Windows) and NEVER override explicit environment variables.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def default_config_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA", "").strip()
        if base:
            return Path(base) / "OriginSci"
    return Path.home() / ".config" / "originsci"


def saved_env_config_path() -> Path:
    override = os.environ.get("ORIGINSCI_MCP_ENV_FILE", "").strip()
    if override:
        return Path(os.path.expandvars(override))
    return default_config_dir() / "mcp_env.json"


def default_workspace_root() -> Path:
    return default_config_dir() / "mcp_workspace"


def load_saved_env_config() -> Dict[str, Any]:
    """Load persisted local MCP environment defaults unless disabled via ORIGINSCI_MCP_NO_SAVED_ENV=1."""
    if str(os.environ.get("ORIGINSCI_MCP_NO_SAVED_ENV", "")).strip().lower() in ("1", "true", "yes"):
        return {}
    cfg_p = saved_env_config_path()
    if not cfg_p.is_file():
        return {}
    try:
        obj = json.loads(cfg_p.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def save_env_config(
    *,
    input_roots: List[str],
    workspace_root: str,
    originsci_python: Optional[str] = None,
    persistent_worker: bool = True,
    worker_idle_s: int = 120,
    path: Optional[Path] = None,
) -> Path:
    target = path or saved_env_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload: Dict[str, Any] = {
        "schema_version": 1,
        "input_roots": [str(Path(os.path.expandvars(p)).resolve()) for p in input_roots if str(p).strip()],
        "workspace_root": str(Path(os.path.expandvars(workspace_root)).resolve()),
        "originsci_python": str(Path(os.path.expandvars(originsci_python)).resolve()) if originsci_python else None,
        "persistent_worker": bool(persistent_worker),
        "worker_idle_s": int(worker_idle_s),
    }
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def resolve_repo_root(hint_file: Optional[Path] = None) -> Path:
    """Resolve the repository root containing `skills/origin-sci-pipeline/scripts/run_pipeline.py`."""
    env_root = os.environ.get("ORIGINSCI_REPO_ROOT", "").strip()
    if env_root:
        cand = Path(os.path.expandvars(env_root)).resolve()
        if (cand / "skills" / "origin-sci-pipeline" / "scripts" / "run_pipeline.py").is_file():
            return cand
    base = (hint_file or Path(__file__)).resolve().parent
    for anc in (base, *base.parents):
        if (anc / "skills" / "origin-sci-pipeline" / "scripts" / "run_pipeline.py").is_file():
            return anc
    cwd = Path.cwd().resolve()
    for anc in (cwd, *cwd.parents):
        if (anc / "skills" / "origin-sci-pipeline" / "scripts" / "run_pipeline.py").is_file():
            return anc
    return (hint_file or Path(__file__)).resolve().parents[2]


def probe_python_runtime(py_path: str | Path, *, timeout_s: float = 8.0) -> Tuple[str, str]:
    """
    Probe a candidate Python interpreter without importing Origin COM.
    Returns `(tier, version_str)` where tier is `'originpro' | 'py310' | 'invalid'`.
    """
    p = Path(os.path.expandvars(str(py_path or "").strip()))
    if not p.is_file():
        return ("invalid", "")
    code = (
        "import sys, importlib.util; "
        "ver = f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}'; "
        "ok = sys.version_info >= (3, 10); "
        "op = bool(importlib.util.find_spec('originpro')) if ok else False; "
        "print(('originpro' if op else 'py310') + '|' + ver if ok else 'invalid|' + ver)"
    )
    try:
        proc = subprocess.run(
            [str(p), "-B", "-c", code],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        if proc.returncode != 0:
            return ("invalid", "")
        last = (proc.stdout or "").strip().splitlines()[-1].strip()
        if "|" in last:
            tier, ver = last.split("|", 1)
            if tier in ("originpro", "py310"):
                return (tier, ver)
    except Exception:
        pass
    return ("invalid", "")


def _iter_candidate_pythons() -> List[Path]:
    """Collect candidate Python >= 3.10 executables (explicit env, conda/venv, Origin bundled, PATH)."""
    seen: set[str] = set()
    out: List[Path] = []

    def _add(p: Optional[Path]) -> None:
        if p is None:
            return
        try:
            if not p.is_file():
                return
            key = os.path.normcase(str(p.resolve()))
        except OSError:
            return
        if key not in seen:
            seen.add(key)
            out.append(p.resolve())

    for env_key in ("ORIGINSCI_PYTHON", "SCIORIGIN_PYTHON"):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            _add(Path(os.path.expandvars(raw)))

    saved = load_saved_env_config()
    if isinstance(saved.get("originsci_python"), str) and saved["originsci_python"].strip():
        _add(Path(os.path.expandvars(saved["originsci_python"].strip())))

    _add(Path(sys.executable))

    home = Path.home()
    if os.name == "nt":
        conda_roots = [
            home / ".conda" / "envs",
            home / "miniconda3" / "envs",
            home / "anaconda3" / "envs",
            home / "miniforge3" / "envs",
            Path(r"C:\ProgramData\Miniconda3\envs"),
            Path(r"C:\ProgramData\Anaconda3\envs"),
        ]
        for env_root in conda_roots:
            if env_root.is_dir():
                try:
                    for sub in sorted(env_root.iterdir()):
                        if sub.is_dir():
                            _add(sub / "python.exe")
                except OSError:
                    pass
        # OriginLab bundled Python directories (Program Files / ProgramData / registry)
        origin_bases: List[Path] = []
        for drive_root in (Path(r"C:\Program Files\OriginLab"), Path(r"D:\Program Files\OriginLab")):
            if drive_root.is_dir():
                try:
                    for sub in sorted(drive_root.iterdir(), reverse=True):
                        if sub.is_dir():
                            origin_bases.append(sub)
                except OSError:
                    pass
        try:
            import winreg

            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                for subkey in (r"SOFTWARE\OriginLab", r"SOFTWARE\WOW6432Node\OriginLab"):
                    try:
                        with winreg.OpenKey(hive, subkey) as k:
                            idx = 0
                            while True:
                                try:
                                    name = winreg.EnumKey(k, idx)
                                    idx += 1
                                except OSError:
                                    break
                                try:
                                    with winreg.OpenKey(k, name) as sk:
                                        for val_name in ("InstallDir", "Path", "ExePath"):
                                            try:
                                                v, _ = winreg.QueryValueEx(sk, val_name)
                                                if isinstance(v, str) and v.strip():
                                                    vp = Path(v.strip())
                                                    origin_bases.append(vp.parent if vp.is_file() else vp)
                                            except OSError:
                                                pass
                                except OSError:
                                    pass
                    except OSError:
                        pass
        except Exception:
            pass
        for ob in origin_bases:
            for rel in ("Python/python.exe", "Py3/python.exe", "Python311/python.exe", "Python310/python.exe"):
                _add(ob / rel)
    else:
        for base in (home / ".conda" / "envs", home / "miniconda3" / "envs", home / "miniforge3" / "envs"):
            if base.is_dir():
                try:
                    for sub in sorted(base.iterdir()):
                        if sub.is_dir():
                            _add(sub / "bin" / "python")
                except OSError:
                    pass

    for cmd_name in ("python", "python3"):
        found = shutil.which(cmd_name)
        if found:
            _add(Path(found))

    return out


def discover_scientific_python() -> Dict[str, Any]:
    """
    Auto-discover the best Python >= 3.10 interpreter for OriginSci CLI execution.
    Prefers an interpreter with `originpro` installed; falls back to the first valid Python >= 3.10.
    """
    best_originpro: Optional[Dict[str, str]] = None
    best_py310: Optional[Dict[str, str]] = None
    checked: List[Dict[str, str]] = []

    for cand in _iter_candidate_pythons():
        tier, ver = probe_python_runtime(cand)
        rec = {"path": str(cand), "tier": tier, "version": ver}
        checked.append(rec)
        if tier == "originpro" and best_originpro is None:
            best_originpro = rec
            break
        if tier == "py310" and best_py310 is None:
            best_py310 = rec

    chosen = best_originpro or best_py310
    return {
        "found": chosen is not None,
        "has_originpro": best_originpro is not None,
        "selected": chosen,
        "checked_count": len(checked),
        "candidates": checked[:12],
    }
