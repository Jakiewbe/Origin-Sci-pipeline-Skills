from __future__ import annotations

import argparse
import base64
import copy
import difflib
import io
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import queue
import threading
import contextlib
import urllib.error
import urllib.request
from contextlib import nullcontext
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
PRESET_DIR = SKILL_ROOT / "presets"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _build_anonymized_doctor_report(info: Mapping[str, Any]) -> Dict[str, Any]:
    """Build a privacy-safe compatibility summary with zero host/user paths."""
    keep_keys = (
        "status",
        "origin_installed",
        "origin_release",
        "recommended_release",
        "version_float",
        "compatibility_tier",
        "verification_status",
        "edition",
        "ui_language",
        "originpro_installed",
        "originpro_version",
        "needs_com_text_shield",
        "probes",
        "live_probes",
        "summary_en",
        "summary_zh",
    )
    out: Dict[str, Any] = {
        "schema_version": 1,
        "python_version": sys.version.split()[0],
        "platform": platform.system(),
    }
    for k in keep_keys:
        if k in info:
            out[k] = info[k]
    return out


def _run_doctor_command(
    oc_mod: Any,
    *,
    live: bool = False,
    report: Optional[str] = None,
    force_refresh: bool = False,
    uff_audit: bool = False,
    uff_root: Optional[str] = None,
) -> Dict[str, Any]:
    """Zero-numpy doctor dispatcher supporting `--live`, `--uff-audit`, `--report <path>`, and `--force-refresh`."""
    if uff_audit and not live:
        audit_fn = getattr(oc_mod, "audit_origin_uff_hygiene", None)
        if callable(audit_fn):
            out_uff = dict(audit_fn(uff_dir=uff_root, include_details=True))
            if report:
                rep_p = Path(report).resolve()
                rep_p.parent.mkdir(parents=True, exist_ok=True)
                anon_uff = oc_mod.anonymize_uff_audit_report(out_uff)
                rep_p.write_text(json.dumps(anon_uff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                out_uff["report_file"] = str(rep_p)
            return out_uff
    if live:
        live_fn = getattr(oc_mod, "run_live_doctor_probes", None)
        if callable(live_fn):
            try:
                res = live_fn(report_path=report, force_refresh=bool(force_refresh))
            except TypeError:
                res = live_fn()
            if isinstance(res, dict):
                return res
        base = dict(oc_mod.detect_installed_origins())
        base["live_probes"] = {
            "status": "unavailable",
            "detail": "run_live_doctor_probes is not available in this origin_compat build.",
        }
        if report:
            rep_p = Path(report).resolve()
            rep_p.parent.mkdir(parents=True, exist_ok=True)
            rep_p.write_text(
                json.dumps(_build_anonymized_doctor_report(base), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            base["report_file"] = str(rep_p)
        return base

    base = dict(oc_mod.detect_installed_origins())
    if uff_audit:
        audit_fn = getattr(oc_mod, "audit_origin_uff_hygiene", None)
        if callable(audit_fn):
            base["uff_hygiene_detail"] = audit_fn(uff_dir=uff_root, include_details=True)
    if report:
        rep_p = Path(report).resolve()
        rep_p.parent.mkdir(parents=True, exist_ok=True)
        rep_p.write_text(
            json.dumps(_build_anonymized_doctor_report(base), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        base["report_file"] = str(rep_p)
    return base


# Zero-dependency fast path so `doctor` / `check-origin` / `list-packs` work without importing
# `numpy` / `pandas` / `originpro` (and `0/6` domain subpacks), while rejecting extra arguments cleanly.
if __name__ == "__main__":
    _raw_argv = sys.argv[1:]
    _want_utf8 = (
        os.environ.get("ORIGINSCI_MCP_CALL") == "1"
        or os.environ.get("PYTHONUTF8") == "1"
        or os.environ.get("PYTHONIOENCODING", "").lower().startswith("utf")
        or any(a in ("audit-paper", "inspect-project", "preview-graph", "plan-edit", "apply-edit", "undo-edit") for a in _raw_argv[:2])
    )
    if _want_utf8:
        for _stream_nm in ("stdout", "stderr"):
            _st_obj = getattr(sys, _stream_nm, None)
            if _st_obj is not None and hasattr(_st_obj, "reconfigure"):
                try:
                    _st_obj.reconfigure(encoding="utf-8", errors="strict")
                except Exception:
                    pass
    _has_help = any(f in _raw_argv for f in ("-h", "--help"))
    _args_no_dbg = [a for a in _raw_argv if a != "--debug-traceback"]
    if (not _has_help) and _args_no_dbg and _args_no_dbg[0] in ("doctor", "check-origin"):
        import origin_compat as _oc_fast

        _doc_parser = argparse.ArgumentParser(prog=f"run_pipeline.py {_args_no_dbg[0]}")
        _doc_parser.add_argument("--debug-traceback", action="store_true", default=False)
        _doc_parser.add_argument("cmd", choices=["doctor", "check-origin"])
        _doc_parser.add_argument("--live", action="store_true", default=False)
        _doc_parser.add_argument("--uff-audit", dest="uff_audit", action="store_true", default=False)
        _doc_parser.add_argument("--uff-root", dest="uff_root", default=None)
        _doc_parser.add_argument("--report", dest="report", default=None)
        _doc_parser.add_argument("--force-refresh", dest="force_refresh", action="store_true", default=False)
        _doc_args = _doc_parser.parse_args(_raw_argv)
        _doc_out = _run_doctor_command(
            _oc_fast,
            live=bool(_doc_args.live),
            report=_doc_args.report,
            force_refresh=bool(_doc_args.force_refresh),
            uff_audit=bool(_doc_args.uff_audit),
            uff_root=_doc_args.uff_root,
        )
        print(json.dumps(_doc_out, ensure_ascii=False, indent=2))
        sys.exit(0)
    if (not _has_help) and _args_no_dbg and _args_no_dbg[0] == "uff-clean":
        import origin_compat as _oc_uff

        _uc_parser = argparse.ArgumentParser(prog="run_pipeline.py uff-clean")
        _uc_parser.add_argument("--debug-traceback", action="store_true", default=False)
        _uc_parser.add_argument("cmd", choices=["uff-clean"])
        _uc_parser.add_argument("--uff-root", dest="uff_root", default=None)
        _uc_parser.add_argument("--dry-run", dest="dry_run", action="store_true", default=False)
        _uc_parser.add_argument("--apply", dest="apply", action="store_true", default=False)
        _uc_parser.add_argument("--include-external-root", dest="include_external_roots", action="append", default=[])
        _uc_parser.add_argument("--remove-all-external", dest="remove_all_external", action="store_true", default=False)
        _uc_parser.add_argument("--prune-stray-exports", dest="prune_stray_exports", action="store_true", default=False)
        _uc_parser.add_argument("--no-registry", dest="no_registry", action="store_true", default=False)
        _uc_parser.add_argument("--vault-dir", dest="vault_dir", default=None)
        _uc_args = _uc_parser.parse_args(_raw_argv)
        try:
            if _uc_args.apply and _uc_args.dry_run:
                raise ValueError("ERR_INVALID_ARGUMENT: Cannot pass both --apply and --dry-run.")
            _uc_out = _oc_uff.clean_origin_uff(
                uff_dir=_uc_args.uff_root,
                apply=bool(_uc_args.apply),
                include_external_roots=_uc_args.include_external_roots,
                remove_all_external=bool(_uc_args.remove_all_external),
                prune_stray_exports=bool(_uc_args.prune_stray_exports),
                clean_registry=not bool(_uc_args.no_registry),
                vault_dir=_uc_args.vault_dir,
            )
            print(json.dumps(_uc_out, ensure_ascii=False, indent=2))
            sys.exit(0)
        except Exception as _uc_exc:
            print(json.dumps({"status": "error", "error": str(_uc_exc)}, ensure_ascii=False, indent=2))
            sys.exit(1)
    if (not _has_help) and _args_no_dbg and _args_no_dbg[0] == "uff-rollback":
        import origin_compat as _oc_rb

        _urb_parser = argparse.ArgumentParser(prog="run_pipeline.py uff-rollback")
        _urb_parser.add_argument("--debug-traceback", action="store_true", default=False)
        _urb_parser.add_argument("cmd", choices=["uff-rollback"])
        _urb_parser.add_argument("--backup-id", dest="backup_id", default=None)
        _urb_parser.add_argument("--backup-dir", dest="backup_dir", default=None)
        _urb_parser.add_argument("--uff-root", dest="uff_root", default=None)
        _urb_parser.add_argument("--dry-run", dest="dry_run", action="store_true", default=False)
        _urb_parser.add_argument("--apply", dest="apply", action="store_true", default=False)
        _urb_parser.add_argument("--vault-dir", dest="vault_dir", default=None)
        _urb_args = _urb_parser.parse_args(_raw_argv)
        try:
            if _urb_args.apply and _urb_args.dry_run:
                raise ValueError("ERR_INVALID_ARGUMENT: Cannot pass both --apply and --dry-run.")
            _urb_out = _oc_rb.rollback_origin_uff(
                backup_id=_urb_args.backup_id,
                backup_dir=_urb_args.backup_dir,
                uff_dir=_urb_args.uff_root,
                apply=bool(_urb_args.apply),
                vault_dir=_urb_args.vault_dir,
            )
            print(json.dumps(_urb_out, ensure_ascii=False, indent=2))
            sys.exit(0)
        except Exception as _urb_exc:
            print(json.dumps({"status": "error", "error": str(_urb_exc)}, ensure_ascii=False, indent=2))
            sys.exit(1)
    if (not _has_help) and _args_no_dbg == ["list-packs"]:
        import packs as _pk_fast

        print(json.dumps({"domain_packs": _pk_fast.list_domain_packs()}, ensure_ascii=False, indent=2))
        sys.exit(0)
    if (not _has_help) and _args_no_dbg and _args_no_dbg[0] == "list-templates":
        import origin_compat as _oc_tpl

        _lt_parser = argparse.ArgumentParser(prog="run_pipeline.py list-templates")
        _lt_parser.add_argument("--debug-traceback", action="store_true", default=False)
        _lt_parser.add_argument("cmd", choices=["list-templates"])
        _lt_parser.add_argument("-q", "--query", dest="query", default=None)
        _lt_parser.add_argument(
            "-k",
            "--kind",
            dest="kind",
            default="all",
            choices=["all", "template", "templates", "theme", "themes", "palette", "palettes", "project", "projects"],
        )
        _lt_parser.add_argument("--include-system", dest="include_system", action="store_true", default=False)
        _lt_parser.add_argument("--limit", dest="limit", type=int, default=200)
        _lt_args = _lt_parser.parse_args(_raw_argv)
        _lt_out = _oc_tpl.discover_local_origin_assets(
            query=_lt_args.query,
            kind=_lt_args.kind,
            include_system=bool(_lt_args.include_system),
            max_items=int(_lt_args.limit),
        )
        print(json.dumps(_lt_out, ensure_ascii=False, indent=2))
        sys.exit(0)
    if (not _has_help) and _args_no_dbg and _args_no_dbg[0] in ("inspect-project", "preview-graph", "plan-edit", "apply-edit", "undo-edit"):
        import origin_edit_engine as _oee_fast

        sys.exit(_oee_fast.run_edit_cli(_raw_argv))
    if (not _has_help) and len(_args_no_dbg) > 1 and _args_no_dbg[0] == "list-packs":
        _doc_cmd = _args_no_dbg[0]
        _extra = _args_no_dbg[1:]
        sys.stderr.write(
            f"usage: run_pipeline.py {_doc_cmd}\nrun_pipeline.py: error: unrecognized arguments: {' '.join(_extra)}\n"
        )
        sys.exit(2)

try:
    import numpy as np
    if (
        __name__ == "__main__"
        and (not _has_help)
        and _args_no_dbg
        and _args_no_dbg[0] == "init-template"
        and ("--from" not in _raw_argv)
        and not any(a.startswith("--from=") for a in _raw_argv)
    ):
        import chart_grammar as _cg_fast

        _it_parser = argparse.ArgumentParser(prog="run_pipeline.py init-template", add_help=False)
        _it_parser.add_argument("--debug-traceback", action="store_true", default=False)
        _it_parser.add_argument("cmd", choices=["init-template"])
        _it_parser.add_argument("mode")
        _it_parser.add_argument("--data-contract", dest="data_contract", action="store_true", default=False)
        _it_parser.add_argument("--skip-origin", dest="skip_origin", action="store_true", default=False)
        _it_parser.add_argument("--data", dest="data_source", default=None)
        _it_parser.add_argument("-o", "--output", dest="output", default=None)
        try:
            _it_args, _it_unk = _it_parser.parse_known_args(_raw_argv)
        except SystemExit:
            _it_args, _it_unk = None, ["_"]
        if (
            _it_args is not None
            and not _it_unk
            and _it_args.mode in _cg_fast.GRAMMAR_MODE_ALIASES
            and ((not _it_args.data_contract) or _it_args.mode == "chart_grammar")
        ):
            _fast_tpl = (
                _cg_fast.build_data_contract_starter_template()
                if _it_args.data_contract
                else _cg_fast.generate_mode_template(_it_args.mode)
            )
            if _it_args.output:
                _fast_out_p = Path(_it_args.output).resolve()
                _fast_out_p.parent.mkdir(parents=True, exist_ok=True)
                _fast_out_p.write_text(json.dumps(_fast_tpl, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                _fast_res: Any = {
                    "status": "success",
                    "mode": _it_args.mode,
                    "output_file": str(_fast_out_p),
                    "encoding": "utf-8",
                }
            else:
                _fast_res = _fast_tpl
            print(json.dumps(_fast_res, ensure_ascii=False, indent=2))
            sys.exit(0)
    import chart_grammar
    import domain_workflows
    import excel_exporter
    import native_workflows
    import origin_builder
    import origin_edit_engine
    import origin_native_ops
    import origin_compat
    import origin_extension as _origin_ext_mod
    import origin_project_io
    import origin_renderer
    import origin_theme
    import tabular_core as tc
    import validator
except (ModuleNotFoundError, ImportError) as _exc_dep:
    if __name__ == "__main__":
        if any(f in sys.argv[1:] for f in ("-h", "--help")):
            _sub = next((a for a in sys.argv[1:] if not a.startswith("-")), "")
            print(
                f"usage: run_pipeline.py {_sub + ' ' if _sub else ''}[options]\n"
                "SciOrigin Pipeline CLI (zero-dependency help).\n"
                "Subcommands: doctor, check-origin, list-modes, list-packs, list-templates, scan, inspect, propose, inspect-opju, audit-opju, extract-style, init-template, validate, run, run-batch, deploy, rollback, inspect-project, preview-graph, plan-edit, apply-edit, undo-edit, mcp-worker.\n"
                "Note: plotting/validation requires numpy, scipy, pandas, openpyxl, pillow, matplotlib (plus originpro on Windows)."
            )
            sys.exit(0)
        _missing_nm = getattr(_exc_dep, "name", None) or str(_exc_dep)
        print(
            json.dumps(
                {
                    "status": "error",
                    "execution_mode": "error",
                    "error_code": "ERR_DEPENDENCY_MISSING",
                    "message": f"Required Python package is missing: {_missing_nm}",
                    "hint": "Install required packages: pip install numpy scipy pandas openpyxl pillow matplotlib (plus originpro on Windows).",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        sys.exit(2)
    raise


# Public & test-contract re-exports via module attribute bindings (zero duplicate top-level `def`s)
OriginExtensionError = _origin_ext_mod.OriginExtensionError
parse_and_prepare_origin_extension = _origin_ext_mod.parse_and_prepare_origin_extension
parse_origin_extension_labtalk = _origin_ext_mod.parse_origin_extension_labtalk
run_python_extension_hook = _origin_ext_mod.run_python_extension_hook
validate_origin_extension_property = _origin_ext_mod.validate_origin_extension_property
validate_render_template_config = native_workflows.validate_render_template_config
validate_update_existing_config = native_workflows.validate_update_existing_config
validate_compose_figure_config = native_workflows.validate_compose_figure_config
import contextvars

_load_plain_tabular_sheet = tc.load_dataframe_sheet
_load_strict_tabular_table = tc.load_strict_table
_ACTIVE_PRELOAD_TABLE_CACHE_VAR: contextvars.ContextVar[Optional[Dict[Tuple[Any, ...], Any]]] = contextvars.ContextVar(
    "sciorigin_preload_table_cache",
    default=None,
)


def _load_plain_tabular_sheet_cached(path: Path, *, sheet: Any = 0, header_row: Any = 0) -> Any:
    """Request-local table cache active only inside `_preload_grammar_config_data` (preserves int vs str sheet selector type)."""
    cache = _ACTIVE_PRELOAD_TABLE_CACHE_VAR.get()
    if cache is None:
        return _load_plain_tabular_sheet(path, sheet=sheet, header_row=header_row)
    try:
        resolved_p = str(Path(path).resolve())
    except Exception:
        resolved_p = str(path)
    key = (resolved_p, type(sheet).__name__, sheet, type(header_row).__name__, header_row)
    if key in cache:
        return cache[key]
    df_loaded = _load_plain_tabular_sheet(path, sheet=sheet, header_row=header_row)
    cache[key] = df_loaded
    return df_loaded
_skipped_rendered_audit = validator.skipped_rendered_audit
_finalize_audit = validator.finalize_audit


def _get_electrochem_transforms() -> Any:
    import electrochem_transforms

    return electrochem_transforms


def _get_packs() -> Any:
    import packs

    return packs


def _get_parsers() -> Any:
    import parsers

    return parsers


def _parse_captured_json_object(raw_text: str) -> Dict[str, Any]:
    text = str(raw_text or "").strip()
    if not text:
        return {"status": "error", "error_code": "ERR_WORKER_EMPTY"}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    # Fallback: locate the last top-level JSON object if any preamble text preceded it.
    dec = json.JSONDecoder()
    for idx in range(len(text) - 1, -1, -1):
        if text[idx] != "{":
            continue
        try:
            obj, end = dec.raw_decode(text, idx)
            if isinstance(obj, dict) and not text[end:].strip():
                return obj
        except ValueError:
            continue
    raise ValueError("ERR_WORKER_PROTOCOL")


def _run_mcp_worker() -> None:
    """Serve bounded UTF-8 NDJSON CLI requests while retaining one shared Origin session."""
    for _stream_nm in ("stdout", "stderr"):
        _st_obj = getattr(sys, _stream_nm, None)
        if _st_obj is not None and hasattr(_st_obj, "reconfigure"):
            try:
                _st_obj.reconfigure(encoding="utf-8", errors="strict")
            except Exception:
                pass
    idle_raw = os.environ.get("ORIGINSCI_MCP_WORKER_IDLE_S", "120")
    try:
        idle_s = max(0.05, float(idle_raw))
    except ValueError:
        idle_s = 120.0
    requests: "queue.Queue[Optional[str]]" = queue.Queue()

    def _reader() -> None:
        try:
            for line in sys.stdin:
                requests.put(line)
        finally:
            requests.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    original_argv = list(sys.argv)
    initial_cwd = os.getcwd()
    edit_cmds = {"inspect-project", "preview-graph", "plan-edit", "apply-edit", "undo-edit"}
    try:
        with origin_builder.shared_origin_session(strict_isolation=True):
            last_yield_seen_ns = origin_builder.get_origin_lock_yield_mtime_ns()
            idle_started = time.monotonic()
            while True:
                line = None
                wait_poll_s = min(0.25, idle_s)
                while True:
                    remaining = idle_s - (time.monotonic() - idle_started)
                    if remaining <= 0:
                        break
                    try:
                        line = requests.get(timeout=min(wait_poll_s, remaining))
                        break
                    except queue.Empty:
                        cur_yield_ns = origin_builder.get_origin_lock_yield_mtime_ns()
                        if cur_yield_ns > last_yield_seen_ns:
                            print("[mcp-worker] yielding idle Origin COM session to waiting process", file=sys.stderr, flush=True)
                            line = None
                            break
                if line is None:
                    break
                req: Any = None
                try:
                    req = json.loads(line)
                    if not isinstance(req, dict) or req.get("op") == "shutdown":
                        break
                    req_id = req.get("id")
                    raw_args = req.get("args")
                    if not isinstance(raw_args, list) or not raw_args or not all(isinstance(x, str) for x in raw_args):
                        raise ValueError("ERR_WORKER_PROTOCOL")
                    def _exec_worker_once() -> Tuple[int, Dict[str, Any]]:
                        os.chdir(initial_cwd)
                        origin_builder.set_active_style(None)
                        cap_buf = io.StringIO()
                        ec_local = 0
                        with contextlib.redirect_stdout(cap_buf):
                            if raw_args[0] in edit_cmds:
                                import origin_edit_engine as _oee_worker

                                ec_local = int(_oee_worker.run_edit_cli(raw_args))
                            else:
                                sys.argv = [str(SCRIPT_DIR / "run_pipeline.py")] + list(raw_args)
                                try:
                                    main()
                                except SystemExit as se:
                                    ec_local = int(se.code) if isinstance(se.code, int) else (0 if se.code is None else 2)
                        return ec_local, _parse_captured_json_object(cap_buf.getvalue())

                    exit_code, payload = _exec_worker_once()
                    _retryable_cmds = {
                        "inspect-project",
                        "audit-opju",
                    }
                    if (
                        isinstance(payload, dict)
                        and payload.get("status") == "error"
                        and payload.get("error_code") != "ERR_ORIGIN_MODAL_BLOCKED"
                        and raw_args[0] in _retryable_cmds
                        and not origin_builder.get_shared_origin_session_stats().get("healthy", True)
                    ):
                        print(
                            f"[mcp-worker] transient Origin COM fault on '{raw_args[0]}'; recovering session and retrying once",
                            file=sys.stderr,
                            flush=True,
                        )
                        exit_code, payload = _exec_worker_once()
                    print(
                        json.dumps({"id": req_id, "cli_exit_code": exit_code, "result": payload}, ensure_ascii=False),
                        flush=True,
                    )
                    if not origin_builder.get_shared_origin_session_stats().get("healthy", True):
                        # Exit cleanly after emitting the response so the parent MCP adapter spawns a fresh worker.
                        print("[mcp-worker] shared Origin session marked unhealthy; exiting for fresh respawn", file=sys.stderr, flush=True)
                        break
                except Exception as exc:
                    err_code = (
                        "ERR_ORIGIN_MODAL_BLOCKED"
                        if isinstance(exc, origin_compat.OriginModalBlockedError)
                        else "ERR_WORKER_PROTOCOL"
                    )
                    print(
                        json.dumps(
                            {
                                "id": req.get("id") if isinstance(req, dict) else None,
                                "cli_exit_code": 2,
                                "result": {
                                    "status": "error",
                                    "error_code": err_code,
                                    "detail": str(exc)[:240],
                                },
                            },
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                    if isinstance(exc, (AssertionError, origin_compat.OriginModalBlockedError)) or not origin_builder.get_shared_origin_session_stats().get("healthy", True):
                        print(f"[mcp-worker] terminating after fatal session error ({err_code}): {exc}", file=sys.stderr, flush=True)
                        break
                finally:
                    try:
                        os.chdir(initial_cwd)
                    except OSError:
                        pass
                    try:
                        origin_builder.set_active_style(None)
                    except Exception:
                        pass
                    last_yield_seen_ns = origin_builder.get_origin_lock_yield_mtime_ns()
                    idle_started = time.monotonic()
    finally:
        sys.argv = original_argv
        try:
            os.chdir(initial_cwd)
        except OSError:
            pass


def _get_plotter() -> Any:
    """Lazy-import `plotter` ONLY when `--skip-origin` offline fallback is explicitly requested."""
    import plotter

    return plotter


# Canonical 44-mode template & alias SSOT (`27` grammar + `14` domain + `3` native = `44` modes)
TEMPLATES: Dict[str, Dict[str, Any]] = {
    **domain_workflows.DOMAIN_TEMPLATES,
    **{m: chart_grammar.generate_mode_template(m) for m in chart_grammar.SUPPORTED_GRAMMAR_MODES},
    **native_workflows.NATIVE_TEMPLATES,
}

CANONICAL_DOMAIN_MODES: Tuple[str, ...] = tuple(
    sorted(set(domain_workflows.DOMAIN_TEMPLATES.keys()) | set(native_workflows.NATIVE_TEMPLATES.keys()))
)
CANONICAL_ALL_MODES: Tuple[str, ...] = tuple(
    sorted(set(chart_grammar.SUPPORTED_GRAMMAR_MODES) | set(CANONICAL_DOMAIN_MODES))
)
GRAMMAR_ALIAS_MODES: Tuple[str, ...] = tuple(
    k for k in chart_grammar.GRAMMAR_MODE_ALIASES.keys() if k not in chart_grammar.SUPPORTED_GRAMMAR_MODES
)
ALL_INIT_TEMPLATE_MODES: List[str] = sorted(
    set(CANONICAL_ALL_MODES) | set(chart_grammar.GRAMMAR_MODE_ALIASES.keys())
)


def cmd_scan(args: argparse.Namespace) -> Dict[str, Any]:
    return _get_parsers().scan_directory(args.target)


_HEADER_UNIT_RE = chart_grammar._HEADER_UNIT_RE
_NON_UNIT_QUALIFIER_RE = chart_grammar._NON_UNIT_QUALIFIER_RE
_ERR_STANDALONE_RE = chart_grammar._ERR_STANDALONE_RE
_ERR_SUFFIX_RE = chart_grammar._ERR_SUFFIX_RE
_ERR_PREFIX_RE = chart_grammar._ERR_PREFIX_RE
_ERR_WRAP_RE = chart_grammar._ERR_WRAP_RE

_DISCIPLINE_PRESET_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    (
        "style_electrochem",
        re.compile(
            r"voltage|potential|capacity|mah|mwh|coulombic|impedance|nyquist|bode|overpotential|tafel|faradaic|"
            r"cycle|cycling|cathode|anode|battery|electrolyte|current|discharge|charge|lsv|eis|oer|orr|her|ecsa|"
            r"电压|电位|电势|容量|库仑|阻抗|过电位|电流|循环|充放电|电池|电解液|电化学",
            re.IGNORECASE,
        ),
    ),
    (
        "style_spectroscopy",
        re.compile(
            r"wavelength|raman|binding.?energy|cm[-⁻]1|cm⁻¹|wavenumber|ftir|xps|xrd|2theta|2θ|nmr|ppm|"
            r"absorbance|transmittance|intensity|fluorescence|uv-?vis|spectrum|spectra|raman.?shift|"
            r"波长|波数|拉曼|结合能|红外|光谱|衍射|透射率|吸光度|荧光|化学位移",
            re.IGNORECASE,
        ),
    ),
    (
        "style_mechanics",
        re.compile(
            r"stress|strain|mpa|gpa|modulus|young|tensile|compressive|fracture|fatigue|hardness|creep|"
            r"displacement|load|force|\bkn\b|yield.?strength|elongation|"
            r"应力|应变|模量|拉伸|压缩|断裂|疲劳|硬度|位移|载荷|力学|韧性",
            re.IGNORECASE,
        ),
    ),
    (
        "style_photonics",
        re.compile(
            r"photon|laser|refractive|optical|luminescence|quantum.?efficiency|\beqe\b|\biqe\b|photocurrent|"
            r"irradiance|fluence|bandgap|terahertz|\bthz\b|cavity|waveguide|reflectance|transmittivity|"
            r"光子|激光|折射率|光学|量子效率|光电流|带隙|反射率|光致发光|波导",
            re.IGNORECASE,
        ),
    ),
    (
        "style_ecology",
        re.compile(
            r"species|biodiversity|shannon|richness|abundance|biomass|canopy|trophic|habitat|ecosystem|"
            r"\bnpp\b|\bgpp\b|\bndvi\b|salinity|transect|community|population|"
            r"物种|多样性|丰度|生物量|生态|群落|生境|植被|种群",
            re.IGNORECASE,
        ),
    ),
    (
        "style_pharmacology",
        re.compile(
            r"ic50|ec50|dose|concentration|inhibition|viability|pharmacokinetic|\bauc\b|cmax|clearance|"
            r"half.?life|cytotoxicity|agonist|antagonist|\bmg/kg\b|μm|"
            r"剂量|半数抑制|抑制率|药代|药物|细胞活力|毒性|受体|浓度",
            re.IGNORECASE,
        ),
    ),
    (
        "style_geoscience",
        re.compile(
            r"depth|elevation|altitude|seismic|magnitude|lithology|porosity|permeability|stratigraphy|"
            r"mineral|isotope|δ18o|δ13c|d18o|d13c|sediment|basalt|crust|fault|geochem|latitude|longitude|"
            r"深度|高程|海拔|地震|岩性|孔隙度|渗透率|地层|矿物|同位素|沉积|地质|经度|纬度",
            re.IGNORECASE,
        ),
    ),
    (
        "style_machine_learning",
        re.compile(
            r"epoch|loss|train|val|validation|perplexity|bleu|rouge|learning.?rate|gradient|transformer|"
            r"embedding|latency|throughput|flops|params|ablation|benchmark|reward|"
            r"训练|验证|损失|轮次|学习率|困惑度|推理|延迟|吞吐|消融|基准",
            re.IGNORECASE,
        ),
    ),
    (
        "style_ai_classification",
        re.compile(
            r"\broc\b|auroc|auprc|precision|recall|\bf1\b|\bfpr\b|\btpr\b|sensitivity|specificity|"
            r"confusion|accuracy|classifier|logits|threshold|"
            r"准确率|精确率|召回率|灵敏度|特异度|混淆矩阵|分类|阈值",
            re.IGNORECASE,
        ),
    ),
    (
        "style_biomedicine",
        re.compile(
            r"survival|kaplan|hazard|gene|expression|log2fc|fold.?change|pvalue|p_value|\bfdr\b|padj|"
            r"transcript|protein|western|elisa|cell|tumor|patient|cohort|biomarker|\brna\b|\bdna\b|"
            r"存活|生存|基因|表达|蛋白|细胞|肿瘤|患者|队列|显著性|差异表达",
            re.IGNORECASE,
        ),
    ),
    (
        "style_environment",
        re.compile(
            r"pm2\.?5|pm10|\baqi\b|co2|ch4|nox|so2|ozone|\bcod\b|\bbod\b|\btoc\b|heavy.?metal|pollutant|"
            r"emission|wastewater|degradation|removal|dissolved.?oxygen|turbidity|rainfall|runoff|"
            r"污染物|排放|废水|降解|去除率|水质|大气|空气质量|浊度|降雨|径流|环境",
            re.IGNORECASE,
        ),
    ),
    (
        "style_chemical_engineering",
        re.compile(
            r"catalyst|catalysis|conversion|selectivity|yield|\btof\b|\bton\b|ghsv|whsv|reactor|kinetics|"
            r"arrhenius|activation.?energy|adsorption|desorption|isotherm|\bbet\b|pore|mass.?transfer|"
            r"reynolds|nusselt|viscosity|flow.?rate|mass.?activity|specific.?activity|"
            r"催化剂|催化|转化率|选择性|产率|收率|反应器|动力学|活化能|吸附|脱附|孔径|传质|黏度|流速|活性",
            re.IGNORECASE,
        ),
    ),
    (
        "style_semiconductor",
        re.compile(
            r"\bvgs\b|\bvds\b|\bids\b|mosfet|\bfet\b|mobility|subthreshold|on/off|gate|drain|channel|"
            r"transconductance|threshold.?voltage|\bvth\b|wafer|doping|carrier|hall|sheet.?resistance|cmos|diode|"
            r"栅压|漏极|源极|迁移率|亚阈值|阈值电压|晶圆|掺杂|载流子|方块电阻|半导体|器件",
            re.IGNORECASE,
        ),
    ),
)

_UNIT_TO_QUANTITY_LABEL: Dict[str, str] = {
    "mah/g": "Specific Capacity",
    "mah": "Capacity",
    "wh/kg": "Energy Density",
    "w/kg": "Power Density",
    "ma/cm^2": "Current Density",
    "a/cm^2": "Current Density",
    "a/mg_pt": "Mass Activity",
    "a/mg": "Mass Activity",
    "a/g": "Specific Current",
    "v": "Potential",
    "mv": "Potential",
    "mpa": "Stress",
    "gpa": "Modulus",
    "%": "Percentage",
    "nm": "Wavelength",
    "cm^-1": "Wavenumber",
    "a.u.": "Intensity",
    "au": "Intensity",
    "ev": "Energy",
    "mev": "Energy",
    "kev": "Energy",
    "uev": "Energy",
    "k": "Temperature",
    "c": "Temperature",
    "°c": "Temperature",
    "g": "Mass",
    "mg": "Mass",
    "s": "Time",
    "min": "Time",
    "h": "Time",
    "hz": "Frequency",
    "khz": "Frequency",
    "mhz": "Frequency",
    "ghz": "Frequency",
    "thz": "Frequency",
    "cm^-1": "Wavenumber",
    "cm-1": "Wavenumber",
    "ohm": "Resistance",
    "ω": "Resistance",
}


def _canonicalize_unit_key(raw_unit: Optional[str]) -> str:
    """Delegate to unified `chart_grammar.canonicalize_unit_key` (strict SI prefix case preservation)."""
    return chart_grammar.canonicalize_unit_key(raw_unit)


def _parse_header_label_unit(col_name: str, *, allow_physical_suffix: bool = False) -> Tuple[str, Optional[str], str]:
    """Delegate to unified `chart_grammar.parse_header_label_unit` (ASCII/fullwidth brackets + optional physical suffix)."""
    return chart_grammar.parse_header_label_unit(col_name, allow_physical_suffix=allow_physical_suffix)


def _norm_match_key(text: str) -> str:
    s = re.sub(r"[\s_\-\.]+", "", str(text or "").strip().lower())
    return s


def _strip_mean_suffix(label: str) -> str:
    return re.sub(r"[\s_\-\.]*(?:mean|avg|average|val|value|均值|平均)$", "", str(label or "").strip(), flags=re.IGNORECASE).strip()


def _parse_error_col_stem_and_unit(col_name: str) -> Tuple[bool, Optional[str], str, str, bool]:
    """Delegate to unified `chart_grammar.parse_error_col_stem_and_unit`."""
    return chart_grammar.parse_error_col_stem_and_unit(col_name)


def _detect_error_column_stem(col_name: str) -> Tuple[bool, Optional[str], str]:
    """Return `(is_error_col, base_stem_or_None_if_standalone, err_kind)`."""
    is_err, stem, kind, _, _ = _parse_error_col_stem_and_unit(col_name)
    return is_err, stem, kind


def _error_col_unit_compatible(err_col_name: str, val_col_name: str) -> bool:
    """Delegate to unified `chart_grammar.error_col_unit_compatible`."""
    return chart_grammar.error_col_unit_compatible(err_col_name, val_col_name)


def _pair_error_columns(
    numeric_cols: List[Dict[str, Any]],
    x_col: Optional[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Tuple[str, str]], List[Dict[str, str]]]:
    """Pair `*_SD`, `*_SE`, `*_std`, `*_err`, `±`, `误差`, `标准差` columns to matching value columns.

    Orphaned error-named columns with no matching value column (or incompatible physical units) are kept as
    separate curves so unit-mismatched error bars (e.g. `Energy_meV` + `SD (eV)`) are never silently bound.
    """
    candidates = [c for c in numeric_cols if c is not x_col]
    classified: List[Tuple[Dict[str, Any], bool, Optional[str], str]] = []
    for c in candidates:
        is_err, stem, kind = _detect_error_column_stem(c["name"])
        classified.append((c, is_err, stem, kind))

    value_cols = [c for c, is_err, _, _ in classified if not is_err]
    if not value_cols:
        return candidates, {}, []

    # Build lookup index for value columns (list per key; strip qualifier brackets like `(mean)` so exact stems match!)
    val_key_map: Dict[str, List[Dict[str, Any]]] = {}
    for vc in value_cols:
        v_base, _, _ = _parse_header_label_unit(vc["name"], allow_physical_suffix=True)
        v_core = chart_grammar.strip_trailing_qualifier_brackets(v_base)
        for k_str in (vc["name"], v_base, v_core, _strip_mean_suffix(v_base), _strip_mean_suffix(v_core)):
            nk = _norm_match_key(k_str)
            if nk:
                lst = val_key_map.setdefault(nk, [])
                if vc not in lst:
                    lst.append(vc)

    paired_map: Dict[str, Tuple[str, str]] = {}
    paired_records: List[Dict[str, str]] = []
    unpaired_err_cols: List[Dict[str, Any]] = []

    def _header_tokens(col_name_str: str) -> List[str]:
        base_s, _, _ = _parse_header_label_unit(col_name_str, allow_physical_suffix=True)
        return [t.lower() for t in re.split(r"[\s\-_/&+,()（）【】\[\]]+", base_s) if t.strip()]

    def _stem_matches_col(stem_str: str, vc_obj: Dict[str, Any]) -> bool:
        s_nk = _norm_match_key(stem_str)
        v_base, _, _ = _parse_header_label_unit(vc_obj["name"], allow_physical_suffix=True)
        v_nk = _norm_match_key(v_base)
        if s_nk and len(s_nk) >= 2 and (v_nk.startswith(s_nk) or s_nk.startswith(v_nk)):
            return True
        s_toks = [t.lower() for t in re.split(r"[\s\-_/&+,()（）【】\[\]]+", stem_str) if len(t.strip()) >= 2]
        if not s_toks:
            return False
        v_toks = set(_header_tokens(vc_obj["name"]))
        return all(st in v_toks for st in s_toks)

    def _can_pair(err_c: Dict[str, Any], val_c: Optional[Dict[str, Any]]) -> bool:
        return (
            val_c is not None
            and val_c["name"] not in paired_map
            and _error_col_unit_compatible(err_c["name"], val_c["name"])
        )

    last_val_col: Optional[Dict[str, Any]] = None
    for c, is_err, stem, kind in classified:
        if not is_err:
            last_val_col = c
            continue
        matched_val: Optional[Dict[str, Any]] = None
        if stem:
            nk = _norm_match_key(stem)
            nk_sm = _norm_match_key(_strip_mean_suffix(stem))
            exact_cands: List[Dict[str, Any]] = []
            for key_cand in (nk, nk_sm):
                for vc_cand in val_key_map.get(key_cand, ()):
                    if vc_cand not in exact_cands:
                        exact_cands.append(vc_cand)
            if exact_cands:
                # Exact stem match exists (e.g. `Energy_meV` for `Energy_SD_eV`): ONLY pair with a unit-compatible
                # exact candidate; NEVER fall through to fuzzy prefix/token matching against a different quantity
                # (e.g. `EnergyLoss_eV`).
                for vc_cand in exact_cands:
                    if _can_pair(c, vc_cand):
                        matched_val = vc_cand
                        break
            else:
                if (
                    matched_val is None
                    and _can_pair(c, last_val_col)
                    and last_val_col is not None
                    and _stem_matches_col(stem, last_val_col)
                ):
                    matched_val = last_val_col
                if matched_val is None:
                    # Global prefix match fallback (e.g., `Pristine_SD` matching `Pristine_Capacity (mAh/g)`)
                    for vc in value_cols:
                        if not _can_pair(c, vc):
                            continue
                        v_base, _, _ = _parse_header_label_unit(vc["name"], allow_physical_suffix=True)
                        v_nk = _norm_match_key(v_base)
                        if nk and len(nk) >= 2 and (v_nk.startswith(nk) or nk.startswith(v_nk)):
                            matched_val = vc
                            break
                if matched_val is None:
                    # Token-in-header fallback (e.g., `Coated_SD` -> `Al2O3-Coated NCM811 (mAh/g)`)
                    for vc in value_cols:
                        if not _can_pair(c, vc):
                            continue
                        if _stem_matches_col(stem, vc):
                            matched_val = vc
                            break
        elif _can_pair(c, last_val_col):
            matched_val = last_val_col
        elif len(value_cols) == 1 and _can_pair(c, value_cols[0]):
            matched_val = value_cols[0]

        if matched_val is not None and _can_pair(c, matched_val):
            err_label = "SE" if kind in ("SE", "SEM", "标准误") else ("SD" if kind in ("SD", "STD", "STDEV", "标准差") else "error")
            paired_map[matched_val["name"]] = (c["name"], err_label)
            paired_records.append({"value_col": matched_val["name"], "error_col": c["name"], "error_type": err_label})
        else:
            unpaired_err_cols.append(c)

    final_vals = [c for c in candidates if c in value_cols or c in unpaired_err_cols]
    return final_vals, paired_map, paired_records


def _infer_discipline_style_preset(path: Path, columns: List[Dict[str, Any]]) -> Tuple[str, Optional[str]]:
    """Score all 13 `style_*` discipline presets by Chinese + English header & filename keywords."""
    corpus = " ".join([path.stem] + [str(c.get("name", "")) for c in columns])
    best_preset = "style_publication_minimal"
    best_score = 0
    best_matches: List[str] = []
    for preset_id, rx in _DISCIPLINE_PRESET_PATTERNS:
        hits = rx.findall(corpus)
        if not hits:
            continue
        uniq_hits = sorted({str(h).strip().lower() for h in hits if str(h).strip()})
        score = len(hits) + len(uniq_hits)
        if score > best_score:
            best_score = score
            best_preset = preset_id
            best_matches = uniq_hits[:4]
    if best_score > 0:
        return best_preset, ", ".join(best_matches)
    return "style_publication_minimal", None


def _derive_group_y_axis(series_cols: List[Dict[str, Any]]) -> Tuple[str, Optional[str]]:
    """Build a crisp Y-axis `(label, unit)` without concatenating 6 headers."""
    parsed = [_parse_header_label_unit(c["name"], allow_physical_suffix=True) for c in series_cols]
    labels = [p[0] for p in parsed]
    units = [p[1] for p in parsed if p[1]]
    unit_keys = [p[2] for p in parsed if p[2]]
    all_have_unit = len(units) == len(series_cols)
    shared_unit = units[0] if (all_have_unit and len(set(unit_keys)) == 1) else None
    shared_ukey = unit_keys[0] if shared_unit else ""

    if len(series_cols) == 1:
        return labels[0], shared_unit

    # Check common multi-token prefix (e.g., `Voltage 0`..`Voltage 6` -> `Voltage`)
    tok_lists = [re.split(r"[\s_\-]+", lb.strip()) for lb in labels if lb.strip()]
    common_toks: List[str] = []
    if tok_lists and len(tok_lists) == len(labels):
        for tok_i in range(min(len(t) for t in tok_lists)):
            cand_t = tok_lists[0][tok_i]
            if all(t[tok_i].lower() == cand_t.lower() for t in tok_lists[1:]):
                common_toks.append(cand_t)
            else:
                break
    if common_toks:
        prefix = " ".join(common_toks).strip()
        if len(prefix) >= 2 and not prefix.isdigit():
            return prefix, shared_unit

    if shared_ukey and shared_ukey.lower() in _UNIT_TO_QUANTITY_LABEL:
        return _UNIT_TO_QUANTITY_LABEL[shared_ukey.lower()], shared_unit

    if len(labels) <= 2:
        joined = " / ".join(labels)
        if len(joined) <= 42:
            return joined, shared_unit

    if shared_unit:
        return "Value", shared_unit
    return "Value", None


def _inspect_tabular_fallback(
    target_p: Path,
    *,
    suggest: bool = False,
    sheet: Any = 0,
    journal_spec: Optional[str] = None,
    style_preset: Optional[str] = None,
    data_ref: Optional[str] = None,
    output_dir: str = "./out_figure",
) -> Dict[str, Any]:
    """Inspect categorical/grouped CSV/TSV/Excel tables when spectrum XY inspection is not applicable."""
    import pandas as pd

    sheet_names: Optional[List[str]] = None
    if target_p.suffix.lower() in (".xlsx", ".xls", ".xlsm"):
        with pd.ExcelFile(target_p) as xf:
            sheet_names = [str(s) for s in xf.sheet_names]
    df = _load_plain_tabular_sheet(target_p, sheet=sheet)
    columns_info: List[Dict[str, Any]] = []
    for col in df.columns:
        ser = df[col]
        num = pd.to_numeric(ser, errors="coerce")
        valid_num = num.dropna()
        non_null = ser.dropna()
        clean_lbl, parsed_u, _ = _parse_header_label_unit(str(col))
        info: Dict[str, Any] = {
            "name": str(col),
            "clean_label": clean_lbl,
            "unit": parsed_u,
            "non_null": int(len(non_null)),
            "null_count": int(len(ser) - len(non_null)),
        }
        if len(non_null) > 0 and len(valid_num) >= max(1, int(0.8 * len(non_null))):
            info["kind"] = "numeric"
            info["min"] = float(valid_num.min())
            info["max"] = float(valid_num.max())
            info["numeric_count"] = int(len(valid_num))
        else:
            info["kind"] = "categorical"
            vc = non_null.astype(str).value_counts()
            info["unique_count"] = int(len(vc))
            info["top_values"] = {str(k): int(v) for k, v in vc.head(12).items()}
        columns_info.append(info)
    sample_rows = [
        {str(k): (None if pd.isna(v) else (v.item() if hasattr(v, "item") else v)) for k, v in row.items()}
        for row in df.head(5).to_dict(orient="records")
    ]
    out: Dict[str, Any] = {
        "status": "ok",
        "kind": "tabular",
        "file": str(target_p.resolve()),
        "rows": int(len(df)),
        "columns": [str(c) for c in df.columns],
        "column_summary": columns_info,
        "sample_rows": sample_rows,
    }
    if suggest:
        out["chart_recommendation"] = _recommend_table_chart(
            target_p,
            df,
            columns_info,
            journal_spec=journal_spec,
            style_preset=style_preset,
            data_ref=data_ref,
            output_dir=output_dir,
            sheet=sheet,
        )
    if sheet_names is not None:
        out["sheets"] = sheet_names
    return out


def _recommend_table_chart(
    path: Path,
    df: Any,
    columns: List[Dict[str, Any]],
    *,
    journal_spec: Optional[str] = None,
    style_preset: Optional[str] = None,
    data_ref: Optional[str] = None,
    output_dir: str = "./out_figure",
    sheet: Any = 0,
) -> Dict[str, Any]:
    """Moderate-taste smart proposal: pairs error bars, splits incompatible units, sets publication defaults,
    and declares every inferred choice transparently in `assumptions` + `alternatives` without altering data."""
    numeric = [c for c in columns if c["kind"] == "numeric"]
    cats = [c for c in columns if c["kind"] == "categorical" and c["non_null"]]
    assumptions: List[str] = []
    alternatives: List[Dict[str, Any]] = []
    advice: List[str] = []

    if style_preset:
        preset = str(style_preset).strip()
        assumptions.append(f"style_preset='{preset}' (explicitly requested via --style-preset).")
    else:
        preset, matched_kw = _infer_discipline_style_preset(path, columns)
        if matched_kw:
            assumptions.append(
                f"style_preset='{preset}' inferred from keywords ({matched_kw}); override via --style-preset or starter_config.style_preset."
            )
        else:
            assumptions.append(
                f"style_preset='{preset}' (default publication minimal); override via --style-preset for discipline themes."
            )

    if journal_spec is not None:
        js_key, _ = origin_theme.resolve_journal_spec_entry(journal_spec)
        if js_key is None:
            raise ValueError(
                f"Invalid journal_spec {journal_spec!r}. Valid built-in options: {list(origin_theme.VALID_JOURNAL_SPECS)} "
                "(or any of 253 SciFigureAtlas journals such as 'jacs_single', 'am_double', 'science_2col', "
                "or publisher family defaults such as 'publisher:elsevier_double', 'publisher:wiley_double')."
            )
        js_norm = js_key
    else:
        js_norm = None

    # Identify X / grouping column before error pairing
    # Note: for long-format tables (x + y + optional y_err + group column)
    group_cand = next(
        (
            c
            for c in cats
            if re.fullmatch(r"sample(_id)?|group|series|condition|样品|组别", c["name"], re.I)
            and 1 < c["unique_count"] < c["non_null"]
        ),
        None,
    )
    raw_first_num = numeric[0] if numeric else None
    pre_vals, pre_err_map, _ = _pair_error_columns(numeric, raw_first_num)
    group = group_cand if (group_cand is not None and raw_first_num is not None and len(pre_vals) == 1) else None
    category = cats[0] if (not group and cats and (columns[0] in cats or len(numeric) == 1)) else None
    x = category or raw_first_num
    ys, paired_err_map, paired_err_records = _pair_error_columns(numeric, x)

    if not ys:
        return {
            "mode": None,
            "style_preset": preset,
            "journal_spec": js_norm,
            "assumptions": assumptions,
            "alternatives": [],
            "starter_config": None,
            "advice": ["Choose an X column and at least one numeric Y column."],
        }

    if paired_err_records:
        pair_desc = ", ".join(f"{r['value_col']} +/- {r['error_col']} ({r['error_type']})" for r in paired_err_records)
        assumptions.append(
            f"Auto-paired {len(paired_err_records)} error column(s) as y_err_col instead of separate curves: {pair_desc}."
        )

    eff_data_ref = data_ref or ("./" + path.name)
    x_name = x["name"]
    _, x_unit, _ = _parse_header_label_unit(x_name)

    cat_vals: List[str] = []
    unique_cat_vals: List[str] = []
    max_cat_len = 0
    total_cat_chars = 0
    has_replicated_categories = False
    if category is not None:
        cat_vals = df[tc.resolve_column(df, x_name)].dropna().astype(str).tolist()
        unique_cat_vals = list(dict.fromkeys(cat_vals))
        max_cat_len = max((len(v) for v in unique_cat_vals), default=0)
        total_cat_chars = sum(len(v) for v in unique_cat_vals)
        has_replicated_categories = bool(unique_cat_vals and len(unique_cat_vals) < len(cat_vals))
    long_names = bool(category and max_cat_len > 14)
    crowded_cat_x = bool(
        category and (max_cat_len > 12 or total_cat_chars > 42 or (len(unique_cat_vals) >= 6 and max_cat_len > 8))
    )

    log_axes: List[str] = []
    if not category and x["min"] > 0 and x["max"] / x["min"] >= 1000:
        log_axes.append("x")
    minimum = min(c["min"] for c in ys)
    if minimum > 0 and max(c["max"] for c in ys) / minimum >= 1000:
        log_axes.append("y1")

    count = group["unique_count"] if group else len(ys)
    n_pts_per_curve = int(len(df) // max(1, group["unique_count"])) if group else int(len(df))
    high_density = bool((not category) and n_pts_per_curve > 40)

    if count > 6:
        advice.append("Split into panels or use waterfall for related curves.")
    if long_names or crowded_cat_x:
        advice.append("Long category names detected; x-tick rotation applied and horizontal/multi-panel alternatives included.")
    if log_axes:
        advice.append("Consider log10 on " + ", ".join(log_axes) + " after checking units (kept linear by default).")

    # Group Y series by case-preserving normalized physical unit BEFORE domain heuristics so mixed SI scales
    # (`meV` vs `MeV`, `eV` vs `meV`) and error-bar-paired datasets are never collapsed onto one axis.
    unit_order: List[str] = []
    unit_buckets: Dict[str, List[Dict[str, Any]]] = {}
    for c in ys:
        _, _, ukey = _parse_header_label_unit(c["name"], allow_physical_suffix=True)
        if ukey not in unit_buckets:
            unit_order.append(ukey)
            unit_buckets[ukey] = []
        unit_buckets[ukey].append(c)
    distinct_nonempty_units = [uk for uk in unit_order if uk]
    incompatible_units = len(distinct_nonempty_units) >= 2
    mixed_unit_presence = bool(distinct_nonempty_units and ("" in unit_buckets))

    # Wide electronic/phonon band-structure table heuristic:
    # Monotonic numeric k-coordinate + >=4 band columns (or >=6 band-like columns) with compatible units
    # and no paired error columns -> propose first-class `band_structure`.
    _BAND_INDEX_COL_RE = re.compile(
        r"^(?:(?:row|pt|point|step|sample|item|seq)[_\-\s]?(?:index|idx|id|num|no)|index|idx|id|unnamed:\s*\d+|序号|编号)$",
        re.I,
    )
    _BAND_K_COL_RE = re.compile(
        r"^(?:k(?:[_\-\s]?(?:dist|path|coord|point|vec|val))?|kpt|wave[_\-\s]?vector|x|coord)(?:\s*[\(\[].*[\)\]])?$",
        re.I,
    )
    if (
        (not category)
        and (not group)
        and (not paired_err_records)
        and x is not None
        and len(ys) >= 4
        and len(df) >= 15
    ):
        _all_num_bc = [x] + list(ys)
        _k_hdr_cands_bc = [c for c in _all_num_bc if _BAND_K_COL_RE.match(str(c["name"]).strip())]
        _band_k_col: Optional[Dict[str, Any]] = None
        _band_ys_cand: List[Dict[str, Any]] = []
        if _BAND_INDEX_COL_RE.match(str(x_name).strip()):
            # Leading index column (`row_idx`, `index`, etc.) must NEVER be treated as k-axis or plotted as a band!
            if len(_k_hdr_cands_bc) == 1:
                _band_k_col = _k_hdr_cands_bc[0]
                _band_ys_cand = [
                    c
                    for c in _all_num_bc
                    if c["name"] != _band_k_col["name"]
                    and not _BAND_INDEX_COL_RE.match(str(c["name"]).strip())
                    and not _BAND_K_COL_RE.match(str(c["name"]).strip())
                ]
        elif len(_k_hdr_cands_bc) <= 1 and (not _k_hdr_cands_bc or _k_hdr_cands_bc[0]["name"] == x_name):
            _band_k_col = x
            _band_ys_cand = [
                c
                for c in ys
                if not _BAND_INDEX_COL_RE.match(str(c["name"]).strip())
                and not _BAND_K_COL_RE.match(str(c["name"]).strip())
            ]
        # Re-evaluate physical unit compatibility strictly on the actual candidate band columns `_band_ys_cand`
        _by_ukeys = [_parse_header_label_unit(c["name"], allow_physical_suffix=True)[2] for c in _band_ys_cand]
        _by_nonempty_u = {uk for uk in _by_ukeys if uk}
        _by_incompat = len(_by_nonempty_u) >= 2 or (bool(_by_nonempty_u) and ("" in _by_ukeys))

        if _band_k_col is not None and len(_band_ys_cand) >= 4 and not _by_incompat:
            _bk_name = str(_band_k_col["name"])
            _, _bk_unit, _ = _parse_header_label_unit(_bk_name)
            _x_hdr_clean = _bk_name.strip()
            _k_explicit_hdr = bool(
                re.match(r"^(?:k_?dist|k_?path|k_?coord|k_?point|kpt|wave_?vector)\b", _x_hdr_clean, re.I)
            )
            _k_bare_hdr = bool(re.match(r"^k(?:\s*\(|$)", _x_hdr_clean, re.I))
            _band_col_re = re.compile(
                r"^(?:band|e_?band|eig|eigen|cb|vb|spin_?up|spin_?dn|spin_?down|up|dn|down)[_\-\s]?\d+$",
                re.I,
            )
            _band_col_hits = sum(1 for c in _band_ys_cand if _band_col_re.match(str(c["name"]).strip()))
            _stem_band_hint = bool(re.search(r"(?:^|[_\-\s])(band|bands|bandstructure|dispersion|ek)(?:$|[_\-\s])", path.stem, re.I))
            _spans_zero_e = min(c["min"] for c in _band_ys_cand) < 0.0 < max(c["max"] for c in _band_ys_cand)
            _is_band_table = (
                (_k_explicit_hdr and len(_band_ys_cand) >= 4)
                or (_k_bare_hdr and len(_band_ys_cand) >= 4 and (_band_col_hits / max(1, len(_band_ys_cand)) >= 0.50 or _stem_band_hint or (len(_band_ys_cand) >= 8 and _spans_zero_e)))
                or (len(_band_ys_cand) >= 6 and (_band_col_hits / max(1, len(_band_ys_cand)) >= 0.70 or (_stem_band_hint and _band_col_hits >= 4)))
            )
            if _is_band_table:
                try:
                    import pandas as _pd
                    _k_raw_ser = _pd.to_numeric(df[tc.resolve_column(df, _bk_name)], errors="coerce")
                    _k_mono = False
                    if not _k_raw_ser.isna().any() and len(_k_raw_ser) >= 15:
                        chart_grammar.validate_monotonic_k_coords(_k_raw_ser.to_numpy(dtype=float).tolist())
                        _k_mono = True
                except Exception:
                    _k_mono = False
                if _k_mono:
                    _up_cols = [c["name"] for c in _band_ys_cand if re.match(r"^(?:spin_?up|up)[_\-\s]?\d*$", str(c["name"]).strip(), re.I)]
                    _dn_cols = [c["name"] for c in _band_ys_cand if re.match(r"^(?:spin_?dn|spin_?down|dn|down)[_\-\s]?\d*$", str(c["name"]).strip(), re.I)]
                    _band_preset = style_preset or "style_semiconductor"
                    _band_js = js_norm
                    _band_dpi = int(origin_theme.resolve_export_spec({}, journal_spec=_band_js)["dpi"])
                    _inferred_y_lbl, _inferred_y_unit = _derive_group_y_axis(_band_ys_cand)
                    _alt_y1_ax: Dict[str, Any] = {"label": _inferred_y_lbl}
                    if _inferred_y_unit:
                        _alt_y1_ax["unit"] = _inferred_y_unit
                    _band_cfg: Dict[str, Any] = {
                        "mode": "band_structure",
                        "title": path.stem,
                        "output_dir": output_dir,
                        "style_preset": _band_preset,
                        **({"journal_spec": _band_js} if _band_js else {}),
                        "input_file": eff_data_ref,
                        "k_col": _bk_name,
                        "energy_reference": "as_provided",
                        "energy_unit": str(_inferred_y_unit or ""),
                        **({"y_label": _inferred_y_lbl} if (_inferred_y_lbl and _inferred_y_lbl != "Value") else {}),
                        "fermi_line": False,
                        "gap": {"mode": "off"},
                        "export": {"formats": ["tif", "pdf"], "dpi": _band_dpi, "compression": "lzw", "crop": "tight_in_page", "build_opju": True},
                    }
                    if sheet not in (None, 0, "0"):
                        _band_cfg["sheet"] = sheet
                    if _up_cols and _dn_cols and (len(_up_cols) + len(_dn_cols)) == len(_band_ys_cand):
                        _band_cfg["band_groups"] = [
                            {"name": "Spin up", "cols": _up_cols, "color": "#1D4ED8", "line_style": "solid", "line_width_pt": 1.3},
                            {"name": "Spin down", "cols": _dn_cols, "color": "#DC2626", "line_style": "dashed", "line_width_pt": 1.15},
                        ]
                        assumptions.append(
                            f"Detected spin-polarized band table ({len(_up_cols)} Spin up + {len(_dn_cols)} Spin down columns); routed to native mode='band_structure'."
                        )
                    else:
                        _band_cfg["band_cols"] = [c["name"] for c in _band_ys_cand]
                        assumptions.append(
                            f"Detected wide band-structure table ({len(_band_ys_cand)} bands along monotonic '{_bk_name}'); routed to native mode='band_structure' with uniform color and suppressed legend."
                        )
                    assumptions.append(
                        "Preserved energy_reference='as_provided' (no fabricated Fermi shift or Γ-point labels). Add explicit k_path.tick_positions/tick_labels and energy_reference='fermi_relative' or 'absolute'+fermi_energy once verified."
                    )
                    return {
                        "mode": "band_structure",
                        "style_preset": _band_preset,
                        "journal_spec": _band_js,
                        "assumptions": assumptions,
                        "alternatives": [
                            {
                                "label": "Multi-curve line_scatter (chart_grammar fallback)",
                                "reason": "Use if columns are independent curves rather than electronic/phonon bands.",
                                "starter_config": {
                                    "mode": "chart_grammar",
                                    "title": path.stem,
                                    "output_dir": output_dir,
                                    "style_preset": preset,
                                    **({"journal_spec": _band_js} if _band_js else {}),
                                    "panels": [
                                        {
                                            "panel_id": "panel_a",
                                            "x_axis": {"label": _bk_name, **({"unit": _bk_unit} if _bk_unit else {})},
                                            "y1_axis": _alt_y1_ax,
                                            **({"legend_style": "none"} if len(_band_ys_cand) > 12 else {}),
                                            "layers": [
                                                {
                                                    "mark": "line_scatter",
                                                    "input_file": eff_data_ref,
                                                    **({"sheet": sheet} if sheet not in (None, 0, "0") else {}),
                                                    "x_col": _bk_name,
                                                    "marker_style": "none",
                                                    "series": [{"name": c["name"], "y_col": c["name"]} for c in _band_ys_cand],
                                                }
                                            ],
                                        }
                                    ],
                                },
                            }
                        ],
                        "starter_config": _band_cfg,
                        "advice": [
                            "Fill k_path.tick_positions & tick_labels with exact high-symmetry k-coordinates; add k_path.break_before_rows for discontinuous X|U segments.",
                            "Optionally add a 'dos' block (energy + PDOS series or dos.input_file) for a coupled Band+PDOS figure.",
                        ],
                    }

    def _build_series_items(cols_subset: List[Dict[str, Any]], strip_unit_from_name: bool) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for c in cols_subset:
            c_lbl, _, _ = _parse_header_label_unit(c["name"], allow_physical_suffix=True)
            disp_name = c_lbl if (strip_unit_from_name and c_lbl) else c["name"]
            entry: Dict[str, Any] = {"name": disp_name, "y_col": c["name"]}
            if c["name"] in paired_err_map:
                entry["y_err_col"] = paired_err_map[c["name"]][0]
            items.append(entry)
        return items

    def _make_x_axis(n_panels_target: int) -> Dict[str, Any]:
        ax_d: Dict[str, Any] = {"label": x_name}
        if x_unit:
            ax_d["unit"] = x_unit
        if crowded_cat_x:
            rot = 45 if (max_cat_len > 16 or total_cat_chars > 65 or n_panels_target > 1) else 35
            ax_d["tick_policy"] = {"rotation": rot}
        return ax_d

    def _make_y_axis(cols_subset: List[Dict[str, Any]]) -> Dict[str, Any]:
        y_lbl, y_u = _derive_group_y_axis(cols_subset)
        ax_d: Dict[str, Any] = {"label": y_lbl}
        if y_u:
            ax_d["unit"] = y_u
        return ax_d

    def _make_layer(cols_subset: List[Dict[str, Any]], *, y_axis: str = "y1", force_mark: Optional[str] = None) -> Dict[str, Any]:
        mk = force_mark or ("bar_grouped_gradient" if category else "line_scatter")
        y_lbl_chk, y_u_chk = _derive_group_y_axis(cols_subset)
        strip_u = bool(y_u_chk and len(cols_subset) > 1)
        ly: Dict[str, Any] = {
            "mark": mk,
            "input_file": eff_data_ref,
            "x_col": x_name,
            "series": _build_series_items(cols_subset, strip_unit_from_name=strip_u),
        }
        if sheet not in (None, 0, "0"):
            ly["sheet"] = sheet
        if y_axis != "y1":
            ly["y_axis"] = y_axis
        if "bar" in mk:
            ly["clean_sample_prefix"] = False
            if len(cols_subset) > 1 or len(unique_cat_vals) > 4:
                ly["show_value_labels"] = False
        elif high_density:
            ly["marker_style"] = "none"
            if any(c["name"] in paired_err_map for c in cols_subset):
                ly["marker_every"] = max(2, (n_pts_per_curve + 19) // 20)
        return ly

    panels: List[Dict[str, Any]] = []
    layout_cfg: Optional[Dict[str, Any]] = None
    primary_mark = "bar_grouped_gradient" if category else "line_scatter"
    unit_groups_meta: List[Dict[str, Any]] = []
    for uk in unit_order:
        grp_cols = unit_buckets[uk]
        g_lbl, g_u = _derive_group_y_axis(grp_cols)
        unit_groups_meta.append({"unit": g_u, "axis_label": g_lbl, "columns": [c["name"] for c in grp_cols]})

    def _pick_smart_legend_style(cols_subset: List[Dict[str, Any]]) -> Optional[str]:
        """Choose an unoccupied legend corner from actual data extents (falls back to interior_top)."""
        if category is not None or group is not None or len(cols_subset) < 2:
            return None
        try:
            import pandas as _pd

            xv = _pd.to_numeric(df[tc.resolve_column(df, x_name)], errors="coerce").to_numpy(dtype=float)
            xs_all: List[float] = []
            ys_all: List[float] = []
            for c_sub in cols_subset:
                yv = _pd.to_numeric(df[tc.resolve_column(df, c_sub["name"])], errors="coerce").to_numpy(dtype=float)
                m_ok = np.isfinite(xv) & np.isfinite(yv)
                if bool(np.any(m_ok)):
                    xs_all.extend(xv[m_ok].tolist())
                    ys_all.extend(yv[m_ok].tolist())
            if not xs_all:
                return None
            x_lo, x_hi = min(xs_all), max(xs_all)
            y_lo, y_hi = min(ys_all), max(ys_all)
            x_sp = max(x_hi - x_lo, 1e-12)
            y_sp = max(y_hi - y_lo, 1e-12)
            nx = [(vx - x_lo) / x_sp for vx in xs_all]
            ny = [(vy - y_lo) / y_sp for vy in ys_all]
            corners = (
                ("corner_upper_right", 0.56, 1.01, 0.62, 1.01),
                ("corner_lower_left", -0.01, 0.44, -0.01, 0.38),
                ("corner_upper_left", -0.01, 0.44, 0.62, 1.01),
                ("corner_lower_right", 0.56, 1.01, -0.01, 0.38),
            )
            best_corner = "corner_upper_right"
            best_hits = len(nx) + 1
            for cname, cx0, cx1, cy0, cy1 in corners:
                hits = sum(1 for px, py in zip(nx, ny) if cx0 <= px <= cx1 and cy0 <= py <= cy1)
                if hits == 0:
                    return cname
                if hits < best_hits:
                    best_hits = hits
                    best_corner = cname
            total_leg_chars = sum(len(_parse_header_label_unit(c_sub["name"])[0]) for c_sub in cols_subset)
            if len(cols_subset) >= 3 and total_leg_chars > 36 and (js_norm is None or "single" in js_norm):
                return best_corner
            return "interior_top" if best_hits > 0 else best_corner
        except Exception:
            return None

    else_single_legend = None
    if group is not None:
        y0 = ys[0]
        y0_lbl, y0_u, _ = _parse_header_label_unit(y0["name"])
        data_blk: Dict[str, Any] = {
            "source": eff_data_ref,
            "x": x_name,
            "y": y0["name"],
            "group": group["name"],
            "mark": "line" if high_density else "line_scatter",
        }
        if x_unit:
            data_blk["x_unit"] = x_unit
        if y0_u:
            data_blk["y_unit"] = y0_u
        if y0["name"] in paired_err_map:
            data_blk["y_error"] = paired_err_map[y0["name"]][0]
            data_blk["error_type"] = paired_err_map[y0["name"]][1]
        y1_ax_g: Dict[str, Any] = {"label": y0_lbl}
        if y0_u:
            y1_ax_g["unit"] = y0_u
        panels = [{"panel_id": "a", "x_axis": _make_x_axis(1), "y1_axis": y1_ax_g, "data": data_blk}]
    elif incompatible_units:
        # Build unit-separated groups (keeping distinct physical units apart!)
        split_groups = [unit_buckets[uk] for uk in unit_order]
        if category is not None or len(split_groups) > 2:
            # Categorical bars or >=3 incompatible units -> clean multi-panel side-by-side grid (no overlapping bars!)
            n_pnl = len(split_groups)
            layout_cfg = {"type": "grid", "nrows": 1, "ncols": n_pnl}
            for p_i, grp_cols in enumerate(split_groups):
                pid = chr(ord("a") + p_i)
                p_obj: Dict[str, Any] = {
                    "panel_id": pid,
                    "x_axis": _make_x_axis(n_pnl),
                    "y1_axis": _make_y_axis(grp_cols),
                    "layers": [_make_layer(grp_cols)],
                }
                if len(grp_cols) == 1:
                    p_obj["show_legend"] = False
                panels.append(p_obj)
            assumptions.append(
                f"Detected {len(distinct_nonempty_units)} incompatible physical units ({', '.join(distinct_nonempty_units)}): "
                f"proposed a {n_pnl}-panel side-by-side layout so different units never collide on one Y axis."
            )
            if len(split_groups) == 2:
                dual_panel = {
                    "panel_id": "a",
                    "x_axis": _make_x_axis(1),
                    "y1_axis": _make_y_axis(split_groups[0]),
                    "y2_axis": _make_y_axis(split_groups[1]),
                    "layers": [
                        _make_layer(split_groups[0], y_axis="y1", force_mark="bar_grouped_gradient"),
                        _make_layer(split_groups[1], y_axis="y2", force_mark="line_scatter"),
                    ],
                }
                alternatives.append(
                    {
                        "id": "dual_y_bar_line",
                        "summary": "Compact dual-Y combo (left bars + right line/symbols) on a single panel.",
                        "when_to_use": "Use if you want a single compact panel instead of 2 side-by-side panels.",
                        "starter_config": {
                            "mode": "chart_grammar",
                            "title": path.stem,
                            "style_preset": preset,
                            **({"journal_spec": js_norm} if js_norm else {}),
                            "export": {"crop": "page"},
                            "output_dir": output_dir,
                            "panels": [dual_panel],
                        },
                    }
                )
        else:
            # Continuous numeric X + 2 incompatible units -> clean dual-Y single panel!
            grp1, grp2 = split_groups[0], split_groups[1]
            panels = [
                {
                    "panel_id": "a",
                    "x_axis": _make_x_axis(1),
                    "y1_axis": _make_y_axis(grp1),
                    "y2_axis": _make_y_axis(grp2),
                    "layers": [
                        _make_layer(grp1, y_axis="y1"),
                        _make_layer(grp2, y_axis="y2"),
                    ],
                }
            ]
            assumptions.append(
                f"Detected 2 incompatible physical units ({distinct_nonempty_units[0]} vs {distinct_nonempty_units[1]}): "
                "proposed a dual-Y panel (y1_axis + y2_axis); see alternatives for a 2-panel split."
            )
            alternatives.append(
                {
                    "id": "two_panel_split",
                    "summary": "2-panel side-by-side layout separating the two physical units.",
                    "when_to_use": "Use if overlapping dual-Y curves feel visually busy.",
                    "starter_config": {
                        "mode": "chart_grammar",
                        "title": path.stem,
                        "style_preset": preset,
                        **({"journal_spec": js_norm} if js_norm else {}),
                        "export": {"crop": "page"},
                        "layout": {"type": "grid", "nrows": 1, "ncols": 2},
                        "output_dir": output_dir,
                        "panels": [
                            {"panel_id": "a", "x_axis": _make_x_axis(2), "y1_axis": _make_y_axis(grp1), "layers": [_make_layer(grp1)]},
                            {"panel_id": "b", "x_axis": _make_x_axis(2), "y1_axis": _make_y_axis(grp2), "layers": [_make_layer(grp2)]},
                        ],
                    },
                }
            )
    else:
        ly_single = _make_layer(ys)
        p_single: Dict[str, Any] = {
            "panel_id": "a",
            "x_axis": _make_x_axis(1),
            "y1_axis": _make_y_axis(ys),
            "layers": [ly_single],
        }
        if category is not None and len(ys) == 1:
            p_single["show_legend"] = False
        else:
            else_single_legend = _pick_smart_legend_style(ys)
            if else_single_legend:
                p_single["legend_style"] = else_single_legend
                assumptions.append(
                    f"legend_style='{else_single_legend}' chosen from least-occupied data quadrant; override via panels[0].legend_style."
                )
        panels = [p_single]

    eff_journal_spec = js_norm
    if js_norm:
        assumptions.append(f"journal_spec='{eff_journal_spec}' (explicitly requested via --journal-spec).")
    else:
        assumptions.append(
            "journal_spec omitted (single-plot starter is journal-neutral by default; bind a journal at compose_figure or pass --journal-spec)."
        )

    if high_density:
        sparse_step = max(5, n_pts_per_curve // 12)
        if paired_err_records:
            err_thin_step = max(2, (n_pts_per_curve + 19) // 20)
            assumptions.append(
                f"High point density (N={n_pts_per_curve} > 40) with paired error bars: defaulted to pure line "
                f"(marker_style='none', marker_every={err_thin_step}) to prevent dense error-bar ink overload."
            )
        else:
            assumptions.append(
                f"High point density (N={n_pts_per_curve} > 40): defaulted to pure line (marker_style='none') to prevent dense symbol clutter; "
                f"override with marker_style='circle_solid' and marker_every={sparse_step}."
            )
        alternatives.append(
            {
                "id": "sparse_markers",
                "summary": f"Show sparse markers every {sparse_step} points (marker_every={sparse_step}) along the line.",
                "when_to_use": "Use when curves must be distinguished in grayscale print.",
                "patch": {"marker_every": sparse_step, "marker_style": "circle_solid"},
            }
        )

    if crowded_cat_x:
        rot_applied = panels[0]["x_axis"].get("tick_policy", {}).get("rotation", 35)
        assumptions.append(
            f"Long/crowded categorical X labels (max {max_cat_len} chars, {len(unique_cat_vals)} unique items): set x_axis.tick_policy.rotation={rot_applied} "
            "to prevent overlap; adjust rotation or use shorter labels/horizontal layout."
        )
        alternatives.append(
            {
                "id": "horizontal_or_wrapped_categories",
                "summary": "Use horizontal bar orientation or wrap long labels with '\\n' / label_map (and a wider 180 mm canvas).",
                "when_to_use": "Use if rotated X-axis category names still consume too much vertical margin.",
                "patch": {"width_mm": 180.0, "x_axis": {"tick_policy": {"rotation": 45}}},
            }
        )

    if has_replicated_categories:
        assumptions.append(
            f"Detected replicated categorical rows ({len(cat_vals)} rows across {len(unique_cat_vals)} unique '{x_name}' categories): "
            "bars auto-aggregate replicates as mean +/- SD (declared in meta.error_type='SD')."
        )

    if log_axes:
        assumptions.append(
            f"Axis {', '.join(log_axes)} spans >=3 orders of magnitude on positive data; kept linear (never silently forced log10)."
        )
        alternatives.append(
            {
                "id": "log10_scale",
                "summary": f"Switch {', '.join(log_axes)} axis to scale='log10' after verifying physical positivity.",
                "when_to_use": "Use when multi-decade exponential/power-law trends are obscured on linear scale.",
                "patch": {f"{ax}_axis": {"scale": "log10"} for ax in log_axes},
            }
        )

    starter: Dict[str, Any] = {
        "mode": "chart_grammar",
        "title": path.stem,
        "style_preset": preset,
        "export": {"crop": "page"},
        "output_dir": output_dir,
    }
    if eff_journal_spec is not None:
        starter["journal_spec"] = eff_journal_spec
    if paired_err_records:
        err_types_seen = sorted({r["error_type"] for r in paired_err_records})
        starter["meta"] = {"error_type": err_types_seen[0] if len(err_types_seen) == 1 else "/".join(err_types_seen)}
        for alt in alternatives:
            if isinstance(alt, dict) and isinstance(alt.get("starter_config"), dict):
                alt["starter_config"].setdefault("meta", dict(starter["meta"]))
    elif has_replicated_categories:
        starter["meta"] = {"error_type": "SD"}
        for alt in alternatives:
            if isinstance(alt, dict) and isinstance(alt.get("starter_config"), dict):
                alt["starter_config"].setdefault("meta", {"error_type": "SD"})
    if layout_cfg is not None:
        starter["layout"] = layout_cfg
    starter["panels"] = panels

    return {
        "mode": starter["mode"],
        "mark": primary_mark,
        "style_preset": preset,
        "journal_spec": eff_journal_spec,
        "series_count": count,
        "panel_count": len(panels),
        "log10": bool(log_axes),
        "log10_axes": log_axes,
        "facet": count > 6,
        "horizontal_bar": long_names,
        "paired_error_columns": paired_err_records,
        "unit_groups": unit_groups_meta,
        "assumptions": assumptions,
        "alternatives": alternatives,
        "advice": advice,
        "starter_config": starter,
    }


def cmd_propose(args: argparse.Namespace) -> Dict[str, Any]:
    """Propose a publication-ready task_config.json from a CSV/TSV/Excel table (optionally writing `-o`)."""
    target_p = Path(args.target)
    if not target_p.is_file():
        raise FileNotFoundError(f"Data table not found: {target_p}")
    out_path_raw = getattr(args, "output", None)
    data_ref: Optional[str] = None
    out_p: Optional[Path] = None
    if out_path_raw:
        out_p = Path(out_path_raw).resolve()
        if out_p.suffix.lower() in (".opju", ".opj"):
            raise ValueError(
                f"ERR_OVERWRITE_PROTECTED: propose -o output path '{out_p}' must be a JSON config, never an Origin project."
            )
        if out_p.exists():
            try:
                is_same_underlying = os.path.samefile(out_p, target_p)
            except OSError:
                is_same_underlying = (out_p == target_p.resolve())
            if is_same_underlying:
                raise ValueError(
                    f"ERR_OVERWRITE_INPUT: propose -o output path '{out_p}' points to the same underlying file (or hardlink) as raw input '{target_p}'."
                )
        elif out_p == target_p.resolve():
            raise ValueError(
                f"ERR_OVERWRITE_INPUT: propose -o output path '{out_p}' must not overwrite the raw input data file."
            )
        if out_p.suffix.lower() != ".json":
            raise ValueError(
                f"ERR_OVERWRITE_PROTECTED: propose -o output path '{out_p}' must end with '.json'."
            )
        try:
            rel_s = os.path.relpath(str(target_p.resolve()), str(out_p.parent)).replace("\\", "/")
            data_ref = rel_s if rel_s.startswith(".") else f"./{rel_s}"
        except ValueError:
            data_ref = str(target_p.resolve()).replace("\\", "/")

    sheet_arg = getattr(args, "sheet", 0)
    if isinstance(sheet_arg, str) and sheet_arg.isdigit():
        sheet_arg = int(sheet_arg)

    report = _inspect_tabular_fallback(
        target_p,
        suggest=True,
        sheet=sheet_arg,
        journal_spec=getattr(args, "journal_spec", None),
        style_preset=getattr(args, "style_preset", None),
        data_ref=data_ref,
        output_dir=str(getattr(args, "output_dir", None) or "./out_figure"),
    )
    rec = report.get("chart_recommendation") or {}
    starter = rec.get("starter_config")
    if out_p is not None:
        if not isinstance(starter, dict):
            raise ValueError("ERR_PROPOSE_NO_STARTER: Could not infer a plottable starter_config from this table.")
        if out_p.exists():
            try:
                if os.path.samefile(out_p, target_p):
                    raise ValueError(
                        f"ERR_OVERWRITE_INPUT: propose -o output path '{out_p}' points to the same underlying file (or hardlink) as raw input '{target_p}'."
                    )
            except OSError:
                pass
        out_p.parent.mkdir(parents=True, exist_ok=True)
        # Atomic sibling write + os.replace so an existing file/hardlink is NEVER truncated in place!
        payload_bytes = (json.dumps(starter, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        tmp_p = out_p.parent / f".{out_p.name}.propose_{os.getpid()}_{time.time_ns()}.tmp"
        fd_w = os.open(str(tmp_p), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            with os.fdopen(fd_w, "wb") as fh_w:
                fd_w = -1
                fh_w.write(payload_bytes)
                fh_w.flush()
                os.fsync(fh_w.fileno())
            os.replace(str(tmp_p), str(out_p))
        except Exception:
            if fd_w >= 0:
                try:
                    os.close(fd_w)
                except OSError:
                    pass
            try:
                if tmp_p.exists():
                    tmp_p.unlink()
            except OSError:
                pass
            raise
        report["output_file"] = str(out_p)
        report["encoding"] = "utf-8"
        report["next_command"] = f'run "{out_p.name}"'
    return report


def cmd_inspect(args: argparse.Namespace) -> Dict[str, Any]:
    target_p = Path(args.target)
    ext_low = target_p.suffix.lower()
    skip_orig = bool(getattr(args, "skip_origin", False))
    graph_sel = getattr(args, "graph", None)
    if not ext_low and not target_p.exists():
        probed_uff = origin_compat.resolve_local_origin_asset(
            args.target,
            expected_exts=(".otpu", ".otp", ".oth", ".pal", ".opju", ".opj", ".opu"),
        )
        if probed_uff is not None:
            target_p = probed_uff
            ext_low = target_p.suffix.lower()
    if ext_low in (".otpu", ".otp", ".oth", ".pal", ".opu"):
        return origin_builder.inspect_template_origin(
            str(target_p) if target_p.exists() else args.target,
            graph_selector=graph_sel,
            skip_origin=skip_orig,
        )
    if ext_low in (".opju", ".opj"):
        resolved_opju = origin_compat.resolve_local_origin_asset(
            str(target_p) if target_p.exists() else args.target,
            expected_exts=(".opju", ".opj"),
        ) or target_p
        if graph_sel is not None or bool(getattr(args, "with_style", False)):
            return origin_builder.inspect_template_origin(
                str(resolved_opju),
                graph_selector=graph_sel,
                skip_origin=skip_orig,
            )
        proj_out = origin_builder.inspect_opju_origin(resolved_opju)
        proj_out["recommended_adaptation"] = {
            "path_a_style_profile_cmd": f'extract-style "{resolved_opju.name}" -o custom_style.json --paper-style-out paper_style.json',
            "path_b_structural_config_cmd": f'init-template update_existing --from "{resolved_opju.name}" --data <your_new_data.csv> -o task_config.json',
        }
        return proj_out
    if getattr(args, "suggest", False) and ext_low in (".csv", ".tsv", ".xlsx", ".xls", ".xlsm"):
        return _inspect_tabular_fallback(target_p, suggest=True)
    # Confirmed-header generic multi-column/categorical CSV/TSV: zero-discipline tabular report (no parsers/packs).
    if tc.sniff_generic_header_table(target_p) is not None:
        return _inspect_tabular_fallback(target_p)
    try:
        return _get_parsers().inspect_data_file(args.target)
    except ValueError:
        if target_p.exists() and ext_low in (".csv", ".tsv", ".txt", ".xlsx", ".xls", ".xlsm"):
            return _inspect_tabular_fallback(target_p)
        raise


def cmd_extract_style(args: argparse.Namespace) -> Dict[str, Any]:
    """
    Path A Personal Research Style Extractor: inspect 1..N local Origin `.otpu`/`.otp`/`.oth`/`.pal`/`.opju`
    assets and write portable `style_preset` JSON and/or `paper_style` JSON configurations.
    """
    raw_sources = list(args.sources or [])
    if not raw_sources:
        raise ValueError("extract-style requires at least one source (.otpu, .otp, .oth, .pal, .opju).")

    inspected: List[Dict[str, Any]] = []
    for src in raw_sources:
        inspected.append(
            origin_builder.inspect_template_origin(
                src,
                graph_selector=getattr(args, "graph", None),
                skip_origin=bool(getattr(args, "skip_origin", False)),
            )
        )

    out_style_p = Path(args.output).resolve() if args.output else None
    out_paper_p = Path(args.paper_style_out).resolve() if args.paper_style_out else None

    style_rel_for_paper: Optional[str] = None
    if out_style_p is not None and out_paper_p is not None:
        try:
            rel_sp = os.path.relpath(out_style_p, start=out_paper_p.parent).replace("\\", "/")
            if not rel_sp.startswith((".", "/")):
                rel_sp = f"./{rel_sp}"
            style_rel_for_paper = rel_sp
        except ValueError:
            style_rel_for_paper = str(out_style_p)
    elif out_style_p is not None:
        style_rel_for_paper = f"./{out_style_p.name}"

    synth = origin_theme.synthesize_style_profile(
        inspected,
        preset_id=args.preset_id,
        paper_id=args.paper_id,
        style_filename=style_rel_for_paper,
        journal_spec=args.journal_spec,
    )

    written_style: Optional[str] = None
    written_paper: Optional[str] = None
    if out_style_p is not None:
        out_style_p.parent.mkdir(parents=True, exist_ok=True)
        out_style_p.write_text(json.dumps(synth["style_preset"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written_style = str(out_style_p)
    if out_paper_p is not None:
        out_paper_p.parent.mkdir(parents=True, exist_ok=True)
        out_paper_p.write_text(json.dumps(synth["paper_style"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written_paper = str(out_paper_p)

    result: Dict[str, Any] = {
        "status": "success",
        "style_file": written_style,
        "paper_style_file": written_paper,
        "extraction_report": synth["extraction_report"],
    }
    if out_style_p is None and out_paper_p is None:
        result["style_preset"] = synth["style_preset"]
        result["paper_style"] = synth["paper_style"]
    return result


def _assert_mcp_allowed_path(resolved: Path, *, field_name: str = "path") -> Path:
    """Defense-in-depth MCP root confinement enforced even after secondary JSON hydration."""
    if os.environ.get("ORIGINSCI_MCP_CALL") == "1" and os.environ.get("ORIGINSCI_MCP_ALLOWED_ROOTS"):
        roots_raw = [Path(r).resolve() for r in os.environ["ORIGINSCI_MCP_ALLOWED_ROOTS"].split(os.pathsep) if r.strip()]
        if roots_raw:
            res_real = resolved.resolve()
            for r_ok in roots_raw:
                try:
                    res_real.relative_to(r_ok)
                    return resolved
                except ValueError:
                    continue
            raise PermissionError(f"ERR_PATH_OUTSIDE_ROOT: {field_name} '{resolved}' escapes authorized MCP roots.")
    return resolved


def _resolve_config_data_path(
    raw_path: str | Path,
    base_dir: Optional[str | Path],
    findings: Optional[List[Dict[str, str]]] = None,
    *,
    strict: bool = False,
    field_name: str = "data.source",
) -> Path:
    """Resolve data file paths against the config directory first (with logged CWD fallback for legacy callers)."""
    p = Path(str(raw_path).strip())
    if p.is_absolute() or not base_dir:
        return _assert_mcp_allowed_path(p.resolve(), field_name=field_name)
    base_p = Path(base_dir)
    cand_cfg = (base_p / p).resolve()
    if cand_cfg.exists():
        return _assert_mcp_allowed_path(cand_cfg, field_name=field_name)
    if not strict:
        cand_cwd = p.resolve()
        if cand_cwd.exists() and cand_cwd != cand_cfg:
            if findings is not None:
                findings.append(
                    {
                        "level": "WARN_LEGACY_CWD_PATH_FALLBACK",
                        "region": field_name,
                        "detail": (
                            f"Relative path '{raw_path}' was not found under config dir '{base_p}'; "
                            f"fell back to CWD '{cand_cwd}'. Prefer config-relative or absolute paths."
                        ),
                    }
                )
            return _assert_mcp_allowed_path(cand_cwd, field_name=field_name)
    return _assert_mcp_allowed_path(cand_cfg, field_name=field_name)


_CONFIG_SCALAR_PATH_KEYS = frozenset(
    {"input_file", "matrix_file", "file_path", "file", "isotherm_file", "psd_file", "reference_image"}
)
_CONFIG_LIST_PATH_KEYS = frozenset({"files", "replicates"})
_CONFIG_NESTED_DICT_KEYS = frozenset({"left_y", "right_y", "main", "inset", "sub_spec", "side_panel", "data", "dos"})
_CONFIG_NESTED_LIST_KEYS = frozenset({"panels", "layers", "insets", "tracks", "series", "curves", "samples", "groups", "datasets", "band_groups"})


def _is_placeholder_path(raw: str) -> bool:
    s = raw.strip()
    return (not s) or s.startswith("<") or ("<REQUIRED" in s.upper())


def _relativize_for_repro(raw_path: str, orig_base_dir: Optional[Path], repro_dir: Path) -> str:
    """Rewrite a file path so it remains valid relative to `repro_dir` when re-running `repro_config.json`."""
    p = Path(raw_path.strip())
    if p.is_absolute():
        abs_p = p.resolve()
    elif orig_base_dir is not None:
        cand = (orig_base_dir / p).resolve()
        abs_p = cand if cand.exists() else (p.resolve() if p.exists() else cand)
    else:
        abs_p = p.resolve()
    try:
        rel_str = os.path.relpath(str(abs_p), str(repro_dir.resolve()))
        return Path(rel_str).as_posix()
    except ValueError:
        return abs_p.as_posix()


def _rewrite_paths_for_repro_in_place(
    node: Any,
    orig_base_dir: Optional[Path],
    repro_dir: Path,
    *,
    prefix: str = "",
) -> None:
    if not isinstance(node, dict):
        return
    for k in _CONFIG_SCALAR_PATH_KEYS:
        val = node.get(k)
        if isinstance(val, str) and val.strip() and not _is_placeholder_path(val):
            node[k] = _relativize_for_repro(val, orig_base_dir, repro_dir)
    if prefix == "" and isinstance(node.get("paper_style"), str) and node["paper_style"].strip():
        ps_s = node["paper_style"].strip()
        ps_p = Path(ps_s)
        cand_ps = ps_p if ps_p.is_absolute() else ((orig_base_dir / ps_p) if orig_base_dir else ps_p)
        if cand_ps.exists() or (not ps_p.is_absolute() and ps_p.exists()):
            node["paper_style"] = _relativize_for_repro(ps_s, orig_base_dir, repro_dir)
    if prefix == "" and isinstance(node.get("style_preset"), str) and node["style_preset"].strip():
        sp_target, sp_builtin = origin_theme.resolve_theme_file_source(node["style_preset"], orig_base_dir)
        if not sp_builtin:
            node["style_preset"] = _relativize_for_repro(str(sp_target), orig_base_dir, repro_dir)
        elif sp_target.stem in origin_theme.BUILTIN_STYLE_ALIASES:
            # Canonical bare alias prevents a same-named custom `style_*.json` in `repro_dir` from shadowing
            # a built-in preset when re-running `*_repro_config.json`.
            node["style_preset"] = sp_target.stem
    if prefix == "" and isinstance(node.get("paper_style"), dict):
        # Inline paper_style resolves its effective theme key (`base_theme` or else `style_preset`, as in
        # `load_paper_style`) against the config dir with the same locator as `load_theme`.
        ps_d = node["paper_style"]
        bt_key = "base_theme" if ps_d.get("base_theme") else "style_preset"
        bt_val = ps_d.get(bt_key)
        if isinstance(bt_val, str) and bt_val.strip():
            bt_target, bt_builtin = origin_theme.resolve_theme_file_source(bt_val, orig_base_dir)
            if not bt_builtin:
                ps_d[bt_key] = _relativize_for_repro(str(bt_target), orig_base_dir, repro_dir)
            elif bt_target.stem in origin_theme.BUILTIN_STYLE_ALIASES:
                ps_d[bt_key] = bt_target.stem
    if prefix.endswith(".data") or prefix == "data":
        src_val = node.get("source")
        if isinstance(src_val, str) and src_val.strip() and not _is_placeholder_path(src_val):
            node["source"] = _relativize_for_repro(src_val, orig_base_dir, repro_dir)
    for lk in _CONFIG_LIST_PATH_KEYS:
        lv = node.get(lk)
        if isinstance(lv, list):
            node[lk] = [
                _relativize_for_repro(it, orig_base_dir, repro_dir)
                if (isinstance(it, str) and it.strip() and not _is_placeholder_path(it))
                else it
                for it in lv
            ]
    for dk in _CONFIG_NESTED_DICT_KEYS:
        sub = node.get(dk)
        if isinstance(sub, dict):
            _rewrite_paths_for_repro_in_place(sub, orig_base_dir, repro_dir, prefix=(f"{prefix}.{dk}" if prefix else dk))
    for lst_k in _CONFIG_NESTED_LIST_KEYS:
        sub_l = node.get(lst_k)
        if isinstance(sub_l, list):
            for idx, item in enumerate(sub_l):
                if isinstance(item, dict):
                    _rewrite_paths_for_repro_in_place(
                        item, orig_base_dir, repro_dir, prefix=(f"{prefix}.{lst_k}[{idx}]" if prefix else f"{lst_k}[{idx}]")
                    )


_REPRO_STRIP_NESTED_KEYS = frozenset({
    "_data_file_hydrated_key",
    "_config_dir",
    "_source_dir",
    "_source_path",
    "_normalized",
    "_mcp_staged_sha256s",
    "_mcp_verified_json_cache",
})


def _strip_nested_internal_keys_in_place(node: Any) -> None:
    if isinstance(node, dict):
        for k in list(node.keys()):
            if k in _REPRO_STRIP_NESTED_KEYS:
                node.pop(k, None)
            else:
                _strip_nested_internal_keys_in_place(node[k])
    elif isinstance(node, list):
        for item in node:
            _strip_nested_internal_keys_in_place(item)


def _build_portable_repro_config(cfg: Dict[str, Any], repro_dir: Path) -> Dict[str, Any]:
    """Create a self-contained reproducible config whose paths resolve cleanly from `repro_dir`."""
    orig_base = Path(cfg["_config_dir"]).resolve() if cfg.get("_config_dir") else None
    repro = copy.deepcopy({k: v for k, v in cfg.items() if not str(k).startswith("_")})
    _strip_nested_internal_keys_in_place(repro)
    repro["output_dir"] = "./origin_native_out"
    _rewrite_paths_for_repro_in_place(repro, orig_base, repro_dir)
    return repro


def _resolve_config_relative_paths_in_place(
    node: Any,
    base_dir: Path,
    findings: Optional[List[Dict[str, str]]] = None,
    *,
    prefix: str = "",
) -> None:
    """Recursively normalize relative data file references against `base_dir` (`cfg_p.parent`)."""
    if not isinstance(node, dict):
        return

    for k in _CONFIG_SCALAR_PATH_KEYS:
        val = node.get(k)
        if isinstance(val, str) and val.strip() and not _is_placeholder_path(val):
            fp = f"{prefix}.{k}" if prefix else k
            node[k] = str(_resolve_config_data_path(val, base_dir, findings, field_name=fp))

    pf_val = node.get("preset_file")
    if isinstance(pf_val, str) and pf_val.strip() and not _is_placeholder_path(pf_val):
        pf_p = Path(pf_val.strip())
        if not pf_p.is_absolute() and not (PRESET_DIR / pf_p).exists():
            fp = f"{prefix}.preset_file" if prefix else "preset_file"
            node["preset_file"] = str(_resolve_config_data_path(pf_val, base_dir, findings, field_name=fp))

    if prefix == "" and isinstance(node.get("style_preset"), str) and node["style_preset"].strip():
        sp_s = node["style_preset"].strip()
        sp_p = Path(sp_s)
        is_builtin_sp = sp_s in origin_theme.BUILTIN_STYLE_ALIASES or (
            not sp_p.is_absolute() and ((PRESET_DIR / sp_p).exists() or (PRESET_DIR / f"{sp_s}.json").exists())
        )
        if not is_builtin_sp and not sp_p.is_absolute() and ((base_dir / sp_p).exists() or sp_p.exists()):
            node["style_preset"] = str(_resolve_config_data_path(sp_s, base_dir, findings, field_name="style_preset"))

    if prefix.endswith(".data") or prefix == "data":
        src_val = node.get("source")
        if isinstance(src_val, str) and src_val.strip() and not _is_placeholder_path(src_val):
            node["source"] = str(_resolve_config_data_path(src_val, base_dir, findings, field_name=f"{prefix}.source"))

    for lk in _CONFIG_LIST_PATH_KEYS:
        lv = node.get(lk)
        if isinstance(lv, list):
            new_l: List[Any] = []
            for idx, it in enumerate(lv):
                if isinstance(it, str) and it.strip() and not _is_placeholder_path(it):
                    fp = f"{prefix}.{lk}[{idx}]" if prefix else f"{lk}[{idx}]"
                    new_l.append(str(_resolve_config_data_path(it, base_dir, findings, field_name=fp)))
                else:
                    new_l.append(it)
            node[lk] = new_l

    for dk in _CONFIG_NESTED_DICT_KEYS:
        sub = node.get(dk)
        if isinstance(sub, dict):
            _resolve_config_relative_paths_in_place(
                sub, base_dir, findings, prefix=(f"{prefix}.{dk}" if prefix else dk)
            )

    for lst_k in _CONFIG_NESTED_LIST_KEYS:
        sub_l = node.get(lst_k)
        if isinstance(sub_l, list):
            for idx, item in enumerate(sub_l):
                if isinstance(item, dict):
                    _resolve_config_relative_paths_in_place(
                        item,
                        base_dir,
                        findings,
                        prefix=(f"{prefix}.{lst_k}[{idx}]" if prefix else f"{lst_k}[{idx}]"),
                    )


def _read_plain_xy_text(path: Path, x_col: int = 0, y_col: int = 1) -> Tuple[List[float], List[float]]:
    """Zero-discipline ASCII 2+ column XY reader for plain `.txt`/`.dat` curves (`despike=False`)."""
    txt = tc.read_text_auto(path)
    xs: List[float] = []
    ys: List[float] = []
    req_len = max(x_col, y_col) + 1
    for line in txt.splitlines():
        s = line.strip()
        if not s or s[0] in ("#", "*", ";", "["):
            continue
        parts = [tok for tok in re.split(r"[\s,;]+", s) if tok]
        if len(parts) >= req_len:
            try:
                xv = float(parts[x_col])
                yv = float(parts[y_col])
                if np.isfinite(xv) and np.isfinite(yv):
                    xs.append(xv)
                    ys.append(yv)
            except ValueError:
                continue
    if len(xs) < 2:
        raise ValueError(f"Insufficient numeric XY rows in {path}")
    x_arr = np.asarray(xs, dtype=float)
    y_arr = np.asarray(ys, dtype=float)
    order = np.argsort(x_arr)
    return x_arr[order].tolist(), y_arr[order].tolist()


def _extract_1d_xy_from_file_item(
    item: Dict[str, Any],
    parent_block: Dict[str, Any],
    *,
    base_dir: Optional[Path] = None,
    findings: Optional[List[Dict[str, str]]] = None,
) -> Tuple[List[float], List[float]]:
    """Load numeric `(x, y)` arrays from a tabular/EIS/Neware/XRD/FTIR/JSONL/XY file referenced by a series spec."""
    import pandas as pd

    raw_fp = item.get("file") or parent_block.get("input_file")
    eff_base = base_dir or (Path(parent_block["_config_dir"]) if parent_block.get("_config_dir") else None)
    fpath = _resolve_config_data_path(raw_fp, eff_base, findings, field_name="series.file")
    modality = str(item.get("modality") or parent_block.get("modality") or "").strip().upper()
    ext = fpath.suffix.lower()

    if modality == "EIS":
        pr = _get_parsers().parse_eis(fpath)
        return pr["z_real"].tolist(), pr["neg_z_imag"].tolist()
    if modality == "XRD":
        pr = _get_parsers().parse_xrd(fpath)
        return pr["x"].tolist(), pr["y"].tolist()
    if modality == "FTIR":
        pr = _get_parsers().parse_ftir(fpath)
        return pr["x"].tolist(), pr["y"].tolist()
    if ext == ".ndax":
        nd = _get_parsers().parse_neware_auto(fpath, mass_mg_override=item.get("mass_mg"))
        dc = _get_parsers().extract_primary_discharge_curve(nd, voltage_cutoff=item.get("voltage_cutoff"))
        qk = "specific_capacity_mAh_g" if dc.get("has_active_mass") else "capacity_mAh"
        return dc[qk].tolist(), dc["voltage_V"].tolist()

    if ext in (".jdx", ".dx", ".jcamp", ".s1p", ".s2p", ".jsonl"):
        dp = _get_packs().parse_domain_file(fpath)
        if "x" in dp and "y" in dp:
            return [float(v) for v in dp["x"]], [float(v) for v in dp["y"]]
        if "freq_hz" in dp:
            yk = str(item.get("y_key") or ("s21_db" if dp.get("s21_db") is not None else "s11_db"))
            f_scale = float(item.get("freq_scale", 1e-9))
            return [float(v) * f_scale for v in dp["freq_hz"]], [float(v) for v in dp[yk]]
        if isinstance(dp.get("metrics"), dict) and dp["metrics"]:
            mk = str(item.get("metric") or parent_block.get("metric") or next(iter(dp["metrics"].keys())))
            if mk not in dp["metrics"]:
                raise KeyError(f"Metric {mk!r} not found in JSONL metrics {list(dp['metrics'].keys())}.")
            m_entry = dp["metrics"][mk]
            if isinstance(m_entry, dict):
                xv_m = m_entry.get("x") if m_entry.get("x") is not None else dp.get("steps")
                yv_m = (
                    m_entry.get("y")
                    if m_entry.get("y") is not None
                    else (m_entry.get("mean") if m_entry.get("mean") is not None else m_entry.get("values"))
                )
                if xv_m is not None and yv_m is not None:
                    return [float(v) for v in xv_m], [float(v) for v in yv_m]
            elif "steps" in dp:
                return [float(v) for v in dp["steps"]], [float(v) for v in m_entry]

    xc_ref = item.get("x_col", parent_block.get("x_col", 0))
    yc_ref = item.get("y_col", parent_block.get("y_col", 1))
    despike = bool(item.get("despike", False))

    if ext in (".xlsx", ".xlsm", ".xls", ".csv", ".tsv") or (
        ext in (".txt", ".dat")
        and not despike
        and (
            isinstance(xc_ref, str)
            or isinstance(yc_ref, str)
            or "header_row" in item
            or "header_row" in parent_block
        )
    ):
        df = _load_plain_tabular_sheet(
            fpath,
            sheet=item.get("sheet", parent_block.get("sheet", 0)),
            header_row=item.get("header_row", parent_block.get("header_row", 0)),
        )
        xc = tc.resolve_column(df, xc_ref)
        yc = tc.resolve_column(df, yc_ref)
        xv = pd.to_numeric(df[xc], errors="coerce").to_numpy(dtype=float)
        yv = pd.to_numeric(df[yc], errors="coerce").to_numpy(dtype=float)
        m = np.isfinite(xv) & np.isfinite(yv)
        return xv[m].tolist(), yv[m].tolist()

    if ext in (".txt", ".dat") and not despike:
        return _read_plain_xy_text(fpath, x_col=int(xc_ref), y_col=int(yc_ref))

    pr_xy = _get_parsers().parse_xy_text(
        fpath,
        despike=despike,
        x_col=int(xc_ref),
        y_col=int(yc_ref),
    )
    return pr_xy["x"].tolist(), pr_xy["y"].tolist()


def _extract_1d_xy_err_from_file_item(
    item: Dict[str, Any],
    parent_block: Dict[str, Any],
    *,
    base_dir: Optional[Path] = None,
    findings: Optional[List[Dict[str, str]]] = None,
) -> Tuple[List[Any], List[float], Optional[List[float]]]:
    """Load `(x, y, y_err)` arrays from a tabular/instrument file, preserving aligned `y_err_col`/`yerr_col`."""
    import pandas as pd

    yerr_ref = item.get("y_err_col", item.get("yerr_col"))
    raw_fp = item.get("file") or parent_block.get("input_file")
    eff_base = base_dir or (Path(parent_block["_config_dir"]) if parent_block.get("_config_dir") else None)
    fpath = _resolve_config_data_path(raw_fp, eff_base, findings, field_name="series.file")
    ext = fpath.suffix.lower()
    modality = str(item.get("modality") or parent_block.get("modality") or "").strip().upper()
    xc_ref = item.get("x_col", parent_block.get("x_col", 0))
    yc_ref = item.get("y_col", parent_block.get("y_col", 1))
    despike = bool(item.get("despike", False))

    is_tabular_src = (
        not modality
        and (
            ext in (".xlsx", ".xlsm", ".xls", ".csv", ".tsv")
            or (
                ext in (".txt", ".dat")
                and not despike
                and (
                    isinstance(xc_ref, str)
                    or isinstance(yc_ref, str)
                    or "header_row" in item
                    or "header_row" in parent_block
                )
            )
        )
    )
    if is_tabular_src:
        df = _load_plain_tabular_sheet_cached(
            fpath,
            sheet=item.get("sheet", parent_block.get("sheet", 0)),
            header_row=item.get("header_row", parent_block.get("header_row", 0)),
        )
        xc = tc.resolve_column(df, xc_ref)
        yc = tc.resolve_column(df, yc_ref)
        xv_num = pd.to_numeric(df[xc], errors="coerce").to_numpy(dtype=float)
        yv_num = pd.to_numeric(df[yc], errors="coerce").to_numpy(dtype=float)
        if bool(np.any(np.isfinite(xv_num))):
            mask = np.isfinite(xv_num) & np.isfinite(yv_num)
            x_out: List[Any] = xv_num[mask].tolist()
        else:
            # Categorical X labels (e.g., dual-Y bar + line overlay over named samples)
            x_raw_ser = df[xc]
            x_valid = x_raw_ser.notna() & x_raw_ser.astype(str).str.strip().ne("")
            mask = x_valid.to_numpy(dtype=bool) & np.isfinite(yv_num)
            x_out = [str(v).strip() for v in x_raw_ser[mask].tolist()]
        y_out = yv_num[mask].tolist()
        err_out: Optional[List[float]] = None
        if yerr_ref is not None:
            ec = tc.resolve_column(df, yerr_ref)
            if not _error_col_unit_compatible(str(ec), str(yc)):
                raise ValueError(
                    f"ERR_UNIT_MISMATCH: error column '{ec}' physical unit conflicts with value column '{yc}'."
                )
            ev_num = pd.to_numeric(df[ec], errors="coerce").to_numpy(dtype=float)
            err_out = [float(v) if np.isfinite(v) else float("nan") for v in ev_num[mask]]
        return x_out, y_out, err_out

    sx, sy = _extract_1d_xy_from_file_item(item, parent_block, base_dir=base_dir, findings=findings)
    return sx, sy, None


def _apply_tabular_series_extraction(
    block: Dict[str, Any],
    loaded_tables: Dict[str, Any],
    summary_tables: Dict[str, Any],
    summary_name: str,
    force_100: bool = False,
    *,
    base_dir: Optional[Path] = None,
    findings: Optional[List[Dict[str, str]]] = None,
) -> None:
    """Load tabular sheet and aggregate replicates / filter / normalize (with zero-discipline fast path)."""
    inp = block.get("input_file")
    if not inp:
        return
    eff_base = base_dir or (Path(block["_config_dir"]) if block.get("_config_dir") else None)
    inp_p = _resolve_config_data_path(inp, eff_base, findings, field_name="input_file")
    df = _load_plain_tabular_sheet(
        inp_p,
        sheet=block.get("sheet", 0),
        header_row=block.get("header_row", 0),
    )
    loaded_tables[str(inp)] = df
    loaded_tables[str(inp_p)] = df
    loaded_tables.setdefault("main", df)

    list_key = "stacks" if "stacks" in block else ("series" if "series" in block else None)
    if list_key is None or block.get("x_col") is None:
        return

    raw_items = block.get(list_key, [])
    if not raw_items or not all(
        isinstance(it, dict)
        and it.get("values") is None
        and it.get("y") is None
        and any(it.get(k) is not None for k in ("y_col", "col", "column", "value_col"))
        for it in raw_items
    ):
        return

    specs_for_ext = []
    for it in raw_items:
        sp = dict(it)
        err_col_tok = sp.get("y_err_col", sp.get("yerr_col"))
        if err_col_tok is not None and "y_err" not in sp:
            sp["y_err"] = err_col_tok
        yc_chk_ref = sp.get("y_col", sp.get("col", sp.get("column", sp.get("value_col"))))
        ye_chk_ref = sp.get("y_err")
        if yc_chk_ref is not None and ye_chk_ref is not None and isinstance(ye_chk_ref, (str, int)):
            yc_chk_nm = tc.resolve_column(df, yc_chk_ref)
            ye_chk_nm = tc.resolve_column(df, ye_chk_ref)
            if not _error_col_unit_compatible(str(ye_chk_nm), str(yc_chk_nm)):
                raise ValueError(
                    f"ERR_UNIT_MISMATCH: error column '{ye_chk_nm}' physical unit conflicts with value column '{yc_chk_nm}'."
                )
        specs_for_ext.append(sp)

    norm_flag = bool(force_100 or block.get("normalize_100", False))

    # Zero-discipline-pack fast path for unique-row plain tables without replicate aggregation/filtering
    if not block.get("sample_filter") and not block.get("label_map"):
        import pandas as pd

        xc_name = tc.resolve_column(df, block["x_col"])
        clean_pfx = bool(block.get("clean_sample_prefix", True))
        raw_x_vals = [
            origin_theme.clean_semantic_sample_name(str(v), clean_pfx)
            for v in df[xc_name].tolist()
            if pd.notna(v) and str(v).strip() != ""
        ]
        if raw_x_vals and len(raw_x_vals) == len(df) and len(set(raw_x_vals)) == len(raw_x_vals):
            extracted_mat: List[List[float]] = []
            extracted_errs: List[Optional[List[float]]] = []
            can_fast_path = True
            for sp in specs_for_ext:
                yc_ref = sp.get("y_col", sp.get("col", sp.get("column", sp.get("value_col"))))
                yc_name = tc.resolve_column(df, yc_ref)
                yv = pd.to_numeric(df[yc_name], errors="coerce").to_numpy(dtype=float)
                if not bool(np.all(np.isfinite(yv))):
                    can_fast_path = False
                    break
                extracted_mat.append(yv.tolist())
                ye_ref = sp.get("y_err")
                if ye_ref is not None and isinstance(ye_ref, (str, int)):
                    ye_name = tc.resolve_column(df, ye_ref)
                    ev = pd.to_numeric(df[ye_name], errors="coerce").fillna(0.0).to_numpy(dtype=float)
                    extracted_errs.append(ev.tolist())
                else:
                    extracted_errs.append(None)
            if can_fast_path and extracted_mat:
                if norm_flag:
                    totals = [
                        sum(max(0.0, extracted_mat[si][ri]) for si in range(len(extracted_mat)))
                        for ri in range(len(raw_x_vals))
                    ]
                    if all(t > 1e-12 for t in totals):
                        extracted_mat = [
                            [round((max(0.0, extracted_mat[si][ri]) / totals[ri]) * 100.0, 6) for ri in range(len(raw_x_vals))]
                            for si in range(len(extracted_mat))
                        ]
                    else:
                        can_fast_path = False
            if can_fast_path and extracted_mat:
                block["categories"] = raw_x_vals
                tbl_dict: Dict[str, Any] = {str(xc_name): raw_x_vals}
                for orig_it, vals_l, errs_l in zip(raw_items, extracted_mat, extracted_errs):
                    orig_it["values"] = vals_l
                    tbl_dict[str(orig_it.get("name") or orig_it.get("y_col"))] = vals_l
                    if errs_l is not None:
                        orig_it["y_err"] = errs_l
                summary_tables[summary_name] = pd.DataFrame(tbl_dict)
                return

    ext = _get_electrochem_transforms().extract_table_series(
        df,
        x_col=block["x_col"],
        series_specs=specs_for_ext,
        sample_filter=block.get("sample_filter"),
        label_map=block.get("label_map"),
        normalize_100=norm_flag,
        clean_sample_prefix=bool(block.get("clean_sample_prefix", True)),
    )
    block["categories"] = ext["categories"]
    for orig_it, ext_s in zip(raw_items, ext["series"]):
        orig_it["values"] = ext_s["values"].tolist()
        if ext_s["errors"] is not None:
            orig_it["y_err"] = ext_s["errors"].tolist()
        if ext_s.get("unit") and not orig_it.get("y_unit"):
            orig_it["y_unit"] = ext_s["unit"]
    summary_tables[summary_name] = ext["table_df"]


def _preload_grammar_config_data(
    cfg: Dict[str, Any],
    findings: List[Dict[str, str]],
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], List[str]]:
    """
    Preload external tabular / matrix / pulse / dQ-dV / spectroscopic files into `work_cfg`
    and `loaded_tables` before calling `chart_grammar.compile_config_to_figure_spec`.
    """
    tok_cache = _ACTIVE_PRELOAD_TABLE_CACHE_VAR.set({})
    try:
        return _preload_grammar_config_data_impl(cfg, findings)
    finally:
        _ACTIVE_PRELOAD_TABLE_CACHE_VAR.reset(tok_cache)


def _preload_grammar_config_data_impl(
    cfg: Dict[str, Any],
    findings: List[Dict[str, str]],
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], List[str]]:
    import pandas as pd

    work_cfg = copy.deepcopy(cfg)
    if not work_cfg.get("mode") and (isinstance(work_cfg.get("data"), dict) or work_cfg.get("panels")):
        work_cfg["mode"] = "chart_grammar"

    alias_hit = chart_grammar.resolve_grammar_mode_alias(str(work_cfg["mode"]).strip())
    if alias_hit is not None:
        canon_m, implied_sub = alias_hit
        work_cfg["mode"] = canon_m
        if implied_sub:
            if canon_m == "roc_pr_curve":
                work_cfg.setdefault("curve_kind", implied_sub)
            else:
                work_cfg.setdefault("subtype", implied_sub)

    mode = str(work_cfg["mode"]).strip()
    loaded_tables: Dict[str, Any] = {}
    summary_tables: Dict[str, Any] = {}
    audit_notes: List[str] = list(work_cfg.get("audit_notes", []))

    # 0. Lightweight declarative `data` contract loader (strict read-only; zero discipline imports)
    cfg_base_dir: Optional[Path] = Path(work_cfg["_config_dir"]) if work_cfg.get("_config_dir") else None
    if cfg_base_dir is not None:
        _resolve_config_relative_paths_in_place(work_cfg, cfg_base_dir, findings)
    chart_grammar.hydrate_cfg_from_data_file(work_cfg)
    data_blk = work_cfg.get("data")
    if isinstance(data_blk, dict) and data_blk.get("source") and not work_cfg.get("series"):
        src_p = _resolve_config_data_path(
            data_blk["source"],
            cfg_base_dir,
            findings,
            field_name="data.source",
        )
        df_d = _load_plain_tabular_sheet(
            src_p,
            sheet=data_blk.get("sheet", 0),
            header_row=data_blk.get("header_row", 0),
        )
        loaded_tables["main"] = df_d
        loaded_tables[str(src_p)] = df_d
        xc = tc.resolve_column(df_d, data_blk["x"])
        yc = tc.resolve_column(df_d, data_blk["y"])
        err_c = tc.resolve_column(df_d, data_blk["y_error"]) if data_blk.get("y_error") is not None else None
        if err_c is not None and not _error_col_unit_compatible(str(err_c), str(yc)):
            raise ValueError(
                f"ERR_UNIT_MISMATCH: data.y_error column '{err_c}' physical unit conflicts with data.y column '{yc}'."
            )
        grp_c = tc.resolve_column(df_d, data_blk["group"]) if data_blk.get("group") is not None else None
        err_type = str(data_blk.get("error_type") or "").strip()
        if err_type:
            work_cfg.setdefault("meta", {})["error_type"] = err_type

        row_pos_map: Dict[Any, int] = {idx: pos + 1 for pos, idx in enumerate(df_d.index)}

        def _fmt_row_preview(row_nums: List[int]) -> str:
            head = ", ".join(str(r) for r in row_nums[:10])
            return f"{head} (+{len(row_nums) - 10} more)" if len(row_nums) > 10 else head

        def _extract_contract_series(sub_df: Any, s_name: str) -> Dict[str, Any]:
            xv = pd.to_numeric(sub_df[xc], errors="coerce")
            yv = pd.to_numeric(sub_df[yc], errors="coerce")
            mask = xv.notna() & yv.notna()
            n_dropped = int((~mask).sum())
            if n_dropped > 0:
                dropped_rows = [row_pos_map[idx] for idx in sub_df.index[~mask]]
                msg = (
                    f"Excluded {n_dropped} row(s) with non-numeric/missing x or y values from '{src_p.name}' "
                    f"(1-based data rows: {_fmt_row_preview(dropped_rows)})."
                )
                findings.append(
                    {
                        "level": "WARN_CONTRACT_DROPPED_NONNUMERIC_ROWS",
                        "region": f"data[{s_name}]",
                        "detail": msg,
                    }
                )
                audit_notes.append(msg)
            s_entry: Dict[str, Any] = {
                "name": s_name,
                "x": xv[mask].astype(float).tolist(),
                "y": yv[mask].astype(float).tolist(),
            }
            if err_c is not None:
                ev = pd.to_numeric(sub_df[err_c], errors="coerce")
                s_entry["y_err"] = [float(v) if pd.notna(v) else float("nan") for v in ev[mask]]
            if err_type:
                s_entry.setdefault("meta", {})["error_type"] = err_type
            if data_blk.get("x_unit"):
                s_entry["x_unit"] = str(data_blk["x_unit"])
            if data_blk.get("y_unit"):
                s_entry["y_unit"] = str(data_blk["y_unit"])
            return s_entry

        built_series: List[Dict[str, Any]] = []
        if grp_c is not None:
            grp_raw = df_d[grp_c]
            missing_grp_mask = grp_raw.isna() | grp_raw.where(grp_raw.notna(), "").astype(str).str.strip().eq("")
            n_missing_grp = int(missing_grp_mask.sum())
            if n_missing_grp > 0:
                missing_rows = [row_pos_map[idx] for idx in df_d.index[missing_grp_mask]]
                msg_g = (
                    f"Excluded {n_missing_grp} row(s) with missing/blank group in column '{grp_c}' from '{src_p.name}' "
                    f"(1-based data rows: {_fmt_row_preview(missing_rows)})."
                )
                findings.append(
                    {
                        "level": "WARN_CONTRACT_DROPPED_MISSING_GROUP_ROWS",
                        "region": f"data.group[{grp_c}]",
                        "detail": msg_g,
                    }
                )
                audit_notes.append(msg_g)
            df_valid_grp = df_d.loc[~missing_grp_mask]
            grp_keys = df_valid_grp[grp_c].astype(str).str.strip()
            for grp_val, sub_df in df_valid_grp.groupby(grp_keys, sort=False):
                s_built = _extract_contract_series(sub_df, str(grp_val))
                if s_built["x"]:
                    built_series.append(s_built)
        else:
            s_built = _extract_contract_series(df_d, str(data_blk.get("name") or src_p.stem))
            if s_built["x"]:
                built_series.append(s_built)

        if not built_series or sum(len(s.get("x") or []) for s in built_series) == 0:
            raise ValueError(
                f"ERR_CONTRACT_EMPTY_DATA: No valid numeric (x, y) rows remained in '{src_p.name}' "
                f"(x='{xc}', y='{yc}') after excluding missing/non-numeric or blank-group rows."
            )
        if mode == "chart_grammar" and not work_cfg.get("panels"):
            x_lbl = work_cfg.get("x_label") or str(xc)
            y_lbl = work_cfg.get("y_label") or str(yc)
            x_unit = str(work_cfg.get("x_unit") or data_blk.get("x_unit") or "")
            y_unit = str(work_cfg.get("y_unit") or work_cfg.get("y1_unit") or data_blk.get("y_unit") or "")
            x_ax_d: Dict[str, Any] = {"label": x_lbl}
            y1_ax_d: Dict[str, Any] = {"label": y_lbl}
            if x_unit:
                x_ax_d["unit"] = x_unit
            if y_unit:
                y1_ax_d["unit"] = y_unit
            raw_data_mk = data_blk.get("mark") or work_cfg.get("mark") or "line_scatter"
            norm_data_mk, norm_data_imp = chart_grammar.normalize_layer_mark(
                raw_data_mk, has_yerr=(err_c is not None)
            )
            data_layer_d: Dict[str, Any] = {
                "mark": norm_data_mk,
                "series": built_series,
            }
            if norm_data_imp.get("marker_style"):
                data_layer_d["marker_style"] = norm_data_imp["marker_style"]
            panel_entry: Dict[str, Any] = {
                "panel_id": "panel_a",
                "x_axis": x_ax_d,
                "y1_axis": y1_ax_d,
                "layers": [data_layer_d],
            }
            if err_type:
                panel_entry["meta"] = {"error_type": err_type}
            work_cfg["panels"] = [panel_entry]
        else:
            work_cfg["series"] = built_series

    # 1. 2D Contour / Pseudocolor Matrix
    if mode == "contour_pseudocolor_2d":
        has_inline_mat = work_cfg.get("matrix_z") is not None or work_cfg.get("z_matrix") is not None
        if not has_inline_mat and any(
            work_cfg.get(k) is not None for k in ("input_file", "matrix_file", "file_path", "curves", "series", "files")
        ):
            mat_in = dict(work_cfg)
            mat_in.pop("mode", None)
            if work_cfg.get("matrix_mode"):
                mat_in["mode"] = work_cfg["matrix_mode"]
            if work_cfg.get("matrix_file") and not mat_in.get("file_path"):
                mat_in["file_path"] = work_cfg["matrix_file"]
            mat_res = _get_electrochem_transforms().load_2d_field_matrix(mat_in)
            loaded_tables["main"] = mat_res
            loaded_tables["matrix"] = mat_res
            if work_cfg.get("input_file"):
                loaded_tables[str(work_cfg["input_file"])] = mat_res
            if mat_res.get("y_is_categorical") and mat_res.get("y_labels") and not work_cfg.get("state_labels"):
                work_cfg["state_labels"] = mat_res["y_labels"]
            if mat_res.get("nan_imputed_count", 0) > 0:
                audit_notes.append(f"2D matrix imputed {mat_res['nan_imputed_count']} missing/trailing NaN entries.")

        side_cfg = work_cfg.get("side_panel")
        if isinstance(side_cfg, dict):
            if side_cfg.get("file") and side_cfg.get("x") is None and side_cfg.get("y") is None:
                sx, sy = _extract_1d_xy_from_file_item(side_cfg, side_cfg)
                side_cfg["x"] = sx
                side_cfg["y"] = sy
            for s_it in side_cfg.get("series", []):
                if isinstance(s_it, dict) and s_it.get("file") and s_it.get("y") is None:
                    sx, sy = _extract_1d_xy_from_file_item(s_it, side_cfg)
                    s_it["x"] = sx
                    s_it["y"] = sy

        return work_cfg, loaded_tables, summary_tables, audit_notes

    # 2. Bar Modes (`bar_grouped_gradient`, `bar_stacked`, `bar_stacked_100pct`)
    if mode in ("bar_grouped_gradient", "bar_stacked", "bar_stacked_100pct"):
        _apply_tabular_series_extraction(
            work_cfg,
            loaded_tables,
            summary_tables,
            summary_name="柱状图统计汇总",
            force_100=(mode == "bar_stacked_100pct"),
        )
        return work_cfg, loaded_tables, summary_tables, audit_notes

    # 3. Dual-Y Combo
    if mode == "dual_y_combo":
        for side_name in ("left_y", "right_y"):
            side_b = work_cfg.get(side_name)
            if isinstance(side_b, dict):
                for inherited in ("input_file", "sheet", "header_row", "x_col", "sample_filter", "label_map"):
                    if inherited in work_cfg and inherited not in side_b:
                        side_b[inherited] = work_cfg[inherited]
                geom_s = str(side_b.get("geom", side_b.get("mark", "line_scatter"))).lower()
                _apply_tabular_series_extraction(
                    side_b,
                    loaded_tables,
                    summary_tables,
                    summary_name=f"双Y轴_{side_name}",
                    force_100=(geom_s == "bar_stacked_100pct"),
                )
                for s_it in side_b.get("series", side_b.get("curves", [])):
                    if isinstance(s_it, dict):
                        if s_it.get("y") is None and s_it.get("values") is not None:
                            s_it["y"] = s_it["values"]
                        elif s_it.get("y") is None and s_it.get("file") and side_b.get("x_col") is None:
                            sx, sy = _extract_1d_xy_from_file_item(s_it, side_b)
                            s_it["x"] = sx
                            s_it["y"] = sy
                if side_b.get("categories") and not work_cfg.get("categories"):
                    work_cfg["categories"] = side_b["categories"]
        return work_cfg, loaded_tables, summary_tables, audit_notes

    # 4. Electrochem Kinetics (`pulse_align`, `galvanostatic_dqdv`, `ragone`)
    if mode == "electrochem_kinetics":
        subtype = str(work_cfg.get("subtype", "pulse_align")).strip().lower()
        raw_s = work_cfg.get("series", work_cfg.get("curves", []))
        pulse_rows: List[Dict[str, Any]] = []

        if subtype == "pulse_align":
            for idx, c_it in enumerate(raw_s):
                if not isinstance(c_it, dict):
                    continue
                need_file = c_it.get("y") is None and (c_it.get("file") or work_cfg.get("input_file"))
                if need_file:
                    tx, vy = _extract_1d_xy_from_file_item(c_it, work_cfg)
                    t_scale = float(c_it.get("time_scale", work_cfg.get("time_scale", 1.0)))
                    tx = [v * t_scale for v in tx]
                    decomp = _get_electrochem_transforms().align_and_decompose_pulse(
                        tx,
                        vy,
                        t_pulse_start=c_it.get("t_pulse_start", work_cfg.get("t_pulse_start")),
                        t_pulse_end=c_it.get("t_pulse_end", work_cfg.get("t_pulse_end")),
                        pre_window_s=float(c_it.get("pre_window_s", work_cfg.get("pre_window_s", 1.0))),
                    )
                    c_it["x"] = decomp["t_windowed"].tolist()
                    c_it["y"] = decomp["v_windowed"].tolist()
                    c_it["already_aligned"] = True
                    c_it.setdefault("meta", {}).update(
                        {
                            k: decomp[k]
                            for k in (
                                "v_before",
                                "v_instant",
                                "v_pulse_end",
                                "v_final",
                                "delta_v0_app",
                                "delta_v_slow_app",
                                "delta_v_total_app",
                                "t_pulse_start",
                                "t_pulse_duration_s",
                            )
                        }
                    )
                    pulse_rows.append({"Curve": c_it.get("name", f"Pulse_{idx+1}"), **c_it["meta"]})
                    if idx == 0 or c_it.get("primary_decomposition"):
                        loaded_tables["pulse_decomposition"] = decomp
                elif bool(c_it.get("decompose", work_cfg.get("auto_decompose", False))) and c_it.get("x") and c_it.get("y"):
                    decomp = _get_electrochem_transforms().align_and_decompose_pulse(
                        c_it["x"],
                        c_it["y"],
                        t_pulse_start=c_it.get("t_pulse_start", work_cfg.get("t_pulse_start")),
                        t_pulse_end=c_it.get("t_pulse_end", work_cfg.get("t_pulse_end")),
                        pre_window_s=float(c_it.get("pre_window_s", work_cfg.get("pre_window_s", 1.0))),
                    )
                    c_it["x"] = decomp["t_windowed"].tolist()
                    c_it["y"] = decomp["v_windowed"].tolist()
                    c_it["already_aligned"] = True
                    loaded_tables.setdefault("pulse_decomposition", decomp)

            if pulse_rows:
                summary_tables["脉冲极化分解指标"] = pd.DataFrame(pulse_rows)
            return work_cfg, loaded_tables, summary_tables, audit_notes

        if subtype == "galvanostatic_dqdv":
            dqdv_built: List[Dict[str, Any]] = []
            auto_guides: List[Dict[str, Any]] = list(work_cfg.get("dqdv_guides", []))
            for idx, c_it in enumerate(raw_s):
                if not isinstance(c_it, dict):
                    continue
                if c_it.get("y") is None and (c_it.get("file") or work_cfg.get("input_file")):
                    qx, vy = _extract_1d_xy_from_file_item(c_it, work_cfg)
                    c_it["x"] = qx
                    c_it["y"] = vy
                if not work_cfg.get("dqdv_series") and c_it.get("x") is not None and c_it.get("y") is not None and len(c_it["x"]) >= 6:
                    dq_res = _get_electrochem_transforms().compute_dq_dv(
                        voltage=c_it["y"],
                        capacity=c_it["x"],
                        smooth_window=int(work_cfg.get("smooth_window", 11)),
                        polyorder=int(work_cfg.get("polyorder", 2)),
                        min_dv=float(work_cfg.get("min_dv", 1e-3)),
                    )
                    dq_y = dq_res["abs_dq_dv"] if bool(work_cfg.get("abs_dqdv", False)) else dq_res["dq_dv"]
                    dqdv_built.append(
                        {
                            "name": c_it.get("name", f"Series_{idx+1}"),
                            "x": dq_res["voltage_v"].tolist(),
                            "y": dq_y.tolist(),
                            "color": c_it.get("color"),
                            "role": c_it.get("role"),
                            "meta": {"peaks_detail": dq_res["peaks_detail"], "peak_positions": dq_res["peak_positions"]},
                        }
                    )
                    if idx == 0:
                        loaded_tables["dq_dv"] = dq_res
                    if dq_res["peak_positions"] and not auto_guides and idx == 0:
                        for pk_v in dq_res["peak_positions"][:2]:
                            auto_guides.append(
                                {
                                    "kind": "vline",
                                    "value": float(pk_v),
                                    "label": f"{float(pk_v):.2f} V",
                                    "color": c_it.get("color", "#D84B5C"),
                                    "line_style": "dashed",
                                }
                            )
            if dqdv_built and not work_cfg.get("dqdv_series"):
                work_cfg["dqdv_series"] = dqdv_built
            if auto_guides and not work_cfg.get("dqdv_guides"):
                work_cfg["dqdv_guides"] = auto_guides
            return work_cfg, loaded_tables, summary_tables, audit_notes

        for c_it in raw_s:
            if isinstance(c_it, dict) and c_it.get("y") is None and (c_it.get("file") or work_cfg.get("input_file")):
                rx, ry = _extract_1d_xy_from_file_item(c_it, work_cfg)
                c_it["x"] = rx
                c_it["y"] = ry
        return work_cfg, loaded_tables, summary_tables, audit_notes

    # 5. Curve With Inset
    if mode == "curve_with_inset":
        main_b = work_cfg.get("main", work_cfg)
        for s_it in main_b.get("series", main_b.get("curves", [])):
            if isinstance(s_it, dict) and s_it.get("y") is None and (s_it.get("file") or main_b.get("input_file")):
                mx, my = _extract_1d_xy_from_file_item(s_it, main_b, base_dir=cfg_base_dir, findings=findings)
                s_it["x"] = mx
                s_it["y"] = my
        insets_l = work_cfg.get("insets") or ([work_cfg["inset"]] if work_cfg.get("inset") else [])
        for ins_b in insets_l:
            if isinstance(ins_b, dict) and str(ins_b.get("mode", "zoom")).lower() in ("subchart", "subpanel"):
                sub_b = ins_b.get("sub_spec", ins_b)
                for s_it in sub_b.get("series", sub_b.get("curves", [])):
                    if isinstance(s_it, dict) and s_it.get("y") is None and (s_it.get("file") or sub_b.get("input_file")):
                        ix, iy = _extract_1d_xy_from_file_item(s_it, sub_b, base_dir=cfg_base_dir, findings=findings)
                        s_it["x"] = ix
                        s_it["y"] = iy
        return work_cfg, loaded_tables, summary_tables, audit_notes

    # 6. Universal Multi-Panel `chart_grammar`
    if mode == "chart_grammar":
        for p_idx, p_cfg in enumerate(work_cfg.get("panels", [])):
            if not isinstance(p_cfg, dict):
                continue
            if p_cfg.get("panel_mode"):
                sub_c = copy.deepcopy(p_cfg)
                for _meta_k in ("_config_dir", "_mcp_staged_sha256s", "_mcp_verified_json_cache"):
                    if work_cfg.get(_meta_k) is not None:
                        sub_c.setdefault(_meta_k, work_cfg[_meta_k])
                sub_c["mode"] = sub_c.pop("panel_mode")
                pre_sub, sub_lt, sub_st, sub_notes = _preload_grammar_config_data(sub_c, findings)
                pre_sub["panel_mode"] = pre_sub.pop("mode")
                for _meta_k in ("_config_dir", "_mcp_staged_sha256s", "_mcp_verified_json_cache"):
                    pre_sub.pop(_meta_k, None)
                p_cfg.clear()
                p_cfg.update(pre_sub)
                loaded_tables.update(sub_lt)
                for k_s, v_s in sub_st.items():
                    summary_tables[f"P{p_idx+1}_{k_s}"] = v_s
                audit_notes.extend(sub_notes)
            elif isinstance(p_cfg.get("data"), dict) and p_cfg["data"].get("source") and not p_cfg.get("layers"):
                sub_c = {"mode": "chart_grammar", "data": copy.deepcopy(p_cfg["data"])}
                for _meta_k in ("_config_dir", "_mcp_staged_sha256s", "_mcp_verified_json_cache"):
                    if work_cfg.get(_meta_k) is not None:
                        sub_c[_meta_k] = work_cfg[_meta_k]
                for passthrough_k in ("x_label", "y_label", "x_unit", "y_unit", "y1_unit", "mark"):
                    if passthrough_k in p_cfg:
                        sub_c[passthrough_k] = p_cfg[passthrough_k]
                pre_sub, sub_lt, _, sub_notes = _preload_grammar_config_data(sub_c, findings)
                loaded_tables.update(sub_lt)
                audit_notes.extend(sub_notes)
                if pre_sub.get("panels"):
                    p_built_d = pre_sub["panels"][0]
                    p_cfg["layers"] = p_built_d.get("layers", [])
                    for _ax_k in ("x_axis", "y1_axis"):
                        _built_ax = p_built_d.get(_ax_k)
                        if isinstance(_built_ax, dict):
                            if not isinstance(p_cfg.get(_ax_k), dict):
                                p_cfg[_ax_k] = dict(_built_ax)
                            else:
                                for _ak, _av in _built_ax.items():
                                    if not p_cfg[_ax_k].get(_ak) and _av:
                                        p_cfg[_ax_k][_ak] = _av
            else:
                for l_idx, l_cfg in enumerate(p_cfg.get("layers", [])):
                    if not isinstance(l_cfg, dict):
                        continue
                    mk, mk_imp = chart_grammar.normalize_layer_mark(l_cfg.get("mark", "line_scatter"))
                    if mk_imp.get("marker_style") and l_cfg.get("marker_style") is None and l_cfg.get("marker") is None:
                        l_cfg["marker_style"] = mk_imp["marker_style"]
                    if mk in ("bar_grouped_gradient", "bar_stacked", "bar_stacked_100pct"):
                        _apply_tabular_series_extraction(
                            l_cfg,
                            loaded_tables,
                            summary_tables,
                            summary_name=f"P{p_idx+1}_L{l_idx+1}",
                            force_100=(mk == "bar_stacked_100pct"),
                            base_dir=cfg_base_dir,
                            findings=findings,
                        )
                    elif mk == "contour_pseudocolor" and l_cfg.get("matrix_z") is None and l_cfg.get("input_file"):
                        l_cfg_res = dict(l_cfg)
                        l_cfg_res["input_file"] = str(
                            _resolve_config_data_path(l_cfg["input_file"], cfg_base_dir, findings, field_name="layer.input_file")
                        )
                        m_res = _get_electrochem_transforms().load_2d_field_matrix(l_cfg_res)
                        l_cfg["matrix_x"] = m_res["matrix_x"]
                        l_cfg["matrix_y"] = m_res["matrix_y"]
                        l_cfg["matrix_z"] = m_res["matrix_z"]
                    else:
                        for s_it in l_cfg.get("series", l_cfg.get("curves", [])):
                            if isinstance(s_it, dict) and s_it.get("y") is None and (s_it.get("file") or l_cfg.get("input_file")):
                                sx, sy, serr = _extract_1d_xy_err_from_file_item(
                                    s_it, l_cfg, base_dir=cfg_base_dir, findings=findings
                                )
                                s_it["x"] = sx
                                s_it["y"] = sy
                                if serr is not None and s_it.get("y_err") is None:
                                    s_it["y_err"] = serr

    # 7. xy_fit_and_band / dose_response_4pl
    if mode in ("xy_fit_and_band", "dose_response_4pl"):
        for s_it in work_cfg.get("series", []):
            if isinstance(s_it, dict) and s_it.get("y") is None and s_it.get("replicates") is None and (s_it.get("file") or work_cfg.get("input_file")):
                sx, sy = _extract_1d_xy_from_file_item(s_it, work_cfg)
                s_it["x"] = sx
                s_it["y"] = sy
        if work_cfg.get("x") is None or work_cfg.get("y") is None:
            s_list_fit = work_cfg.get("series", [])
            if s_list_fit and isinstance(s_list_fit[0], dict) and s_list_fit[0].get("x") is not None and s_list_fit[0].get("y") is not None:
                work_cfg["x"] = s_list_fit[0]["x"]
                work_cfg["y"] = s_list_fit[0]["y"]
            elif not s_list_fit and work_cfg.get("input_file"):
                sx_top, sy_top = _extract_1d_xy_from_file_item(work_cfg, work_cfg)
                work_cfg["x"] = sx_top
                work_cfg["y"] = sy_top
        return work_cfg, loaded_tables, summary_tables, audit_notes

    # 8. bode_dual_panel
    if mode == "bode_dual_panel":
        for s_it in work_cfg.get("series", []):
            if not isinstance(s_it, dict):
                continue
            fpath_raw = s_it.get("file") or work_cfg.get("input_file")
            if fpath_raw and s_it.get("freq_Hz") is None:
                try:
                    fpath = Path(fpath_raw)
                    if fpath.suffix.lower() in (".bin", ".txt", ".csv", ".mpt", ".dta"):
                        pr = _get_parsers().parse_eis(fpath)
                        s_it["freq_Hz"] = pr["freq_Hz"].tolist() if hasattr(pr["freq_Hz"], "tolist") else list(pr["freq_Hz"])
                        s_it["z_mod"] = pr["z_mod"].tolist() if hasattr(pr["z_mod"], "tolist") else list(pr["z_mod"])
                        s_it["phase_deg"] = pr["phase_deg"].tolist() if hasattr(pr["phase_deg"], "tolist") else list(pr["phase_deg"])
                        s_it["z_real"] = pr["z_real"].tolist() if hasattr(pr["z_real"], "tolist") else list(pr["z_real"])
                        s_it["neg_z_imag"] = pr["neg_z_imag"].tolist() if hasattr(pr["neg_z_imag"], "tolist") else list(pr["neg_z_imag"])
                except Exception as _e:
                    audit_notes.append(f"bode_dual_panel EIS parse failed for {fpath_raw}: {_e}")
        return work_cfg, loaded_tables, summary_tables, audit_notes

    # 8b. band_structure (strict row order & coordinate alignment; zero silent row drops)
    if mode == "band_structure":
        _k_col_hdr_re = re.compile(
            r"^(?:k(?:[_\-\s]?(?:dist|path|coord|point|vec|val))?|kpt|wave[_\-\s]?vector|x|coord)(?:\s*[\(\[（【［].*[\)\]）】］])?$",
            re.I,
        )
        _idx_col_hdr_re = re.compile(
            r"^(?:(?:row|pt|point|step|sample|item|seq)[_\-\s]?(?:index|idx|id|num|no)|index|idx|id|unnamed:\s*\d+|序号|编号)$",
            re.I,
        )
        _dos_e_col_hdr_re = chart_grammar._DOS_ENERGY_COL_HDR_RE
        inp_b = work_cfg.get("input_file")
        if inp_b:
            df_b = _load_plain_tabular_sheet_cached(
                inp_b,
                sheet=work_cfg.get("sheet", 0),
                header_row=work_cfg.get("header_row", 0),
            )
            loaded_tables[str(inp_b)] = df_b
            if work_cfg.get("k_col") is not None:
                k_col_spec: Any = work_cfg["k_col"]
            elif work_cfg.get("x_col") is not None:
                k_col_spec = work_cfg["x_col"]
            else:
                explicit_primary_bcols: set[Any] = set()
                if isinstance(work_cfg.get("band_cols"), list):
                    for cs in work_cfg["band_cols"]:
                        try:
                            explicit_primary_bcols.add(tc.resolve_column(df_b, cs))
                        except Exception:
                            pass
                if isinstance(work_cfg.get("band_groups"), list):
                    for g_it_k in work_cfg["band_groups"]:
                        if isinstance(g_it_k, dict) and not g_it_k.get("file"):
                            for cs in (g_it_k.get("cols") or g_it_k.get("band_cols") or []):
                                try:
                                    explicit_primary_bcols.add(tc.resolve_column(df_b, cs))
                                except Exception:
                                    pass
                col0_b = df_b.columns[0]
                k_pool_p = [
                    c
                    for c in df_b.columns
                    if c not in explicit_primary_bcols
                    and not _idx_col_hdr_re.match(chart_grammar.normalize_header_dashes(str(c).strip()))
                    and _k_col_hdr_re.match(chart_grammar.normalize_header_dashes(str(c).strip()))
                ]
                if _idx_col_hdr_re.match(chart_grammar.normalize_header_dashes(str(col0_b).strip())) or col0_b in explicit_primary_bcols:
                    if len(k_pool_p) == 1:
                        k_col_spec = k_pool_p[0]
                    else:
                        raise ValueError(
                            f"band_structure primary table leading column '{col0_b}' is an index or band column "
                            f"and no unique k-coordinate column could be inferred (candidates={k_pool_p}); specify 'k_col' explicitly."
                        )
                elif len(k_pool_p) == 1:
                    k_col_spec = k_pool_p[0]
                elif len(k_pool_p) > 1:
                    raise ValueError(
                        f"band_structure primary table has multiple candidate k-coordinate columns {k_pool_p}; specify 'k_col' explicitly."
                    )
                else:
                    k_col_spec = 0
            k_col_name = tc.resolve_column(df_b, k_col_spec)
            _, primary_k_u, primary_k_uk = _parse_header_label_unit(str(k_col_name), allow_physical_suffix=False)
            if primary_k_u:
                _cfg_ku_s = str(work_cfg.get("k_unit") or work_cfg.get("x_unit") or "").strip()
                if not _cfg_ku_s:
                    work_cfg["k_unit"] = primary_k_u
                elif _canonicalize_unit_key(_cfg_ku_s) != primary_k_uk:
                    raise ValueError(
                        f"ERR_SHARED_AXIS_CONFLICT: band_structure k_unit/x_unit ({_cfg_ku_s!r}) conflicts with "
                        f"primary k-column '{k_col_name}' unit ({primary_k_u!r})."
                    )
                _raw_xl_pre = str(work_cfg.get("x_label") or "").strip()
                if _raw_xl_pre:
                    _, _xl_u_pre, _xl_uk_pre = _parse_header_label_unit(_raw_xl_pre, allow_physical_suffix=False)
                    if _xl_uk_pre and _xl_uk_pre != primary_k_uk:
                        raise ValueError(
                            f"ERR_SHARED_AXIS_CONFLICT: band_structure x_label embedded unit ({_xl_u_pre!r}) conflicts "
                            f"with primary k-column '{k_col_name}' unit ({primary_k_u!r})."
                        )
            eff_primary_k_u = primary_k_u or (str(work_cfg.get("k_unit") or work_cfg.get("x_unit") or "").strip() or None)
            eff_primary_k_uk = _canonicalize_unit_key(eff_primary_k_u) if eff_primary_k_u else ""
            k_num = pd.to_numeric(df_b[k_col_name], errors="coerce")
            if k_num.isna().any():
                bad_rows_k = [int(i) for i in k_num.index[k_num.isna()].tolist()[:5]]
                raise ValueError(
                    f"band_structure k-column '{k_col_name}' contains non-numeric/missing rows {bad_rows_k}; "
                    "refusing to drop rows silently because break_before_rows and gap.vbm/cbm row indices depend on exact row positions."
                )
            df_bv = df_b.reset_index(drop=True)
            primary_k = k_num.astype(float).to_numpy(dtype=float)
            if not bool(np.all(np.isfinite(primary_k))):
                raise ValueError(f"band_structure k-column '{k_col_name}' contains non-finite values.")
            k_span_p = float(np.max(primary_k) - np.min(primary_k)) if primary_k.size else 0.0
            k_cmp_tol_p = (1e-9 * k_span_p) if k_span_p > 0.0 else 0.0

            def _check_inline_k_matches(raw_arr: Any, label_k: str) -> None:
                arr_k = np.asarray([float(v) for v in raw_arr], dtype=float)
                if (
                    len(arr_k) != len(primary_k)
                    or not bool(np.all(np.isfinite(arr_k)))
                    or (primary_k.size > 0 and float(np.max(np.abs(arr_k - primary_k))) > k_cmp_tol_p)
                ):
                    raise ValueError(
                        f"band_structure specifies both inline '{label_k}' and 'input_file' with mismatched k-coordinates."
                    )

            if work_cfg.get("k") is not None:
                _check_inline_k_matches(work_cfg["k"], "k")
            if work_cfg.get("x") is not None:
                _check_inline_k_matches(work_cfg["x"], "x")
            if work_cfg.get("k") is None and work_cfg.get("x") is None:
                work_cfg["k"] = primary_k.tolist()

            has_inline_series_b = isinstance(work_cfg.get("series"), list) and len(work_cfg["series"]) > 0
            if has_inline_series_b:
                for s_idx_b, s_it_b in enumerate(work_cfg["series"]):
                    if isinstance(s_it_b, dict):
                        for s_lbl_b, s_val_b in (("x", s_it_b.get("x")), ("k", s_it_b.get("k"))):
                            if s_val_b is not None:
                                _check_inline_k_matches(s_val_b, f"series[{s_idx_b}].{s_lbl_b}")
            if isinstance(work_cfg.get("bands"), list):
                for b_idx_b, b_it_b in enumerate(work_cfg["bands"]):
                    if isinstance(b_it_b, dict):
                        for b_lbl_b, b_val_b in (("x", b_it_b.get("x")), ("k", b_it_b.get("k"))):
                            if b_val_b is not None:
                                _check_inline_k_matches(b_val_b, f"bands[{b_idx_b}].{b_lbl_b}")
            if isinstance(work_cfg.get("band_groups"), list):
                for g_idx_b, g_it_b in enumerate(work_cfg["band_groups"]):
                    if isinstance(g_it_b, dict) and isinstance(g_it_b.get("bands"), list):
                        for b_idx_b, b_it_b in enumerate(g_it_b["bands"]):
                            if isinstance(b_it_b, dict):
                                for b_lbl_b, b_val_b in (("x", b_it_b.get("x")), ("k", b_it_b.get("k"))):
                                    if b_val_b is not None:
                                        _check_inline_k_matches(b_val_b, f"band_groups[{g_idx_b}].bands[{b_idx_b}].{b_lbl_b}")

            loaded_band_col_names: List[str] = []

            raw_grps_b = work_cfg.get("band_groups")
            if isinstance(raw_grps_b, list) and raw_grps_b:
                for g_it in raw_grps_b:
                    if not isinstance(g_it, dict) or g_it.get("bands") is not None:
                        continue
                    g_df = df_bv
                    g_k_col_exclude: Optional[Any] = k_col_name
                    col_specs_g = g_it.get("cols") if g_it.get("cols") is not None else g_it.get("band_cols")
                    if g_it.get("file"):
                        g_df_raw = _load_plain_tabular_sheet_cached(
                            g_it["file"],
                            sheet=g_it.get("sheet", work_cfg.get("sheet", 0)),
                            header_row=g_it.get("header_row", work_cfg.get("header_row", 0)),
                        )
                        loaded_tables[str(g_it["file"])] = g_df_raw
                        g_df = g_df_raw.reset_index(drop=True)
                        if len(g_df) != len(primary_k):
                            raise ValueError(
                                f"band_structure external group file {g_it['file']!r} row count ({len(g_df)}) "
                                f"does not match primary k-path length ({len(primary_k)})."
                            )
                        raw_ask = g_it.get("assume_same_k", False)
                        if not isinstance(raw_ask, bool):
                            raise ValueError(
                                f"band_structure external group {g_it['file']!r} 'assume_same_k' must be a boolean, got {raw_ask!r}."
                            )
                        assume_same_k_g = raw_ask
                        resolved_explicit_g = (
                            [tc.resolve_column(g_df, cs) for cs in col_specs_g]
                            if col_specs_g is not None
                            else None
                        )
                        g_k_spec = g_it.get("k_col")
                        if g_k_spec is None:
                            cand_pool_g = (
                                [c for c in g_df.columns if c not in resolved_explicit_g]
                                if resolved_explicit_g is not None
                                else list(g_df.columns)
                            )
                            k_named_g = [
                                c
                                for c in cand_pool_g
                                if (c == k_col_name or _k_col_hdr_re.match(chart_grammar.normalize_header_dashes(str(c).strip())))
                            ]
                            if len(k_named_g) == 1:
                                g_k_spec = k_named_g[0]
                            elif len(k_named_g) > 1:
                                raise ValueError(
                                    f"band_structure external group file {g_it['file']!r} has multiple candidate "
                                    f"k-coordinate columns {k_named_g}; specify 'k_col' (and 'cols') explicitly."
                                )
                        if g_k_spec is None:
                            if not assume_same_k_g:
                                raise ValueError(
                                    f"band_structure external group file {g_it['file']!r} has no verifiable "
                                    f"k-coordinate column matching '{k_col_name}'; specify 'k_col', include a matching "
                                    "k-column, or set 'assume_same_k': true."
                                )
                            g_k_col_exclude = None
                        else:
                            g_k_nm = tc.resolve_column(g_df, g_k_spec)
                            _, g_k_u, g_k_uk = _parse_header_label_unit(str(g_k_nm), allow_physical_suffix=False)
                            if eff_primary_k_uk and g_k_uk and g_k_uk != eff_primary_k_uk:
                                raise ValueError(
                                    f"ERR_SHARED_AXIS_CONFLICT: band_structure external group file {g_it['file']!r} "
                                    f"k-column '{g_k_nm}' unit ({g_k_u!r}) conflicts with primary k-column "
                                    f"'{k_col_name}' unit ({eff_primary_k_u!r})."
                                )
                            if (bool(eff_primary_k_uk) != bool(g_k_uk)) and not assume_same_k_g:
                                raise ValueError(
                                    f"ERR_SHARED_AXIS_CONFLICT: band_structure external group file {g_it['file']!r} "
                                    f"k-column '{g_k_nm}' unit ({g_k_u!r}) cannot be verified against primary k-column "
                                    f"'{k_col_name}' unit ({eff_primary_k_u!r}); align k-column units or set 'assume_same_k': true."
                                )
                            g_k_num = pd.to_numeric(g_df[g_k_nm], errors="coerce")
                            g_k_arr = g_k_num.to_numpy(dtype=float)
                            if (
                                g_k_num.isna().any()
                                or not bool(np.all(np.isfinite(g_k_arr)))
                                or (primary_k.size > 0 and float(np.max(np.abs(g_k_arr - primary_k))) > k_cmp_tol_p)
                            ):
                                raise ValueError(
                                    f"band_structure external group file {g_it['file']!r} k-column '{g_k_nm}' "
                                    "does not match primary k-path coordinates point-by-point."
                                )
                            g_k_col_exclude = g_k_nm
                    if col_specs_g is None:
                        rem_g = [c for c in g_df.columns if c != g_k_col_exclude]
                        bad_non_band_g = [
                            str(c)
                            for c in rem_g
                            if _idx_col_hdr_re.match(chart_grammar.normalize_header_dashes(str(c).strip()))
                            or _k_col_hdr_re.match(chart_grammar.normalize_header_dashes(str(c).strip()))
                        ]
                        if bad_non_band_g:
                            raise ValueError(
                                f"band_structure group table contains non-band index/coordinate column(s) {bad_non_band_g} "
                                "while 'cols' was omitted; specify explicit 'cols' so index/coordinate columns are never plotted as bands."
                            )
                        col_specs_g = rem_g
                    g_dict: Dict[str, List[float]] = {}
                    for cs in col_specs_g:
                        rc_nm = tc.resolve_column(g_df, cs)
                        loaded_band_col_names.append(str(rc_nm))
                        g_dict[str(rc_nm)] = pd.to_numeric(g_df[rc_nm], errors="coerce").astype(float).tolist()
                    g_it["bands"] = g_dict
            elif work_cfg.get("bands") is None and not has_inline_series_b:
                if work_cfg.get("band_cols") is not None:
                    b_cols_spec = work_cfg["band_cols"]
                else:
                    rem_p = [c for c in df_bv.columns if c != k_col_name]
                    bad_non_band_p = [
                        str(c)
                        for c in rem_p
                        if _idx_col_hdr_re.match(chart_grammar.normalize_header_dashes(str(c).strip()))
                        or _k_col_hdr_re.match(chart_grammar.normalize_header_dashes(str(c).strip()))
                    ]
                    if bad_non_band_p:
                        raise ValueError(
                            f"band_structure primary table contains non-band index/coordinate column(s) {bad_non_band_p} "
                            "while 'band_cols' was omitted; specify explicit 'band_cols' so index/coordinate columns are never plotted as bands."
                        )
                    b_cols_spec = rem_p
                b_dict: Dict[str, List[float]] = {}
                for cs in b_cols_spec:
                    rc_nm = tc.resolve_column(df_bv, cs)
                    loaded_band_col_names.append(str(rc_nm))
                    vals_c = pd.to_numeric(df_bv[rc_nm], errors="coerce")
                    b_dict[str(rc_nm)] = vals_c.astype(float).tolist()
                work_cfg["bands"] = b_dict

            # Enforce/infer physical unit consistency & Fermi-relative header conflict check on loaded band column headers
            if loaded_band_col_names:
                _cfg_b_ref = str(work_cfg.get("energy_reference") or "").strip().lower()
                if _cfg_b_ref == "absolute":
                    for _bnm_chk in loaded_band_col_names:
                        if chart_grammar._FERMI_REL_HDR_RE.match(chart_grammar.normalize_header_dashes(str(_bnm_chk).strip())):
                            raise ValueError(
                                f"Ambiguous band energy reference: primary band column '{_bnm_chk}' is explicitly Fermi-relative "
                                "and cannot be combined with energy_reference='absolute' (would double-shift by -fermi_energy)."
                            )
                _parsed_bu = [_parse_header_label_unit(nm, allow_physical_suffix=True) for nm in loaded_band_col_names]
                _raw_bu = [p[1] for p in _parsed_bu if p[1]]
                _keys_bu = [p[2] for p in _parsed_bu]
                _nonempty_bu = {uk for uk in _keys_bu if uk}
                if len(_nonempty_bu) >= 2 or (bool(_nonempty_bu) and ("" in _keys_bu)):
                    raise ValueError(
                        f"band_structure source band columns have mixed or incompatible physical units: {loaded_band_col_names}."
                    )
                if len(_raw_bu) == len(loaded_band_col_names) and len(_nonempty_bu) == 1:
                    _hdr_u_b = _raw_bu[0]
                    _hdr_uk_b = next(iter(_nonempty_bu))
                    _cfg_eu_s = str(work_cfg.get("energy_unit") or "").strip()
                    _cfg_yu_s = str(work_cfg.get("y_unit") or "").strip()
                    _, _ylbl_u_b, _ylbl_uk_b = _parse_header_label_unit(str(work_cfg.get("y_label") or ""), allow_physical_suffix=True)
                    if _cfg_eu_s and _canonicalize_unit_key(_cfg_eu_s) != _hdr_uk_b:
                        raise ValueError(
                            f"band_structure config energy_unit ({_cfg_eu_s!r}) conflicts with source band column unit ({_hdr_u_b!r})."
                        )
                    if _cfg_yu_s and _canonicalize_unit_key(_cfg_yu_s) != _hdr_uk_b:
                        raise ValueError(
                            f"band_structure config y_unit ({_cfg_yu_s!r}) conflicts with source band column unit ({_hdr_u_b!r})."
                        )
                    if _ylbl_uk_b and _ylbl_uk_b != _hdr_uk_b:
                        raise ValueError(
                            f"band_structure config y_label ({work_cfg.get('y_label')!r}) embeds unit ({_ylbl_u_b!r}) "
                            f"which conflicts with source band column unit ({_hdr_u_b!r})."
                        )
                    if not _cfg_eu_s and not _cfg_yu_s:
                        work_cfg["energy_unit"] = _hdr_u_b
                        if work_cfg.get("y_unit") is not None and not _cfg_yu_s:
                            work_cfg.pop("y_unit", None)

        dos_blk = work_cfg.get("dos")
        if isinstance(dos_blk, dict) and dos_blk.get("input_file"):
            df_d = _load_plain_tabular_sheet_cached(
                dos_blk["input_file"],
                sheet=dos_blk.get("sheet", 0),
                header_row=dos_blk.get("header_row", 0),
            )
            loaded_tables[str(dos_blk["input_file"])] = df_d
            if dos_blk.get("energy_col") is not None:
                e_col_spec: Any = dos_blk["energy_col"]
            else:
                explicit_dos_cols: set[Any] = set()
                if isinstance(dos_blk.get("cols"), list):
                    for dc in dos_blk["cols"]:
                        try:
                            explicit_dos_cols.add(tc.resolve_column(df_d, dc))
                        except Exception:
                            pass
                if isinstance(dos_blk.get("series"), list):
                    for ds_k in dos_blk["series"]:
                        if isinstance(ds_k, dict):
                            cref_k = ds_k.get("col") if ds_k.get("col") is not None else (ds_k.get("y_col") if ds_k.get("y_col") is not None else ds_k.get("name"))
                            if cref_k is not None:
                                try:
                                    explicit_dos_cols.add(tc.resolve_column(df_d, cref_k))
                                except Exception:
                                    pass
                _norm_d_hdr = lambda col_v: chart_grammar.normalize_header_dashes(str(col_v).strip())
                d_col0 = df_d.columns[0]
                e_cands_d = [
                    c
                    for c in df_d.columns
                    if c not in explicit_dos_cols
                    and not _idx_col_hdr_re.match(_norm_d_hdr(c))
                    and _dos_e_col_hdr_re.match(_norm_d_hdr(c))
                ]
                e_like_bad_d = [
                    str(c)
                    for c in df_d.columns
                    if c not in explicit_dos_cols
                    and c not in e_cands_d
                    and not _idx_col_hdr_re.match(_norm_d_hdr(c))
                    and chart_grammar._DOS_ENERGY_LIKE_HDR_RE.match(_norm_d_hdr(c))
                ]
                if e_like_bad_d and len(e_cands_d) == 0:
                    raise ValueError(
                        f"band_structure dos table contains energy-like column(s) {e_like_bad_d} with unrecognized "
                        "or wrong-case unit suffix; use standard SI unit case (e.g. kJ, MJ, meV, MeV, eV) or "
                        "specify 'dos.energy_col' and 'dos.energy_unit' explicitly."
                    )
                if (
                    _idx_col_hdr_re.match(_norm_d_hdr(d_col0))
                    or d_col0 in explicit_dos_cols
                    or chart_grammar._DOS_VAL_COL_HDR_RE.match(_norm_d_hdr(d_col0))
                ):
                    if len(e_cands_d) == 1:
                        e_col_spec = e_cands_d[0]
                    else:
                        raise ValueError(
                            f"band_structure dos leading column '{d_col0}' is an index or DOS intensity column "
                            f"and no unique energy column could be inferred (candidates={e_cands_d}); specify 'dos.energy_col' explicitly."
                        )
                elif len(e_cands_d) == 1:
                    e_col_spec = e_cands_d[0]
                elif len(e_cands_d) > 1:
                    raise ValueError(
                        f"band_structure dos table has multiple candidate energy columns {e_cands_d}; specify 'dos.energy_col' explicitly."
                    )
                else:
                    e_col_spec = 0
            e_col_nm = tc.resolve_column(df_d, e_col_spec)
            e_col_str = str(e_col_nm).strip()
            e_col_norm = chart_grammar.normalize_header_dashes(e_col_str)
            _, _dos_hdr_u, _dos_hdr_uk = _parse_header_label_unit(e_col_str, allow_physical_suffix=True)
            if (
                _dos_hdr_u is None
                and not str(dos_blk.get("energy_unit") or "").strip()
                and chart_grammar._DOS_ENERGY_LIKE_HDR_RE.match(e_col_norm)
                and not _dos_e_col_hdr_re.match(e_col_norm)
            ):
                raise ValueError(
                    f"band_structure dos energy column '{e_col_nm}' has an unrecognized or wrong-case unit suffix; "
                    "use standard SI unit case (e.g. kJ, MJ, meV, MeV, eV) or specify 'dos.energy_unit' explicitly."
                )
            if _dos_hdr_u:
                _cfg_du_s = str(dos_blk.get("energy_unit") or "").strip()
                if not _cfg_du_s:
                    dos_blk["energy_unit"] = _dos_hdr_u
                elif _canonicalize_unit_key(_cfg_du_s) != _dos_hdr_uk:
                    raise ValueError(
                        f"band_structure dos.energy_unit ({_cfg_du_s!r}) conflicts with DOS energy column unit ({_dos_hdr_u!r})."
                    )
            if chart_grammar._FERMI_REL_HDR_RE.match(e_col_norm):
                _cfg_dref = str(dos_blk.get("energy_reference") or "").strip().lower()
                if not _cfg_dref:
                    dos_blk["energy_reference"] = "fermi_relative"
                elif _cfg_dref == "absolute":
                    raise ValueError(
                        f"band_structure dos.energy_reference='absolute' conflicts with Fermi-relative DOS energy "
                        f"header '{e_col_nm}'; set dos.energy_reference='fermi_relative' or use an absolute energy column."
                    )
            e_num = pd.to_numeric(df_d[e_col_nm], errors="coerce")
            if e_num.isna().any():
                bad_rows_e = [int(i) for i in e_num.index[e_num.isna()].tolist()[:5]]
                raise ValueError(
                    f"band_structure dos energy column '{e_col_nm}' contains non-numeric/missing rows {bad_rows_e}."
                )
            df_dv = df_d.reset_index(drop=True)
            file_dos_e = e_num.astype(float).to_numpy(dtype=float)
            if not bool(np.all(np.isfinite(file_dos_e))):
                raise ValueError(f"band_structure dos energy column '{e_col_nm}' contains non-finite values.")
            if dos_blk.get("energy") is None:
                dos_blk["energy"] = file_dos_e.tolist()
            else:
                inline_dos_e = np.asarray([float(v) for v in dos_blk["energy"]], dtype=float)
                de_span = float(np.max(file_dos_e) - np.min(file_dos_e)) if file_dos_e.size else 0.0
                de_tol = (1e-9 * de_span) if de_span > 0.0 else 0.0
                if (
                    len(inline_dos_e) != len(file_dos_e)
                    or not bool(np.all(np.isfinite(inline_dos_e)))
                    or (file_dos_e.size > 0 and float(np.max(np.abs(inline_dos_e - file_dos_e))) > de_tol)
                ):
                    raise ValueError(
                        "band_structure dos specifies both inline 'energy' and 'input_file' with mismatched energy grids."
                    )
            loaded_dos_col_names: List[str] = []
            if isinstance(dos_blk.get("series"), list) and dos_blk["series"]:
                for ds_it in dos_blk["series"]:
                    if isinstance(ds_it, dict) and ds_it.get("values") is None and ds_it.get("dos") is None:
                        col_ref = (
                            ds_it["col"]
                            if ds_it.get("col") is not None
                            else (ds_it["y_col"] if ds_it.get("y_col") is not None else ds_it.get("name"))
                        )
                        if col_ref is not None:
                            rc_d = tc.resolve_column(df_dv, col_ref)
                            loaded_dos_col_names.append(str(rc_d))
                            ds_it["values"] = pd.to_numeric(df_dv[rc_d], errors="coerce").astype(float).tolist()
            else:
                if dos_blk.get("cols") is not None:
                    d_cols = dos_blk["cols"]
                else:
                    rem_d = [c for c in df_dv.columns if c != e_col_nm]
                    bad_non_dos = [
                        str(c)
                        for c in rem_d
                        if _idx_col_hdr_re.match(chart_grammar.normalize_header_dashes(str(c).strip()))
                        or _k_col_hdr_re.match(chart_grammar.normalize_header_dashes(str(c).strip()))
                        or _dos_e_col_hdr_re.match(chart_grammar.normalize_header_dashes(str(c).strip()))
                        or chart_grammar._DOS_ENERGY_LIKE_HDR_RE.match(chart_grammar.normalize_header_dashes(str(c).strip()))
                    ]
                    if bad_non_dos:
                        raise ValueError(
                            f"band_structure dos table contains non-DOS index/coordinate column(s) {bad_non_dos} "
                            "while 'dos.cols'/'dos.series' was omitted; specify explicit 'dos.cols' or 'dos.series'."
                        )
                    d_cols = rem_d
                dos_blk["series"] = []
                for dc in d_cols:
                    rc_d_nm = str(tc.resolve_column(df_dv, dc))
                    loaded_dos_col_names.append(rc_d_nm)
                    dos_blk["series"].append(
                        {
                            "name": rc_d_nm,
                            "values": pd.to_numeric(df_dv[rc_d_nm], errors="coerce").astype(float).tolist(),
                        }
                    )
            if loaded_dos_col_names:
                _parsed_du = [_parse_header_label_unit(nm, allow_physical_suffix=True) for nm in loaded_dos_col_names]
                _raw_du = [p[1] for p in _parsed_du if p[1]]
                _keys_du = [p[2] for p in _parsed_du]
                _nonempty_du = {uk for uk in _keys_du if uk}
                if len(_nonempty_du) >= 2 or (bool(_nonempty_du) and ("" in _keys_du)):
                    raise ValueError(
                        f"band_structure dos series columns have mixed or incompatible physical units: {loaded_dos_col_names}."
                    )
                if len(_raw_du) == len(loaded_dos_col_names) and len(_nonempty_du) == 1:
                    _hdr_u_d = _raw_du[0]
                    _hdr_uk_d = next(iter(_nonempty_du))
                    _cfg_dxu_s = str(dos_blk.get("x_unit") or "").strip()
                    _, _dxlbl_u, _dxlbl_uk = _parse_header_label_unit(str(dos_blk.get("x_label") or ""), allow_physical_suffix=True)
                    if _cfg_dxu_s and _canonicalize_unit_key(_cfg_dxu_s) != _hdr_uk_d:
                        raise ValueError(
                            f"band_structure dos.x_unit ({_cfg_dxu_s!r}) conflicts with DOS series column unit ({_hdr_u_d!r})."
                        )
                    if _dxlbl_uk and _dxlbl_uk != _hdr_uk_d:
                        raise ValueError(
                            f"band_structure dos.x_label ({dos_blk.get('x_label')!r}) embeds unit ({_dxlbl_u!r}) "
                            f"which conflicts with DOS series column unit ({_hdr_u_d!r})."
                        )
                    if not _cfg_dxu_s:
                        dos_blk["x_unit"] = _hdr_u_d
        return work_cfg, loaded_tables, summary_tables, audit_notes

    # 9. stat_distribution
    if mode == "stat_distribution":
        inp = work_cfg.get("input_file")
        if inp:
            try:
                df_stat = _load_plain_tabular_sheet(
                    inp,
                    sheet=work_cfg.get("sheet", 0),
                    header_row=work_cfg.get("header_row", 0),
                )
                loaded_tables[str(inp)] = df_stat
                group_col = work_cfg.get("group_col")
                value_col = work_cfg.get("value_col")
                s_filt = work_cfg.get("sample_filter")
                lbl_map = work_cfg.get("label_map") or {}
                work_df_s = df_stat.copy()
                if isinstance(s_filt, dict):
                    for fk, fv in s_filt.items():
                        if fk in work_df_s.columns:
                            allowed_v = {str(x).strip() for x in (fv if isinstance(fv, (list, tuple, set)) else [fv])}
                            work_df_s = work_df_s.loc[work_df_s[fk].astype(str).str.strip().isin(allowed_v)].copy()
                extracted_series: List[Dict[str, Any]] = []
                if group_col and value_col and group_col in work_df_s.columns and value_col in work_df_s.columns:
                    if isinstance(s_filt, (list, tuple)):
                        allowed_g = [str(x).strip() for x in s_filt]
                        work_df_s = work_df_s.loc[work_df_s[group_col].astype(str).str.strip().isin(set(allowed_g))].copy()
                        order_lk = {k: idx_k for idx_k, k in enumerate(allowed_g)}
                        work_df_s["_rk_"] = work_df_s[group_col].astype(str).str.strip().map(lambda v: order_lk.get(v, 999))
                        work_df_s = work_df_s.sort_values("_rk_", kind="mergesort").drop(columns=["_rk_"])
                    for grp_name, grp_df in work_df_s.groupby(group_col, sort=False):
                        vals = pd.to_numeric(grp_df[value_col], errors="coerce").dropna().tolist()
                        g_raw = str(grp_name).strip()
                        g_clean = origin_theme.clean_semantic_sample_name(g_raw)
                        disp_nm = str(lbl_map.get(g_raw, lbl_map.get(g_clean, g_clean)))
                        if vals:
                            summary_tables[disp_nm] = pd.DataFrame({disp_nm: vals})
                            extracted_series.append({"name": disp_nm, "y": vals})
                else:
                    for col in work_df_s.columns:
                        vals = pd.to_numeric(work_df_s[col], errors="coerce").dropna().tolist()
                        if vals:
                            c_str = str(col).strip()
                            disp_nm = str(lbl_map.get(c_str, c_str))
                            summary_tables[disp_nm] = pd.DataFrame({disp_nm: vals})
                            extracted_series.append({"name": disp_nm, "y": vals})
                if not work_cfg.get("series") and extracted_series:
                    work_cfg["series"] = extracted_series
            except Exception as _e:
                audit_notes.append(f"stat_distribution load failed: {_e}")
        return work_cfg, loaded_tables, summary_tables, audit_notes

    # 10. matrix_heatmap
    if mode == "matrix_heatmap":
        if work_cfg.get("matrix_z") is None:
            try:
                load_fn = getattr(_get_electrochem_transforms(), "load_2d_field_matrix", None)
                if load_fn is not None:
                    m_res = load_fn(work_cfg)
                    _mx = m_res.get("matrix_x")
                    _my = m_res.get("matrix_y")
                    _mz = m_res.get("matrix_z")
                    _xl = m_res.get("x_labels")
                    _yl = m_res.get("y_labels")
                    work_cfg["matrix_x"] = _mx.tolist() if hasattr(_mx, "tolist") else list(_mx) if _mx is not None else None
                    work_cfg["matrix_y"] = _my.tolist() if hasattr(_my, "tolist") else list(_my) if _my is not None else None
                    work_cfg["matrix_z"] = _mz.tolist() if hasattr(_mz, "tolist") else (_mz if _mz is None else list(_mz))
                    if _xl is not None and not work_cfg.get("x_labels"):
                        work_cfg["x_labels"] = [str(v) for v in (_xl.tolist() if hasattr(_xl, "tolist") else list(_xl))]
                    if _yl is not None and not work_cfg.get("y_labels"):
                        work_cfg["y_labels"] = [str(v) for v in (_yl.tolist() if hasattr(_yl, "tolist") else list(_yl))]
                else:
                    inp = work_cfg.get("input_file")
                    if inp:
                        df_m = _load_plain_tabular_sheet(inp, sheet=work_cfg.get("sheet", 0))
                        loaded_tables[str(inp)] = df_m
                        z_arr = df_m.to_numpy(dtype=float)
                        work_cfg["matrix_z"] = z_arr.tolist()
                        work_cfg["matrix_x"] = list(range(1, z_arr.shape[1] + 1))
                        work_cfg["matrix_y"] = list(range(1, z_arr.shape[0] + 1))
                        if not work_cfg.get("x_labels"):
                            work_cfg["x_labels"] = [str(c) for c in df_m.columns]
                        if not work_cfg.get("y_labels"):
                            work_cfg["y_labels"] = [str(idx) for idx in df_m.index]
            except Exception as _e:
                audit_notes.append(f"matrix_heatmap load failed: {_e}")
        return work_cfg, loaded_tables, summary_tables, audit_notes

    # 11. Cross-science statistical, survival, optical, ternary, polar/radar, multi-track & vector modes
    if mode in (
        "stat_bar_dot_sig",
        "stat_violin_raincloud",
        "volcano_plot",
        "forest_ablation_plot",
        "free_energy_diagram",
        "kaplan_meier_plot",
        "roc_pr_curve",
        "nmr_spectrum",
        "broken_axis_plot",
        "dual_x_optical_spectrum",
        "ternary_diagram",
        "polar_radar_plot",
        "multi_track_profile",
        "vector_quiver_field",
    ):
        if mode == "broken_axis_plot" and str(work_cfg.get("mark", "")).lower() in (
            "bar_grouped_gradient",
            "bar_stacked",
            "bar_stacked_100pct",
        ):
            _apply_tabular_series_extraction(
                work_cfg,
                loaded_tables,
                summary_tables,
                summary_name="BrokenAxis_Table",
                force_100=(str(work_cfg.get("mark", "")).lower() == "bar_stacked_100pct"),
            )

        inp = work_cfg.get("input_file")
        df_cs = None
        if inp:
            inp_p = Path(inp)
            try:
                if inp_p.suffix.lower() in (".jdx", ".dx", ".jcamp", ".s1p", ".s2p", ".jsonl"):
                    sx_d, sy_d = _extract_1d_xy_from_file_item(work_cfg, work_cfg)
                    if not work_cfg.get("series"):
                        work_cfg["series"] = [{"name": work_cfg.get("sample_name", inp_p.stem), "x": sx_d, "y": sy_d}]
                else:
                    df_cs = _load_plain_tabular_sheet(
                        inp,
                        sheet=work_cfg.get("sheet", 0),
                        header_row=work_cfg.get("header_row", 0),
                    )
                    loaded_tables["main"] = df_cs
                    loaded_tables[str(inp)] = df_cs
            except Exception as _e:
                audit_notes.append(f"{mode} preload failed: {_e}")

        for s_it in work_cfg.get("series", work_cfg.get("curves", [])):
            if isinstance(s_it, dict) and s_it.get("file"):
                if mode == "ternary_diagram" and s_it.get("a") is None:
                    df_t = _load_plain_tabular_sheet(
                        s_it["file"],
                        sheet=s_it.get("sheet", work_cfg.get("sheet", 0)),
                        header_row=s_it.get("header_row", work_cfg.get("header_row", 0)),
                    )
                    ac = tc.resolve_column(df_t, s_it.get("a_col", work_cfg.get("a_col", 0)))
                    bc = tc.resolve_column(df_t, s_it.get("b_col", work_cfg.get("b_col", 1)))
                    cc = tc.resolve_column(df_t, s_it.get("c_col", work_cfg.get("c_col", 2)))
                    s_it["a"] = pd.to_numeric(df_t[ac], errors="coerce").dropna().tolist()
                    s_it["b"] = pd.to_numeric(df_t[bc], errors="coerce").dropna().tolist()
                    s_it["c"] = pd.to_numeric(df_t[cc], errors="coerce").dropna().tolist()
                elif mode == "polar_radar_plot" and s_it.get("theta") is None and s_it.get("y") is None:
                    tx, ry = _extract_1d_xy_from_file_item(s_it, work_cfg)
                    if str(work_cfg.get("subtype", "polar")).lower() == "radar":
                        s_it["y"] = ry
                    else:
                        s_it["theta"] = tx
                        s_it["r"] = ry
                elif s_it.get("y") is None:
                    sx_f, sy_f = _extract_1d_xy_from_file_item(s_it, work_cfg)
                    s_it["x"] = sx_f
                    s_it["y"] = sy_f

        for tr_it in work_cfg.get("tracks", []):
            if isinstance(tr_it, dict) and tr_it.get("file") and tr_it.get("x") is None:
                dx_f, xv_f = _extract_1d_xy_from_file_item(tr_it, work_cfg)
                if bool(tr_it.get("depth_in_col0", True)):
                    tr_it["depth"] = dx_f
                    tr_it["x"] = xv_f
                else:
                    tr_it["x"] = dx_f
                    tr_it["depth"] = xv_f

        if df_cs is not None and not df_cs.empty:
            cols_lower = {str(c).strip().lower(): c for c in df_cs.columns}
            if mode == "kaplan_meier_plot" and not work_cfg.get("groups") and not work_cfg.get("arms"):
                t_col = work_cfg.get("time_col") or next((cols_lower[k] for k in ("time", "os_months", "survival_time", "months", "days") if k in cols_lower), df_cs.columns[0])
                e_col = work_cfg.get("event_col") or next((cols_lower[k] for k in ("event", "status", "dead", "censored") if k in cols_lower), df_cs.columns[1])
                g_col = work_cfg.get("group_col") or next((cols_lower[k] for k in ("group", "arm", "cohort", "treatment") if k in cols_lower), None)
                if g_col and g_col in df_cs.columns:
                    work_cfg["groups"] = [
                        {
                            "name": str(gn).strip(),
                            "time": pd.to_numeric(gdf[t_col], errors="coerce").dropna().tolist(),
                            "event": pd.to_numeric(gdf[e_col], errors="coerce").dropna().astype(int).tolist(),
                        }
                        for gn, gdf in df_cs.groupby(g_col, sort=False)
                    ]
                else:
                    work_cfg["groups"] = [
                        {
                            "name": str(work_cfg.get("sample_name", "Cohort")),
                            "time": pd.to_numeric(df_cs[t_col], errors="coerce").dropna().tolist(),
                            "event": pd.to_numeric(df_cs[e_col], errors="coerce").dropna().astype(int).tolist(),
                        }
                    ]
            elif mode == "roc_pr_curve" and not work_cfg.get("models") and not work_cfg.get("series"):
                y_col = work_cfg.get("label_col") or next((cols_lower[k] for k in ("y_true", "label", "target", "outcome", "class") if k in cols_lower), df_cs.columns[0])
                s_cols = work_cfg.get("score_cols") or ([work_cfg["score_col"]] if work_cfg.get("score_col") else [c for c in df_cs.columns if c != y_col])
                yt_arr = pd.to_numeric(df_cs[y_col], errors="coerce")
                models_ext = []
                for sc_nm in s_cols:
                    if sc_nm in df_cs.columns:
                        ys_arr = pd.to_numeric(df_cs[sc_nm], errors="coerce")
                        m_ok = yt_arr.notna() & ys_arr.notna()
                        if m_ok.any():
                            models_ext.append({"name": str(sc_nm), "y_true": yt_arr[m_ok].astype(int).tolist(), "y_score": ys_arr[m_ok].astype(float).tolist()})
                if models_ext:
                    work_cfg["models"] = models_ext
            elif mode == "ternary_diagram" and not work_cfg.get("series"):
                ac = tc.resolve_column(df_cs, work_cfg.get("a_col", 0))
                bc = tc.resolve_column(df_cs, work_cfg.get("b_col", 1))
                cc = tc.resolve_column(df_cs, work_cfg.get("c_col", 2))
                g_col = work_cfg.get("group_col") or next((cols_lower[k] for k in ("group", "phase", "series", "class") if k in cols_lower and cols_lower[k] not in (ac, bc, cc)), None)
                if not work_cfg.get("component_labels"):
                    work_cfg["component_labels"] = [str(ac), str(bc), str(cc)]
                if g_col and g_col in df_cs.columns:
                    work_cfg["series"] = [
                        {
                            "name": str(gn).strip(),
                            "a": pd.to_numeric(gdf[ac], errors="coerce").dropna().tolist(),
                            "b": pd.to_numeric(gdf[bc], errors="coerce").dropna().tolist(),
                            "c": pd.to_numeric(gdf[cc], errors="coerce").dropna().tolist(),
                        }
                        for gn, gdf in df_cs.groupby(g_col, sort=False)
                    ]
                else:
                    work_cfg["series"] = [
                        {
                            "name": str(work_cfg.get("sample_name", "Compositions")),
                            "a": pd.to_numeric(df_cs[ac], errors="coerce").dropna().tolist(),
                            "b": pd.to_numeric(df_cs[bc], errors="coerce").dropna().tolist(),
                            "c": pd.to_numeric(df_cs[cc], errors="coerce").dropna().tolist(),
                        }
                    ]
            elif mode == "polar_radar_plot" and not work_cfg.get("series"):
                if str(work_cfg.get("subtype", "polar")).lower() == "radar":
                    cat_c = df_cs.columns[0]
                    work_cfg.setdefault("categories", [str(v) for v in df_cs[cat_c].tolist()])
                    work_cfg["series"] = [
                        {"name": str(c), "y": pd.to_numeric(df_cs[c], errors="coerce").dropna().tolist()}
                        for c in df_cs.columns[1:]
                    ]
                else:
                    th_c = df_cs.columns[0]
                    th_v = pd.to_numeric(df_cs[th_c], errors="coerce").dropna().tolist()
                    work_cfg["series"] = [
                        {"name": str(c), "theta": th_v, "r": pd.to_numeric(df_cs[c], errors="coerce").dropna().tolist()}
                        for c in df_cs.columns[1:]
                    ]
            elif mode == "multi_track_profile" and not work_cfg.get("tracks"):
                d_col = work_cfg.get("depth_col") or next((cols_lower[k] for k in ("depth", "depth_m", "age_ka", "elevation") if k in cols_lower), df_cs.columns[0])
                d_vals = pd.to_numeric(df_cs[d_col], errors="coerce")
                tracks_ext = []
                for c in df_cs.columns:
                    if c == d_col:
                        continue
                    xv_c = pd.to_numeric(df_cs[c], errors="coerce")
                    m_ok = d_vals.notna() & xv_c.notna()
                    if m_ok.any():
                        tracks_ext.append({"name": str(c), "x_label": str(c), "depth": d_vals[m_ok].tolist(), "x": xv_c[m_ok].tolist()})
                if tracks_ext:
                    work_cfg["tracks"] = tracks_ext
            elif mode == "vector_quiver_field" and work_cfg.get("x") is None:
                xc = tc.resolve_column(df_cs, work_cfg.get("x_col", cols_lower.get("x", 0)))
                yc = tc.resolve_column(df_cs, work_cfg.get("y_col", cols_lower.get("y", 1)))
                uc = tc.resolve_column(df_cs, work_cfg.get("u_col", cols_lower.get("u", 2)))
                vc = tc.resolve_column(df_cs, work_cfg.get("v_col", cols_lower.get("v", 3)))
                work_cfg["x"] = pd.to_numeric(df_cs[xc], errors="coerce").dropna().tolist()
                work_cfg["y"] = pd.to_numeric(df_cs[yc], errors="coerce").dropna().tolist()
                work_cfg["u"] = pd.to_numeric(df_cs[uc], errors="coerce").dropna().tolist()
                work_cfg["v"] = pd.to_numeric(df_cs[vc], errors="coerce").dropna().tolist()
            elif mode in ("nmr_spectrum", "broken_axis_plot", "dual_x_optical_spectrum") and not work_cfg.get("series"):
                xc = df_cs.columns[0]
                xv_base = pd.to_numeric(df_cs[xc], errors="coerce")
                work_cfg["series"] = [
                    {
                        "name": str(c),
                        "x": xv_base[xv_base.notna() & pd.to_numeric(df_cs[c], errors="coerce").notna()].tolist(),
                        "y": pd.to_numeric(df_cs[c], errors="coerce")[xv_base.notna() & pd.to_numeric(df_cs[c], errors="coerce").notna()].tolist(),
                    }
                    for c in df_cs.columns[1:]
                ]
        return work_cfg, loaded_tables, summary_tables, audit_notes

    return work_cfg, loaded_tables, summary_tables, audit_notes


native_workflows.register_preload_grammar_fn(_preload_grammar_config_data)


def _run_grammar_semantic_audits(
    work_cfg: Dict[str, Any],
    fig_spec: Any,
    layout_plan_obj: Any,
    findings: List[Dict[str, str]],
    audit_notes: Optional[List[str]] = None,
    *,
    swallow_exceptions: bool = False,
) -> None:
    """Run the zero-discipline config-typo/semantic/statistical/axis/layout auditors on a compiled `FigureSpec`."""
    for audit_attr in (
        "audit_grammar_config_key_typos",
        "validate_plot_data_contract",
        "audit_statistical_rigor",
        "audit_survival_and_roc",
        "audit_figure_axes",
        "audit_series_palette",
        "audit_figure_layout",
    ):
        stat_audit_fn = getattr(validator, audit_attr, None)
        if not callable(stat_audit_fn):
            continue
        try:
            if audit_attr == "validate_plot_data_contract":
                stat_findings = stat_audit_fn(work_cfg, fig_spec)
            elif audit_attr in ("audit_survival_and_roc", "audit_grammar_config_key_typos"):
                stat_findings = stat_audit_fn(work_cfg)
            elif audit_attr == "audit_figure_layout":
                if layout_plan_obj is None:
                    continue
                stat_findings = stat_audit_fn(fig_spec, layout_plan=layout_plan_obj)
            else:
                stat_findings = stat_audit_fn(fig_spec)
            if isinstance(stat_findings, dict):
                stat_findings = (
                    list(stat_findings.get("findings") or [])
                    + list(stat_findings.get("blocking_errors") or [])
                    + list(stat_findings.get("warnings") or [])
                )
            if isinstance(stat_findings, list):
                for sf in stat_findings:
                    if isinstance(sf, dict):
                        findings.append({str(k): str(v) for k, v in sf.items()})
                        if audit_notes is not None and (sf.get("message") or sf.get("detail")):
                            audit_notes.append(str(sf.get("message") or sf.get("detail")))
        except Exception:
            if not swallow_exceptions:
                raise


def _compile_grammar_spec_with_data_hint(
    work_cfg: Dict[str, Any],
    *,
    loaded_tables: Dict[str, Any],
    resolved_theme: Dict[str, Any],
) -> Any:
    """Compile grammar config, rewriting empty-`panels` failure when `data.file|input_file|path|csv` was used instead of `data.source`."""
    try:
        return chart_grammar.compile_config_to_figure_spec(
            work_cfg, loaded_tables=loaded_tables, resolved_theme=resolved_theme
        )
    except ValueError as exc:
        data_blk = work_cfg.get("data")
        if (
            isinstance(data_blk, dict)
            and not data_blk.get("source")
            and not work_cfg.get("panels")
            and "requires non-empty `panels` list" in str(exc)
        ):
            for bad_src_k in ("file", "input_file", "path", "csv"):
                if bad_src_k in data_blk:
                    raise ValueError(
                        f"ERR_CONFIG_VALIDATION: `data.{bad_src_k}` is not supported by the declarative `data` contract; "
                        "use `data.source` instead."
                    ) from exc
        raise


def _heal_budget(value):
    if type(value) is not int or value < 0:
        raise ValueError("auto_heal must be a non-negative integer")
    return value


def _apply_visual_patch(cfg, hint):
    """Single-source delegator to `validator.apply_extended_visual_patch` (no duplicate fallback copy)."""
    if not isinstance(hint, dict):
        return cfg, {}
    return validator.apply_extended_visual_patch(cfg, hint)


_VISUAL_PATCH_KEYS = (
    "legend_style",
    "x_axis.rotation",
    "x_axis.tick_policy.rotation",
    "y_headroom_pct",
    "marker_every",
    "line_only",
    "style_overrides.typography.tick_label_pt",
    "style_overrides.typography.legend_pt",
    "style_overrides.typography.callout_pt",
    "style_overrides.series_palette",
    "layout.gap_mm",
    "layout.margins_mm",
    "export.crop",
)


def _visual_critic_receipt(status: str, elapsed_s: float, *, error_code: Optional[str] = None) -> Dict[str, Any]:
    receipt: Dict[str, Any] = {
        "status": status,
        "elapsed_s": round(max(0.0, float(elapsed_s)), 3),
    }
    if error_code:
        receipt["error_code"] = str(error_code)
    return receipt


def _redact_visual_critic_text(value: Any, *, extra_secrets: Sequence[str] = ()) -> str:
    text = str(value or "")
    ext_redact = getattr(validator, "redact_vlm_text", None)
    if callable(ext_redact):
        text = str(ext_redact(text))
    for secret in (str(os.environ.get("ORIGINSCI_CRITIC_API_KEY") or ""), *(str(s or "") for s in extra_secrets)):
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"(?i)Bearer\s+[A-Za-z0-9._\-]+", "Bearer [REDACTED]", text)
    return text


def _materialize_critic_preview_jpeg(audit: Mapping[str, Any], dest_dir: Path, tag: str) -> Tuple[Optional[str], Dict[str, Any]]:
    """Compress the best raster from a draft audit into a <=960 px, <=180 KB JPEG."""
    from PIL import Image

    src_path: Optional[Path] = None
    files_map = audit.get("files") if isinstance(audit, Mapping) else None
    if isinstance(files_map, Mapping):
        for fp in files_map:
            p = Path(str(fp))
            if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".tif", ".tiff") and p.is_file():
                src_path = p
                if p.suffix.lower() in (".jpg", ".jpeg") and "preview" in p.name.lower():
                    break
    if src_path is None:
        return None, {}
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_p = dest_dir / f"critic_{tag}.jpg"
    with Image.open(io.BytesIO(src_path.read_bytes())) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        if max(w, h) > 960:
            scale = 960.0 / float(max(w, h))
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
            rgb = rgb.resize((max(16, int(round(w * scale))), max(16, int(round(h * scale)))), resample)
        quality = 80
        while quality >= 40:
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
            if len(data) <= 180 * 1024 or quality == 40:
                out_p.write_bytes(data)
                return str(out_p), {"width_px": rgb.size[0], "height_px": rgb.size[1], "size_bytes": len(data)}
            quality -= 15
    return None, {}


def _call_visual_critic(
    spec: Optional[str],
    *,
    preview_jpg_path: Optional[str],
    preview_metadata: Optional[Mapping[str, Any]] = None,
    visual_report: Mapping[str, Any],
    mode: str,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Call an explicitly opted-in local or OpenAI-compatible visual critic.

    The adapter receives only a compact report and compressed preview JPEG. Credentials are
    read from the process environment and are never included in receipts or errors.
    """
    raw = str(spec or os.environ.get("ORIGINSCI_VISUAL_CRITIC") or "").strip()
    if not raw:
        return {}, _visual_critic_receipt("skipped", 0.0, error_code="disabled")
    t0 = time.perf_counter()
    in_mcp = os.environ.get("ORIGINSCI_MCP_CALL") == "1" or os.environ.get("ORIGINSCI_MCP_WORKER_CHILD") == "1"
    meta_clean = dict(preview_metadata or {})
    if preview_jpg_path and not meta_clean and Path(preview_jpg_path).is_file():
        meta_clean = {"size_bytes": Path(preview_jpg_path).stat().st_size}
    allowed_keys_v = getattr(validator, "VISUAL_PATCH_ALLOWED_KEYS", None)
    context = {
        "preview_jpg_path": str(preview_jpg_path or ""),
        "preview_metadata": meta_clean,
        "visual_report": dict(visual_report or {}),
        "allowed_patch_keys": list(allowed_keys_v) if allowed_keys_v else list(_VISUAL_PATCH_KEYS),
        "mode": str(mode or ""),
    }
    resolve_vlm_fn = getattr(validator, "resolve_vlm_critic_config", None)
    resolved_vlm: Optional[Dict[str, Any]] = None
    if callable(resolve_vlm_fn):
        try:
            cand_vlm = resolve_vlm_fn(raw)
            if isinstance(cand_vlm, dict):
                resolved_vlm = cand_vlm
        except Exception:
            resolved_vlm = None

    def _run_http_vlm(base_url: str, model: str, api_key: str, timeout_s: float) -> str:
        remote_context = {k: v for k, v in context.items() if k != "preview_jpg_path"}
        content_parts: List[Dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    "Return strict JSON {\"verdict\":\"pass\"|\"revise\",\"summary\":\"...\",\"patch\":{...}} "
                    "using only allowed_patch_keys. Context: "
                    + json.dumps(remote_context, ensure_ascii=False)
                ),
            }
        ]
        if preview_jpg_path and Path(preview_jpg_path).is_file():
            b64 = base64.b64encode(Path(preview_jpg_path).read_bytes()).decode("ascii")
            content_parts.append(
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
            )
        body = json.dumps(
            {"model": model, "messages": [{"role": "user", "content": content_parts}]},
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            base_url.rstrip("/") + "/chat/completions",
            data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if int(getattr(resp, "status", 200)) != 200:
                raise RuntimeError(f"http_{int(resp.status)}")
            outer = json.loads(resp.read().decode("utf-8"))
        content = (((outer.get("choices") or [{}])[0].get("message") or {}).get("content") or "") if isinstance(outer, dict) else ""
        return str(content).strip()

    try:
        if raw.startswith("cmd:") or (resolved_vlm is not None and resolved_vlm.get("kind") == "cmd"):
            if in_mcp or (resolved_vlm is not None and resolved_vlm.get("mcp_forbidden")):
                return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="mcp_cmd_forbidden")
            command = (
                str(resolved_vlm.get("command") or "").strip()
                if (resolved_vlm is not None and resolved_vlm.get("command"))
                else raw[4:].strip()
            )
            if not command:
                raise ValueError("ERR_VISUAL_CRITIC_SPEC")
            argv = shlex.split(command, posix=(os.name != "nt"))
            if not argv:
                raise ValueError("ERR_VISUAL_CRITIC_SPEC")
            cmd_timeout = max(
                1.0,
                float((resolved_vlm or {}).get("timeout_s") or os.environ.get("ORIGINSCI_VISUAL_CRITIC_TIMEOUT_S", "30") or "30"),
            )
            proc = subprocess.run(
                argv,
                input=(json.dumps(context, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=cmd_timeout,
                shell=False,
                check=False,
            )
            if proc.returncode != 0:
                return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="process_failed")
            raw_out = proc.stdout.decode("utf-8", errors="strict").strip()
        elif resolved_vlm is not None:
            if not resolved_vlm.get("enabled"):
                return {}, _visual_critic_receipt("skipped", 0.0, error_code="disabled")
            if not resolved_vlm.get("ready"):
                reason_s = str(resolved_vlm.get("reason") or "").lower()
                if resolved_vlm.get("missing_env") or "missing" in reason_s or "config" in reason_s:
                    err_c = "config_missing"
                elif "unsupported" in reason_s or "unknown" in reason_s:
                    err_c = "unsupported_spec"
                else:
                    err_c = reason_s or "config_missing"
                return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code=err_c)
            base_url = str(resolved_vlm.get("base_url") or "").strip()
            model = str(resolved_vlm.get("model") or "").strip()
            key_env_name = str(resolved_vlm.get("api_key_env") or "ORIGINSCI_CRITIC_API_KEY").strip()
            api_key = str(os.environ.get(key_env_name) or "").strip()
            if not base_url or not model or not api_key:
                return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="config_missing")
            timeout_s = max(
                1.0,
                float(resolved_vlm.get("timeout_s") or os.environ.get("ORIGINSCI_VISUAL_CRITIC_TIMEOUT_S", "30") or "30"),
            )
            try:
                raw_out = _run_http_vlm(base_url, model, api_key, timeout_s)
            except RuntimeError as http_exc:
                if str(http_exc).startswith("http_"):
                    return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code=str(http_exc))
                raise
        elif raw == "openai_compat":
            base_url = str(os.environ.get("ORIGINSCI_CRITIC_BASE_URL") or "").strip()
            model = str(os.environ.get("ORIGINSCI_CRITIC_MODEL") or "").strip()
            api_key = str(os.environ.get("ORIGINSCI_CRITIC_API_KEY") or "").strip()
            if not base_url or not model or not api_key:
                return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="config_missing")
            timeout_s = max(1.0, float(os.environ.get("ORIGINSCI_VISUAL_CRITIC_TIMEOUT_S", "30") or "30"))
            try:
                raw_out = _run_http_vlm(base_url, model, api_key, timeout_s)
            except RuntimeError as http_exc:
                if str(http_exc).startswith("http_"):
                    return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code=str(http_exc))
                raise
        else:
            return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="unsupported_spec")
        result = json.loads(raw_out)
        if not isinstance(result, dict) or result.get("verdict") not in ("pass", "revise") or not isinstance(result.get("summary", ""), str) or not isinstance(result.get("patch", {}), dict):
            return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="invalid_json")
        return result, _visual_critic_receipt("ok", time.perf_counter() - t0)
    except subprocess.TimeoutExpired:
        return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="timeout")
    except (urllib.error.URLError, TimeoutError):
        return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="network_error")
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, OSError):
        return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="invalid_response")


def _choose_visual_config(cfg, budget, draft, *, visual_critic: Optional[str] = None):
    """Compare only visual evidence. A candidate with a broken render cannot win."""
    history = []
    if not budget:
        return cfg, history

    def metrics(audit):
        codes = [f["code"] for f in validator.visual_defects(audit)]
        errors = sum(c.startswith("ERR_") for c in codes)
        return {"errors": errors, "warnings": len(codes)-errors, "score": audit["visual_report"]["score"],
                "codes": codes}

    def rank(m):
        return m["errors"], m["warnings"], -m["score"]

    audit = draft(cfg)
    rejected_attempts: set[tuple[str, str]] = set()
    cand_builder_fn = getattr(validator, "build_auto_heal_candidates", None)
    for iteration in range(1, budget + 1):
        before = metrics(audit)
        if not before["codes"] or any(f["code"] not in before["codes"] for f in audit["blocking_errors"]):
            break
        raw_candidates: List[Tuple[str, Any]] = []
        if callable(cand_builder_fn):
            for c_item in (cand_builder_fn(cfg, audit) or []):
                if isinstance(c_item, dict):
                    c_code = str(c_item.get("code") or c_item.get("trigger") or "").strip()
                    c_patch = c_item.get("patch") if "patch" in c_item else c_item.get("config_patch_hint")
                    raw_candidates.append((c_code, c_patch))
        for hint in audit.get("aesthetics_hints", []):
            if isinstance(hint, dict):
                raw_candidates.append((str(hint.get("code") or "").strip(), hint.get("config_patch_hint")))

        chosen_key = None
        chosen_code = ""
        trial: Any = cfg
        patch: Dict[str, Any] = {}
        for h_code, h_patch in raw_candidates:
            if h_code not in before["codes"]:
                continue
            if h_code == "WARN_DATA_COMPRESSED":
                continue
            cand_trial, cand_patch = _apply_visual_patch(cfg, h_patch)
            if not cand_patch or cand_trial == cfg:
                continue
            attempt_key = (h_code, json.dumps(cand_patch, sort_keys=True))
            if attempt_key in rejected_attempts:
                continue
            chosen_key = attempt_key
            chosen_code = h_code
            trial, patch = cand_trial, cand_patch
            break
        if chosen_key is None:
            break
        entry = {"round": iteration, "trigger": chosen_code, "patch": patch, "before": before, "accepted": False}
        history.append(entry)
        try:
            candidate = draft(trial)
        except ValueError as exc:
            entry["rejected_reason"] = str(exc)[:240]
            rejected_attempts.add(chosen_key)
            continue
        after = entry["after"] = metrics(candidate)
        if (rank(after) >= rank(before) or not candidate.get("passed_file_integrity", True)
                or any(f["code"] not in after["codes"] for f in candidate["blocking_errors"])):
            rejected_attempts.add(chosen_key)
            continue
        entry["accepted"] = True
        rejected_attempts.clear()
        cfg, audit = trial, candidate
    critic_spec = str(visual_critic or os.environ.get("ORIGINSCI_VISUAL_CRITIC") or "").strip()
    if critic_spec and budget and len(history) < budget:
        # Critic gets at most one turn inside the auto-heal budget after deterministic checks.
        current_audit = audit
        preview_path = current_audit.get("_critic_preview_jpg")
        preview_meta = current_audit.get("_critic_preview_meta") or {}
        if not preview_path:
            for fp in current_audit.get("files") or {}:
                if str(fp).lower().endswith((".jpg", ".jpeg", ".png")) and Path(str(fp)).is_file():
                    preview_path = str(fp)
                    break
        advice, receipt = _call_visual_critic(
            critic_spec,
            preview_jpg_path=preview_path,
            preview_metadata=preview_meta,
            visual_report=current_audit.get("visual_report") or {},
            mode=str(cfg.get("mode") or ""),
        )
        critic_entry: Dict[str, Any] = {"kind": "visual_critic", "receipt": receipt, "accepted": False}
        if advice:
            critic_entry["verdict"] = advice.get("verdict")
            critic_entry["summary"] = _redact_visual_critic_text(advice.get("summary", ""))[:500]
        if advice.get("verdict") == "revise":
            trial, patch = _apply_visual_patch(cfg, advice.get("patch"))
            if patch and trial != cfg:
                critic_entry["patch"] = patch
                try:
                    candidate = draft(trial)
                    before = metrics(current_audit)
                    after = metrics(candidate)
                    critic_entry["before"] = before
                    critic_entry["after"] = after
                    non_regressing = rank(after) <= rank(before)
                    if (
                        non_regressing
                        and candidate.get("passed_file_integrity", True)
                        and not any(f["code"].startswith("ERR_") for f in candidate.get("blocking_errors", []))
                    ):
                        cfg, audit = trial, candidate
                        critic_entry["accepted"] = True
                except Exception:
                    critic_entry["rejected_reason"] = "draft_failed"
        history.append(critic_entry)
    return cfg, history


def _run_grammar_mode(cfg, out_dir, raw_out_dir, skip_origin, findings, *, origin_extension=None, auto_heal=2, visual_critic=None):
    budget = 0 if origin_extension is not None else _heal_budget(auto_heal)
    if skip_origin and budget:
        try:
            _get_plotter()
        except ImportError:
            budget = 0  # Final pass records the existing matplotlib-unavailable warning.
    # Read inputs once. Every draft and the final pass start from the same hydrated rows.
    hydrated, tables, summaries, notes = _preload_grammar_config_data(cfg, findings)
    session = origin_builder.shared_origin_session() if budget and not skip_origin else nullcontext()
    critic_active = bool(str(visual_critic or os.environ.get("ORIGINSCI_VISUAL_CRITIC") or "").strip())
    critic_tmp_ctx = tempfile.TemporaryDirectory(prefix="originsci_critic_") if (budget and critic_active) else nullcontext()
    draft_counter = {"n": 0}

    with session, critic_tmp_ctx as critic_dir:
        inplace_cache: Dict[str, Any] = {"candidate": None, "render_res": None}
        allow_inplace = bool(budget and not skip_origin and not critic_active and origin_extension is None)

        def draft(candidate):
            draft_counter["n"] += 1
            with tempfile.TemporaryDirectory(prefix="originsci_qa_") as tmp:
                aud = _render_grammar_pass(
                    candidate, Path(tmp), raw_out_dir, skip_origin, [], draft=True,
                    loaded_tables=tables, summary_tables=summaries, audit_notes=[],
                    inplace_out_dir=(out_dir if allow_inplace else None),
                    inplace_cache=(inplace_cache if allow_inplace else None),
                )
                if critic_dir is not None and isinstance(aud, dict):
                    try:
                        p_jpg, p_meta = _materialize_critic_preview_jpeg(aud, Path(critic_dir), str(draft_counter["n"]))
                        if p_jpg:
                            aud["_critic_preview_jpg"] = p_jpg
                            aud["_critic_preview_meta"] = p_meta
                    except Exception:
                        pass
                return aud

        best, history = _choose_visual_config(hydrated, budget, draft, visual_critic=visual_critic)
        repro = cfg
        for entry in history:
            if entry["accepted"]:
                repro, _ = _apply_visual_patch(repro, entry["patch"])
        critic_entries = [h for h in history if h.get("kind") == "visual_critic"]
        critic_receipt = critic_entries[-1].get("receipt") if critic_entries else None
        pre_res = inplace_cache["render_res"] if (inplace_cache["render_res"] is not None and inplace_cache["candidate"] == best) else None
        result = _render_grammar_pass(
            best, out_dir, raw_out_dir, skip_origin, findings,
            loaded_tables=tables, summary_tables=summaries, audit_notes=notes,
            origin_extension=origin_extension, history=history, repro=repro,
            visual_critic_receipt=critic_receipt,
            pre_rendered_res=pre_res,
        )
    if budget and not skip_origin:
        result["origin_session_stats"] = origin_builder.get_shared_origin_session_stats()
        uff_after_shared = origin_compat.get_last_uff_guard_report()
        if uff_after_shared is not None:
            result["uff_hygiene_guard"] = uff_after_shared
        if isinstance(result.get("origin_compat"), dict):
            if uff_after_shared is not None:
                result["origin_compat"]["uff_hygiene_guard"] = uff_after_shared
            oc_warns = list(result["origin_compat"].get("warnings") or [])
            for _pw in origin_compat.get_session_compat_warnings():
                if _pw not in oc_warns:
                    oc_warns.append(_pw)
            result["origin_compat"]["warnings"] = oc_warns
            oc_diags = list(result["origin_compat"].get("diagnostics") or [])
            for _pd in origin_compat.get_session_diagnostics():
                if _pd not in oc_diags:
                    oc_diags.append(_pd)
            result["origin_compat"]["diagnostics"] = oc_diags
    return result


def _render_grammar_pass(
    cfg: Dict[str, Any],
    out_dir: Path,
    raw_out_dir: Path,
    skip_origin: bool,
    findings: List[Dict[str, str]],
    *,
    origin_extension: Optional[Dict[str, Any]] = None,
    loaded_tables: Dict[str, Any],
    summary_tables: Dict[str, Any],
    audit_notes: List[str],
    draft: bool = False,
    history: Optional[List[Dict[str, Any]]] = None,
    repro: Optional[Dict[str, Any]] = None,
    visual_critic_receipt: Optional[Dict[str, Any]] = None,
    inplace_out_dir: Optional[Path] = None,
    inplace_cache: Optional[Dict[str, Any]] = None,
    pre_rendered_res: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Execute declarative Chart Grammar modes end-to-end via OriginPro native rendering + Source Data export."""
    style_g, _, exp_spec, ps_norm = origin_theme.resolve_style_bundle(
        cfg, base_dir=cfg.get("_config_dir"), validate_overrides=True
    )
    js_name = style_g.get("journal_spec") or cfg.get("journal_spec") or (ps_norm.get("journal_spec") if ps_norm else None)
    origin_builder.set_active_style(style_g)

    work_cfg = copy.deepcopy(cfg)
    if ps_norm is not None:
        work_cfg["paper_style"] = ps_norm
    if js_name and not work_cfg.get("journal_spec"):
        work_cfg["journal_spec"] = js_name
    fig_spec = _compile_grammar_spec_with_data_hint(
        work_cfg, loaded_tables=loaded_tables, resolved_theme=style_g
    )

    fig_spec.build_opju = bool(exp_spec["build_opju"])
    fig_spec.meta["export_spec"] = exp_spec
    fig_spec.meta["export_pdf"] = bool(exp_spec["export_pdf"])
    for adv in exp_spec.get("advisories") or []:
        findings.append({"level": "INFO_EXPORT_SPEC", "region": "Export_Spec", "detail": str(adv)})
        audit_notes.append(str(adv))
    if cfg.get("locale"):
        fig_spec.meta["locale"] = str(cfg["locale"])
    if js_name:
        fig_spec.meta["journal_spec"] = str(js_name)
    if ps_norm is not None:
        fig_spec.meta["paper_id"] = str(ps_norm["paper_id"])

    layout_plan_obj = (
        chart_grammar.solve_figure_layout_inches(fig_spec, origin_builder.get_active_spec())
        if fig_spec.layout is not None
        else None
    )
    if draft:
        draft_exp = origin_builder.draft_export_options(exp_spec)
        if not skip_origin and inplace_out_dir is not None and inplace_cache is not None:
            import inspect as _insp

            render_fn = origin_renderer.render_figure_spec_origin
            try:
                supports_draft_gate = "draft_gate" in _insp.signature(render_fn).parameters
            except (TypeError, ValueError):
                supports_draft_gate = False
            if supports_draft_gate:
                stem_i = origin_renderer._sanitize_file_stem(fig_spec.title, default=f"SciOrigin_{fig_spec.mode}")
                opju_target_i = Path(inplace_out_dir) / f"{stem_i}.opju"

                def _audit_and_decide(draft_files: List[str], draft_snapshot: Dict[str, Any]):
                    aud_d = validator.audit_rendered_deliverables(
                        draft_files,
                        fig_spec=fig_spec,
                        export_spec=draft_exp,
                        opju_snapshot=draft_snapshot,
                        layout_plan=layout_plan_obj,
                        offline_mode=False,
                    )
                    v_defects = validator.visual_defects(aud_d)
                    is_clean = (len(v_defects) == 0 and not (aud_d.get("blocking_errors") or []))
                    return aud_d, is_clean

                gated_res = render_fn(
                    fig_spec,
                    out_dir=inplace_out_dir,
                    out_opju=opju_target_i,
                    export_images=True,
                    draft_gate={
                        "draft_dir": out_dir,
                        "draft_export_spec": draft_exp,
                        "audit_and_decide": _audit_and_decide,
                    },
                )
                if isinstance(gated_res, dict) and gated_res.get("finalized_in_place"):
                    inplace_cache["candidate"] = cfg
                    inplace_cache["render_res"] = gated_res
                if isinstance(gated_res, dict) and isinstance(gated_res.get("draft_audit"), dict):
                    return gated_res["draft_audit"]

        fig_spec.build_opju = False
        fig_spec.meta.update(export_spec=draft_exp, export_pdf=False)
        snapshot = {}
        if skip_origin:
            files = _get_plotter().render_figure_spec_offline_preview(
                fig_spec, out_dir, export_spec=draft_exp, layout_plan=layout_plan_obj,
                style=style_g, qa_snapshot=snapshot, draft=True)
        else:
            result = origin_renderer.render_figure_spec_origin(fig_spec, out_dir=out_dir)
            snapshot = result["opju_snapshot"]
            files = result["all_exported_files"]
        return validator.audit_rendered_deliverables(
            files, fig_spec=fig_spec, export_spec=draft_exp, opju_snapshot=snapshot,
            layout_plan=layout_plan_obj, offline_mode=skip_origin)

    _run_grammar_semantic_audits(
        work_cfg, fig_spec, layout_plan_obj, findings, audit_notes=audit_notes, swallow_exceptions=True
    )

    stem = origin_renderer._sanitize_file_stem(fig_spec.title, default=f"SciOrigin_{fig_spec.mode}")
    xlsx_path = excel_exporter.export_multi_chart_workbook(
        fig_spec,
        raw_out_dir / f"Source_Data_{stem}.xlsx",
        summary_tables=summary_tables or None,
        audit_notes=audit_notes or None,
        locale=cfg.get("locale"),
    )
    expected_files: List[str] = [xlsx_path]

    origin_compat_info: Optional[Dict[str, Any]] = None
    rendered_audit: Optional[Dict[str, Any]] = None
    offline_preview_audit: Optional[Dict[str, Any]] = None
    repro_config_path: Optional[str] = None
    ext_receipt: Optional[Dict[str, Any]] = None
    if not skip_origin:
        opju_target = out_dir / f"{stem}.opju"
        if pre_rendered_res is not None:
            render_res = pre_rendered_res
        else:
            render_kw: Dict[str, Any] = {
                "out_dir": out_dir,
                "out_opju": opju_target,
                "export_images": True,
            }
            if origin_extension is not None:
                render_kw["origin_extension"] = origin_extension
            render_res = origin_renderer.render_figure_spec_origin(
                fig_spec,
                **render_kw,
            )
        opju_path = render_res["opju"]
        if opju_path:
            expected_files.append(opju_path)
        expected_files.extend(render_res["all_exported_files"])
        figures_payload: Any = (
            {"primary": render_res["primary_figures"], "panels": render_res["panel_figures"]}
            if render_res["panel_figures"]
            else render_res["primary_figures"]
        )
        origin_compat_info = render_res.get("origin_compat")
        if isinstance(origin_compat_info, dict):
            for cw in origin_compat_info.get("warnings") or []:
                cw_str = str(cw).strip()
                if cw_str:
                    findings.append({"level": "INFO_ORIGIN_COMPAT", "region": "Origin_Compat", "detail": cw_str})
                    audit_notes.append(cw_str)
        ext_receipt = render_res.get("origin_extension")
        audit_deliv_fn = getattr(validator, "audit_rendered_deliverables", None)
        if callable(audit_deliv_fn):
            deliv_files = list(render_res.get("all_exported_files") or [])
            if opju_path:
                deliv_files.append(opju_path)
            try:
                rendered_audit = audit_deliv_fn(
                    deliv_files,
                    fig_spec=fig_spec,
                    export_spec=exp_spec,
                    opju_snapshot=render_res.get("opju_snapshot"),
                    layout_plan=layout_plan_obj,
                )
            except Exception as aud_exc:
                aud_err = {
                    "level": "ERROR_RENDER_AUDIT",
                    "code": "ERR_RENDER_AUDIT_EXCEPTION",
                    "region": "Rendered_Audit",
                    "detail": str(aud_exc),
                }
                findings.append(aud_err)
                rendered_audit = {
                    "status": "error",
                    "passed": False,
                    "passed_file_integrity": False,
                    "blocking_errors": [aud_err],
                    "findings": [aud_err],
                }
        do_origin_flag = bool(opju_path is not None)
        exec_mode_str = "origin_native"
    else:
        opju_path = None
        do_origin_flag = False
        exec_mode_str = "offline_preview"
        repro_cfg = _build_portable_repro_config(repro or cfg, out_dir)
        repro_p = out_dir / f"{stem}_repro_config.json"
        repro_p.write_text(json.dumps(repro_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        repro_config_path = str(repro_p)
        expected_files.append(repro_config_path)

        try:
            pl_mod = _get_plotter()
            preview_snapshot = {}
            preview_figs = pl_mod.render_figure_spec_offline_preview(
                fig_spec,
                out_dir,
                stem=stem,
                export_spec=exp_spec,
                layout_plan=layout_plan_obj,
                style=style_g, qa_snapshot=preview_snapshot,
            )
            figures_payload = preview_figs
            preview_files = [p for p in preview_figs.values() if p]
            expected_files.extend(preview_files)
            audit_deliv_fn = getattr(validator, "audit_rendered_deliverables", None)
            if callable(audit_deliv_fn) and preview_files:
                offline_exp = {
                    "dpi": max(150, min(300, int(round(float(exp_spec.get("dpi") or 300))))),
                    "crop": "tight",
                }
                offline_preview_audit = audit_deliv_fn(
                    preview_files,
                    fig_spec=fig_spec,
                    export_spec=offline_exp,
                    opju_snapshot=preview_snapshot,
                    layout_plan=layout_plan_obj,
                    offline_mode=True,
                )
            rendered_audit = _skipped_rendered_audit(
                reason="offline_preview",
                offline_preview=offline_preview_audit,
            )
        except ImportError as exc_mpl:
            figures_payload = {}
            msg_mpl = f"Offline preview rendering skipped because matplotlib is unavailable ({exc_mpl}); exported Source Data and repro_config.json."
            findings.append({"level": "WARN_MATPLOTLIB_UNAVAILABLE", "region": "Offline_Preview", "detail": msg_mpl})
            audit_notes.append(msg_mpl)
            rendered_audit = _skipped_rendered_audit(reason="matplotlib_unavailable")

    payload: Dict[str, Any] = {
        "status": "success",
        "execution_mode": exec_mode_str,
        "mode": fig_spec.mode,
        "subtype": fig_spec.subtype,
        "style_preset": fig_spec.style_preset,
        "title": fig_spec.title,
        "xlsx": xlsx_path,
        "opju": opju_path,
        "figures": figures_payload,
        "metrics": fig_spec.summary_metrics,
        "export_spec": exp_spec,
    }
    payload["auto_heal_history"] = history or []
    if visual_critic_receipt is not None:
        payload["visual_critic_receipt"] = visual_critic_receipt
    if repro_config_path is not None:
        payload["repro_config"] = repro_config_path
    if offline_preview_audit is not None:
        payload["offline_preview_audit"] = offline_preview_audit
    if ps_norm is not None:
        payload["paper_id"] = ps_norm["paper_id"]
    if fig_spec.layout is not None:
        payload["layout"] = fig_spec.layout.to_dict()
        if "layout_plan" in fig_spec.meta:
            payload["layout_plan"] = fig_spec.meta["layout_plan"]
    if origin_compat_info is not None:
        payload["origin_compat"] = origin_compat_info
        if origin_compat_info.get("uff_hygiene_guard") is not None:
            payload["uff_hygiene_guard"] = origin_compat_info["uff_hygiene_guard"]
    if skip_origin:
        payload["preview_fidelity"] = "approximate_offline"
    return _finalize_audit(
        out_dir,
        payload,
        expected_files,
        findings,
        do_origin=do_origin_flag,
        fail_on_semantic_errors=True,
        rendered_audit=rendered_audit,
        origin_extension_receipt=ext_receipt,
        native_origin_used=(not skip_origin),
    )


_NATIVE_RENDER_PATH_MODES = ("render_template", "update_existing", "compose_figure")


def _read_verified_json_file(cfg_p: Path, *, expected_sha256: Optional[str] = None, label: str = "config") -> Any:
    """Read a JSON file via a single `O_NOFOLLOW` descriptor, verify regular file & optional SHA-256 before parsing."""
    import hashlib
    import hmac
    import stat

    if not cfg_p.exists():
        raise FileNotFoundError(f"{label} file not found: {cfg_p}")
    open_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(cfg_p), open_flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"ERR_CONFIG_TAMPERED: {label} '{cfg_p.name}' must be a regular file.")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw_bytes = fh.read()
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
    if expected_sha256 is not None:
        exp_clean = str(expected_sha256).strip().lower()
        actual_sha = hashlib.sha256(raw_bytes).hexdigest().lower()
        if not exp_clean or not hmac.compare_digest(actual_sha, exp_clean):
            raise ValueError(
                f"ERR_CONFIG_TAMPERED: {label} '{cfg_p.name}' failed SHA-256 verification before consumption."
            )
    return json.loads(raw_bytes.decode("utf-8-sig"))


def _verify_staged_json_digests(cfg: Dict[str, Any]) -> None:
    """Single-open SHA-256 verification & in-memory binding for MCP-staged secondary JSONs (zero second disk open)."""
    staged_map = cfg.get("_mcp_staged_sha256s")
    if not isinstance(staged_map, dict) or not staged_map:
        return
    verified_cache: Dict[str, Any] = {}
    for raw_p, exp_sha in staged_map.items():
        if not isinstance(raw_p, str) or not raw_p.strip() or not isinstance(exp_sha, str) or not exp_sha.strip():
            raise ValueError("ERR_CONFIG_TAMPERED: malformed _mcp_staged_sha256s entry.")
        p_res = Path(raw_p).resolve()
        parsed = _read_verified_json_file(p_res, expected_sha256=exp_sha, label="staged JSON")
        verified_cache[os.path.normcase(str(p_res))] = parsed
    cfg["_mcp_verified_json_cache"] = verified_cache

    def _bind_verified_style_refs(node: Any, depth: int = 0) -> Any:
        if depth > 8:
            return node
        if isinstance(node, dict):
            for sk in ("style_preset", "paper_style", "theme", "base_theme", "preset_file"):
                sv = node.get(sk)
                if isinstance(sv, str) and sv.strip():
                    k_norm = os.path.normcase(str(Path(sv.strip()).resolve()))
                    if k_norm in verified_cache and isinstance(verified_cache[k_norm], dict):
                        node[sk] = _bind_verified_style_refs(copy.deepcopy(verified_cache[k_norm]), depth + 1)
                elif isinstance(sv, dict):
                    _bind_verified_style_refs(sv, depth + 1)
            tf_v = node.get("theme_file")
            if isinstance(tf_v, str) and tf_v.strip():
                tf_norm = os.path.normcase(str(Path(tf_v.strip()).resolve()))
                if tf_norm in verified_cache and isinstance(verified_cache[tf_norm], dict):
                    node.setdefault("style_preset", _bind_verified_style_refs(copy.deepcopy(verified_cache[tf_norm]), depth + 1))
                    node.pop("theme_file", None)
            for mk in ("panels", "layers", "subplots", "insets"):
                mv = node.get(mk)
                if isinstance(mv, list):
                    for item in mv:
                        _bind_verified_style_refs(item, depth + 1)
        return node

    for v_cached in list(verified_cache.values()):
        if isinstance(v_cached, dict):
            _bind_verified_style_refs(v_cached, 0)
    _bind_verified_style_refs(cfg, 0)


def _load_preflight_config(
    cfg_p: Path,
    *,
    journal_spec: Optional[str] = None,
    paper_style: Optional[str | Path | Dict[str, Any]] = None,
    expected_sha256: Optional[str] = None,
    preloaded_cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], str, Path]:
    """Shared side-effect-free config gate for `run` and `validate`: root type, mode inference/support, output_dir.

    Raises before any directory is created so an invalid config never leaves an empty `output_dir` behind.
    """
    if preloaded_cfg is not None:
        cfg = copy.deepcopy(preloaded_cfg)
    else:
        cfg = _read_verified_json_file(cfg_p, expected_sha256=expected_sha256, label="config")
    if not isinstance(cfg, dict):
        raise ValueError(f"ERR_CONFIG_ROOT_TYPE: Root JSON value must be an object, got {type(cfg).__name__}.")
    _verify_staged_json_digests(cfg)
    if "auto_heal" in cfg:
        _heal_budget(cfg["auto_heal"])
    cfg["_config_dir"] = str(cfg_p.parent)
    # Hydrate `.json` `data_file` (top-level & panel-level, purely from verified cache under MCP) BEFORE mode inference
    # so `validate_plot_config`, `render_plot`, `render_batch`, and direct CLI share 100% identical semantics.
    chart_grammar.hydrate_cfg_from_data_file(cfg)
    if paper_style is not None:
        if isinstance(paper_style, dict):
            cfg["paper_style"] = copy.deepcopy(paper_style)
        else:
            ps_tok = str(paper_style).strip()
            if ps_tok:
                ps_cand = Path(ps_tok)
                cfg["paper_style"] = str(ps_cand.resolve()) if ps_cand.exists() else ps_tok
    if journal_spec is not None and journal_spec != "":
        cfg["journal_spec"] = journal_spec if isinstance(journal_spec, str) else str(journal_spec)
    if not cfg.get("mode"):
        rp_hint = str(cfg.get("render_path") or "").strip().lower()
        if rp_hint in _NATIVE_RENDER_PATH_MODES:
            cfg["mode"] = rp_hint
        elif isinstance(cfg.get("data"), dict) or cfg.get("panels"):
            cfg["mode"] = "chart_grammar"
    if not cfg.get("mode"):
        raise ValueError("ERR_CONFIG_VALIDATION: Missing required 'mode' (or declarative 'data'/'panels').")
    mode = str(cfg["mode"]).strip()
    if not (
        mode in _NATIVE_RENDER_PATH_MODES
        or chart_grammar.resolve_grammar_mode_alias(mode) is not None
        or mode in domain_workflows.DOMAIN_TEMPLATES
    ):
        raise ValueError(f"Unsupported pipeline mode: {mode}. Supported: {list(CANONICAL_ALL_MODES)}")

    raw_od = cfg.get("output_dir")
    if not isinstance(raw_od, str) or not raw_od.strip():
        if mode == "compose_figure":
            raise ValueError("ERR_COMPOSE_CONFIG: compose_figure requires non-empty 'output_dir'.")
        raise ValueError("ERR_CONFIG_OUTPUT_DIR: task_config.json requires a non-empty string 'output_dir'.")
    out_abs = origin_builder.assert_no_symlink_lineage(raw_od, base_dir=cfg_p.parent, label="output_dir")
    out_dir = out_abs.resolve()
    return cfg, mode, out_dir


_VALID_REFERENCE_IMAGE_EXTS = frozenset({".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp", ".webp"})
_ALLOWED_DELIVERY_KEYS = frozenset({"stage", "overwrite", "batch_id"})


def _validate_delivery_and_reference_cfg(
    cfg: Mapping[str, Any],
    base_dir: Path,
    *,
    cli_stage: bool = False,
    cli_overwrite: bool = False,
    cli_batch_id: Optional[str] = None,
) -> Tuple[bool, bool, Optional[str]]:
    """
    Canonical validator for top-level `delivery`, `reference_image`, and `export` (`trim_pad_px`)
    shared identically across `validate` and `run`.
    """
    raw_del = cfg.get("delivery")
    if raw_del is not None:
        if not isinstance(raw_del, dict):
            raise ValueError(f"ERR_CONFIG_VALIDATION: 'delivery' must be an object/dict, got {type(raw_del).__name__}.")
        unknown_del = sorted(set(raw_del.keys()) - _ALLOWED_DELIVERY_KEYS)
        if unknown_del:
            raise ValueError(
                f"ERR_CONFIG_VALIDATION: Unknown key(s) in 'delivery': {unknown_del} (allowed: {sorted(_ALLOWED_DELIVERY_KEYS)})."
            )
        cfg_stage = (
            tc.require_strict_bool(raw_del, "stage", default=False, label="delivery.stage")
            if "stage" in raw_del
            else False
        )
        cfg_overwrite = (
            tc.require_strict_bool(raw_del, "overwrite", default=False, label="delivery.overwrite")
            if "overwrite" in raw_del
            else False
        )
        raw_cfg_bid = raw_del.get("batch_id")
        if raw_cfg_bid is not None:
            origin_builder.validate_safe_batch_id(raw_cfg_bid)
    else:
        cfg_stage = False
        cfg_overwrite = False
        raw_cfg_bid = None

    eff_stage = bool(cli_stage) or bool(cfg_stage)
    eff_overwrite = bool(cli_overwrite) or bool(cfg_overwrite)
    if eff_stage and eff_overwrite:
        raise ValueError("ERR_CONFIG_VALIDATION: Pass either --stage (delivery.stage) or --overwrite (delivery.overwrite), not both.")

    eff_batch_id: Optional[str] = None
    if cli_batch_id is not None:
        eff_batch_id = origin_builder.validate_safe_batch_id(cli_batch_id)
    elif raw_cfg_bid is not None:
        eff_batch_id = origin_builder.validate_safe_batch_id(raw_cfg_bid)

    raw_ref = cfg.get("reference_image")
    if raw_ref is not None:
        if not isinstance(raw_ref, str) or not raw_ref.strip():
            raise ValueError("ERR_CONFIG_VALIDATION: 'reference_image' must be a non-empty file path string.")
        ref_p = tc.resolve_asset_path(raw_ref, base_dir)
        if not ref_p.is_file():
            raise FileNotFoundError(f"ERR_FILE_NOT_FOUND: reference_image does not exist: {ref_p}")
        if ref_p.suffix.lower() not in _VALID_REFERENCE_IMAGE_EXTS:
            raise ValueError(
                f"ERR_CONFIG_VALIDATION: reference_image '{ref_p.name}' must be a raster image ({sorted(_VALID_REFERENCE_IMAGE_EXTS)})."
            )

    # Always validate export_spec (`trim_pad_px` range and `crop=='page'` mutual exclusion)
    origin_theme.resolve_export_spec(dict(cfg))
    return eff_stage, eff_overwrite, eff_batch_id


def _assert_source_outside_target_ledgers(
    src_p: Path,
    target_out_dir: Path,
    *,
    src_label: str,
) -> None:
    """Reject source assets residing inside `<target_out_dir>/_staging` or `<target_out_dir>/_backups` (`ERR_SOURCE_ALIAS`)."""
    tgt_res = target_out_dir.resolve()
    cand_paths = [Path(os.path.abspath(str(src_p)))]
    if src_p.exists():
        cand_paths.append(src_p.resolve())
    for ledger_sub in ("_staging", "_backups"):
        led_dir = tgt_res / ledger_sub
        led_res = led_dir.resolve() if led_dir.exists() else Path(os.path.abspath(str(led_dir)))
        led_nc = os.path.normcase(str(led_res)).rstrip("\\/")
        led_prefix = led_nc + os.sep
        for cp in cand_paths:
            cp_nc = os.path.normcase(str(cp)).rstrip("\\/")
            if cp_nc == led_nc or cp_nc.startswith(led_prefix):
                raise ValueError(
                    f"ERR_SOURCE_ALIAS: {src_label} '{src_p}' resides inside managed delivery ledger directory "
                    f"('{ledger_sub}') under '{target_out_dir}'; move the source asset outside '_staging'/'_backups'."
                )


def _check_native_source_alias_against_target(
    cfg: Mapping[str, Any],
    mode: str,
    *,
    base_dir: Path,
    target_out_dir: Path,
) -> None:
    """Enforce `ERR_SOURCE_ALIAS` / `ERR_COMPOSE_SOURCE_ALIAS` against final `target_out_dir` (and `_staging`/`_backups`) before execution."""
    if mode == "render_template":
        tpl_raw = cfg.get("template")
        raw_tpl_p = tpl_raw.get("path") if isinstance(tpl_raw, dict) else None
        if isinstance(raw_tpl_p, str) and raw_tpl_p.strip():
            tpl_p = tc.resolve_asset_path(raw_tpl_p, base_dir)
            if tpl_p is not None:
                _assert_source_outside_target_ledgers(tpl_p, target_out_dir, src_label="template.path")
    elif mode == "update_existing":
        raw_src = cfg.get("source_opju")
        if isinstance(raw_src, str) and raw_src.strip():
            src_p = tc.resolve_asset_path(raw_src, base_dir)
            if src_p is not None and not src_p.exists() and Path(raw_src.strip()).parent == Path("."):
                src_p = (
                    origin_compat.resolve_local_origin_asset(
                        raw_src.strip(), base_dir=base_dir, expected_exts=(".opju", ".opj")
                    )
                    or src_p
                )
            if src_p is not None:
                _assert_source_outside_target_ledgers(src_p, target_out_dir, src_label="source_opju")
            if src_p is not None and src_p.exists() and src_p.suffix.lower() in (".opju", ".opj"):
                raw_out_name = cfg.get("output_opju_name")
                if raw_out_name is not None and str(raw_out_name).strip():
                    out_name = Path(str(raw_out_name).strip().replace("\\", "/")).name
                    if Path(out_name).suffix.lower() not in (".opju", ".opj"):
                        out_name = f"{out_name}{src_p.suffix}"
                else:
                    out_name = f"{src_p.stem}_updated{src_p.suffix}"
                src_resolved = src_p.resolve()
                working_p = (target_out_dir / out_name).resolve()
                src_norm_ci = os.path.normcase(str(src_resolved))
                for cand_p in (working_p, working_p.with_suffix(".opju"), working_p.with_suffix(".opj")):
                    if (
                        cand_p == src_resolved
                        or os.path.normcase(str(cand_p)) == src_norm_ci
                        or (cand_p.exists() and os.path.samefile(src_resolved, cand_p))
                    ):
                        raise ValueError(
                            f"ERR_SOURCE_ALIAS: Working copy {working_p} (or its .opj/.opju sibling redirect {cand_p}) "
                            f"aliases source_opju {src_p}; choose a distinct output_dir or output_opju_name."
                        )
    elif mode == "compose_figure":
        raw_panels = cfg.get("panels")
        if isinstance(raw_panels, list):
            norm_title = str(cfg.get("title") or "ComposeFig").strip() or "ComposeFig"
            file_stem = origin_renderer._sanitize_file_stem(norm_title, default="ComposeFig")
            raw_out_name = cfg.get("output_opju_name")
            if raw_out_name is not None and str(raw_out_name).strip():
                out_name = Path(str(raw_out_name).strip().replace("\\", "/")).name
                if Path(out_name).suffix.lower() not in (".opju", ".opj"):
                    out_name = f"{out_name}.opju"
            else:
                out_name = f"{file_stem}.opju"
            out_opju_p = (target_out_dir / out_name).resolve()
            out_candidates: List[Path] = [
                out_opju_p,
                out_opju_p.with_suffix(".opju"),
                out_opju_p.with_suffix(".opj"),
                (target_out_dir / f"{file_stem}.tif").resolve(),
                (target_out_dir / f"{file_stem}.tiff").resolve(),
                (target_out_dir / f"{file_stem}.png").resolve(),
                (target_out_dir / f"{file_stem}.pdf").resolve(),
                (target_out_dir / "_qa_previews" / f"{file_stem}_preview.jpg").resolve(),
            ]
            for p_raw in raw_panels:
                if not isinstance(p_raw, dict):
                    continue
                for src_kind, raw_val in (
                    ("source_opju", p_raw.get("source_opju")),
                    ("source_image", p_raw.get("source_image")),
                    ("image_path", p_raw.get("image_path")),
                ):
                    if isinstance(raw_val, str) and raw_val.strip():
                        src_p = tc.resolve_asset_path(raw_val, base_dir)
                        if src_p is not None:
                            _assert_source_outside_target_ledgers(src_p, target_out_dir, src_label=src_kind)
                        if src_p is not None and src_p.exists() and src_p.is_file():
                            src_res = src_p.resolve()
                            src_ci = os.path.normcase(str(src_res))
                            for cand in out_candidates:
                                if (
                                    cand == src_res
                                    or os.path.normcase(str(cand)) == src_ci
                                    or (cand.exists() and os.path.samefile(src_res, cand))
                                ):
                                    raise ValueError(
                                        f"ERR_COMPOSE_SOURCE_ALIAS: Composed output artifact {cand} aliases {src_kind} {src_p}; "
                                        f"choose a distinct output_dir, title, or output_opju_name."
                                    )


def _collect_protected_source_paths(
    cfg: Mapping[str, Any],
    mode: str,
    *,
    base_dir: Path,
) -> List[str]:
    """Collect canonical resolved paths of immutable input `.opju`/`.opj`/panel assets for `stage_manifest.json`."""
    found: List[str] = []
    seen_ci: set[str] = set()

    def _record(p_cand: Optional[Path]) -> None:
        if p_cand is None or not p_cand.exists() or not p_cand.is_file():
            return
        res_s = str(p_cand.resolve())
        k_ci = os.path.normcase(res_s)
        if k_ci not in seen_ci:
            seen_ci.add(k_ci)
            found.append(res_s)

    if mode == "update_existing":
        raw_src = cfg.get("source_opju")
        if isinstance(raw_src, str) and raw_src.strip():
            src_p = tc.resolve_asset_path(raw_src, base_dir)
            if src_p is not None and not src_p.exists() and Path(raw_src.strip()).parent == Path("."):
                src_p = (
                    origin_compat.resolve_local_origin_asset(
                        raw_src.strip(), base_dir=base_dir, expected_exts=(".opju", ".opj")
                    )
                    or src_p
                )
            _record(src_p)
    elif mode == "compose_figure":
        raw_panels = cfg.get("panels")
        if isinstance(raw_panels, list):
            for p_raw in raw_panels:
                if not isinstance(p_raw, dict):
                    continue
                for key_nm in ("source_opju", "source_image", "image_path"):
                    raw_val = p_raw.get(key_nm)
                    if isinstance(raw_val, str) and raw_val.strip():
                        _record(tc.resolve_asset_path(raw_val, base_dir))
    return found


def _resolve_batch_configs(configs: Optional[List[str]], manifest: Optional[str | Path]) -> Tuple[List[Path], Optional[Path]]:
    if bool(configs) == bool(manifest):
        raise ValueError("run-batch requires config paths or --manifest, but not both")
    base_dir = Path.cwd()
    manifest_path: Optional[Path] = None
    if manifest:
        manifest_path = Path(manifest).resolve()
        obj = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        base_dir = manifest_path.parent
        if isinstance(obj, list):
            raw_items: List[Any] = obj
        elif isinstance(obj, dict) and isinstance(obj.get("configs"), list):
            raw_items = obj["configs"]
        elif isinstance(obj, dict) and isinstance(obj.get("figures"), list):
            raw_items = [item.get("source") for item in obj["figures"] if isinstance(item, dict)]
        else:
            raise ValueError("ERR_BATCH_MANIFEST: expected a list, {'configs': [...]}, or paper_manifest.json {'figures': [...]}")
    else:
        raw_items = list(configs or [])
    paths: List[Path] = []
    for item in raw_items:
        if isinstance(item, dict):
            item = item.get("config") or item.get("source") or item.get("path")
        if not isinstance(item, str) or not item.strip():
            raise ValueError("ERR_BATCH_MANIFEST: every config entry must be a non-empty path")
        p = Path(item.strip())
        resolved_p = (base_dir / p if not p.is_absolute() else p).resolve()
        if resolved_p.suffix.lower() != ".json":
            raise ValueError(f"ERR_BATCH_NON_CONFIG: run-batch expects .json task configs, got {resolved_p.name!r}")
        paths.append(resolved_p)
    if not paths:
        raise ValueError("ERR_BATCH_EMPTY: no configs supplied")
    return paths, manifest_path


def _cleanup_delivery_process_artifacts(target_out_dir: Path) -> List[str]:
    """Remove transient QA/audit process files from a clean delivery directory without touching final figures or backups."""
    removed: List[str] = []
    qa_dir = target_out_dir / "_qa_previews"
    if qa_dir.is_dir() and not qa_dir.is_symlink():
        shutil.rmtree(qa_dir, ignore_errors=True)
        if not qa_dir.exists():
            removed.append(str(qa_dir))
    for fn in ("quality_audit.json",):
        fp = target_out_dir / fn
        if fp.is_file() and not fp.is_symlink():
            try:
                fp.unlink()
                removed.append(str(fp))
            except OSError:
                pass
    for fp in sorted(target_out_dir.glob("*_repro_config.json")):
        if fp.is_file() and not fp.is_symlink():
            try:
                fp.unlink()
                removed.append(str(fp))
            except OSError:
                pass
    return removed


def cmd_run_batch(
    configs: Optional[List[str]] = None,
    *,
    manifest: Optional[str | Path] = None,
    skip_origin: bool = False,
    journal_spec: Optional[str] = None,
    paper_style: Optional[str] = None,
    auto_heal: Optional[int] = None,
    visual_critic: Optional[str] = None,
    stage: bool = False,
    batch_id: Optional[str] = None,
    continue_on_error: bool = False,
    clean_delivery: bool = False,
    expected_sha256_map: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    paths, manifest_path = _resolve_batch_configs(configs, manifest)
    started = time.perf_counter()
    items: List[Dict[str, Any]] = []
    succeeded = failed = 0
    norm_sha_map: Dict[str, str] = {}
    if isinstance(expected_sha256_map, dict):
        for k_p, v_h in expected_sha256_map.items():
            if isinstance(k_p, str) and isinstance(v_h, str):
                norm_sha_map[os.path.normcase(str(Path(k_p).resolve()))] = v_h.strip().lower()
    session_ctx = origin_builder.shared_origin_session(strict_isolation=True) if not skip_origin else nullcontext()
    with session_ctx:
        for cfg_path in paths:
            t0 = time.perf_counter()
            origin_builder.set_active_style(None)
            try:
                exp_h_cur = norm_sha_map.get(os.path.normcase(str(Path(cfg_path).resolve()))) if norm_sha_map else None
                if expected_sha256_map is not None and not exp_h_cur:
                    raise ValueError(f"ERR_CONFIG_TAMPERED: missing expected SHA-256 for batch config '{cfg_path}'.")
                result = cmd_run_config(
                    cfg_path,
                    skip_origin=skip_origin,
                    journal_spec=journal_spec,
                    paper_style=paper_style,
                    auto_heal=auto_heal,
                    visual_critic=visual_critic,
                    stage=stage,
                    batch_id=batch_id,
                    clean_delivery=clean_delivery,
                    expected_config_sha256=exp_h_cur,
                )
                if not isinstance(result, dict):
                    result = {"status": "error", "error_code": "ERR_BATCH_BAD_RESULT"}
            except Exception as exc:
                result = _format_cli_exception(exc, cmd="run-batch", config_path=cfg_path)
            ok = str(result.get("status") or "").lower() == "success"
            succeeded += int(ok)
            failed += int(not ok)
            item: Dict[str, Any] = {
                "config": str(cfg_path),
                "status": result.get("status", "error"),
                "elapsed_s": round(time.perf_counter() - t0, 3),
                "execution_mode": result.get("execution_mode"),
                "opju": result.get("opju"),
                "figures": result.get("figures"),
                "visual_report": result.get("visual_report"),
                "visual_critic_receipt": result.get("visual_critic_receipt"),
            }
            if not ok:
                item["error_code"] = result.get("error_code")
                item["detail"] = result.get("detail") or result.get("message")
            items.append(item)
            if not ok and not continue_on_error:
                break
    stats = origin_builder.get_shared_origin_session_stats() if not skip_origin else {
        "active": False, "healthy": True, "strict_isolation": False, "cold_starts": 0, "reuses": 0, "recoveries": 0,
    }
    return {
        "status": "success" if failed == 0 and len(items) == len(paths) else "error",
        "execution_mode": "origin_native" if not skip_origin else "offline_preview",
        "total": len(paths),
        "succeeded": succeeded,
        "failed": failed + max(0, len(paths) - len(items)),
        "items": items,
        "elapsed_s": round(time.perf_counter() - started, 3),
        "manifest": str(manifest_path) if manifest_path else None,
        "origin_session_stats": stats,
        "uff_hygiene_guard": (origin_compat.get_last_uff_guard_report() if not skip_origin else None),
        **({"preview_fidelity": "approximate_offline"} if skip_origin else {}),
    }


def cmd_run_config(
    config_path: str | Path,
    skip_origin: bool = False,
    journal_spec: Optional[str | None] = None,
    paper_style: Optional[str | Path | Dict[str, Any]] = None,
    *,
    allow_origin_extension: bool = False,
    auto_heal: Optional[int] = None,
    visual_critic: Optional[str] = None,
    stage: bool = False,
    overwrite: bool = False,
    batch_id: Optional[str] = None,
    clean_delivery: bool = False,
    expected_config_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    if auto_heal is not None:
        _heal_budget(auto_heal)
    cfg_p = Path(config_path).resolve()
    cfg, mode, target_out_dir = _load_preflight_config(
        cfg_p,
        journal_spec=journal_spec,
        paper_style=paper_style,
        expected_sha256=expected_config_sha256,
    )

    eff_stage, eff_overwrite, eff_batch_id = _validate_delivery_and_reference_cfg(
        cfg,
        cfg_p.parent,
        cli_stage=stage,
        cli_overwrite=overwrite,
        cli_batch_id=batch_id,
    )
    _check_native_source_alias_against_target(cfg, mode, base_dir=cfg_p.parent, target_out_dir=target_out_dir)
    protected_sources = _collect_protected_source_paths(cfg, mode, base_dir=cfg_p.parent)

    with origin_project_io.delivery_dir_lock(target_out_dir):
        findings: List[Dict[str, str]] = []
        eff_bid_used: Optional[str] = None
        sandbox_dir: Optional[Path] = None
        work_stage_dir: Optional[Path] = None
        final_stage_dir: Optional[Path] = None
        prior_stage_state: Optional[Dict[str, Any]] = None

        if eff_stage:
            eff_bid_used, work_stage_dir, final_stage_dir, prior_stage_state = (
                origin_project_io.prepare_staging_transaction_workspace(target_out_dir, batch_id=eff_batch_id)
            )
            out_dir = work_stage_dir
            cfg["output_dir"] = str(out_dir)
            if isinstance(cfg.get("writeback"), dict) and cfg["writeback"].get("enabled") is True:
                cfg["writeback"] = {**cfg["writeback"], "enabled": False}
            pre_run_sigs: Dict[str, Tuple[int, int]] = {}
        else:
            guard_res = origin_builder.evaluate_delivery_target_guard(cfg, mode, target_out_dir, config_path=cfg_p)
            if guard_res.get("sibling_warning"):
                findings.append(guard_res["sibling_warning"])
            if (not eff_overwrite) and guard_res.get("blocked"):
                return {
                    "status": "error",
                    "execution_mode": "error",
                    "native_origin_executed": False,
                    "mode": mode,
                    "title": str(cfg.get("title") or f"SciOrigin_{mode}"),
                    "error_code": str(guard_res.get("error_code") or "ERR_TARGET_EXISTS_PROTECTED"),
                    "detail": str(guard_res.get("detail") or ""),
                    "protected_files": list(guard_res.get("protected_files") or []),
                    "opju": None,
                    "figures": {},
                }
            if eff_overwrite and eff_batch_id is not None:
                bk_cand = target_out_dir / "_backups" / eff_batch_id
                if bk_cand.exists():
                    raise ValueError(
                        f"ERR_BATCH_ALREADY_EXISTS: Backup batch '{eff_batch_id}' already exists at '{bk_cand}'; "
                        "specify a new `--batch-id` so prior backups are preserved."
                    )
            sandbox_dir = origin_project_io.create_delivery_sandbox_dir(target_out_dir)
            out_dir = sandbox_dir
            cfg["output_dir"] = str(out_dir)
            pre_run_sigs = {}

        run_res: Optional[Dict[str, Any]] = None
        try:
            ext_plan: Optional[Dict[str, Any]] = None
            if cfg.get("origin_extension") is not None:
                wb_raw = cfg.get("writeback")
                wb_enabled = (
                    tc.require_strict_bool(wb_raw, "enabled", default=False, label="writeback.enabled")
                    if isinstance(wb_raw, dict)
                    else False
                )
                src_opju_hint: Optional[Path] = None
                if isinstance(cfg.get("source_opju"), str) and cfg["source_opju"].strip():
                    src_opju_hint = tc.resolve_asset_path(cfg["source_opju"], cfg_p.parent)
                try:
                    ext_plan = parse_and_prepare_origin_extension(
                        cfg["origin_extension"],
                        mode=mode,
                        base_dir=cfg_p.parent,
                        allow_origin_extension=allow_origin_extension,
                        skip_origin=skip_origin,
                        writeback_enabled=wb_enabled,
                        source_opju=src_opju_hint,
                    )
                except OriginExtensionError as exc:
                    findings.append(
                        {
                            "level": "ERROR_ORIGIN_EXTENSION",
                            "code": exc.code,
                            "region": "Origin_Extension",
                            "detail": exc.detail,
                        }
                    )
                    err_payload: Dict[str, Any] = {
                        "status": "error",
                        "mode": mode,
                        "title": str(cfg.get("title") or f"SciOrigin_{mode}"),
                        "error_code": exc.code,
                        "detail": exc.detail,
                        "opju": None,
                        "figures": {},
                    }
                    run_res = _finalize_audit(
                        out_dir,
                        err_payload,
                        [],
                        findings,
                        do_origin=False,
                        fail_on_semantic_errors=True,
                        rendered_audit=_skipped_rendered_audit(),
                        origin_extension_receipt=exc.receipt,
                    )
                    if sandbox_dir is not None:
                        origin_project_io.sync_non_success_sandbox_audit_to_target(
                            sandbox_dir=sandbox_dir,
                            target_out_dir=target_out_dir,
                            run_payload=run_res,
                            overwrite=eff_overwrite,
                        )
                    elif work_stage_dir is not None and final_stage_dir is not None:
                        origin_project_io.rewrite_sandbox_paths_in_payload(
                            run_res, sandbox_dir=work_stage_dir, target_out_dir=final_stage_dir
                        )
                    return run_res

            # 0. Native Origin template/project/layout workflows (0/6 discipline imports)
            if mode == "render_template":
                run_res = native_workflows.run_render_template_mode(
                    cfg, out_dir, skip_origin=skip_origin, findings=findings, origin_extension=ext_plan
                )
            elif mode == "update_existing":
                run_res = native_workflows.run_update_existing_mode(
                    cfg,
                    out_dir,
                    skip_origin=skip_origin,
                    findings=findings,
                    origin_extension=ext_plan,
                    defer_writeback_to_commit=(not eff_stage),
                )
            elif mode == "compose_figure":
                run_res = native_workflows.run_compose_figure_mode(
                    cfg, out_dir, skip_origin=skip_origin, findings=findings, preload_grammar_fn=_preload_grammar_config_data
                )
            else:
                raw_out_dir = out_dir / "原始数据"
                raw_out_dir.mkdir(parents=True, exist_ok=True)

                # 1. Declarative Chart Grammar modes & subtype/shorthand aliases (27 canonical + 39 aliases)
                if chart_grammar.resolve_grammar_mode_alias(mode) is not None:
                    run_res = _run_grammar_mode(
                        cfg, out_dir, raw_out_dir, skip_origin=skip_origin, findings=findings, origin_extension=ext_plan,
                        auto_heal=_heal_budget(cfg.get("auto_heal", 2) if auto_heal is None else auto_heal),
                        visual_critic=visual_critic or cfg.get("visual_critic"),
                    )
                # 2. Procedural domain characterization modes (including waterfall adaptive default_step = 1.24)
                elif mode in domain_workflows.DOMAIN_TEMPLATES:
                    _resolve_config_relative_paths_in_place(cfg, cfg_p.parent, findings)
                    run_res = domain_workflows.run_domain_mode(
                        cfg, mode, out_dir, raw_out_dir, skip_origin=skip_origin, findings=findings
                    )
                else:
                    raise ValueError(f"Unsupported pipeline mode: {mode}. Supported: {list(CANONICAL_ALL_MODES)}")

            if isinstance(run_res, dict):
                run_ok = str(run_res.get("status") or "").strip().lower() == "success"
                if eff_stage and work_stage_dir is not None and final_stage_dir is not None and eff_bid_used is not None:
                    if run_ok:
                        origin_builder.sync_emitted_deliverable_hashes(work_stage_dir, pre_run_sigs, run_res)
                        diff_1to1 = origin_builder.build_run_1to1_visual_diff(
                            cfg,
                            run_res,
                            exec_out_dir=work_stage_dir,
                            target_out_dir=target_out_dir,
                            base_dir=cfg_p.parent,
                            skip_origin=skip_origin,
                        )
                        if diff_1to1 is not None:
                            run_res["visual_diff_1to1"] = diff_1to1
                        run_res["staging"] = origin_project_io.commit_staged_batch_workspace(
                            target_out_dir=target_out_dir,
                            work_stage_dir=work_stage_dir,
                            final_stage_dir=final_stage_dir,
                            batch_id=eff_bid_used,
                            run_payload=run_res,
                            prior_state=prior_stage_state,
                            protected_source_paths=protected_sources,
                        )
                    elif (not final_stage_dir.exists()) and bool(
                        origin_project_io._collect_run_deliverable_relpaths(work_stage_dir)
                    ):
                        run_res["staging"] = origin_project_io.commit_staged_batch_workspace(
                            target_out_dir=target_out_dir,
                            work_stage_dir=work_stage_dir,
                            final_stage_dir=final_stage_dir,
                            batch_id=eff_bid_used,
                            run_payload=run_res,
                            prior_state=prior_stage_state,
                            protected_source_paths=protected_sources,
                        )
                    else:
                        origin_project_io.rewrite_sandbox_paths_in_payload(
                            run_res, sandbox_dir=work_stage_dir, target_out_dir=final_stage_dir
                        )
                elif sandbox_dir is not None:
                    if run_ok:
                        origin_builder.sync_emitted_deliverable_hashes(sandbox_dir, pre_run_sigs, run_res)
                        if cfg.get("reference_image") or cfg.get("source_opju"):
                            diff_1to1 = origin_builder.build_run_1to1_visual_diff(
                                cfg,
                                run_res,
                                exec_out_dir=sandbox_dir,
                                target_out_dir=(target_out_dir if eff_overwrite else sandbox_dir),
                                base_dir=cfg_p.parent,
                                skip_origin=skip_origin,
                            )
                            if diff_1to1 is not None:
                                run_res["visual_diff_1to1"] = diff_1to1
                        prom_res = origin_project_io.promote_sandbox_run_to_target(
                            sandbox_dir=sandbox_dir,
                            target_out_dir=target_out_dir,
                            run_payload=run_res,
                            overwrite=eff_overwrite,
                            batch_id=eff_batch_id,
                            writeback_fn=origin_builder.execute_safe_opju_writeback,
                        )
                        if prom_res.get("blocked"):
                            return {
                                "status": "error",
                                "execution_mode": "error",
                                "native_origin_executed": bool(run_res.get("native_origin_executed", False)),
                                "mode": mode,
                                "title": str(cfg.get("title") or f"SciOrigin_{mode}"),
                                "error_code": str(prom_res.get("error_code") or "ERR_TARGET_EXISTS_PROTECTED"),
                                "detail": str(prom_res.get("detail") or ""),
                                "protected_files": list(prom_res.get("protected_files") or []),
                                "opju": None,
                                "figures": {},
                            }
                        if prom_res.get("writeback_failed"):
                            return run_res
                        if eff_overwrite and isinstance(prom_res.get("overwrite_receipt"), dict):
                            run_res["overwrite_backup"] = prom_res["overwrite_receipt"]
                        cfg_clean_deliv = bool(
                            clean_delivery
                            or (isinstance(cfg.get("export"), dict) and cfg["export"].get("clean_delivery"))
                            or (isinstance(cfg.get("export_spec"), dict) and cfg["export_spec"].get("clean_delivery"))
                            or cfg.get("clean_delivery")
                        )
                        if cfg_clean_deliv:
                            run_res["cleaned_process_artifacts"] = _cleanup_delivery_process_artifacts(target_out_dir)
                    else:
                        origin_project_io.sync_non_success_sandbox_audit_to_target(
                            sandbox_dir=sandbox_dir,
                            target_out_dir=target_out_dir,
                            run_payload=run_res,
                            overwrite=eff_overwrite,
                        )
                        _preserve_failed_qa_previews(
                            sandbox_dir=sandbox_dir,
                            target_out_dir=target_out_dir,
                            run_payload=run_res,
                        )
            if isinstance(run_res, dict):
                if "uff_hygiene_guard" not in run_res:
                    oc_d = run_res.get("origin_compat")
                    if isinstance(oc_d, dict) and oc_d.get("uff_hygiene_guard") is not None:
                        run_res["uff_hygiene_guard"] = oc_d["uff_hygiene_guard"]
                if skip_origin and (
                    run_res.get("execution_mode") == "offline_preview" or run_res.get("status") == "success"
                ):
                    run_res.setdefault("preview_fidelity", "approximate_offline")
            return run_res
        finally:
            preserve_sentinel = getattr(
                origin_project_io, "_UNDO_FAILURE_SENTINEL", "_PRESERVE_RECOVERY_ON_UNDO_FAILURE.json"
            )
            for tmp_ws in (work_stage_dir, sandbox_dir):
                if tmp_ws is not None:
                    stg_parent = tmp_ws.parent
                    if tmp_ws.exists() and not (tmp_ws / preserve_sentinel).exists():
                        shutil.rmtree(tmp_ws, ignore_errors=True)
                    try:
                        if stg_parent.is_dir() and not any(stg_parent.iterdir()):
                            stg_parent.rmdir()
                    except OSError:
                        pass


def _preserve_failed_qa_previews(
    *,
    sandbox_dir: Path,
    target_out_dir: Path,
    run_payload: Dict[str, Any],
) -> List[str]:
    """Copy failed QA preview images out of the ephemeral sandbox before cleanup so callers can inspect failures.

    Never overwrites an existing target file; uses a `_failed` suffix if a filename already exists in `_qa_previews`.
    """
    sb_res = sandbox_dir.resolve()
    tgt_res = target_out_dir.resolve()
    if not sb_res.is_dir():
        return []
    try:
        origin_project_io.assert_no_symlink_lineage(tgt_res, label="target_out_dir")
    except Exception:
        return []

    candidates: List[Path] = []
    qa_src_dir = sb_res / "_qa_previews"
    if qa_src_dir.is_dir():
        candidates.extend(sorted(qa_src_dir.glob("*_preview.jpg")))
        candidates.extend(sorted(p for p in qa_src_dir.glob("*.jpg") if p not in candidates))
        candidates.extend(sorted(qa_src_dir.glob("*.png")))
    if not candidates:
        # Offline preview PNGs/JPGs directly under sandbox_dir when `_qa_previews` was not emitted
        candidates.extend(sorted(sb_res.glob("*_preview.jpg")))
        candidates.extend(sorted(p for p in sb_res.glob("*.png") if p not in candidates))
        candidates.extend(sorted(p for p in sb_res.glob("*.jpg") if p not in candidates))

    if not candidates:
        return []

    qa_dst_dir = tgt_res / "_qa_previews"
    try:
        origin_project_io.assert_no_symlink_lineage(qa_dst_dir, label="_qa_previews")
        qa_dst_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        return []

    preserved: List[str] = []
    for src in candidates:
        try:
            src_real = src.resolve(strict=True)
            src_real.relative_to(sb_res)
        except (OSError, ValueError):
            continue
        if not src_real.is_file() or src_real.is_symlink():
            continue
        # Always write failed QA previews to a non-colliding `*_failed_preview.<ext>` filename
        # so re-running into the same `output_dir` never trips `ERR_TARGET_EXISTS_PROTECTED`.
        raw_stem = src_real.stem
        for _qa_suf in ("_offline_preview", "_failed_preview", "_preview", "_failed"):
            if raw_stem.lower().endswith(_qa_suf):
                raw_stem = raw_stem[: -len(_qa_suf)]
                break
        dst = qa_dst_dir / f"{raw_stem}_failed_preview{src_real.suffix}"
        if dst.exists() or dst.is_symlink():
            for _dup_idx in range(2, 1000):
                cand_dst = qa_dst_dir / f"{raw_stem}_failed_preview_{_dup_idx}{src_real.suffix}"
                if not cand_dst.exists() and not cand_dst.is_symlink():
                    dst = cand_dst
                    break
        try:
            if dst.exists() or dst.is_symlink():
                continue
            shutil.copy2(str(src_real), str(dst))
            preserved.append(str(dst.resolve()))
        except OSError:
            continue

    if preserved:
        run_payload["failed_qa_previews"] = preserved
        run_payload["failed_qa_preview"] = preserved[0]
        if isinstance(run_payload.get("quality_audit"), dict):
            run_payload["quality_audit"]["failed_qa_previews"] = preserved
    return preserved


def _rank_close_values(bad_token: Optional[str], candidates: Sequence[str], *, limit: int = 8) -> List[str]:
    """Order candidate values putting closest `difflib` matches first."""
    uniq: List[str] = []
    seen: set[str] = set()
    for c in candidates:
        s = str(c)
        if s and s not in seen:
            seen.add(s)
            uniq.append(s)
    if not bad_token:
        return uniq[:limit]
    tok = str(bad_token).strip()
    low_map = {u.lower(): u for u in uniq}
    close_low = difflib.get_close_matches(tok.lower(), list(low_map.keys()), n=min(5, limit), cutoff=0.35)
    ranked = [low_map[k] for k in close_low]
    for u in uniq:
        if u not in ranked:
            ranked.append(u)
        if len(ranked) >= limit:
            break
    return ranked[:limit]


def _format_cli_exception(
    exc: BaseException,
    *,
    cmd: Optional[str] = None,
    config_path: Optional[str | Path] = None,
    execution_mode: str = "error",
) -> Dict[str, Any]:
    """Convert unhandled CLI exceptions into concise, machine-readable JSON diagnostics with actionable hints."""
    if isinstance(exc, KeyError) and exc.args and isinstance(exc.args[0], str):
        msg = exc.args[0].strip() or exc.__class__.__name__
    else:
        msg = str(exc).strip() or exc.__class__.__name__
    err_code = "ERR_PIPELINE_RUNTIME"
    field_path: Optional[str] = None
    hint = "Inspect the message above and run 'validate <task_config.json>' before re-running."
    fix_hint: Optional[str] = None
    valid_options: Optional[List[str]] = None
    valid_values: Optional[List[str]] = None

    if isinstance(exc, OriginExtensionError):
        err_code = exc.code
        field_path = "origin_extension"
        msg = exc.detail
        hint = "Pass --allow-origin-extension on native runs (never with --skip-origin) and verify relative path, sha256, and LabTalk allowlist."
        fix_hint = hint
    elif isinstance(exc, UnicodeDecodeError):
        err_code = "ERR_CONFIG_ENCODING"
        field_path = str(config_path) if config_path else "config"
        hint = (
            "The config file is not valid UTF-8 (PowerShell 5.1 '>' redirection writes UTF-16LE BOM). "
            "Re-create it with 'propose <data.csv> -o task_config.json' or 'init-template <mode> -o task_config.json'."
        )
        fix_hint = hint
    elif isinstance(exc, json.JSONDecodeError):
        err_code = "ERR_CONFIG_JSON_SYNTAX"
        field_path = f"line {exc.lineno}, col {exc.colno}"
        hint = "Fix JSON syntax (check commas, quotes, and escape Windows backslashes as '/' or '\\\\')."
        fix_hint = hint
    elif isinstance(exc, FileNotFoundError):
        low_fnf = msg.lower()
        if "style preset not found" in low_fnf:
            err_code = "ERR_STYLE_PRESET_NOT_FOUND"
            field_path = "style_preset"
            m_sp = re.search(r"style preset not found:\s*(.+)$", msg, re.IGNORECASE)
            bad_sp = m_sp.group(1).strip().strip("'\"") if m_sp else None
            all_presets = sorted(set(origin_theme.BUILTIN_STYLE_ALIASES.values()))
            valid_values = _rank_close_values(bad_sp, all_presets, limit=8)
            valid_options = all_presets
            top_sp = valid_values[0] if valid_values else "style_publication_minimal"
            fix_hint = (
                f"Replace style_preset={bad_sp!r} with {top_sp!r} "
                "(or omit style_preset to use default 'style_publication_minimal')."
            )
            hint = fix_hint
        else:
            err_code = "ERR_FILE_NOT_FOUND"
            hint = "Verify the file path exists. Relative paths resolve against task_config.json's parent directory."
            fix_hint = hint
    elif isinstance(exc, ModuleNotFoundError):
        err_code = "ERR_DEPENDENCY_MISSING"
        hint = "Install required packages: pip install numpy scipy pandas openpyxl pillow matplotlib (plus originpro on Windows)."
        fix_hint = hint
    else:
        m_code = re.match(r"^(ERR_[A-Z0-9_]+)\s*:\s*(.*)$", msg, flags=re.DOTALL)
        if m_code:
            err_code = m_code.group(1)
            msg = m_code.group(2).strip() or msg
        elif isinstance(exc, KeyError):
            err_code = "ERR_MISSING_KEY"
            field_path = str(exc.args[0]) if exc.args else None
            hint = f"Add required key '{field_path}' (or generate a starter via 'propose <data.csv> -o task_config.json')."
            fix_hint = hint
        elif isinstance(exc, (ValueError, TypeError)):
            err_code = "ERR_CONFIG_VALIDATION"

        low_msg = msg.lower()
        if "unsupported pipeline mode" in low_msg or "unsupported chart grammar mode" in low_msg:
            err_code = "ERR_UNSUPPORTED_MODE"
            field_path = "mode"
            m_md = re.search(r"mode[:\s]+['\"]?([A-Za-z0-9_\-]+)['\"]?", msg, re.IGNORECASE)
            bad_md = m_md.group(1) if m_md else None
            all_modes = list(CANONICAL_ALL_MODES)
            valid_options = all_modes
            valid_values = _rank_close_values(bad_md, list(CANONICAL_ALL_MODES) + list(GRAMMAR_ALIAS_MODES), limit=8)
            best_m = valid_values[0] if valid_values else "chart_grammar"
            fix_hint = (
                f"Replace mode={bad_md!r} with {best_m!r} (for general CSV/Excel tables use 'chart_grammar' or run 'propose <file> -o task_config.json')."
            )
            hint = fix_hint
        elif "layerspec.mark must be one of" in low_msg:
            err_code = "ERR_INVALID_MARK"
            field_path = "panels[0].layers[0].mark"
            m_mk = re.search(r"got\s+['\"]([^'\"]+)['\"]", msg)
            bad_mk = m_mk.group(1) if m_mk else None
            natural_aliases = ["line", "scatter", "bar", "stacked_bar", "box", "violin", "heatmap", "area", "errorbar"]
            all_marks = list(chart_grammar.SUPPORTED_LAYER_MARKS)
            valid_options = all_marks
            valid_values = _rank_close_values(bad_mk, natural_aliases + all_marks, limit=8)
            best_mk = valid_values[0] if valid_values else "line_scatter"
            fix_hint = (
                f"Replace mark={bad_mk!r} with {best_mk!r} (accepted natural aliases: line, bar, stacked_bar, box, violin, heatmap, area, errorbar)."
            )
            hint = fix_hint
        elif "style preset not found" in low_msg or "style_preset" in low_msg:
            err_code = "ERR_STYLE_PRESET_NOT_FOUND"
            field_path = "style_preset"
            m_sp = re.search(r"(?:not found|got|invalid)[:\s]+['\"]?([^'\"\s,]+)['\"]?", msg, re.IGNORECASE)
            bad_sp = m_sp.group(1) if m_sp else None
            all_presets = sorted(set(origin_theme.BUILTIN_STYLE_ALIASES.values()))
            valid_options = all_presets
            valid_values = _rank_close_values(bad_sp, all_presets, limit=8)
            best_sp = valid_values[0] if valid_values else "style_publication_minimal"
            fix_hint = f"Replace style_preset with {best_sp!r} (or omit to use 'style_publication_minimal')."
            hint = fix_hint
        elif "journal_spec" in low_msg:
            if err_code == "ERR_CONFIG_VALIDATION":
                err_code = "ERR_JOURNAL_SPEC"
            field_path = field_path or "journal_spec"
            m_js = re.search(r"(?:journal_spec|got)\s+['\"]([^'\"]+)['\"]", msg, re.IGNORECASE)
            bad_js = m_js.group(1) if m_js else None
            all_js = list(getattr(origin_theme, "VALID_JOURNAL_SPECS", ()))
            valid_options = all_js
            valid_values = _rank_close_values(bad_js, all_js, limit=6)
            if bad_js:
                try:
                    sf_reg = origin_theme._get_scifigure_registry()
                    sf_cat = origin_theme.PRESET_DIR / "scifigure_catalog.json"
                    if sf_reg is not None and sf_cat.is_file():
                        for hit in sf_reg.search_journals(bad_js, limit=4, catalog_path=sf_cat):
                            cand = sf_reg.to_originsci_spec(hit)["spec_id"]
                            if cand not in valid_values:
                                valid_values.append(cand)
                        if bad_js.lower().startswith("publisher:") or not any(c.startswith("sf_") for c in valid_values):
                            for pub_hit in sf_reg.list_publishers(catalog_path=sf_cat):
                                pub_cand = f"publisher:{pub_hit['id']}_double"
                                if bad_js.lower().startswith("publisher:"):
                                    if pub_cand not in valid_values and len(valid_values) < 10:
                                        valid_values.append(pub_cand)
                                elif pub_hit["id"] in ("elsevier", "wiley", "acs"):
                                    if pub_cand not in valid_values and len(valid_values) < 10:
                                        valid_values.append(pub_cand)
                except Exception:
                    pass
            best_js = valid_values[0] if valid_values else "nature_single_89mm"
            fix_hint = (
                f"Replace journal_spec with {best_js!r} (built-in: 'nature_single_89mm'/'nature_double_183mm', "
                "any of 253 SciFigureAtlas journals such as 'jacs_double', 'am_single', 'science_2col', "
                "or a publisher family default such as 'publisher:elsevier_double', 'publisher:wiley_double')."
            )
            hint = fix_hint
        elif "column" in low_msg and ("not found" in low_msg or "available" in low_msg):
            if err_code in ("ERR_CONFIG_VALIDATION", "ERR_MISSING_KEY"):
                err_code = "ERR_DATA_COLUMN_NOT_FOUND"
            field_path = "data"
            m_col = re.search(r"column\s+['\"]([^'\"]+)['\"]", msg, re.IGNORECASE)
            bad_col = m_col.group(1) if m_col else None
            m_avail = re.search(r"available(?:\s+columns)?\s*[:=]\s*\[([^\]]+)\]", msg, re.IGNORECASE)
            if m_avail:
                avail_cols = [c.strip().strip("'\"") for c in m_avail.group(1).split(",") if c.strip().strip("'\"")]
                valid_values = _rank_close_values(bad_col, avail_cols, limit=8)
                if valid_values:
                    fix_hint = f"Replace column {bad_col!r} with {valid_values[0]!r} (available: {valid_values[:5]})."
            if not fix_hint:
                fix_hint = "Run 'propose <data_file>' or 'inspect <data_file>' first to verify exact column headers."
            hint = fix_hint
        elif "axisspec.scale must be one of" in low_msg:
            err_code = "ERR_AXIS_SCALE"
            field_path = "panels[0].y1_axis.scale"
            m_sc = re.search(r"got\s+['\"]([^'\"]+)['\"]", msg)
            bad_sc = m_sc.group(1) if m_sc else None
            all_sc = list(getattr(origin_theme, "VALID_AXIS_SCALES", ("linear", "log10")))
            valid_options = all_sc
            valid_values = _rank_close_values(bad_sc, all_sc, limit=6)
            fix_hint = f"Set axis scale to one of {all_sc} (e.g. 'linear' or 'log10')."
            hint = fix_hint
        elif "marker_every" in low_msg:
            field_path = field_path or "marker_every"
            fix_hint = "Set marker_every to an integer >= 1 (e.g. 5 or 10), or omit it."
            hint = fix_hint
        elif "y_headroom_pct" in low_msg:
            field_path = field_path or "y_headroom_pct"
            fix_hint = "Set y_headroom_pct to a number between 0 and 100 (recommended: 15 to 25)."
            hint = fix_hint

    session_entered = bool(getattr(exc, "_origin_session_entered", False))
    eff_exec_mode = "origin_native" if (session_entered and execution_mode == "error") else execution_mode
    out: Dict[str, Any] = {
        "status": "error",
        "execution_mode": eff_exec_mode,
        "native_origin_executed": session_entered,
        "error_code": err_code,
        "exception_type": exc.__class__.__name__,
        "message": msg,
        "hint": hint,
        "fix_hint": fix_hint or hint,
    }
    if cmd:
        out["command"] = cmd
    if config_path:
        out["config_file"] = str(config_path)
    if field_path:
        out["field_path"] = field_path
    if valid_values:
        out["valid_values"] = valid_values
    if valid_options:
        out["valid_options"] = valid_options
    return out


def _compile_paper_source(source: Path, tracked: set[Path]) -> Dict[str, Any]:
    """Use the same style cascade and tabular parser as run, without rendering or staging."""
    validator.read_paper_json(source)
    cfg, mode, _ = _load_preflight_config(source)
    if mode not in ("chart_grammar", "bar_grouped_gradient", "dual_y_combo"):
        raise ValueError(f"Unsupported paper audit mode {mode}")
    if cfg.get("origin_extension") or cfg.get("writeback"):
        raise ValueError("Paper audit accepts declarative configs only")
    data = cfg.get("data") or {}
    # Every external table reference must be hash-bound by the manifest.  This
    # keeps nested/multi-layer configs from silently auditing a different file.
    data_keys = {"source", "data_file", "file", "input_file"}
    declared = []
    def collect_paths(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in data_keys and isinstance(item, str) and item.strip():
                    declared.append(item)
                collect_paths(item)
        elif isinstance(value, list):
            for item in value:
                collect_paths(item)
    collect_paths(cfg)
    for declared_path in declared:
        if (source.parent / declared_path).resolve() not in tracked:
            raise ValueError(f"Declare {declared_path} in data_sha256")
    if isinstance(cfg.get("paper_style"), str):
        validator.read_paper_json(source.parent / cfg["paper_style"])
    theme, runtime, export, paper = origin_theme.resolve_style_bundle(cfg, base_dir=source.parent)
    work, tables, _, _ = _preload_grammar_config_data(cfg, [])
    if paper:
        work["paper_style"] = paper
    raw_names = [item.get("name") for _, item in chart_grammar._iter_cfg_series_dicts(work)]
    spec = _compile_grammar_spec_with_data_hint(work, loaded_tables=tables, resolved_theme=theme)
    series = []
    for panel in spec.panels:
        for layer in panel.layers:
            if layer.mark not in ("line_scatter", "bar_grouped_gradient", "bar_stacked", "bar_stacked_100pct"):
                raise ValueError(f"Unsupported layer {layer.mark}")
            for s in layer.series:
                series.append(dict(layer=f"{panel.panel_id}/{layer.layer_id}", mark=layer.mark,
                                   name=s.name, color=s.color, line_style=s.line_style,
                                   marker_style=s.marker_style, line_width_pt=s.line_width_pt))
    if len(raw_names) != len(series) or not all(raw_names):
        raise ValueError("Require named series with unambiguous source bindings")
    for name, item in zip(raw_names, series):
        item["raw_name"] = name
    return dict(page=spec.title, kind=spec.mode, style_preset=spec.style_preset,
                journal_spec=spec.journal_spec, series=series,
                style=validator.paper_style_fields(theme, runtime, export, spec.width_mm))


def cmd_audit_paper(manifest: str | Path) -> Dict[str, Any]:
    return validator.audit_paper_manifest(Path(manifest).resolve(), _compile_paper_source)


def cmd_validate_config(
    config_path: str | Path,
    *,
    journal_spec: Optional[str] = None,
    paper_style: Optional[str | Path | Dict[str, Any]] = None,
    allow_origin_extension: bool = False,
    expected_config_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Zero-Origin dry-run validator for `task_config.json` (or `"-"` for stdin JSON) across all 44 modes + grammar aliases.
    Validates JSON encoding/syntax, mode, paths, style cascade, data contract, layout, export_spec,
    `render_template`/`update_existing`/`compose_figure`, and `origin_extension` preflight
    without launching OriginPro or creating output directories.
    """
    is_stdin = str(config_path).strip() == "-"
    preloaded_in: Optional[Dict[str, Any]] = None
    try:
        if is_stdin:
            raw_stdin = sys.stdin.read()
            loaded_in = json.loads(raw_stdin.lstrip("\ufeff"))
            if not isinstance(loaded_in, dict):
                raise ValueError(f"ERR_CONFIG_ROOT_TYPE: Root JSON value must be an object, got {type(loaded_in).__name__}.")
            preloaded_in = loaded_in
            hint_dir = str(loaded_in.get("output_dir") or "").strip()
            cfg_p = (Path(hint_dir).resolve() / "task_config.json") if hint_dir else (Path.cwd() / "task_config.json")
        else:
            cfg_p = Path(config_path).resolve()
        cfg, mode, out_dir = _load_preflight_config(
            cfg_p,
            journal_spec=journal_spec,
            paper_style=paper_style,
            expected_sha256=None if is_stdin else expected_config_sha256,
            preloaded_cfg=preloaded_in,
        )
        del_stage, del_ow, del_bid = _validate_delivery_and_reference_cfg(cfg, cfg_p.parent)
        _check_native_source_alias_against_target(cfg, mode, base_dir=cfg_p.parent, target_out_dir=out_dir)
        if del_stage:
            origin_project_io.assert_no_symlink_lineage(out_dir / "_staging", label="_staging")
            if del_bid is not None:
                stg_cand = out_dir / "_staging" / del_bid
                origin_project_io.assert_no_symlink_lineage(stg_cand, label="stage_dir")
                if stg_cand.exists():
                    origin_project_io._validate_and_extract_prior_stage_dir(stg_cand)
        eff_val_out_dir = (out_dir / "_staging" / (del_bid or "staged_preview")) if del_stage else out_dir
        if del_stage and isinstance(cfg.get("writeback"), dict) and cfg["writeback"].get("enabled") is True:
            cfg = {**cfg, "writeback": {**cfg["writeback"], "enabled": False}}

        findings: List[Dict[str, str]] = []
        summary: Dict[str, Any] = {}
        if cfg.get("delivery") is not None:
            summary["delivery"] = {
                "stage": del_stage,
                "overwrite": del_ow,
                "batch_id": del_bid,
                "effective_output_dir": str(eff_val_out_dir),
            }
        if cfg.get("reference_image") is not None:
            summary["reference_image"] = str(tc.resolve_asset_path(cfg["reference_image"], cfg_p.parent))
        effective_mode = mode

        if cfg.get("origin_extension") is not None:
            wb_raw = cfg.get("writeback")
            wb_enabled = (
                tc.require_strict_bool(wb_raw, "enabled", default=False, label="writeback.enabled")
                if isinstance(wb_raw, dict)
                else False
            )
            src_opju_hint: Optional[Path] = None
            if isinstance(cfg.get("source_opju"), str) and cfg["source_opju"].strip():
                src_opju_hint = tc.resolve_asset_path(cfg["source_opju"], cfg_p.parent)
            ext_plan = parse_and_prepare_origin_extension(
                cfg["origin_extension"],
                mode=mode,
                base_dir=cfg_p.parent,
                allow_origin_extension=allow_origin_extension,
                skip_origin=False,
                writeback_enabled=wb_enabled,
                source_opju=src_opju_hint,
            )
            if ext_plan is not None:
                summary["origin_extension"] = {
                    "kind": ext_plan.get("kind"),
                    "stage": ext_plan.get("stage"),
                    "sha256": ext_plan.get("sha256"),
                }

        if mode == "render_template":
            _, _, pre_meta = validate_render_template_config(cfg, base_dir=cfg_p.parent)
            for adv in (pre_meta.get("export_spec") or {}).get("advisories") or []:
                findings.append({"level": "INFO_EXPORT_SPEC", "region": "Export_Spec", "detail": str(adv)})
            summary = {
                **summary,
                "template_kind": pre_meta["template_kind"],
                "template_sha256": pre_meta["template_sha256"],
                "sheets_loaded": pre_meta["sheets_loaded"],
                "export_spec": pre_meta["export_spec"],
            }
        elif mode == "update_existing":
            norm_cfg, _, pre_meta = validate_update_existing_config(cfg, base_dir=cfg_p.parent, out_dir=eff_val_out_dir)
            for adv in (pre_meta.get("export_spec") or {}).get("advisories") or []:
                findings.append({"level": "INFO_EXPORT_SPEC", "region": "Export_Spec", "detail": str(adv)})
            summary = {
                **summary,
                "source_opju": pre_meta["source_opju"],
                "source_sha256": pre_meta["source_sha256"],
                "tables_loaded": pre_meta["tables_loaded"],
                "writeback": norm_cfg["writeback"],
                "export_spec": pre_meta["export_spec"],
            }
        elif mode == "compose_figure":
            norm_cfg, preflight_plan, _, pre_meta = validate_compose_figure_config(
                cfg, base_dir=cfg_p.parent, out_dir=eff_val_out_dir, preload_grammar_fn=_preload_grammar_config_data
            )
            for adv in preflight_plan.get("advisories") or []:
                findings.append({"level": "WARN_COMPOSE_LAYOUT", "region": "Compose_Layout", "detail": str(adv)})
            for adv in (pre_meta.get("export_spec") or {}).get("advisories") or []:
                findings.append({"level": "INFO_EXPORT_SPEC", "region": "Export_Spec", "detail": str(adv)})
            js_report = pre_meta.get("journal_spec_report")
            if isinstance(js_report, dict):
                if js_report.get("is_publisher_fallback") and js_report.get("disclaimer"):
                    findings.append(
                        {"level": "INFO_JOURNAL_SPEC_FALLBACK", "region": "Journal_Spec", "detail": str(js_report["disclaimer"])}
                    )
                for cf in js_report.get("conflicts") or []:
                    findings.append(
                        {"level": "WARN_JOURNAL_SPEC_CONFLICT", "region": str(cf.get("field") or "Journal_Spec"), "detail": str(cf.get("detail") or "")}
                    )
            summary = {
                **summary,
                "layout_name": norm_cfg["layout_name"],
                "panel_count": len(norm_cfg["panels"]),
                "panel_tags": norm_cfg["panel_tags"],
                "journal_spec": norm_cfg.get("journal_spec"),
                "canvas_lu": preflight_plan.get("canvas_lu"),
                "export_spec": pre_meta["export_spec"],
                **({"journal_spec_report": js_report} if isinstance(js_report, dict) else {}),
            }
        elif chart_grammar.resolve_grammar_mode_alias(mode) is not None:
            raw_grammar_cfg = copy.deepcopy(cfg)
            style_g, _, exp_spec, ps_norm = origin_theme.resolve_style_bundle(
                cfg, base_dir=cfg.get("_config_dir"), validate_overrides=True
            )
            js_name = style_g.get("journal_spec") or cfg.get("journal_spec") or (ps_norm.get("journal_spec") if ps_norm else None)
            origin_builder.set_active_style(style_g)

            work_cfg, loaded_tables, _, _ = _preload_grammar_config_data(cfg, findings)
            if ps_norm is not None:
                work_cfg["paper_style"] = ps_norm
            if js_name and not work_cfg.get("journal_spec"):
                work_cfg["journal_spec"] = js_name
            fig_spec = _compile_grammar_spec_with_data_hint(
                work_cfg, loaded_tables=loaded_tables, resolved_theme=style_g
            )
            effective_mode = fig_spec.mode
            layout_plan_obj = (
                chart_grammar.solve_figure_layout_inches(fig_spec, origin_builder.get_active_spec())
                if fig_spec.layout is not None
                else None
            )
            _run_grammar_semantic_audits(work_cfg, fig_spec, layout_plan_obj, findings, swallow_exceptions=False)
            for adv in exp_spec.get("advisories") or []:
                findings.append({"level": "INFO_EXPORT_SPEC", "region": "Export_Spec", "detail": str(adv)})
            js_report_g = origin_theme.build_journal_spec_report(
                raw_grammar_cfg,
                resolved_journal_spec=js_name,
                effective_width_mm=float(fig_spec.width_mm),
                effective_height_mm=float(fig_spec.height_mm),
                effective_export_spec=exp_spec,
                resolved_paper_style=ps_norm,
                mode=effective_mode,
                requested_journal_spec=journal_spec or cfg.get("journal_spec") or js_name,
            )
            if isinstance(js_report_g, dict):
                if js_report_g.get("is_publisher_fallback") and js_report_g.get("disclaimer"):
                    findings.append(
                        {"level": "INFO_JOURNAL_SPEC_FALLBACK", "region": "Journal_Spec", "detail": str(js_report_g["disclaimer"])}
                    )
                for cf in js_report_g.get("conflicts") or []:
                    findings.append(
                        {"level": "WARN_JOURNAL_SPEC_CONFLICT", "region": str(cf.get("field") or "Journal_Spec"), "detail": str(cf.get("detail") or "")}
                    )
            summary = {
                **summary,
                "title": fig_spec.title,
                "panel_count": len(fig_spec.panels),
                "series_count": sum(len(ly.series) for p in fig_spec.panels for ly in p.layers),
                "journal_spec": js_name,
                "paper_id": ps_norm["paper_id"] if ps_norm else None,
                "export_spec": exp_spec,
                **({"journal_spec_report": js_report_g} if isinstance(js_report_g, dict) else {}),
            }
            palette_warnings = [f for f in findings if f.get("code", "").startswith("WARN_PALETTE_")]
            if palette_warnings:
                summary["aesthetics_hints"] = validator._build_aesthetics_hints(
                    [], palette_warnings, palette=style_g.get("_qa_palette"), layout_target="grammar_no_layout"
                )
            if mode != effective_mode:
                summary["requested_mode"] = mode
        elif mode in domain_workflows.DOMAIN_TEMPLATES:
            _resolve_config_relative_paths_in_place(cfg, cfg_p.parent, findings)
            _, _, dom_exp_spec, _ = origin_theme.resolve_style_bundle(
                cfg, base_dir=cfg.get("_config_dir"), validate_overrides=False
            )
            for adv in dom_exp_spec.get("advisories") or []:
                findings.append({"level": "INFO_EXPORT_SPEC", "region": "Export_Spec", "detail": str(adv)})
            summary = {
                **summary,
                **domain_workflows.validate_domain_mode_config(cfg, mode),
                "export_spec": dom_exp_spec,
            }
        else:
            raise ValueError(f"Unsupported pipeline mode: {mode}. Supported: {list(CANONICAL_ALL_MODES)}")

        blocking: List[Dict[str, str]] = []
        warnings_list: List[Dict[str, str]] = []
        for f in findings:
            sev, _, _ = validator.classify_finding(f)
            if sev == "error":
                blocking.append(f)
            elif sev == "warning":
                warnings_list.append(f)

        if blocking:
            _, first_code, first_msg = validator.classify_finding(blocking[0])
            blk_region = str(blocking[0].get("region") or "").strip() or None
            blk_fix = (
                f"Fix '{blk_region}': {first_msg}"
                if blk_region and first_msg
                else "Resolve the blocking finding(s) in task_config.json before calling 'run'."
            )
            res_blk: Dict[str, Any] = {
                "status": "error",
                "execution_mode": "validate_only",
                "mode": effective_mode,
                "config_file": str(cfg_p),
                "resolved_output_dir": str(out_dir),
                "error_code": first_code or "ERR_SEMANTIC_VALIDATION",
                "message": first_msg or "Blocking validation error.",
                "hint": blk_fix,
                "fix_hint": blk_fix,
                "blocking_errors": blocking,
                "warnings": warnings_list,
                "findings": findings,
                "summary": summary,
            }
            if blk_region:
                res_blk["field_path"] = blk_region
            return res_blk

        return {
            "status": "valid",
            "execution_mode": "validate_only",
            "mode": effective_mode,
            "config_file": str(cfg_p),
            "resolved_output_dir": str(out_dir),
            "warning_count": len(warnings_list),
            "warnings": warnings_list,
            "findings": findings,
            "summary": summary,
        }
    except Exception as exc:
        return _format_cli_exception(exc, cmd="validate", config_path=cfg_p, execution_mode="validate_only")


def _parse_sync_panel_map_arg(raw_pm: Optional[str]) -> Optional[Dict[str, str]]:
    """Parse CLI `--panel-map` strictly (JSON object with no duplicate keys, or `Target=Ref,...` pairs)."""
    if raw_pm is None or not str(raw_pm).strip():
        return None
    pm_txt = str(raw_pm).strip()
    if pm_txt.startswith("{"):
        def _strict_pairs(pairs: List[Tuple[str, Any]]) -> Dict[str, str]:
            out_d: Dict[str, str] = {}
            seen_ci: set[str] = set()
            for k, v in pairs:
                if not isinstance(k, str) or not isinstance(v, str) or not k.strip() or not v.strip():
                    raise ValueError(
                        f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: --panel-map JSON entries must be non-empty strings (got {k!r}: {v!r})."
                    )
                k_clean, v_clean = k.strip(), v.strip()
                if k_clean.casefold() in seen_ci:
                    raise ValueError(f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Duplicate target key {k_clean!r} in --panel-map.")
                seen_ci.add(k_clean.casefold())
                out_d[k_clean] = v_clean
            return out_d

        try:
            pm_obj = json.loads(pm_txt, object_pairs_hook=_strict_pairs)
        except ValueError as exc:
            if "ERR_SYNC_LAYOUT_PANEL_MAP_INVALID" in str(exc):
                raise
            raise ValueError(f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Invalid JSON in --panel-map: {exc}") from exc
        if not isinstance(pm_obj, dict) or not pm_obj:
            raise ValueError("ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: --panel-map JSON must be a non-empty object.")
        return pm_obj

    parsed: Dict[str, str] = {}
    seen_ci_kv: set[str] = set()
    for seg in pm_txt.split(","):
        seg = seg.strip()
        if not seg:
            continue
        if "=" not in seg:
            raise ValueError(
                f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Expected 'Target=Ref' in --panel-map segment {seg!r}."
            )
        tk, rk = seg.split("=", 1)
        tk, rk = tk.strip(), rk.strip()
        if not tk or not rk:
            raise ValueError(f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Empty key/value in --panel-map segment {seg!r}.")
        if tk.casefold() in seen_ci_kv:
            raise ValueError(f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Duplicate target key {tk!r} in --panel-map.")
        seen_ci_kv.add(tk.casefold())
        parsed[tk] = rk
    if not parsed:
        raise ValueError("ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: --panel-map contained no valid Target=Ref entries.")
    return parsed


def main() -> None:
    parser = argparse.ArgumentParser(description="SciOrigin Cross-Discipline Scientific Workflow Execution Engine")
    parser.add_argument(
        "--debug-traceback",
        action="store_true",
        default=False,
        help="Print raw Python tracebacks on unhandled errors instead of structured JSON diagnostics.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="Scan directory and classify experimental modalities & domain packs")
    p_scan.add_argument("target", help="Directory path to scan")

    p_insp = sub.add_parser(
        "inspect",
        help="Inspect data sheets/units/SNR or read-only Origin .otpu/.otp/.oth/.pal/.opju structure & style",
    )
    p_insp.add_argument("target", help="File/directory path or Origin User Files template/theme name to inspect")
    p_insp.add_argument("--graph", dest="graph", default=None, help="Target graph name or 0-based index when inspecting .opju/.opj style")
    p_insp.add_argument("--with-style", dest="with_style", action="store_true", default=False, help="Include extracted visual style profile when inspecting .opju/.opj")
    p_insp.add_argument("--suggest", action="store_true", help="Suggest a chart and portable starter config for a table")
    p_insp.add_argument("--skip-origin", dest="skip_origin", action="store_true", default=False, help="Offline inspection for .oth/.pal/.otpu without launching OriginPro")

    p_prop = sub.add_parser(
        "propose",
        help="Smart publication-ready starter task_config.json proposal from CSV/TSV/Excel (auto-pairs error bars, splits incompatible units, sets journal_spec)",
    )
    p_prop.add_argument("target", help="Path to CSV/TSV/Excel data table")
    p_prop.add_argument("-o", "--output", dest="output", default=None, help="Write proposed starter_config directly to path as UTF-8 (no BOM)")
    p_prop.add_argument("--journal-spec", dest="journal_spec", default=None, help="Optional journal_spec override (default: nature_single_89mm or nature_double_183mm)")
    p_prop.add_argument("--style-preset", dest="style_preset", default=None, help="Optional style_preset override (auto-inferred from headers by default)")
    p_prop.add_argument("--sheet", dest="sheet", default=0, help="Excel sheet name or 0-based index (default 0)")
    p_prop.add_argument("--output-dir", dest="output_dir", default="./out_figure", help="Target output_dir embedded in starter_config (default ./out_figure)")

    p_insp_opju = sub.add_parser("inspect-opju", help="Read-only copy-first inspection of an existing Origin .opju/.opj project")
    p_insp_opju.add_argument("target", help="Path to .opju or .opj project file")

    p_paper = sub.add_parser("audit-paper", help="Read-only paper manifest and sample style audit")
    p_paper.add_argument("target", help="Path to paper_manifest.json")
    p_aud_opju = sub.add_parser(
        "audit-opju",
        help="Read-only native health & pre-redraw triage audit across a .opju/.opj file or figure directory tree",
    )
    p_aud_opju.add_argument("target", help="Path to a .opju/.opj file or directory tree containing projects & .tif exports")
    p_aud_opju.add_argument("--skip-origin", dest="skip_origin", action="store_true", default=False, help="Offline TIFF-only 300 DPI/RGB/LZW audit without launching OriginPro")
    p_aud_opju.add_argument("--strict", dest="strict", action="store_true", default=False, help="Exit with error status when any OPJU or TIFF issue is detected")

    p_ppt = sub.add_parser(
        "export-ppt",
        help="Copy-first export OriginPro graph/layout pages from a .opju/.opj into a PowerPoint .pptx as editable OLE objects or 300 dpi images",
    )
    p_ppt.add_argument("target", help="Path to source .opju or .opj project file (read-only)")
    p_ppt.add_argument("-o", "--output", dest="output", required=True, help="Output .pptx file path")
    p_ppt.add_argument("--pages", dest="pages", default=None, help="Optional comma-separated graph/layout page names (default: all GraphPages, or LayoutPages with --prefer-layout)")
    p_ppt.add_argument("--prefer-layout", dest="prefer_layout", action="store_true", default=False, help="Prefer exporting LayoutPages (e.g. ComposeFig) when --pages is omitted")
    p_ppt.add_argument("--slide-size", dest="slide_size", choices=["16:9", "4:3"], default="16:9", help="Slide aspect ratio when not using --template-pptx/--insert-into (default: 16:9)")
    p_ppt.add_argument("--template-pptx", dest="template_pptx", default=None, help="Optional existing .pptx/.potx template to append slides onto (copy-first)")
    p_ppt.add_argument("--insert-into", dest="insert_into", default=None, help="Optional existing framework .pptx to update in-place/copy-first (use with --slide)")
    p_ppt.add_argument("--slide", dest="slide_index", type=int, default=None, help="1-based slide index inside --insert-into/--template-pptx to replace figure while preserving title & captions")
    p_ppt.add_argument("--ppt-mode", dest="ppt_mode", choices=["origin_ole", "image_300dpi"], default="origin_ole", help="Embedding mode: editable Origin OLE (default) or lossless EMF-free 300 dpi image")
    p_ppt.add_argument("--expected-src-sha256", dest="expected_src_sha256", default=None, help="Optional expected SHA-256 of source .opju verified on the copied working file")
    p_ppt.add_argument("--overwrite", dest="overwrite", action="store_true", default=False, help="Allow overwriting an existing output .pptx (backs up into _backups/)")

    p_expc = sub.add_parser(
        "export-compose",
        help="Read-only EMF-free WYSIWYG re-exporter for a live-linked OriginPro compose_figure .opju (preserves user GUI edits)",
    )
    p_expc.add_argument("target", help="Path to composed .opju/.opj project containing a LayoutPage (read-only)")
    p_expc.add_argument("-o", "--output", dest="output", required=True, help="Output .tif or .png path")
    p_expc.add_argument("--layout-name", dest="layout_name", default=None, help="Target LayoutPage name (default: primary/first LayoutPage)")
    p_expc.add_argument("--dpi", dest="dpi", type=int, default=300, help="Output DPI (default: 300)")
    p_expc.add_argument("--crop", dest="crop", choices=["tight_in_page", "page", "tight"], default="tight_in_page", help="Outer margin crop mode (default: tight_in_page)")
    p_expc.add_argument("--trim-pad-px", dest="trim_pad_px", type=int, default=24, help="White padding in px for tight crops (default: 24)")
    p_expc.add_argument("--width-mm", dest="width_mm", type=float, default=None, help="Target physical width in mm (default: LayoutPage width)")
    p_expc.add_argument("--tag-size-pt", dest="tag_size_pt", type=float, default=None, help="Optional physical font size override (pt) for (a)-(f) panel tags")
    p_expc.add_argument("--layout-backend", dest="layout_backend", choices=["auto", "emf_free_direct", "native_expgraph"], default="auto", help="Export backend (default: auto -> EMF-free direct GraphPage compositor)")
    p_expc.add_argument("--qa-preview", dest="qa_preview", action="store_true", default=False, help="Also save a <=960 px JPEG preview under _qa_previews/")
    p_expc.add_argument("--expected-src-sha256", dest="expected_src_sha256", default=None, help="Optional expected SHA-256 of source .opju verified on the copied working file")
    p_expc.add_argument("--overwrite", dest="overwrite", action="store_true", default=False, help="Allow overwriting existing output image")

    p_sync = sub.add_parser(
        "sync-layout",
        help="Copy-first 1:1 LayoutPage geometry & tag synchronizer from a hand-tuned reference compose .opju to a target compose .opju",
    )
    p_sync.add_argument("--from", dest="reference_opju", required=True, help="Reference hand-tuned compose .opju (strictly read-only)")
    p_sync.add_argument("--to", dest="target_opju", required=True, help="Target compose .opju with matching panel count")
    p_sync.add_argument("-o", "--output", dest="output", default=None, help="Optional output .opju path (default: update --to when --overwrite is set)")
    p_sync.add_argument("--layout-name", dest="layout_name", default=None, help="Optional LayoutPage name (default: primary LayoutPage)")
    p_sync.add_argument("--no-sync-tags", dest="sync_tags", action="store_false", default=True, help="Sync only Panel_* rects without updating Tag_* positions/sizes")
    p_sync.add_argument("--tag-size-pt", dest="tag_size_pt", type=float, default=None, help="Optional uniform tag font size (pt) applied to synced tags")
    p_sync.add_argument("--panel-map", dest="panel_map", default=None, help="Explicit 1:1 target->reference panel mapping (JSON dict or 'TgtA=RefA,TgtB=RefB')")
    p_sync.add_argument("--export-tif", dest="export_tif", default=None, help="Optional output .tif path (or 'auto' for <output>.tif) to re-export via EMF-free compositor")
    p_sync.add_argument("--dpi", dest="dpi", type=int, default=300, help="Export DPI when --export-tif is set (default: 300)")
    p_sync.add_argument("--crop", dest="crop", choices=["tight_in_page", "page", "tight"], default="tight_in_page", help="Crop mode when --export-tif is set")
    p_sync.add_argument("--expected-from-sha256", dest="expected_from_sha256", default=None, help="Optional expected SHA-256 of reference .opju verified on the copied working file")
    p_sync.add_argument("--expected-to-sha256", dest="expected_to_sha256", default=None, help="Optional expected SHA-256 of target .opju verified on the copied working file")
    p_sync.add_argument("--overwrite", dest="overwrite", action="store_true", default=False, help="Allow overwriting target .opju / export .tif (backs up into _backups/)")

    sub.add_parser("list-modes", help="List all supported pipeline & declarative chart grammar modes")
    sub.add_parser("list-packs", help="List pluggable cross-science domain packs and supported extensions")

    p_ltpl = sub.add_parser("list-templates", help="Discover local Origin User Files templates (.otpu/.otp), themes (.oth), and palettes (.pal) without launching OriginPro")
    p_ltpl.add_argument("-q", "--query", dest="query", default=None, help="Filter assets by case-insensitive keyword")
    p_ltpl.add_argument(
        "-k",
        "--kind",
        dest="kind",
        default="all",
        choices=["all", "template", "templates", "theme", "themes", "palette", "palettes", "project", "projects"],
        help="Asset category filter",
    )
    p_ltpl.add_argument("--include-system", dest="include_system", action="store_true", default=False, help="Also list built-in templates/themes in Origin install folder")
    p_ltpl.add_argument("--limit", dest="limit", type=int, default=200, help="Max items per category (default 200)")

    p_doc = sub.add_parser("doctor", help="Detect installed Origin versions, active COM server, User Files templates, UFF hygiene, Python runtime, and compatibility tier")
    p_doc.add_argument("--live", action="store_true", default=False, help="Run live OriginPro COM capability probes (and refresh local profile cache)")
    p_doc.add_argument("--uff-audit", dest="uff_audit", action="store_true", default=False, help="Return detailed read-only Origin User Files Folder (UFF) hygiene audit")
    p_doc.add_argument("--uff-root", dest="uff_root", default=None, help="Explicit Origin User Files Folder override for --uff-audit")
    p_doc.add_argument("--report", dest="report", default=None, help="Write anonymized compatibility report JSON to this path")
    p_doc.add_argument("--force-refresh", dest="force_refresh", action="store_true", default=False, help="Bypass cached live probe profile when --live is set")
    p_chk = sub.add_parser("check-origin", help="Alias for 'doctor': inspect Origin multi-version compatibility")
    p_chk.add_argument("--live", action="store_true", default=False, help="Run live OriginPro COM capability probes")
    p_chk.add_argument("--uff-audit", dest="uff_audit", action="store_true", default=False, help="Return detailed read-only UFF hygiene audit")
    p_chk.add_argument("--uff-root", dest="uff_root", default=None, help="Explicit Origin User Files Folder override for --uff-audit")
    p_chk.add_argument("--report", dest="report", default=None, help="Write anonymized compatibility report JSON to this path")
    p_chk.add_argument("--force-refresh", dest="force_refresh", action="store_true", default=False, help="Bypass cached live probe profile when --live is set")

    p_uc = sub.add_parser(
        "uff-clean",
        help="Read-only preview (--dry-run default) or backup-vault-backed cleanup (--apply) of polluted user_templates.xml, MRFiles.ini, OriginProjHistory.txt, and PathTrack entries",
    )
    p_uc.add_argument("--uff-root", dest="uff_root", default=None, help="Origin User Files Folder override (default: auto-discovered)")
    p_uc.add_argument("--dry-run", dest="dry_run", action="store_true", default=False, help="Read-only preview (default unless --apply is set)")
    p_uc.add_argument("--apply", dest="apply", action="store_true", default=False, help="Apply cleanup after verifying Origin is closed and writing verified backups outside UFF")
    p_uc.add_argument("--include-external-root", dest="include_external_roots", action="append", default=[], help="Explicitly authorize removing external template/MRU/PathTrack entries under this root directory (repeatable)")
    p_uc.add_argument("--remove-all-external", dest="remove_all_external", action="store_true", default=False, help="Also remove remaining external user_templates.xml registrations outside UFF (all UFF-native personal templates remain protected)")
    p_uc.add_argument("--prune-stray-exports", dest="prune_stray_exports", action="store_true", default=False, help="Quarantine backslash-eaten stray export files (e.g. CUsers...pdf) from UFF root into backup vault")
    p_uc.add_argument("--no-registry", dest="no_registry", action="store_true", default=False, help="Skip pruning HKCU Origin Dialog PathTrack registry values")
    p_uc.add_argument("--vault-dir", dest="vault_dir", default=None, help="Backup vault directory override (must lie outside Origin User Files and install dirs)")

    p_urb = sub.add_parser(
        "uff-rollback",
        help="3-state conflict-protected lossless rollback from an OriginSci UFF backup vault entry",
    )
    p_urb.add_argument("--backup-id", dest="backup_id", default=None, help="Backup ID inside the UFF backup vault")
    p_urb.add_argument("--backup-dir", dest="backup_dir", default=None, help="Explicit backup directory containing manifest.json")
    p_urb.add_argument("--uff-root", dest="uff_root", default=None, help="Authorized Origin User Files Folder override (defaults to discovered UFF)")
    p_urb.add_argument("--dry-run", dest="dry_run", action="store_true", default=False, help="Preview rollback actions without writing (default unless --apply is set)")
    p_urb.add_argument("--apply", dest="apply", action="store_true", default=False, help="Restore original files, quarantined exports, and registry values (refuses on post-clean conflict)")
    p_urb.add_argument("--vault-dir", dest="vault_dir", default=None, help="Backup vault directory override")

    p_ext_st = sub.add_parser(
        "extract-style",
        help="Path A: Extract personal style_preset JSON & paper_style.json from local .otpu/.otp/.oth/.pal/.opju assets for all 44 modes",
    )
    p_ext_st.add_argument("sources", nargs="+", help="One or more local .otpu/.otp/.oth/.pal/.opju files (or bare names in Origin User Files)")
    p_ext_st.add_argument("-o", "--output", dest="output", default=None, help="Write standalone style_preset JSON to this path (UTF-8)")
    p_ext_st.add_argument("--paper-style-out", dest="paper_style_out", default=None, help="Optional path to also write paper_style.json (UTF-8)")
    p_ext_st.add_argument("--preset-id", dest="preset_id", default=None, help="Custom preset_id override")
    p_ext_st.add_argument("--paper-id", dest="paper_id", default=None, help="Custom paper_id override")
    p_ext_st.add_argument("--journal-spec", dest="journal_spec", default=None, help="Optional journal_spec to embed in paper_style.json")
    p_ext_st.add_argument("--graph", dest="graph", default=None, help="Target graph name or 0-based index when extracting from .opju/.opj")
    p_ext_st.add_argument("--skip-origin", dest="skip_origin", action="store_true", default=False, help="Offline extraction for .pal/.oth without launching OriginPro")

    p_tpl = sub.add_parser("init-template", help="Print or write a UTF-8 JSON task config template for a mode (or scaffold from a local template via --from)")
    p_tpl.add_argument("mode", choices=ALL_INIT_TEMPLATE_MODES, help="Pipeline mode name")
    p_tpl.add_argument(
        "--from",
        dest="from_asset",
        default=None,
        help="Path B: Scaffold render_template (.otpu/.otp/.oth) or update_existing (.opju/.opj) bindings directly from an existing asset, or attach a .json style_preset",
    )
    p_tpl.add_argument(
        "--data",
        dest="data_source",
        default=None,
        help="Optional CSV/TSV/Excel data file to auto-map column names when scaffolding with --from",
    )
    p_tpl.add_argument(
        "--skip-origin",
        dest="skip_origin",
        action="store_true",
        default=False,
        help="Skip launching OriginPro when scaffolding from .oth/.otpu offline",
    )
    p_tpl.add_argument(
        "--data-contract",
        dest="data_contract",
        action="store_true",
        default=False,
        help="For 'chart_grammar' only: emit a clean single-table CSV/Excel 'data' + 'export' starter config (zero optional packs).",
    )
    p_tpl.add_argument(
        "-o",
        "--output",
        dest="output",
        default=None,
        help="Write template directly to path as UTF-8 (no BOM) instead of relying on shell redirection.",
    )

    p_val = sub.add_parser("validate", help="Dry-run validate a JSON task config (or '-' for stdin) without launching OriginPro")
    p_val.add_argument("config", help="Path to JSON task config file, or '-' to read JSON from stdin")
    p_val.add_argument("--journal-spec", dest="journal_spec", default=None, help="Optional journal spec override")
    p_val.add_argument("--paper-style", dest="paper_style", default=None, help="Optional paper_style.json override")
    p_val.add_argument("--expected-config-sha256", dest="expected_config_sha256", default=None, help="Verify config file SHA-256 before parsing")
    p_val.add_argument(
        "--allow-origin-extension",
        dest="allow_origin_extension",
        action="store_true",
        default=False,
        help="Validate L3 origin_extension as opt-in enabled",
    )

    p_run = sub.add_parser("run", help="Execute a JSON pipeline task specification")
    p_run.add_argument("config", help="Path to JSON task config file")
    p_run.add_argument("--expected-config-sha256", dest="expected_config_sha256", default=None, help="Verify config file SHA-256 before parsing")
    p_run.add_argument("--auto-heal", type=int, metavar="N", help="Visual repair attempts (default 2, 0 disables drafts)")
    p_run.add_argument("--visual-critic", dest="visual_critic", default=None, help="Opt-in local cmd: adapter or openai_compat visual critic")
    p_run.add_argument("--skip-origin", action="store_true", help="Offline fallback: skip OriginPro and export Source Data / offline preview")
    p_run.add_argument(
        "--journal-spec",
        dest="journal_spec",
        default=None,
        help="Journal physical layout spec (e.g. presentation_4_3, nature_single_89mm, science_single_55mm, cell_single_85mm, acs_single_3.25in, ieee_single_3.5in)",
    )
    p_run.add_argument(
        "--paper-style",
        dest="paper_style",
        default=None,
        help="Path to paper_style.json for cross-figure visual consistency (base theme, journal spec, global style overrides, canonical sample colors/markers/line styles)",
    )
    p_run.add_argument(
        "--allow-origin-extension",
        dest="allow_origin_extension",
        action="store_true",
        default=False,
        help="Explicit opt-in enabling audited L3 origin_extension (allowlisted LabTalk .ogs or isolated Python hook)",
    )
    p_run.add_argument(
        "--stage",
        dest="stage",
        action="store_true",
        default=False,
        help="Render into <output_dir>/_staging/<batch_id>/ with 1:1 visual diff & SHA-256 stage_manifest.json without touching live files",
    )
    p_run.add_argument(
        "--overwrite",
        dest="overwrite",
        action="store_true",
        default=False,
        help="Snapshot recoverable pre-overwrite backup into <output_dir>/_backups/<batch_id>/ before replacing non-pipeline or GUI-edited deliverables",
    )
    p_run.add_argument(
        "--batch-id",
        dest="batch_id",
        default=None,
        help="Explicit batch identifier for --stage or --overwrite ledgers",
    )
    p_run.add_argument(
        "--clean-delivery",
        dest="clean_delivery",
        action="store_true",
        default=False,
        help="Remove transient QA/audit process files (_qa_previews, quality_audit.json, *_repro_config.json) after successful delivery; note: removing quality_audit.json activates ERR_TARGET_EXISTS_PROTECTED on future runs into the same directory unless --overwrite is used",
    )

    p_batch = sub.add_parser("run-batch", help="Execute multiple JSON task configs in one shared Origin session")
    p_batch.add_argument("configs", nargs="*", help="Config paths")
    p_batch.add_argument("--manifest", default=None, help="Manifest JSON with configs[] or paper_manifest.json figures[]")
    p_batch.add_argument("--auto-heal", type=int, metavar="N")
    p_batch.add_argument("--visual-critic", dest="visual_critic", default=None)
    p_batch.add_argument("--skip-origin", action="store_true")
    p_batch.add_argument("--journal-spec", dest="journal_spec", default=None)
    p_batch.add_argument("--paper-style", dest="paper_style", default=None)
    p_batch.add_argument("--stage", dest="stage", action="store_true", default=False)
    p_batch.add_argument("--batch-id", dest="batch_id", default=None)
    p_batch.add_argument("--continue-on-error", dest="continue_on_error", action="store_true", default=False)
    p_batch.add_argument("--clean-delivery", dest="clean_delivery", action="store_true", default=False)
    p_batch.add_argument("--expected-config-sha256s", dest="expected_config_sha256s", default=None, help="JSON object mapping config paths to expected SHA-256 digests")

    p_dep = sub.add_parser("deploy", help="Atomically promote a verified staged batch (_staging/<batch_id>) into target output_dir with pre-deploy backup")
    p_dep.add_argument("target", help="Target output_dir (or _staging/<batch_id> directory)")
    p_dep.add_argument("--batch-id", dest="batch_id", default=None, help="Specific staged batch_id when multiple batches exist")
    p_dep.add_argument("--allow-failed-audit", dest="allow_failed_audit", action="store_true", default=False, help="Force deploy even if staged quality_audit reported errors")

    p_rb = sub.add_parser("rollback", help="Losslessly restore pre-deploy files from _backups/<batch_id> while protecting post-deploy manual GUI edits")
    p_rb.add_argument("target", help="Target output_dir (or _backups/<batch_id> directory)")
    p_rb.add_argument("--batch-id", dest="batch_id", default=None, help="Specific backup batch_id when multiple backups exist")
    p_rb.add_argument("--force", dest="force", action="store_true", default=False, help="Force rollback even if target files were manually edited after deploy")

    origin_edit_engine.add_edit_subparsers(sub)

    args = parser.parse_args()
    try:
        if args.cmd == "scan":
            out: Any = cmd_scan(args)
        elif args.cmd == "inspect":
            out = cmd_inspect(args)
        elif args.cmd == "propose":
            out = cmd_propose(args)
        elif args.cmd == "inspect-opju":
            resolved_opju_cli = origin_compat.resolve_local_origin_asset(
                args.target,
                expected_exts=(".opju", ".opj"),
            ) or Path(args.target)
            out = origin_builder.inspect_opju_origin(resolved_opju_cli)
        elif args.cmd == "audit-paper":
            out = cmd_audit_paper(args.target)
        elif args.cmd == "audit-opju":
            out = origin_builder.audit_opju_origin(
                args.target,
                skip_origin=bool(args.skip_origin),
                strict=bool(args.strict),
            )
        elif args.cmd == "export-ppt":
            raw_pages = str(getattr(args, "pages", None) or "").strip()
            pages_list = [p.strip() for p in raw_pages.split(",") if p.strip()] if raw_pages else None
            out = origin_renderer.export_opju_to_ppt_ole(
                args.target,
                args.output,
                pages=pages_list,
                slide_size=str(getattr(args, "slide_size", "16:9") or "16:9"),
                template_pptx=getattr(args, "template_pptx", None),
                overwrite=bool(getattr(args, "overwrite", False)),
                prefer_layout=bool(getattr(args, "prefer_layout", False)),
                insert_into_pptx=getattr(args, "insert_into", None),
                slide_index=getattr(args, "slide_index", None),
                ppt_mode=str(getattr(args, "ppt_mode", "origin_ole") or "origin_ole"),
                expected_src_sha256=getattr(args, "expected_src_sha256", None),
            )
        elif args.cmd == "export-compose":
            out = origin_renderer.export_compose_opju(
                args.target,
                args.output,
                layout_name=getattr(args, "layout_name", None),
                dpi=int(getattr(args, "dpi", 300) or 300),
                crop=str(getattr(args, "crop", "tight_in_page") or "tight_in_page"),
                trim_pad_px=getattr(args, "trim_pad_px", 24),
                target_width_mm=getattr(args, "width_mm", None),
                tag_size_pt=getattr(args, "tag_size_pt", None),
                layout_backend=str(getattr(args, "layout_backend", "auto") or "auto"),
                make_qa_preview=bool(getattr(args, "qa_preview", False)),
                overwrite=bool(getattr(args, "overwrite", False)),
                expected_src_sha256=getattr(args, "expected_src_sha256", None),
            )
        elif args.cmd == "sync-layout":
            parsed_panel_map = _parse_sync_panel_map_arg(getattr(args, "panel_map", None))
            out = origin_renderer.sync_compose_layout(
                args.reference_opju,
                args.target_opju,
                output_opju=getattr(args, "output", None),
                layout_name=getattr(args, "layout_name", None),
                sync_tags=bool(getattr(args, "sync_tags", True)),
                tag_size_pt=getattr(args, "tag_size_pt", None),
                panel_map=parsed_panel_map,
                export_output=getattr(args, "export_tif", None),
                dpi=int(getattr(args, "dpi", 300) or 300),
                crop=str(getattr(args, "crop", "tight_in_page") or "tight_in_page"),
                overwrite=bool(getattr(args, "overwrite", False)),
                expected_ref_sha256=getattr(args, "expected_from_sha256", None),
                expected_tgt_sha256=getattr(args, "expected_to_sha256", None),
            )
        elif args.cmd == "deploy":
            out = origin_builder.deploy_staged_batch(
                args.target,
                batch_id=args.batch_id,
                allow_failed_audit=bool(args.allow_failed_audit),
            )
        elif args.cmd == "rollback":
            out = origin_builder.rollback_deployed_batch(
                args.target,
                batch_id=args.batch_id,
                force=bool(args.force),
            )
        elif args.cmd in origin_edit_engine.EDIT_CLI_SUBCOMMANDS:
            out = origin_edit_engine.dispatch_edit_cli_args(args)
        elif args.cmd in ("doctor", "check-origin"):
            out = _run_doctor_command(
                origin_compat,
                live=bool(getattr(args, "live", False)),
                report=getattr(args, "report", None),
                force_refresh=bool(getattr(args, "force_refresh", False)),
                uff_audit=bool(getattr(args, "uff_audit", False)),
                uff_root=getattr(args, "uff_root", None),
            )
        elif args.cmd == "uff-clean":
            if bool(getattr(args, "apply", False)) and bool(getattr(args, "dry_run", False)):
                raise ValueError("ERR_INVALID_ARGUMENT: Cannot pass both --apply and --dry-run.")
            out = origin_compat.clean_origin_uff(
                uff_dir=getattr(args, "uff_root", None),
                apply=bool(getattr(args, "apply", False)),
                include_external_roots=getattr(args, "include_external_roots", ()) or (),
                remove_all_external=bool(getattr(args, "remove_all_external", False)),
                prune_stray_exports=bool(getattr(args, "prune_stray_exports", False)),
                clean_registry=not bool(getattr(args, "no_registry", False)),
                vault_dir=getattr(args, "vault_dir", None),
            )
        elif args.cmd == "uff-rollback":
            if bool(getattr(args, "apply", False)) and bool(getattr(args, "dry_run", False)):
                raise ValueError("ERR_INVALID_ARGUMENT: Cannot pass both --apply and --dry-run.")
            out = origin_compat.rollback_origin_uff(
                backup_id=getattr(args, "backup_id", None),
                backup_dir=getattr(args, "backup_dir", None),
                uff_dir=getattr(args, "uff_root", None),
                apply=bool(getattr(args, "apply", False)),
                vault_dir=getattr(args, "vault_dir", None),
            )
        elif args.cmd == "list-modes":
            grammar_modes = sorted(chart_grammar.SUPPORTED_GRAMMAR_MODES)
            domain_modes = list(CANONICAL_DOMAIN_MODES)
            js_valid = list(getattr(origin_theme, "VALID_JOURNAL_SPECS", ("presentation_4_3",)))
            sf_meta = origin_theme.scifigure_catalog_summary()
            out = {
                "total_modes": len(grammar_modes) + len(domain_modes),
                "grammar_modes": grammar_modes,
                "domain_pipeline_modes": domain_modes,
                "subtype_aliases": list(GRAMMAR_ALIAS_MODES),
                "journal_specs": js_valid,
                "scifigure_catalog_journals": sf_meta.get("total_journals", 0),
                "scifigure_catalog_publishers": sf_meta.get("total_publishers", 0),
                "style_presets": sorted(set(origin_theme.BUILTIN_STYLE_ALIASES.values())),
            }
        elif args.cmd == "list-packs":
            out = {"domain_packs": _get_packs().list_domain_packs()}
        elif args.cmd == "list-templates":
            out = origin_compat.discover_local_origin_assets(
                query=args.query,
                kind=args.kind,
                include_system=bool(args.include_system),
                max_items=int(args.limit),
            )
        elif args.cmd == "extract-style":
            out = cmd_extract_style(args)
        elif args.cmd == "init-template":
            resolved_gm = chart_grammar.resolve_grammar_mode_alias(args.mode)
            if args.from_asset:
                from_p = Path(str(args.from_asset).strip())
                from_ext = from_p.suffix.lower()
                if args.mode == "render_template":
                    tpl_obj = origin_builder.scaffold_render_template_config(
                        args.from_asset,
                        data_path=args.data_source,
                        session_fn=origin_builder.origin_session,
                        skip_origin=bool(args.skip_origin),
                    )
                elif args.mode == "update_existing":
                    tpl_obj = origin_builder.scaffold_update_existing_config(
                        args.from_asset,
                        data_path=args.data_source,
                        session_fn=origin_builder.origin_session,
                        skip_origin=bool(args.skip_origin),
                    )
                elif from_ext == ".json":
                    def _rebase_init_asset_ref(raw_ref: Any) -> str:
                        s_ref = str(raw_ref or "").strip()
                        if not s_ref:
                            return s_ref
                        cand_p = Path(s_ref)
                        if not cand_p.is_absolute():
                            cwd_cand = (Path.cwd() / cand_p).resolve()
                            if cwd_cand.exists() or "/" in s_ref or "\\" in s_ref or s_ref.lower().endswith((".json", ".csv", ".tsv", ".xlsx", ".xls")):
                                cand_p = cwd_cand
                            else:
                                return s_ref
                        else:
                            cand_p = cand_p.resolve()
                        if args.output:
                            out_dir_p = Path(args.output).resolve().parent
                            try:
                                rel_s = os.path.relpath(str(cand_p), str(out_dir_p)).replace("\\", "/")
                                return rel_s if rel_s.startswith(".") else f"./{rel_s}"
                            except ValueError:
                                return str(cand_p)
                        return str(cand_p) if Path(s_ref).is_absolute() else s_ref

                    style_ref_rebased = _rebase_init_asset_ref(args.from_asset)
                    data_ref_rebased = _rebase_init_asset_ref(args.data_source) if args.data_source else "./processed_data.csv"
                    if args.data_contract:
                        if args.mode != "chart_grammar":
                            raise ValueError(f"--data-contract applies only to 'chart_grammar' (got {args.mode!r}).")
                        tpl_obj = chart_grammar.build_data_contract_starter_template(
                            style_preset=style_ref_rebased,
                            data_source=data_ref_rebased,
                        )
                    elif resolved_gm is not None:
                        tpl_obj = chart_grammar.generate_mode_template(args.mode)
                        tpl_obj["style_preset"] = style_ref_rebased
                    else:
                        tpl_obj = copy.deepcopy(TEMPLATES[args.mode])
                        tpl_obj["style_preset"] = style_ref_rebased
                else:
                    raise ValueError(
                        f"ERR_CONFIG_VALIDATION: Cannot scaffold mode {args.mode!r} directly from {args.from_asset!r}. "
                        f"Use Path A (`extract-style \"{args.from_asset}\" -o custom_style.json`, then pass `--from custom_style.json` or set `\"style_preset\": \"./custom_style.json\"`) "
                        f"to apply its research style across all 44 modes, OR use Path B (`init-template render_template --from \"{args.from_asset}\"` for .otpu/.oth, "
                        f"`init-template update_existing --from \"{args.from_asset}\"` for .opju) for direct 1:1 structural reuse."
                    )
            elif args.data_contract:
                if args.mode != "chart_grammar":
                    raise ValueError(
                        f"--data-contract applies only to 'chart_grammar' (got {args.mode!r}); "
                        f"run 'init-template {args.mode}' without --data-contract to get its mode-specific schema."
                    )
                tpl_obj = chart_grammar.build_data_contract_starter_template()
            elif resolved_gm is not None:
                tpl_obj = chart_grammar.generate_mode_template(args.mode)
            else:
                tpl_obj = copy.deepcopy(TEMPLATES[args.mode])
            if args.output:
                out_p = Path(args.output).resolve()
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(tpl_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                out = {
                    "status": "success",
                    "mode": args.mode,
                    "output_file": str(out_p),
                    "encoding": "utf-8",
                }
            else:
                out = tpl_obj
        elif args.cmd == "validate":
            out = cmd_validate_config(
                args.config,
                journal_spec=args.journal_spec,
                paper_style=args.paper_style,
                allow_origin_extension=bool(args.allow_origin_extension),
                expected_config_sha256=getattr(args, "expected_config_sha256", None),
            )
        elif args.cmd == "run-batch":
            raw_sha_map = getattr(args, "expected_config_sha256s", None)
            parsed_sha_map: Optional[Dict[str, str]] = None
            if raw_sha_map:
                obj_sm = json.loads(raw_sha_map)
                if not isinstance(obj_sm, dict):
                    raise ValueError("ERR_CONFIG_TAMPERED: --expected-config-sha256s must be a JSON object.")
                parsed_sha_map = obj_sm
            out = cmd_run_batch(
                args.configs,
                manifest=args.manifest,
                skip_origin=bool(args.skip_origin),
                journal_spec=args.journal_spec,
                paper_style=args.paper_style,
                auto_heal=args.auto_heal,
                visual_critic=args.visual_critic,
                stage=bool(args.stage),
                batch_id=args.batch_id,
                continue_on_error=bool(args.continue_on_error),
                clean_delivery=bool(getattr(args, "clean_delivery", False)),
                expected_sha256_map=parsed_sha_map,
            )
        else:
            out = cmd_run_config(
                args.config,
                skip_origin=args.skip_origin,
                journal_spec=args.journal_spec,
                paper_style=args.paper_style,
                auto_heal=args.auto_heal,
                allow_origin_extension=bool(args.allow_origin_extension),
                stage=bool(args.stage),
                overwrite=bool(args.overwrite),
                batch_id=args.batch_id,
                visual_critic=getattr(args, "visual_critic", None),
                clean_delivery=bool(getattr(args, "clean_delivery", False)),
                expected_config_sha256=getattr(args, "expected_config_sha256", None),
            )
    except Exception as exc:
        if args.debug_traceback:
            raise
        cfg_ref = getattr(args, "config", None) or getattr(args, "target", None)
        out = _format_cli_exception(exc, cmd=args.cmd, config_path=cfg_ref)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        sys.exit(2)

    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.cmd == "validate" and isinstance(out, dict) and out.get("status") != "valid":
        sys.exit(2)
    if args.cmd == "propose" and isinstance(out, dict) and out.get("status") == "error":
        sys.exit(2)
    if args.cmd in ("run", "run-batch", "deploy", "rollback", "audit-opju", "audit-paper", "export-ppt", "export-compose", "sync-layout") and isinstance(out, dict) and out.get("status") not in ("success", "preflight_only"):
        sys.exit(2)
    if args.cmd in ("inspect-project", "preview-graph", "plan-edit", "apply-edit", "undo-edit") and isinstance(out, dict) and out.get("status") != "success":
        sys.exit(2)


if __name__ == "__main__":
    if _args_no_dbg and _args_no_dbg[0] == "mcp-worker":
        _run_mcp_worker()
    else:
        main()
