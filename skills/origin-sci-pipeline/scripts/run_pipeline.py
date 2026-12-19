from __future__ import annotations

import argparse
import base64
import copy
import io
import json
import os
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
from typing import Any, Dict, List, Mapping, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
PRESET_DIR = SKILL_ROOT / "presets"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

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
    if (not _has_help) and _args_no_dbg in (["doctor"], ["check-origin"]):
        import origin_compat as _oc_fast

        print(json.dumps(_oc_fast.detect_installed_origins(), ensure_ascii=False, indent=2))
        sys.exit(0)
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
    if (not _has_help) and len(_args_no_dbg) > 1 and _args_no_dbg[0] in ("doctor", "check-origin", "list-packs"):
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
                "Subcommands: doctor, check-origin, list-modes, list-packs, list-templates, scan, inspect, inspect-opju, audit-opju, extract-style, init-template, validate, run, run-batch, deploy, rollback, inspect-project, preview-graph, plan-edit, apply-edit, undo-edit, mcp-worker.\n"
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
_load_plain_tabular_sheet = tc.load_dataframe_sheet
_load_strict_tabular_table = tc.load_strict_table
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
            while True:
                try:
                    line = requests.get(timeout=idle_s)
                except queue.Empty:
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
                    os.chdir(initial_cwd)
                    origin_builder.set_active_style(None)
                    capture = io.StringIO()
                    exit_code = 0
                    with contextlib.redirect_stdout(capture):
                        if raw_args[0] in edit_cmds:
                            import origin_edit_engine as _oee_worker

                            exit_code = int(_oee_worker.run_edit_cli(raw_args))
                        else:
                            sys.argv = [str(SCRIPT_DIR / "run_pipeline.py")] + list(raw_args)
                            try:
                                main()
                            except SystemExit as se:
                                exit_code = int(se.code) if isinstance(se.code, int) else (0 if se.code is None else 2)
                    payload = _parse_captured_json_object(capture.getvalue())
                    print(
                        json.dumps({"id": req_id, "cli_exit_code": exit_code, "result": payload}, ensure_ascii=False),
                        flush=True,
                    )
                except Exception as exc:
                    print(
                        json.dumps(
                            {
                                "id": req.get("id") if isinstance(req, dict) else None,
                                "cli_exit_code": 2,
                                "result": {
                                    "status": "error",
                                    "error_code": "ERR_WORKER_PROTOCOL",
                                    "detail": str(exc)[:240],
                                },
                            },
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                finally:
                    try:
                        os.chdir(initial_cwd)
                    except OSError:
                        pass
                    try:
                        origin_builder.set_active_style(None)
                    except Exception:
                        pass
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


def _inspect_tabular_fallback(target_p: Path, *, suggest: bool = False) -> Dict[str, Any]:
    """Inspect categorical/grouped CSV/TSV/Excel tables when spectrum XY inspection is not applicable."""
    import pandas as pd

    sheet_names: Optional[List[str]] = None
    if target_p.suffix.lower() in (".xlsx", ".xls", ".xlsm"):
        with pd.ExcelFile(target_p) as xf:
            sheet_names = [str(s) for s in xf.sheet_names]
    df = _load_plain_tabular_sheet(target_p)
    columns_info: List[Dict[str, Any]] = []
    for col in df.columns:
        ser = df[col]
        num = pd.to_numeric(ser, errors="coerce")
        valid_num = num.dropna()
        non_null = ser.dropna()
        info: Dict[str, Any] = {
            "name": str(col),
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
        out["chart_recommendation"] = _recommend_table_chart(target_p, df, columns_info)
    if sheet_names is not None:
        out["sheets"] = sheet_names
    return out


def _recommend_table_chart(path, df, columns):
    """Map header names directly to the existing file-bound grammar, without guessing units."""
    numeric = [c for c in columns if c["kind"] == "numeric"]
    cats = [c for c in columns if c["kind"] == "categorical" and c["non_null"]]
    headers = " ".join(c["name"] for c in columns).lower()
    preset = "style_publication_minimal"
    if re.search(r"voltage|capacity|mah|电压|容量|current|potential|impedance|电流", headers):
        preset = "style_electrochem"
    elif re.search(r"wavelength|raman|binding energy|cm[-⁻]1|cm⁻¹|wavenumber|波长|波数", headers):
        preset = "style_spectroscopy"
    elif re.search(r"stress|strain|mpa|gpa|应力|应变", headers):
        preset = "style_mechanics"
    group = next((c for c in cats if re.fullmatch(r"sample(_id)?|group|series|condition|样品|组别", c["name"], re.I)
                  and 1 < c["unique_count"] < c["non_null"]), None) if len(numeric) == 2 else None
    category = cats[0] if not group and cats and (columns[0] in cats or len(numeric) == 1) else None
    x = category or (numeric[0] if numeric else None)
    ys = [c for c in numeric if c is not x]
    if not ys:
        return {"mode": None, "style_preset": preset, "starter_config": None,
                "advice": ["Choose an X column and at least one numeric Y column."]}
    x_name = x["name"]
    long_names = bool(category and max(df[tc.resolve_column(df, x_name)].dropna().astype(str).str.len(), default=0) > 14)
    log_axes = []
    if not category and x["min"] > 0 and x["max"] / x["min"] >= 1000:
        log_axes.append("x")
    minimum = min(c["min"] for c in ys)
    if minimum > 0 and max(c["max"] for c in ys) / minimum >= 1000:
        log_axes.append("y1")
    advice = []
    count = group["unique_count"] if group else len(ys)
    if count > 6:
        advice.append("Split into panels or use waterfall for related curves.")
    if long_names:
        advice.append("Use horizontal bars for long category names.")
    if log_axes:
        advice.append("Consider log10 on " + ", ".join(log_axes) + " after checking units.")
    layer = {"mark": "bar_grouped_gradient" if category else "line_scatter",
             "input_file": "./" + path.name, "x_col": x_name,
             "series": [{"name": c["name"], "y_col": c["name"]} for c in ys]}
    if category:
        layer["clean_sample_prefix"] = False
    panel = {"panel_id": "a", "x_axis": {"label": x_name},
             "y1_axis": {"label": ", ".join(c["name"] for c in ys)}, "layers": [layer]}
    if group:
        panel.pop("layers")
        panel["data"] = {"source": layer["input_file"], "x": x_name, "y": ys[0]["name"],
                         "group": group["name"], "mark": "line_scatter"}
    starter = {"mode": "chart_grammar", "title": path.stem, "style_preset": preset,
               "output_dir": "./out_figure", "panels": [panel]}
    return {"mode": starter["mode"], "mark": layer["mark"], "style_preset": preset,
            "series_count": count, "log10": bool(log_axes), "log10_axes": log_axes,
            "facet": count > 6, "horizontal_bar": long_names, "advice": advice, "starter_config": starter}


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
        return p.resolve()
    base_p = Path(base_dir)
    cand_cfg = (base_p / p).resolve()
    if cand_cfg.exists():
        return cand_cfg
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
            return cand_cwd
    return cand_cfg


_CONFIG_SCALAR_PATH_KEYS = frozenset(
    {"input_file", "matrix_file", "file_path", "file", "isotherm_file", "psd_file", "reference_image"}
)
_CONFIG_LIST_PATH_KEYS = frozenset({"files", "replicates"})
_CONFIG_NESTED_DICT_KEYS = frozenset({"left_y", "right_y", "main", "inset", "sub_spec", "side_panel", "data"})
_CONFIG_NESTED_LIST_KEYS = frozenset({"panels", "layers", "insets", "tracks", "series", "curves", "samples", "groups", "datasets"})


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


def _build_portable_repro_config(cfg: Dict[str, Any], repro_dir: Path) -> Dict[str, Any]:
    """Create a self-contained reproducible config whose paths resolve cleanly from `repro_dir`."""
    orig_base = Path(cfg["_config_dir"]).resolve() if cfg.get("_config_dir") else None
    repro = copy.deepcopy({k: v for k, v in cfg.items() if not str(k).startswith("_")})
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
        if "y_err_col" in sp and "y_err" not in sp:
            sp["y_err"] = sp["y_err_col"]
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
            panel_entry: Dict[str, Any] = {
                "panel_id": "panel_a",
                "x_axis": x_ax_d,
                "y1_axis": y1_ax_d,
                "layers": [
                    {
                        "mark": str(data_blk.get("mark") or work_cfg.get("mark") or "line_scatter"),
                        "series": built_series,
                    }
                ],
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
                if work_cfg.get("_config_dir"):
                    sub_c.setdefault("_config_dir", work_cfg["_config_dir"])
                sub_c["mode"] = sub_c.pop("panel_mode")
                pre_sub, sub_lt, sub_st, sub_notes = _preload_grammar_config_data(sub_c, findings)
                pre_sub["panel_mode"] = pre_sub.pop("mode")
                pre_sub.pop("_config_dir", None)
                p_cfg.clear()
                p_cfg.update(pre_sub)
                loaded_tables.update(sub_lt)
                for k_s, v_s in sub_st.items():
                    summary_tables[f"P{p_idx+1}_{k_s}"] = v_s
                audit_notes.extend(sub_notes)
            elif isinstance(p_cfg.get("data"), dict) and p_cfg["data"].get("source") and not p_cfg.get("layers"):
                sub_c = {"mode": "chart_grammar", "data": copy.deepcopy(p_cfg["data"])}
                if work_cfg.get("_config_dir"):
                    sub_c["_config_dir"] = work_cfg["_config_dir"]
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
                    mk = str(l_cfg.get("mark", "line_scatter")).lower()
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
                                sx, sy = _extract_1d_xy_from_file_item(
                                    s_it, l_cfg, base_dir=cfg_base_dir, findings=findings
                                )
                                s_it["x"] = sx
                                s_it["y"] = sy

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
    """Construct a fresh patch from permitted leaves. Never merge arbitrary nested objects."""
    if not isinstance(hint, dict):
        return cfg, {}
    patch = {}
    if hint.get("legend_style") == "interior_top" and cfg.get("legend_style") != "none":
        patch["legend_style"] = "interior_top"
    style = hint.get("style_overrides") or {}
    if isinstance(style, dict):
        typo = style.get("typography")
        if isinstance(typo, dict):
            for k in ("tick_label_pt", "legend_pt", "callout_pt"):
                v = typo.get(k)
                if type(v) in (float, int) and 6 <= v <= 32:
                    patch.setdefault("style_overrides", {}).setdefault("typography", {})[k] = v
        colors = style.get("series_palette")
        if (not cfg.get("paper_style") and isinstance(colors, list) and colors
                and all(isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c) for c in colors)):
            patch.setdefault("style_overrides", {})["series_palette"] = list(colors)
    layout = hint.get("layout")
    if isinstance(layout, dict) and cfg.get("layout"):
        for k in ("gap_mm", "margins_mm"):
            v = layout.get(k)
            if k == "gap_mm" and type(v) in (int, float) and 0 <= v <= 20:
                patch.setdefault("layout", {})[k] = v
            elif k == "margins_mm" and isinstance(v, dict):
                for edge in ("top", "bottom", "left", "right"):
                    if type(v.get(edge)) in (int, float) and 0 <= v[edge] <= 30:
                        patch.setdefault("layout", {}).setdefault(k, {})[edge] = v[edge]
    export = hint.get("export")
    export_key = "export_spec" if isinstance(cfg.get("export_spec"), dict) else "export"
    if isinstance(export, dict) and export.get("crop") in ("page", "tight_in_page"):
        current = cfg.get(export_key) or {}
        if (export["crop"] == "page" and current.get("trim_pad_px", cfg.get("trim_pad_px")) is None
                or export["crop"] == "tight_in_page" and not (current.get("crop") or cfg.get("journal_spec"))):
            patch[export_key] = {"crop": export["crop"]}

    def merge(dst, src):
        for key, val in src.items():
            if isinstance(val, dict) and isinstance(dst.get(key), dict):
                merge(dst[key], val)
            else:
                dst[key] = copy.deepcopy(val)

    if not patch:
        return cfg, {}
    trial = copy.deepcopy(cfg)
    merge(trial, patch)
    if "legend_style" in patch:
        for panel in trial.get("panels") or []:
            if panel.get("legend_style") and panel["legend_style"] != "none":
                panel["legend_style"] = patch["legend_style"]
    palette = patch.get("style_overrides", {}).get("series_palette")
    if palette:
        for index, (_, item) in enumerate(chart_grammar._iter_cfg_series_dicts(trial)):
            if item.get("color"):
                item["color"] = palette[index % len(palette)]
    return trial, patch


_VISUAL_PATCH_KEYS = (
    "legend_style",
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


def _redact_visual_critic_text(value: Any) -> str:
    text = str(value or "")
    secret = str(os.environ.get("ORIGINSCI_CRITIC_API_KEY") or "")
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
    context = {
        "preview_jpg_path": str(preview_jpg_path or ""),
        "preview_metadata": meta_clean,
        "visual_report": dict(visual_report or {}),
        "allowed_patch_keys": list(_VISUAL_PATCH_KEYS),
        "mode": str(mode or ""),
    }
    try:
        if raw.startswith("cmd:"):
            if in_mcp:
                return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="mcp_cmd_forbidden")
            command = raw[4:].strip()
            if not command:
                raise ValueError("ERR_VISUAL_CRITIC_SPEC")
            argv = shlex.split(command, posix=(os.name != "nt"))
            if not argv:
                raise ValueError("ERR_VISUAL_CRITIC_SPEC")
            proc = subprocess.run(
                argv,
                input=(json.dumps(context, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=max(1.0, float(os.environ.get("ORIGINSCI_VISUAL_CRITIC_TIMEOUT_S", "30") or "30")),
                shell=False,
                check=False,
            )
            if proc.returncode != 0:
                return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="process_failed")
            raw_out = proc.stdout.decode("utf-8", errors="strict").strip()
        elif raw == "openai_compat":
            base_url = str(os.environ.get("ORIGINSCI_CRITIC_BASE_URL") or "").strip()
            model = str(os.environ.get("ORIGINSCI_CRITIC_MODEL") or "").strip()
            api_key = str(os.environ.get("ORIGINSCI_CRITIC_API_KEY") or "").strip()
            if not base_url or not model or not api_key:
                return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code="config_missing")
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
            with urllib.request.urlopen(req, timeout=max(1.0, float(os.environ.get("ORIGINSCI_VISUAL_CRITIC_TIMEOUT_S", "30") or "30"))) as resp:
                if int(getattr(resp, "status", 200)) != 200:
                    return {}, _visual_critic_receipt("error", time.perf_counter() - t0, error_code=f"http_{int(resp.status)}")
                outer = json.loads(resp.read().decode("utf-8"))
            content = (((outer.get("choices") or [{}])[0].get("message") or {}).get("content") or "") if isinstance(outer, dict) else ""
            raw_out = str(content).strip()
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
    for iteration in range(1, budget + 1):
        before = metrics(audit)
        if not before["codes"] or any(f["code"] not in before["codes"] for f in audit["blocking_errors"]):
            break
        chosen_key = None
        for hint in audit.get("aesthetics_hints", []):
            if hint["code"] not in before["codes"]:
                continue
            if hint["code"] == "WARN_DATA_COMPRESSED":
                continue
            trial, patch = _apply_visual_patch(cfg, hint.get("config_patch_hint"))
            if not patch or trial == cfg:
                continue
            attempt_key = (hint["code"], json.dumps(patch, sort_keys=True))
            if attempt_key in rejected_attempts:
                continue
            chosen_key = attempt_key
            break
        else:
            break
        entry = {"round": iteration, "trigger": hint["code"], "patch": patch, "before": before, "accepted": False}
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
        def draft(candidate):
            draft_counter["n"] += 1
            with tempfile.TemporaryDirectory(prefix="originsci_qa_") as tmp:
                aud = _render_grammar_pass(
                    candidate, Path(tmp), raw_out_dir, skip_origin, [], draft=True,
                    loaded_tables=tables, summary_tables=summaries, audit_notes=[],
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
        result = _render_grammar_pass(
            best, out_dir, raw_out_dir, skip_origin, findings,
            loaded_tables=tables, summary_tables=summaries, audit_notes=notes,
            origin_extension=origin_extension, history=history, repro=repro,
            visual_critic_receipt=critic_receipt,
        )
    if budget and not skip_origin:
        result["origin_session_stats"] = origin_builder.get_shared_origin_session_stats()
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


def _load_preflight_config(
    cfg_p: Path,
    *,
    journal_spec: Optional[str] = None,
    paper_style: Optional[str | Path | Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], str, Path]:
    """Shared side-effect-free config gate for `run` and `validate`: root type, mode inference/support, output_dir.

    Raises before any directory is created so an invalid config never leaves an empty `output_dir` behind.
    """
    if not cfg_p.exists():
        raise FileNotFoundError(f"Config file not found: {cfg_p}")
    cfg = json.loads(cfg_p.read_text(encoding="utf-8-sig"))
    if not isinstance(cfg, dict):
        raise ValueError(f"ERR_CONFIG_ROOT_TYPE: Root JSON value must be an object, got {type(cfg).__name__}.")
    if "auto_heal" in cfg:
        _heal_budget(cfg["auto_heal"])
    cfg["_config_dir"] = str(cfg_p.parent)
    if paper_style is not None:
        if isinstance(paper_style, dict):
            cfg["paper_style"] = copy.deepcopy(paper_style)
        else:
            ps_tok = str(paper_style).strip()
            if ps_tok:
                ps_cand = Path(ps_tok)
                cfg["paper_style"] = str(ps_cand.resolve()) if ps_cand.exists() else ps_tok
    if journal_spec:
        cfg["journal_spec"] = str(journal_spec).strip()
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
) -> Dict[str, Any]:
    paths, manifest_path = _resolve_batch_configs(configs, manifest)
    started = time.perf_counter()
    items: List[Dict[str, Any]] = []
    succeeded = failed = 0
    session_ctx = origin_builder.shared_origin_session(strict_isolation=True) if not skip_origin else nullcontext()
    with session_ctx:
        for cfg_path in paths:
            t0 = time.perf_counter()
            origin_builder.set_active_style(None)
            try:
                result = cmd_run_config(
                    cfg_path,
                    skip_origin=skip_origin,
                    journal_spec=journal_spec,
                    paper_style=paper_style,
                    auto_heal=auto_heal,
                    visual_critic=visual_critic,
                    stage=stage,
                    batch_id=batch_id,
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
) -> Dict[str, Any]:
    if auto_heal is not None:
        _heal_budget(auto_heal)
    cfg_p = Path(config_path).resolve()
    cfg, mode, target_out_dir = _load_preflight_config(cfg_p, journal_spec=journal_spec, paper_style=paper_style)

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
                    else:
                        origin_project_io.sync_non_success_sandbox_audit_to_target(
                            sandbox_dir=sandbox_dir,
                            target_out_dir=target_out_dir,
                            run_payload=run_res,
                            overwrite=eff_overwrite,
                        )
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


def _format_cli_exception(
    exc: BaseException,
    *,
    cmd: Optional[str] = None,
    config_path: Optional[str | Path] = None,
    execution_mode: str = "error",
) -> Dict[str, Any]:
    """Convert unhandled CLI exceptions into concise, machine-readable JSON diagnostics with actionable hints."""
    msg = str(exc).strip() or exc.__class__.__name__
    err_code = "ERR_PIPELINE_RUNTIME"
    field_path: Optional[str] = None
    hint = "Inspect the message above and run 'validate <task_config.json>' before re-running."
    valid_options: Optional[List[str]] = None

    if isinstance(exc, OriginExtensionError):
        err_code = exc.code
        field_path = "origin_extension"
        msg = exc.detail
        hint = "Pass --allow-origin-extension on native runs (never with --skip-origin) and verify relative path, sha256, and LabTalk allowlist."
    elif isinstance(exc, UnicodeDecodeError):
        err_code = "ERR_CONFIG_ENCODING"
        field_path = str(config_path) if config_path else "config"
        hint = (
            "The config file is not valid UTF-8 (PowerShell 5.1 '>' redirection writes UTF-16LE BOM). "
            "Re-create it with 'init-template <mode> -o task_config.json' or re-save as UTF-8."
        )
    elif isinstance(exc, json.JSONDecodeError):
        err_code = "ERR_CONFIG_JSON_SYNTAX"
        field_path = f"line {exc.lineno}, col {exc.colno}"
        hint = "Fix JSON syntax (check commas, quotes, and escape Windows backslashes as '/' or '\\\\')."
    elif isinstance(exc, FileNotFoundError):
        err_code = "ERR_FILE_NOT_FOUND"
        hint = "Verify the file path exists. Relative paths resolve against task_config.json's parent directory."
    elif isinstance(exc, ModuleNotFoundError):
        err_code = "ERR_DEPENDENCY_MISSING"
        hint = "Install required packages: pip install numpy scipy pandas openpyxl pillow matplotlib (plus originpro on Windows)."
    else:
        m_code = re.match(r"^(ERR_[A-Z0-9_]+)\s*:\s*(.*)$", msg, flags=re.DOTALL)
        if m_code:
            err_code = m_code.group(1)
            msg = m_code.group(2).strip() or msg
        elif isinstance(exc, KeyError):
            err_code = "ERR_MISSING_KEY"
            field_path = str(exc.args[0]) if exc.args else None
            hint = "Check required keys using 'init-template <mode> -o task_config.json'."
        elif isinstance(exc, (ValueError, TypeError)):
            err_code = "ERR_CONFIG_VALIDATION"

        low_msg = msg.lower()
        if "unsupported pipeline mode" in low_msg:
            err_code = "ERR_UNSUPPORTED_MODE"
            field_path = "mode"
            valid_options = list(CANONICAL_ALL_MODES)
            hint = "Choose one of 'valid_options' or run 'list-modes'."
        elif "journal_spec" in low_msg:
            if err_code == "ERR_CONFIG_VALIDATION":
                err_code = "ERR_JOURNAL_SPEC"
            field_path = field_path or "journal_spec"
            valid_options = list(getattr(origin_theme, "VALID_JOURNAL_SPECS", ()))
            hint = "Use one of 'valid_options' for --journal-spec / journal_spec."
        elif "column" in low_msg and ("not found" in low_msg or "available" in low_msg):
            if err_code == "ERR_CONFIG_VALIDATION":
                err_code = "ERR_DATA_COLUMN_NOT_FOUND"
            field_path = field_path or "data"
            hint = "Run 'inspect <data_file>' first to verify exact column headers and units."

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
    }
    if cmd:
        out["command"] = cmd
    if config_path:
        out["config_file"] = str(config_path)
    if field_path:
        out["field_path"] = field_path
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
) -> Dict[str, Any]:
    """
    Zero-Origin dry-run validator for `task_config.json` across all 44 modes + grammar aliases.
    Validates JSON encoding/syntax, mode, paths, style cascade, data contract, layout, export_spec,
    `render_template`/`update_existing`/`compose_figure`, and `origin_extension` preflight
    without launching OriginPro or creating output directories.
    """
    cfg_p = Path(config_path).resolve()
    try:
        cfg, mode, out_dir = _load_preflight_config(cfg_p, journal_spec=journal_spec, paper_style=paper_style)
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
            summary = {
                **summary,
                "layout_name": norm_cfg["layout_name"],
                "panel_count": len(norm_cfg["panels"]),
                "panel_tags": norm_cfg["panel_tags"],
                "canvas_lu": preflight_plan.get("canvas_lu"),
                "export_spec": pre_meta["export_spec"],
            }
        elif chart_grammar.resolve_grammar_mode_alias(mode) is not None:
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
            summary = {
                **summary,
                "title": fig_spec.title,
                "panel_count": len(fig_spec.panels),
                "series_count": sum(len(ly.series) for p in fig_spec.panels for ly in p.layers),
                "journal_spec": js_name,
                "paper_id": ps_norm["paper_id"] if ps_norm else None,
                "export_spec": exp_spec,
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
            return {
                "status": "error",
                "execution_mode": "validate_only",
                "mode": effective_mode,
                "config_file": str(cfg_p),
                "resolved_output_dir": str(out_dir),
                "error_code": first_code or "ERR_SEMANTIC_VALIDATION",
                "message": first_msg or "Blocking validation error.",
                "hint": "Resolve the blocking finding(s) in task_config.json before calling 'run'.",
                "blocking_errors": blocking,
                "warnings": warnings_list,
                "findings": findings,
                "summary": summary,
            }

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

    sub.add_parser("doctor", help="Detect installed Origin versions, active COM server, User Files templates, Python runtime, and compatibility tier")
    sub.add_parser("check-origin", help="Alias for 'doctor': inspect Origin multi-version compatibility")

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

    p_val = sub.add_parser("validate", help="Dry-run validate a JSON task config without launching OriginPro")
    p_val.add_argument("config", help="Path to JSON task config file")
    p_val.add_argument("--journal-spec", dest="journal_spec", default=None, help="Optional journal spec override")
    p_val.add_argument("--paper-style", dest="paper_style", default=None, help="Optional paper_style.json override")
    p_val.add_argument(
        "--allow-origin-extension",
        dest="allow_origin_extension",
        action="store_true",
        default=False,
        help="Validate L3 origin_extension as opt-in enabled",
    )

    p_run = sub.add_parser("run", help="Execute a JSON pipeline task specification")
    p_run.add_argument("config", help="Path to JSON task config file")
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
            out = origin_compat.detect_installed_origins()
        elif args.cmd == "list-modes":
            grammar_modes = sorted(chart_grammar.SUPPORTED_GRAMMAR_MODES)
            domain_modes = list(CANONICAL_DOMAIN_MODES)
            js_valid = list(getattr(origin_theme, "VALID_JOURNAL_SPECS", ("presentation_4_3",)))
            out = {
                "total_modes": len(grammar_modes) + len(domain_modes),
                "grammar_modes": grammar_modes,
                "domain_pipeline_modes": domain_modes,
                "subtype_aliases": list(GRAMMAR_ALIAS_MODES),
                "journal_specs": js_valid,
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
            )
        elif args.cmd == "run-batch":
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
    if args.cmd in ("run", "run-batch", "deploy", "rollback", "audit-opju", "audit-paper") and isinstance(out, dict) and out.get("status") not in ("success", "preflight_only"):
        sys.exit(2)
    if args.cmd in ("inspect-project", "preview-graph", "plan-edit", "apply-edit", "undo-edit") and isinstance(out, dict) and out.get("status") != "success":
        sys.exit(2)


if __name__ == "__main__":
    if _args_no_dbg and _args_no_dbg[0] == "mcp-worker":
        _run_mcp_worker()
    else:
        main()
