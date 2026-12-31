"""
origin_project_io.py - Copy-First OriginPro Project Lifecycle, Template Staging, Writeback & Reopen Verification Engine.

Owns non-destructive `.opju`/`.opj` working-copy creation, `.otpu` template workbook population,
DataRange/Matrix binding snapshots, transactional worksheet column updates, gated atomic writeback,
Project Explorer BFS/LayoutPage composition staging, and post-save read-only reopen verification.

Layering invariant (L1 leaf): imports only stdlib, `layout_solver`, `origin_compat`, `origin_theme`, and
`tabular_core` at top level (zero top-level `numpy`/`pandas`; never `origin_renderer` or `chart_grammar`).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import layout_solver as ls
import origin_compat as oc
import origin_theme as ot
import tabular_core as tc


def activate_layer(op: Any, gp: Any, layer_num_1based: int = 1) -> None:
    """Explicitly activate `gp` and set `page.active` so LabTalk commands hit the intended layer."""
    op.lt_exec(f'win -a "{gp.name}"; page.active = {int(layer_num_1based)};')


def sanitize_file_stem(name: str, default: str = "SciOrigin_Figure") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._ ")
    return cleaned or default


def extract_error_code(exc: BaseException, default_code: str) -> str:
    msg = str(exc or "").strip()
    m = re.match(r"^(ERR_[A-Z0-9_]+)\b", msg)
    if m:
        return m.group(1)
    m_any = re.search(r"\b(ERR_[A-Z0-9_]+)\b", msg)
    return m_any.group(1) if m_any else default_code


def norm_axis_target(
    layer_num: int,
    axis: str,
    *,
    invert: Optional[bool] = None,
    scale: Optional[str] = None,
    limits: Optional[Sequence[float]] = None,
    auto_padded: bool = False,
) -> Dict[str, Any]:
    lim_out: Optional[List[float]] = None
    if limits is not None and len(limits) == 2 and not auto_padded:
        lo, hi = float(limits[0]), float(limits[1])
        if math.isfinite(lo) and math.isfinite(hi):
            lim_out = [min(lo, hi), max(lo, hi)]
    rec: Dict[str, Any] = {
        "layer_num": int(layer_num),
        "axis": str(axis).strip().lower(),
        "invert": (bool(invert) if invert is not None else None),
        "scale": (str(scale) if scale is not None else None),
        "limits": lim_out,
    }
    if auto_padded:
        rec["auto_padded"] = True
    return rec


def build_axis_targets_from_graph_snap(g_snap: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Derive non-None `axis_targets` (`scale`, `invert`) from non-overlay layers of a graph snapshot."""
    if not isinstance(g_snap, dict):
        return []
    targets: List[Dict[str, Any]] = []
    for ly in (g_snap.get("layers") or []):
        if not isinstance(ly, dict) or ly.get("is_typography_overlay"):
            continue
        lnum = int(ly.get("layer_num", 1))
        axes_m = ly.get("axes") if isinstance(ly.get("axes"), dict) else {}
        for ax_nm in ("x", "y"):
            ax_d = axes_m.get(ax_nm) if isinstance(axes_m.get(ax_nm), dict) else {}
            sc = ax_d.get("scale")
            inv = ax_d.get("invert")
            if sc is not None or inv is not None:
                targets.append(
                    norm_axis_target(
                        lnum,
                        ax_nm,
                        invert=(bool(inv) if inv is not None else None),
                        scale=(str(sc) if sc is not None else None),
                        limits=None,
                    )
                )
    return targets


def build_opju_snapshot(
    *,
    capture: str,
    project_path: Optional[str],
    reopen_verified: Optional[bool],
    primary_graph: Optional[str],
    graph_entries: Sequence[Dict[str, Any]],
    exports: Sequence[Dict[str, Any]],
    primary_layout: Optional[Dict[str, Any]] = None,
    layouts: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Assemble the uniform v8.7/v9.0 `opju_snapshot` payload consumed by `validator.audit_rendered_deliverables`."""
    snap: Dict[str, Any] = {
        "schema_version": 1,
        "capture": str(capture),
        "project_path": str(project_path) if project_path else None,
        "reopen_verified": reopen_verified,
        "primary_graph": str(primary_graph) if primary_graph else None,
        "graphs": [dict(g) for g in graph_entries],
        "exports": [dict(e) for e in exports],
    }
    if primary_layout is not None:
        snap["primary_layout"] = dict(primary_layout)
    if layouts is not None:
        snap["layouts"] = [dict(ly) for ly in layouts]
    return snap


# ---------------------------------------------------------------------------
# Native Template Workbook, Graph Binding Snapshot & Copy-First Project Engine
# ---------------------------------------------------------------------------

_DESIGNATION_TO_LETTER: Dict[str, str] = {
    "X": "X",
    "Y": "Y",
    "Z": "Z",
    "XERR": "M",
    "X_ERR": "M",
    "M": "M",
    "YERR": "E",
    "Y_ERR": "E",
    "E": "E",
    "L": "L",
    "LABEL": "L",
    "NONE": "N",
    "N": "N",
}

_ORIGIN_COL_TYPE_TO_DESIGNATION: Dict[int, str] = {
    0: "Y",
    1: "None",
    2: "YErr",
    3: "X",
    4: "L",
    5: "Z",
    6: "XErr",
}

_ORIGIN_SCALE_CODE_TO_NAME: Dict[int, str] = {
    1: "linear",
    2: "log10",
    3: "probability",
    4: "probit",
    5: "reciprocal",
    6: "offset_reciprocal",
    7: "logit",
    8: "ln",
    9: "log2",
}

_MATRIX_PLOT_TYPE_CODES = frozenset({103, 105, 220, 226})


def _normalize_designation_letter(raw: Optional[str]) -> str:
    tok = str(raw if raw is not None else "Y").strip().upper()
    if tok not in _DESIGNATION_TO_LETTER:
        raise ValueError(
            f"Unsupported Origin column designation {raw!r}; expected one of X, Y, Z, XErr, YErr, L, None."
        )
    return _DESIGNATION_TO_LETTER[tok]


def extract_strict_column_values(table_obj: Any, source_ref: Any) -> List[Any]:
    """
    Extract exact row-preserving column values from strict table dicts
    (`{"columns", "data", "by_index", "nrows", "ncols"}`), a `pd.DataFrame`, or a plain column dict.
    """
    if isinstance(source_ref, bool):
        raise ValueError("ERR_COLUMN_NOT_FOUND: Boolean value is not a valid column index or name.")

    if isinstance(table_obj, dict) and "data" in table_obj and "by_index" in table_obj:
        if isinstance(source_ref, int):
            by_idx = table_obj["by_index"]
            if source_ref < 0 or source_ref >= len(by_idx):
                raise KeyError(
                    f"ERR_COLUMN_NOT_FOUND: Column index {source_ref} out of range (ncols={len(by_idx)})."
                )
            return list(by_idx[source_ref])
        key = str(source_ref)
        data_map = table_obj["data"]
        if key not in data_map:
            raise KeyError(
                f"ERR_COLUMN_NOT_FOUND: Column header {key!r} not found in loaded table (available={list(table_obj.get('columns', []))})."
            )
        return list(data_map[key])

    pd_mod = sys.modules.get("pandas")
    if pd_mod is not None and isinstance(table_obj, pd_mod.DataFrame):
        if isinstance(source_ref, int):
            if source_ref < 0 or source_ref >= len(table_obj.columns):
                raise KeyError(f"ERR_COLUMN_NOT_FOUND: Column index {source_ref} out of range.")
            return table_obj.iloc[:, source_ref].tolist()
        key = str(source_ref)
        if key not in table_obj.columns:
            raise KeyError(f"ERR_COLUMN_NOT_FOUND: Column {key!r} not found in DataFrame.")
        return table_obj[key].tolist()

    if isinstance(table_obj, dict):
        if isinstance(source_ref, int):
            keys = list(table_obj.keys())
            if source_ref < 0 or source_ref >= len(keys):
                raise KeyError(f"ERR_COLUMN_NOT_FOUND: Column index {source_ref} out of range.")
            return list(table_obj[keys[source_ref]])
        key = str(source_ref)
        if key not in table_obj:
            raise KeyError(f"ERR_COLUMN_NOT_FOUND: Column {key!r} not found in table dict.")
        return list(table_obj[key])

    raise TypeError(f"Unsupported loaded table object type: {type(table_obj).__name__}")


_extract_strict_column_values = extract_strict_column_values


def _is_missing_cell(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, float) and math.isnan(val):
        return True
    np_mod = sys.modules.get("numpy")
    if np_mod is not None and isinstance(val, (np_mod.floating,)) and math.isnan(float(val)):
        return True
    if isinstance(val, str) and val.strip() == "":
        return True
    return False


def _prepare_origin_column_values(
    raw_values: Sequence[Any],
    *,
    missing: str = "error",
) -> Tuple[List[Any], bool, int]:
    """
    Validate and convert row-preserving values for Origin worksheet injection.
    Returns `(prepared_values, is_numeric, valid_non_missing_count)`.
    Rejects `Inf`/`-Inf` unconditionally; rejects `None`/`NaN`/empty when `missing == 'error'`.
    """
    miss_mode = str(missing or "error").strip().lower()
    if miss_mode not in ("error", "keep"):
        raise ValueError(f"Unsupported missing policy {missing!r}; expected 'error' or 'keep'.")

    has_string = False
    has_numeric = False
    for idx, v in enumerate(raw_values):
        if _is_missing_cell(v):
            if miss_mode == "error":
                raise ValueError(
                    f"ERR_MISSING_VALUE: Missing/empty/NaN cell at row {idx} under missing='error' policy."
                )
            continue
        np_mod = sys.modules.get("numpy")
        num_types = (int, float, np_mod.integer, np_mod.floating) if np_mod is not None else (int, float)
        if isinstance(v, bool):
            has_string = True
        elif isinstance(v, num_types):
            fv = float(v)
            if not math.isfinite(fv):
                raise ValueError(
                    f"ERR_MISSING_VALUE: Non-finite value {v!r} at row {idx} is not allowed."
                )
            has_numeric = True
        else:
            s = str(v).strip()
            try:
                fv = float(s)
                if not math.isfinite(fv):
                    raise ValueError(
                        f"ERR_MISSING_VALUE: Non-finite numeric token {v!r} at row {idx} is not allowed."
                    )
                has_numeric = True
            except ValueError as exc:
                if "ERR_MISSING_VALUE" in str(exc):
                    raise
                has_string = True

    is_numeric = has_numeric and not has_string
    out: List[Any] = []
    valid_cnt = 0
    for v in raw_values:
        if _is_missing_cell(v):
            out.append(float("nan") if is_numeric else "")
        elif is_numeric:
            out.append(float(v))
            valid_cnt += 1
        else:
            out.append(str(v))
            valid_cnt += 1
    return out, is_numeric, valid_cnt


def populate_template_workbook(
    op: Any,
    sheets_spec: Sequence[Dict[str, Any]],
    loaded_tables: Dict[str, Any],
    *,
    book_lname: str,
    missing: str = "error",
) -> Tuple[Any, Dict[str, Any]]:
    """
    Create one Origin workbook containing all `sheets_spec` worksheets in exact array order,
    populating columns with short name (`id`), Long Name, Units, Comments, and Designation,
    and returning `(wb, readback_report)`.
    """
    if not sheets_spec:
        raise ValueError("ERR_MISSING_VALUE: data.sheets must contain at least one worksheet spec.")

    wb = op.new_book("w", lname=str(book_lname or "SciOrigin_TemplateData"))
    sheets_report: Dict[str, Dict[str, Any]] = {}
    used_sheet_ids: set[str] = set()

    for s_idx, sh_spec in enumerate(sheets_spec):
        sh_id = str(sh_spec["id"]).strip()
        if not sh_id:
            raise ValueError(f"data.sheets[{s_idx}].id must be a non-empty Origin short sheet name.")
        if sh_id in used_sheet_ids:
            raise ValueError(f"Duplicate worksheet id {sh_id!r} in data.sheets.")
        used_sheet_ids.add(sh_id)

        if sh_id not in loaded_tables:
            raise KeyError(f"ERR_WORKSHEET_NOT_FOUND: Loaded table missing for sheet id {sh_id!r}.")
        tbl = loaded_tables[sh_id]
        cols_spec = list(sh_spec.get("columns") or [])
        if not cols_spec:
            raise ValueError(f"data.sheets[{s_idx}] ('{sh_id}') must declare at least one column.")

        if s_idx == 0:
            wks = wb[0]
            wks.name = sh_id
        else:
            wks = wb.add_sheet(sh_id)

        wks.cols = len(cols_spec)
        col_readback: List[Dict[str, Any]] = []
        col_map: Dict[str, int] = {}

        for c_idx, c_spec in enumerate(cols_spec):
            col_id = str(c_spec["id"]).strip()
            if not col_id:
                raise ValueError(f"Sheet '{sh_id}' column[{c_idx}].id must be non-empty.")
            if col_id in col_map:
                raise ValueError(f"Duplicate column id {col_id!r} in sheet '{sh_id}'.")

            raw_vals = extract_strict_column_values(tbl, c_spec["source"])
            prep_vals, is_num, valid_cnt = _prepare_origin_column_values(raw_vals, missing=missing)
            desig_letter = _normalize_designation_letter(c_spec.get("designation", "Y"))
            lname = str(c_spec.get("long_name") if c_spec.get("long_name") is not None else "")
            units = str(c_spec.get("units") if c_spec.get("units") is not None else "")
            comments = str(c_spec.get("comments") if c_spec.get("comments") is not None else "")

            colobj = wks.obj[c_idx]
            try:
                if colobj.GetName() != col_id:
                    colobj.SetName(col_id)
            except Exception:
                pass

            wks.from_list(
                c_idx,
                prep_vals,
                lname=lname,
                units=units,
                comments=comments,
                axis=desig_letter,
                start=0,
            )

            actual_sn = str(colobj.GetName() or "")
            actual_ln = str(colobj.GetLongName() or "")
            actual_un = str(colobj.GetUnits() or "")
            actual_cm = str(colobj.GetComments() or "")
            actual_type = int(colobj.GetType())
            actual_desig = _ORIGIN_COL_TYPE_TO_DESIGNATION.get(actual_type, "Unknown")
            try:
                r1, r2 = wks.obj.GetBounds(c_idx, c_idx)
                actual_rows = (int(r2) + 1) if int(r2) >= 0 else 0
            except Exception:
                actual_rows = len(wks.to_list(c_idx))

            col_map[col_id] = c_idx
            col_readback.append(
                {
                    "index": c_idx,
                    "requested_id": col_id,
                    "short_name": actual_sn,
                    "long_name": actual_ln,
                    "units": actual_un,
                    "comments": actual_cm,
                    "designation": actual_desig,
                    "is_numeric": is_num,
                    "input_rows": len(prep_vals),
                    "row_count": actual_rows,
                    "valid_count": valid_cnt,
                }
            )

        sheets_report[sh_id] = {
            "sheet_index": s_idx,
            "sheet_name": wks.name,
            "wks_range": wks.lt_range(True),
            "col_map": col_map,
            "columns": col_readback,
        }

    return wb, {
        "book_name": wb.name,
        "book_long_name": wb.lname,
        "sheets": sheets_report,
    }


def _page_dimensions_inches(gp: Any) -> Tuple[float, float, int, float, float]:
    """Return `(pw_in, ph_in, raw_units, raw_w, raw_h)` WITHOUT modifying `gp.obj.Units`."""
    raw_units = int(getattr(gp.obj, "Units", 0))
    raw_w = float(getattr(gp.obj, "Width", 8.0))
    raw_h = float(getattr(gp.obj, "Height", 6.0))
    if raw_units == 1:  # cm
        pw_in, ph_in = raw_w / 2.54, raw_h / 2.54
    elif raw_units == 2:  # mm
        pw_in, ph_in = raw_w / 25.4, raw_h / 25.4
    elif raw_units == 3:  # pixels @ 96 dpi
        pw_in, ph_in = raw_w / 96.0, raw_h / 96.0
    elif raw_units == 4:  # points
        pw_in, ph_in = raw_w / 72.0, raw_h / 72.0
    else:  # 0 = inches
        pw_in, ph_in = raw_w, raw_h
    return max(0.01, pw_in), max(0.01, ph_in), raw_units, raw_w, raw_h


def _layer_rect_inches_verified(
    op: Any,
    gp: Any,
    layer_num_1based: int,
    pw_in: float,
    ph_in: float,
    layer1_rect_in: Optional[Tuple[float, float, float, float]] = None,
) -> Tuple[int, Tuple[float, float, float, float], bool]:
    """Read `layer.unit/left/top/width/height` WITHOUT mutating layer units, returning `(unit, rect_in, verified)`."""
    try:
        activate_layer(op, gp, layer_num_1based)
        u_raw = float(op.po.LT_evaluate("layer.unit"))
        ll = float(op.po.LT_evaluate("layer.left"))
        lt = float(op.po.LT_evaluate("layer.top"))
        lw = float(op.po.LT_evaluate("layer.width"))
        lh = float(op.po.LT_evaluate("layer.height"))
        if not all(math.isfinite(v) for v in (u_raw, ll, lt, lw, lh)) or lw <= 0.0 or lh <= 0.0:
            return 1, (0.0, 0.0, pw_in, ph_in), False
        u = int(round(u_raw))
    except Exception:
        return 1, (0.0, 0.0, pw_in, ph_in), False

    verified = True
    # Origin `layer.unit` enum: 1=% of page, 2=inch, 3=cm, 4=mm, 5=pixel, 6=point, 7=% of linked layer
    if u == 2:  # inch
        rect = (ll, lt, lw, lh)
    elif u == 3:  # cm
        rect = (ll / 2.54, lt / 2.54, lw / 2.54, lh / 2.54)
    elif u == 4:  # mm
        rect = (ll / 25.4, lt / 25.4, lw / 25.4, lh / 25.4)
    elif u == 5:  # pixel
        rect = (ll / 96.0, lt / 96.0, lw / 96.0, lh / 96.0)
    elif u == 6:  # point
        rect = (ll / 72.0, lt / 72.0, lw / 72.0, lh / 72.0)
    elif u == 7:  # % of linked layer 1
        if layer1_rect_in is not None:
            p_l, p_t, p_w, p_h = layer1_rect_in
            rect = (p_l + (ll / 100.0) * p_w, p_t + (lt / 100.0) * p_h, (lw / 100.0) * p_w, (lh / 100.0) * p_h)
        else:
            rect = (pw_in * (ll / 100.0), ph_in * (lt / 100.0), pw_in * (lw / 100.0), ph_in * (lh / 100.0))
            verified = False
    else:  # 1 = % of page
        rect = (pw_in * (ll / 100.0), ph_in * (lt / 100.0), pw_in * (lw / 100.0), ph_in * (lh / 100.0))

    return u, tuple(round(float(v), 6) for v in rect), verified  # type: ignore[return-value]


def _layer_rect_inches(
    op: Any,
    gp: Any,
    layer_num_1based: int,
    pw_in: float,
    ph_in: float,
    layer1_rect_in: Optional[Tuple[float, float, float, float]] = None,
) -> Tuple[int, Tuple[float, float, float, float]]:
    """Read `layer.unit/left/top/width/height` WITHOUT mutating layer units, converted to inches."""
    u, rect, _verified = _layer_rect_inches_verified(
        op, gp, layer_num_1based, pw_in, ph_in, layer1_rect_in=layer1_rect_in
    )
    return u, rect


def _clean_range_col_token(tok: str) -> Tuple[Optional[str], Optional[Tuple[int, int]]]:
    """
    Parse a single Origin column token like:
      `A`, `A"Cap"`, `B"Voltage"[1:3]`, `Col("Volt")[1:5]`, `2[1:10]`, `A"Cap"[1*:3*]`
    into `(col_ref, fixed_window)`.
    """
    s = str(tok or "").strip()
    if not s:
        return None, None
    fixed_win: Optional[Tuple[int, int]] = None
    m_row = re.search(r"\[(\d+)(\*?)\s*:\s*(\d+)(\*?)\]\s*$", s)
    if m_row:
        r1, star1, r2, star2 = int(m_row.group(1)), m_row.group(2), int(m_row.group(3)), m_row.group(4)
        is_fixed = (not star1 and r1 > 1) or (not star2 and r2 > 0)
        if is_fixed:
            fixed_win = (r1, r2)
        s = s[: m_row.start()].strip()
    m_col = re.match(r'^Col\(\s*"?([^")]+)"?\s*\)$', s, flags=re.IGNORECASE)
    if m_col:
        s = m_col.group(1).strip()
    m_sn_ln = re.match(r'^([A-Za-z0-9_]+)"[^"]*"$', s)
    if m_sn_ln:
        s = m_sn_ln.group(1).strip()
    else:
        s = s.strip('"').strip("'")
    return (s or None), fixed_win


def _parse_origin_plot_range(
    range_str: str,
    non_auto_str: str = "",
    dataset_name: str = "",
) -> Dict[str, Any]:
    """Parse Origin plot range strings into book, sheet, X/Y/error column tokens, and fixed row window."""
    book: Optional[str] = None
    sheet: Optional[str] = None
    x_col: Optional[str] = None
    y_col: Optional[str] = None
    err_cols: List[str] = []
    fixed_win: Optional[List[int]] = None

    src = str(range_str or "").strip()
    m_bs = re.match(r'^\[([^\]]+)\]"?([^"!]+)"?!(.*)$', src)
    if m_bs:
        book = m_bs.group(1).strip().strip('"')
        sheet = m_bs.group(2).strip().strip('"')
        rest = m_bs.group(3).strip()
        rest_no_tail = re.sub(r"\[[^\]]*\]\s*$", "", rest).strip() if rest.startswith("(") else rest
        if rest_no_tail.startswith("(") and rest_no_tail.endswith(")"):
            inner = rest_no_tail[1:-1]
            parts = [p.strip() for p in re.split(r",(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", inner)]
            if len(parts) >= 2:
                x_col, _ = _clean_range_col_token(parts[0])
                y_col, _ = _clean_range_col_token(parts[1])
                for ep in parts[2:]:
                    ec, _ = _clean_range_col_token(ep)
                    if ec:
                        err_cols.append(ec)
            elif len(parts) == 1:
                y_col, _ = _clean_range_col_token(parts[0])
        else:
            y_col, _ = _clean_range_col_token(rest)
    elif dataset_name:
        ds_clean = str(dataset_name).split("@")[0]
        if "_" in ds_clean:
            b_part, c_part = ds_clean.split("_", 1)
            book = b_part.strip() or None
            y_col = c_part.strip() or None

    na_src = str(non_auto_str or "").strip()
    if na_src:
        for m_w in re.finditer(r"\[(\d+)(\*?)\s*:\s*(\d+)(\*?)\]", na_src):
            r1, star1, r2, star2 = int(m_w.group(1)), m_w.group(2), int(m_w.group(3)), m_w.group(4)
            is_fixed = (not star1 and r1 > 1) or (not star2 and r2 > 0)
            if is_fixed:
                fixed_win = [r1, r2]
                break

    return {
        "book": book,
        "sheet": sheet,
        "x_col": x_col,
        "y_col": y_col,
        "err_cols": err_cols,
        "fixed_row_window": fixed_win,
    }


def _find_exact_sheet(op: Any, book_name: str, sheet_ref: str) -> Optional[Any]:
    """Find worksheet by exact book short name and sheet short name (or 1-based sheet index)."""
    if not book_name:
        return None
    try:
        wb = op.find_book("w", str(book_name))
    except Exception:
        wb = None
    if wb is None:
        return None
    if not sheet_ref:
        try:
            return wb[0]
        except Exception:
            return None
    s_ref = str(sheet_ref).strip()
    for wks in wb:
        if wks.name == s_ref:
            return wks
    if s_ref.isdigit():
        idx0 = int(s_ref) - 1
        try:
            if 0 <= idx0 < len(wb):
                return wb[idx0]
        except Exception:
            pass
    return None


def _safe_wks_cols(wks: Any) -> int:
    """Read worksheet column count safely, self-healing transient OriginExt `SystemError` states."""
    if wks is None:
        return 0
    for attempt in range(2):
        try:
            return max(0, int(wks.cols))
        except Exception:
            if attempt == 0:
                time.sleep(0.05)
    try:
        return max(0, int(wks.obj.GetCols()))
    except Exception:
        return 0


def _resolve_col_short_name_and_idx(wks: Any, col_ref: Optional[str]) -> Tuple[Optional[str], int]:
    """Resolve a column reference (short name, 1-based index, or long name) to `(short_name, col_idx_0based)`."""
    if wks is None or not col_ref:
        return col_ref, -1
    s = str(col_ref).strip()
    if s == "#":
        return "#", -1

    n_cols = _safe_wks_cols(wks)
    if n_cols <= 0:
        return s, -1

    long_match: Optional[Tuple[str, int]] = None
    for ci in range(n_cols):
        try:
            col_obj = wks.obj[ci]
            sn = str(col_obj.GetName() or "")
            if sn == s:
                return sn, ci
            if long_match is None:
                ln = str(col_obj.GetLongName() or "")
                if ln == s:
                    long_match = (sn or s, ci)
        except Exception:
            continue

    if s.isdigit():
        ci = int(s) - 1
        if 0 <= ci < n_cols:
            try:
                return str(wks.obj[ci].GetName() or s), ci
            except Exception:
                return s, ci

    if long_match is not None:
        return long_match
    return s, -1


def _find_left_x_col(wks: Any, y_idx: int) -> Tuple[Optional[str], int]:
    """Find the associated X column immediately to the left of `y_idx` (Origin default X rule)."""
    if wks is None or y_idx < 0:
        return None, -1
    n_cols = _safe_wks_cols(wks)
    start_ci = min(int(y_idx) - 1, n_cols - 1) if n_cols > 0 else (int(y_idx) - 1)
    for ci in range(start_ci, -1, -1):
        try:
            if int(wks.obj[ci].GetType()) == 3:
                return str(wks.obj[ci].GetName() or ""), ci
        except Exception:
            continue
    return None, -1


def _extract_raw_slice(
    wks: Any,
    col_idx: int,
    fixed_row_window: Optional[Sequence[int]] = None,
) -> List[Any]:
    if wks is None or col_idx < 0:
        return []
    try:
        vals = wks.to_list(col_idx)
    except Exception:
        return []
    if fixed_row_window and len(fixed_row_window) == 2:
        r1 = max(1, int(fixed_row_window[0])) - 1
        r2 = int(fixed_row_window[1])
        vals = vals[r1:r2] if r2 > 0 else vals[r1:]
    return list(vals)


def _extract_numeric_slice(
    wks: Any,
    col_idx: int,
    fixed_row_window: Optional[Sequence[int]] = None,
) -> List[Optional[float]]:
    vals = _extract_raw_slice(wks, col_idx, fixed_row_window)
    out: List[Optional[float]] = []
    for v in vals:
        try:
            fv = float(v)
            out.append(fv if math.isfinite(fv) else None)
        except (TypeError, ValueError):
            out.append(None)
    return out


def _read_single_axis_snapshot(gl: Any, axis_name: str) -> Dict[str, Any]:
    """
    Read one axis (`x`, `x2`, `y`, `y2`) from an Origin GraphLayer WITHOUT fabricating defaults.
    Any readback error or non-finite value yields `None` fields.
    """
    try:
        ax = gl.axis(axis_name)
        sfrom = float(ax.sfrom)
        sto = float(ax.sto)
        if not (math.isfinite(sfrom) and math.isfinite(sto)) or abs(sfrom) > 1e290 or abs(sto) > 1e290:
            return {"from": None, "to": None, "scale": None, "invert": None}
        scale_name: Optional[str] = None
        try:
            raw_sc = int(ax.scale)
            if raw_sc in _ORIGIN_SCALE_CODE_TO_NAME:
                scale_name = _ORIGIN_SCALE_CODE_TO_NAME[raw_sc]
        except Exception:
            scale_name = None
        inv_flag = bool(sfrom > sto)
        raw_inv = getattr(ax, "invert", None)
        if isinstance(raw_inv, (bool, int)):
            inv_flag = inv_flag or bool(raw_inv)
        return {
            "from": sfrom,
            "to": sto,
            "scale": scale_name,
            "invert": inv_flag,
        }
    except Exception:
        return {"from": None, "to": None, "scale": None, "invert": None}


def _find_matrix_book_and_sheet(
    op: Any,
    book_ref: Optional[str],
    sheet_ref: Optional[str],
    ds_name: str,
    range_str: str,
    p_type_code: int,
) -> Dict[str, Any]:
    """
    Inspect whether a DataPlot binds to a MatrixBook/MatrixSheet (`add_mplot` contour/heatmap/image)
    and count finite matrix values so 2D matrix plots are never falsely flagged as broken worksheet plots.
    """
    is_mat_type = int(p_type_code) in _MATRIX_PLOT_TYPE_CODES
    cand_pairs: List[Tuple[str, str]] = []
    if book_ref:
        cand_pairs.append((str(book_ref).strip(), str(sheet_ref or "").strip()))

    src_rng = str(range_str or "").strip()
    m_rng = re.match(r'^\[([^\]]+)\]"?([^"!]+)"?!', src_rng)
    if m_rng:
        pair_r = (m_rng.group(1).strip().strip('"'), m_rng.group(2).strip().strip('"'))
        if pair_r not in cand_pairs:
            cand_pairs.append(pair_r)

    ds_clean = str(ds_name or "").strip()
    m_ds_br = re.match(r'^\[([^\]]+)\]"?([^"!]+)"?!', ds_clean)
    if m_ds_br:
        pair_d = (m_ds_br.group(1).strip().strip('"'), m_ds_br.group(2).strip().strip('"'))
        if pair_d not in cand_pairs:
            cand_pairs.append(pair_d)
    elif ds_clean:
        ds_head = ds_clean.split("@")[0].split("!")[0]
        if "_" in ds_head:
            b_part, rest_part = ds_head.split("_", 1)
            pair_u = (b_part.strip(), rest_part.split("_")[0].strip())
            if pair_u[0] and pair_u not in cand_pairs:
                cand_pairs.append(pair_u)
        else:
            if (ds_head, "") not in cand_pairs:
                cand_pairs.append((ds_head, ""))

    matched_mb = None
    matched_ms = None
    matched_book_name = ""

    for b_cand, s_cand in cand_pairs:
        if not b_cand:
            continue
        try:
            mb = op.find_book("m", b_cand)
        except Exception:
            mb = None
        if mb is None:
            continue
        matched_mb = mb
        matched_book_name = str(getattr(mb, "name", b_cand) or b_cand)
        if s_cand:
            for ms_it in mb:
                if str(getattr(ms_it, "name", "") or "").lower() == s_cand.lower():
                    matched_ms = ms_it
                    break
            if matched_ms is None and s_cand.isdigit():
                idx0 = int(s_cand) - 1
                try:
                    if 0 <= idx0 < len(mb):
                        matched_ms = mb[idx0]
                except Exception:
                    pass
        if matched_ms is None:
            try:
                matched_ms = mb[0]
            except Exception:
                matched_ms = None
        if matched_ms is not None:
            break

    if matched_ms is None and (is_mat_type or ds_clean.lower().startswith("mbook")):
        try:
            mbooks = list(op.pages("m"))
        except Exception:
            mbooks = []
        ds_low = ds_clean.lower()
        for mb in mbooks:
            mb_nm = str(getattr(mb, "name", "") or "")
            if mb_nm and (ds_low.startswith(mb_nm.lower()) or f"[{mb_nm.lower()}]" in src_rng.lower()):
                matched_mb = mb
                matched_book_name = mb_nm
                try:
                    matched_ms = mb[0]
                except Exception:
                    matched_ms = None
                break
        if matched_ms is None and is_mat_type and len(mbooks) == 1 and not book_ref:
            matched_mb = mbooks[0]
            matched_book_name = str(getattr(matched_mb, "name", "") or "")
            try:
                matched_ms = matched_mb[0]
            except Exception:
                matched_ms = None

    if matched_ms is None and is_mat_type and src_rng and hasattr(op, "find_sheet"):
        try:
            ms_direct = op.find_sheet("m", src_rng)
            if ms_direct is not None:
                matched_ms = ms_direct
                try:
                    mb_p = ms_direct.get_book()
                    matched_book_name = str(getattr(mb_p, "name", "") or book_ref or "")
                except Exception:
                    matched_book_name = str(book_ref or "")
        except Exception:
            pass

    if matched_ms is None:
        return {
            "is_matrix": is_mat_type,
            "found": False,
            "book": str(book_ref or "") or None,
            "sheet": str(sheet_ref or "") or None,
            "valid_count": 0,
            "x_bounds": None,
            "y_bounds": None,
        }

    mat_valid = 0
    try:
        import numpy as np

        arr2d = np.asarray(matched_ms.to_np2d(), dtype=float)
        mat_valid = int(np.count_nonzero(np.isfinite(arr2d)))
    except Exception:
        try:
            sh = getattr(matched_ms, "shape", None)
            if sh and len(sh) >= 2:
                mat_valid = max(0, int(sh[0]) * int(sh[1]))
            else:
                mat_valid = max(0, int(getattr(matched_ms, "rows", 0)) * int(getattr(matched_ms, "cols", 0)))
        except Exception:
            mat_valid = 0

    x_b: Optional[List[float]] = None
    y_b: Optional[List[float]] = None
    try:
        xym = matched_ms.xymap
        if xym and len(xym) >= 4:
            x1, x2, y1, y2 = (float(xym[0]), float(xym[1]), float(xym[2]), float(xym[3]))
            if all(math.isfinite(v) for v in (x1, x2, y1, y2)):
                x_b = [min(x1, x2), max(x1, x2)]
                y_b = [min(y1, y2), max(y1, y2)]
    except Exception:
        pass

    return {
        "is_matrix": True,
        "found": True,
        "book": matched_book_name or str(book_ref or "") or None,
        "sheet": str(getattr(matched_ms, "name", "") or sheet_ref or "") or None,
        "valid_count": mat_valid,
        "x_bounds": x_b,
        "y_bounds": y_b,
    }


_VISUAL_VECTOR_EXCLUDE_RE = re.compile(
    r"^(?:PeakArr|Circ|Line|Arrow|Rect|Poly|CalloutLine|RefLine|Band|Span|Img|BMP|OLE|ZF|ZB)",
    re.IGNORECASE,
)


def _compute_rects_union_area(rects: Sequence[Sequence[float]]) -> float:
    """Compute exact 2D union area of axis-aligned `[left, top, width, height]` rectangles via coordinate grid compression."""
    clean: List[Tuple[float, float, float, float]] = []
    xs_set: set[float] = set()
    ys_set: set[float] = set()
    for r in rects:
        if len(r) < 4:
            continue
        x0, y0, w, h = float(r[0]), float(r[1]), float(r[2]), float(r[3])
        if w <= 0.0 or h <= 0.0 or not (math.isfinite(x0) and math.isfinite(y0) and math.isfinite(w) and math.isfinite(h)):
            continue
        x1, y1 = x0 + w, y0 + h
        clean.append((x0, y0, x1, y1))
        xs_set.add(x0)
        xs_set.add(x1)
        ys_set.add(y0)
        ys_set.add(y1)
    if not clean:
        return 0.0
    if len(clean) == 1:
        r0 = clean[0]
        return (r0[2] - r0[0]) * (r0[3] - r0[1])
    xs = sorted(xs_set)
    ys = sorted(ys_set)
    area = 0.0
    for ix in range(len(xs) - 1):
        cx = 0.5 * (xs[ix] + xs[ix + 1])
        dx = xs[ix + 1] - xs[ix]
        for iy in range(len(ys) - 1):
            cy = 0.5 * (ys[iy] + ys[iy + 1])
            if any(rx0 <= cx <= rx1 and ry0 <= cy <= ry1 for rx0, ry0, rx1, ry1 in clean):
                area += dx * (ys[iy + 1] - ys[iy])
    return area


def snapshot_graph_bindings(op: Any, gp: Any, *, visual_qa: bool = False) -> Dict[str, Any]:
    """
    Capture rich graph page state: PE folder, native page units & dimensions, per-layer physical
    inch rect (`rect_verified`), `rect_page_pct`, `is_2d_cartesian`, `visual_objects` (`bbox_page_pct`),
    nullable `axes` (`x`/`x2`/`y`/`y2`), legacy axis limits/scales/invert,
    GraphObjects count, and per-plot DataRange strings, `data_kind`, `binding_status`,
    fixed row windows, valid point counts, data bounds, and axis clipping counts.
    """
    pw_in, ph_in, raw_units, raw_w, raw_h = _page_dimensions_inches(gp)
    eff_pw_in = max(pw_in, 1e-6)
    eff_ph_in = max(ph_in, 1e-6)
    eff_upi = 61.5
    unit_to_pct_w = 100.0 / (max(pw_in, 1.0) * eff_upi)
    cap_to_pct_h = 100.0 / (max(ph_in, 1.0) * 72.0)
    try:
        folder = str(op.pe.search(gp.name, 0) or "/")
    except Exception:
        folder = "/"

    layers_out: List[Dict[str, Any]] = []
    layer1_rect: Optional[Tuple[float, float, float, float]] = None

    for idx in range(len(gp)):
        gl = gp[idx]
        lay_num = idx + 1
        u_code, rect_in, rect_verified = _layer_rect_inches_verified(
            op, gp, lay_num, pw_in, ph_in, layer1_rect_in=layer1_rect
        )
        if idx == 0:
            layer1_rect = rect_in

        l_pct = (rect_in[0] / eff_pw_in) * 100.0
        t_pct = (rect_in[1] / eff_ph_in) * 100.0
        w_pct = (rect_in[2] / eff_pw_in) * 100.0
        h_pct = (rect_in[3] / eff_ph_in) * 100.0
        rect_page_pct = [round(l_pct, 4), round(t_pct, 4), round(w_pct, 4), round(h_pct, 4)]

        try:
            activate_layer(op, gp, lay_num)
        except Exception:
            pass

        is_2d_cart = False
        try:
            is3d_v = oc.lt_float_safe(op, "layer.is3D")
            is_3d_lay = bool(is3d_v is not None and math.isfinite(is3d_v) and int(round(is3d_v)) == 1)
            if not is_3d_lay:
                is_2d_cart = bool(oc.is_2d_cartesian_layer(op, gp.name, idx))
        except Exception:
            is_2d_cart = False

        scale_k = 1.0
        try:
            fixed_v = oc.lt_float_safe(op, "layer.fixed")
            fixed_i = 1 if (fixed_v is not None and math.isfinite(fixed_v) and int(round(fixed_v)) == 1) else 0
            factor_v = oc.lt_float_safe(op, "layer.factor")
            factor_f = float(factor_v) if (factor_v is not None and math.isfinite(factor_v) and factor_v > 0.0) else 1.0
            scale_k = (
                factor_f
                if fixed_i == 1
                else (ot.compute_origin_layer_scale(rect_in[2], rect_in[3], pw_in, ph_in) * factor_f)
            )
            if not math.isfinite(scale_k) or scale_k <= 0.05:
                scale_k = 1.0
        except Exception:
            scale_k = 1.0

        axes_map = {
            "x": _read_single_axis_snapshot(gl, "x"),
            "x2": _read_single_axis_snapshot(gl, "x2"),
            "y": _read_single_axis_snapshot(gl, "y"),
            "y2": _read_single_axis_snapshot(gl, "y2"),
        }
        if visual_qa and is_2d_cart:
            for key in ("x", "y"):
                for field, prop in (("major_step", "inc"), ("rotation", "label.rotate"), ("tick_label_pt", "label.pt")):
                    value = oc.lt_float_safe(op, f"layer.{key}.{prop}")
                    if value is not None and math.isfinite(value) and (field == "rotation" or value > 0):
                        axes_map[key][field] = value * scale_k if field == "tick_label_pt" else value
                ltype_v = oc.lt_float_safe(op, f"layer.{key}.label.type")
                if ltype_v is not None and math.isfinite(ltype_v):
                    axes_map[key]["label_type"] = int(round(ltype_v))
                lds_v = oc.get_lt_str_safe(op, f"layer.{key}.label.dataset$").strip()
                if lds_v:
                    axes_map[key]["label_dataset"] = lds_v
        ax_x = axes_map["x"]
        ax_y = axes_map["y"]
        xf_s, xt_s = ax_x.get("from"), ax_x.get("to")
        yf_s, yt_s = ax_y.get("from"), ax_y.get("to")
        x_is_log = str(ax_x.get("scale") or "").lower() == "log10"
        y_is_log = str(ax_y.get("scale") or "").lower() == "log10"
        valid_2d_data_axes = (
            is_2d_cart
            and ls.has_valid_axis_span(xf_s, xt_s, is_log=x_is_log)
            and ls.has_valid_axis_span(yf_s, yt_s, is_log=y_is_log)
        )

        try:
            obj_count = int(gl.obj.GraphObjects.Count)
        except Exception:
            obj_count = -1

        def _grobj_is_shown(go_obj: Any, g_name: str, fallback: bool = True) -> bool:
            try:
                lt_sh = oc.lt_float_safe(op, f"{g_name}.show")
                if lt_sh is not None and math.isfinite(lt_sh):
                    return bool(int(round(lt_sh)) != 0)
            except Exception:
                pass
            sh_attr = getattr(go_obj, "Show", None)
            if sh_attr is not None:
                try:
                    return bool(int(sh_attr) != 0)
                except Exception:
                    pass
            try:
                return bool(int(go_obj.Theme.GetIntValue("Show")) != 0)
            except Exception:
                return fallback

        def _query_grobj_anchor_and_box(go_obj: Any, g_name: str) -> Tuple[Optional[Tuple[float, float]], bool, Optional[int], Optional[int], Optional[int]]:
            bg_i, bx_i = 0, 0
            try:
                bg_v = oc.lt_float_safe(op, f"{g_name}.background")
                if bg_v is not None and math.isfinite(bg_v):
                    bg_i = int(round(bg_v))
                bx_v = oc.lt_float_safe(op, f"{g_name}.box")
                if bx_v is not None and math.isfinite(bx_v):
                    bx_i = int(round(bx_v))
            except Exception:
                pass
            has_box_fr = bool(bg_i in (1, 2, 3, 4) or bx_i != 0)
            h_al_t: Optional[int] = None
            v_al_t: Optional[int] = None
            dim_u_t: Optional[int] = None
            try:
                tr_o = go_obj.Theme
                if getattr(tr_o, "Alignment", None) is not None:
                    h_al_t = int(tr_o.Alignment.GetIntValue("Horizontal"))
                    v_al_t = int(tr_o.Alignment.GetIntValue("Vertical"))
                if getattr(tr_o, "Dimension", None) is not None:
                    dim_u_t = int(tr_o.Dimension.GetIntValue("Units"))
            except Exception:
                pass

            anch: Optional[Tuple[float, float]] = None
            try:
                anch = oc.query_grobj_page_pct(op, gp.name, idx, g_name)
            except Exception:
                anch = None
            if anch is None:
                try:
                    att_v = oc.lt_float_safe(op, f"{g_name}.attach")
                    vx = oc.lt_float_safe(op, f"{g_name}.x")
                    vy = oc.lt_float_safe(op, f"{g_name}.y")
                    if vx is not None and vy is not None and math.isfinite(vx) and math.isfinite(vy):
                        att_i = int(round(att_v)) if (att_v is not None and math.isfinite(att_v)) else 0
                        if att_i == 0 and valid_2d_data_axes and xf_s is not None and xt_s is not None and yf_s is not None and yt_s is not None:
                            fx_a = ls.axis_data_to_frac(float(vx), float(xf_s), float(xt_s), is_log=x_is_log)
                            fy_a = ls.axis_data_to_frac(float(vy), float(yf_s), float(yt_s), is_log=y_is_log)
                            anch = (l_pct + fx_a * w_pct, t_pct + (1.0 - fy_a) * h_pct)
                        elif att_i == 1:
                            anch = (float(vx), float(vy))
                        else:
                            anch = (l_pct + float(vx) * w_pct, t_pct + float(vy) * h_pct)
                except Exception:
                    anch = None
            return anch, has_box_fr, h_al_t, v_al_t, dim_u_t

        axis_titles_map: Dict[str, Dict[str, Any]] = {}
        legend_snap: Optional[Dict[str, Any]] = None
        has_color_scale = False
        visual_objects: List[Dict[str, Any]] = []
        try:
            for go in gl.obj.GraphObjects:
                gnm = str(getattr(go, "Name", "") or "").strip()
                if not gnm or gnm.startswith("_"):
                    continue
                gnm_up = gnm.upper()
                if gnm_up in ("SPECTRUM1", "COLORSCALE"):
                    cs_shown = _grobj_is_shown(go, gnm, fallback=True)
                    has_color_scale = has_color_scale or cs_shown
                    if cs_shown:
                        anch_cs, box_cs, _ha_cs, _va_cs, _du_cs = _query_grobj_anchor_and_box(go, gnm)
                        if anch_cs is not None:
                            cs_fs_raw = 20.0
                            try:
                                if getattr(go.Theme, "Font", None) is not None:
                                    cs_fs_raw = float(go.Theme.Font.GetDoubleValue("Size"))
                            except Exception:
                                pass
                            cs_phys_pt = max(6.0, cs_fs_raw * scale_k)
                            cs_w = max(3.5, min(9.0, 2.8 * cs_phys_pt * unit_to_pct_w))
                            cs_h = max(12.0, 0.85 * h_pct)
                            visual_objects.append(
                                {
                                    "name": gnm,
                                    "kind": "colorscale",
                                    "layer_num": lay_num,
                                    "plain_text": "",
                                    "fsize_pt": round(cs_phys_pt, 2),
                                    "angle_deg": 0,
                                    "box_frame": box_cs,
                                    "is_interior": False,
                                    "anchor_page_pct": [round(anch_cs[0], 3), round(anch_cs[1], 3)],
                                    "bbox_page_pct": [
                                        round(anch_cs[0], 3),
                                        round(anch_cs[1], 3),
                                        round(anch_cs[0] + cs_w, 3),
                                        round(anch_cs[1] + cs_h, 3),
                                    ],
                                }
                            )
                    continue

                if gnm.lower() == "legend":
                    try:
                        leg_raw = str(go.Text or "")
                    except Exception:
                        leg_raw = ""
                    leg_plain = ot.strip_origin_rich_text(leg_raw).strip()
                    leg_show = _grobj_is_shown(go, gnm, fallback=bool(leg_plain))
                    leg_fs: Optional[float] = None
                    try:
                        if getattr(go.Theme, "Font", None) is not None:
                            leg_fs = float(go.Theme.Font.GetDoubleValue("Size"))
                    except Exception:
                        pass
                    if leg_fs is None:
                        try:
                            lt_lfs = oc.lt_float_safe(op, f"{gnm}.fsize")
                            if lt_lfs is not None and math.isfinite(lt_lfs) and lt_lfs > 0:
                                leg_fs = float(lt_lfs)
                        except Exception:
                            pass
                    anch_lg, box_lg, ha_lg, _va_lg, du_lg = _query_grobj_anchor_and_box(go, gnm)
                    legend_snap = {
                        "show": leg_show,
                        "raw_text": leg_raw,
                        "plain_text": leg_plain,
                        "fsize": leg_fs,
                        "has_live_swatch": bool("\\l(" in leg_raw),
                        "box_frame": box_lg,
                    }
                    if leg_show and leg_plain and anch_lg is not None:
                        phys_lg_pt = max(5.0, float(leg_fs if leg_fs is not None else 18.0) * scale_k)
                        leg_lines_raw = [ln_s for ln_s in leg_raw.splitlines() if ln_s.strip()] or [leg_plain]
                        has_multi_sw = any(len(re.findall(r"\\l\(\d+(?:\.\d+)?\)", ln_s)) >= 2 for ln_s in leg_lines_raw)
                        has_live_sw = "\\l(" in leg_raw
                        lay_has_box_sw = has_live_sw
                        if not lay_has_box_sw:
                            try:
                                for _dp_lg in gl.plot_list():
                                    _pt_lg = int(getattr(_dp_lg, "plot_type", 0) or 0)
                                    if _pt_lg in (203, 206, 208, 215, 216, 219, 241):
                                        lay_has_box_sw = True
                                        break
                            except Exception:
                                pass
                        leg_bold = True
                        try:
                            bd_lg = oc.lt_float_safe(op, f"{gnm}.bold")
                            if bd_lg is not None and math.isfinite(bd_lg):
                                leg_bold = bool(int(round(float(bd_lg))) != 0) or ("\\b(" in leg_raw)
                        except Exception:
                            pass
                        bold_mult_lg = 1.08 if leg_bold else 1.0
                        leg_m_snap = ls.compute_legend_swatch_metrics_pct(
                            phys_lg_pt,
                            pw_in=eff_pw_in,
                            ph_in=eff_ph_in,
                            units_per_in=eff_upi,
                            w_pct=w_pct,
                            h_pct=h_pct,
                            has_box_swatch=lay_has_box_sw,
                        )
                        sw_w_lg = leg_m_snap["sw_w"]
                        tgap_lg = leg_m_snap["txt_gap"]
                        row_h_lg = leg_m_snap["row_step"]
                        base_ws_lg: List[float] = []
                        line_ws_lg: List[float] = []
                        for ln_s in leg_lines_raw:
                            sw_parts_lg, _seg_ws_lg, tot_rw_lg = ls.split_horizontal_legend_swatch_segments(
                                ln_s,
                                phys_fs_pt=phys_lg_pt,
                                w_pct=w_pct,
                                unit_to_pct_w=unit_to_pct_w,
                                inter_gap_pct=2.7,
                            )
                            if len(sw_parts_lg) >= 2:
                                base_ws_lg.append(tot_rw_lg)
                                pad_rw = tot_rw_lg
                                if leg_bold:
                                    em_last_lg = ls.estimate_origin_rich_text_em(sw_parts_lg[-1])
                                    pad_rw += 0.08 * em_last_lg * phys_lg_pt * unit_to_pct_w
                                line_ws_lg.append(pad_rw + 0.4)
                            else:
                                has_sw = "\\l(" in ln_s
                                ln_vis_lg = re.sub(r"\\l\(\d+(?:\.\d+)?\)\s*", "", ln_s)
                                em_raw_lg = ls.estimate_origin_rich_text_em(ln_vis_lg)
                                sw_add_lg = (sw_w_lg + tgap_lg) if has_sw else 0.0
                                base_ws_lg.append(
                                    sw_add_lg + max(2.0, (em_raw_lg + 0.20) * phys_lg_pt * unit_to_pct_w)
                                )
                                line_ws_lg.append(
                                    sw_add_lg + max(2.0, (em_raw_lg * bold_mult_lg + 0.35) * phys_lg_pt * unit_to_pct_w)
                                )
                        base_lg_w = max(base_ws_lg) if base_ws_lg else 8.0
                        est_lg_w = max(line_ws_lg) if line_ws_lg else 8.0
                        # In sciorigin_grobj_page_pct, Legend returns PosX ONLY when Units == UNITS_PAGE (1); otherwise Left
                        if du_lg is not None and du_lg != 1:
                            eff_ha_lg = 0
                        elif ha_lg in (0, 1, 2):
                            eff_ha_lg = int(ha_lg)
                        else:
                            eff_ha_lg = 1 if (has_multi_sw and du_lg == 1) else 0
                        base_lx0 = (
                            anch_lg[0]
                            if eff_ha_lg == 0
                            else (anch_lg[0] - base_lg_w if eff_ha_lg == 2 else anch_lg[0] - 0.5 * base_lg_w)
                        )
                        base_lx1 = base_lx0 + base_lg_w
                        lx0 = (
                            anch_lg[0]
                            if eff_ha_lg == 0
                            else (anch_lg[0] - est_lg_w if eff_ha_lg == 2 else anch_lg[0] - 0.5 * est_lg_w)
                        )
                        lx1 = lx0 + est_lg_w
                        raw_ly0 = anch_lg[1]
                        raw_ly1 = anch_lg[1] + max(1, len(leg_lines_raw)) * row_h_lg
                        ly0 = (raw_ly0 - 0.15 * row_h_lg) if has_live_sw else raw_ly0
                        ly1 = (raw_ly1 + 0.35 * row_h_lg) if has_live_sw else raw_ly1
                        if raw_ly0 >= -0.2:
                            ly0 = max(0.0, ly0)
                        if raw_ly1 <= 100.2:
                            ly1 = min(100.0, ly1)
                        is_int_lg = (
                            (t_pct <= 0.5 * (ly0 + ly1) <= t_pct + h_pct)
                            and (min(lx1, l_pct + w_pct) - max(lx0, l_pct) > 2.0)
                        )
                        if is_int_lg and base_lx0 >= l_pct - 0.8 and base_lx1 <= l_pct + w_pct + 0.8:
                            lx0 = max(l_pct - 0.5, lx0)
                            lx1 = min(l_pct + w_pct + 0.5, lx1)
                        if base_lx0 >= -0.2:
                            lx0 = max(0.0, lx0)
                        if base_lx1 <= 100.2:
                            lx1 = min(100.0, lx1)
                        # Prefer Origin's real live LabTalk rendered bbox (`left/top/width/height / page.width/height`)
                        # when valid so multi-swatch legends never get underestimated and sliced mid-swatch.
                        try:
                            pw_lt = oc.lt_float_safe(op, "page.width")
                            ph_lt = oc.lt_float_safe(op, "page.height")
                            ll_lt = oc.lt_float_safe(op, f"{gnm}.left")
                            lt_lt = oc.lt_float_safe(op, f"{gnm}.top")
                            lw_lt = oc.lt_float_safe(op, f"{gnm}.width")
                            lh_lt = oc.lt_float_safe(op, f"{gnm}.height")
                            if (
                                pw_lt is not None and ph_lt is not None and pw_lt > 10.0 and ph_lt > 10.0
                                and ll_lt is not None and lt_lt is not None and lw_lt is not None and lh_lt is not None
                                and all(math.isfinite(float(v)) for v in (pw_lt, ph_lt, ll_lt, lt_lt, lw_lt, lh_lt))
                                and float(lw_lt) > 1.0 and float(lh_lt) > 1.0
                            ):
                                rl_p = (float(ll_lt) / float(pw_lt)) * 100.0
                                rt_p = (float(lt_lt) / float(ph_lt)) * 100.0
                                rw_p = (float(lw_lt) / float(pw_lt)) * 100.0
                                rh_p = (float(lh_lt) / float(ph_lt)) * 100.0
                                if 0.5 <= rw_p <= 98.0 and 0.5 <= rh_p <= 90.0 and -5.0 <= rl_p <= 105.0 and -5.0 <= rt_p <= 105.0:
                                    lx0, ly0, lx1, ly1 = rl_p, rt_p, rl_p + rw_p, rt_p + rh_p
                                    is_int_lg = (
                                        (t_pct <= 0.5 * (ly0 + ly1) <= t_pct + h_pct)
                                        and (min(lx1, l_pct + w_pct) - max(lx0, l_pct) > 2.0)
                                    )
                        except Exception:
                            pass
                        leg_vo = {
                            "name": gnm,
                            "kind": "legend",
                            "layer_num": lay_num,
                            "plain_text": leg_plain,
                            "fsize_pt": round(phys_lg_pt, 2),
                            "angle_deg": 0,
                            "box_frame": box_lg,
                            "horizontal": has_multi_sw,
                            "is_interior": is_int_lg,
                            "anchor_page_pct": [round(anch_lg[0], 3), round(anch_lg[1], 3)],
                            "bbox_page_pct": [round(lx0, 3), round(ly0, 3), round(lx1, 3), round(ly1, 3)],
                        }
                        visual_objects.append(leg_vo)
                        legend_snap["bbox_page_pct"] = leg_vo["bbox_page_pct"]
                        legend_snap["is_interior"] = is_int_lg
                    continue

                if gnm in ("XB", "YL", "YR", "XT", "ZF", "ZB"):
                    try:
                        raw_txt = str(go.Text or "")
                    except Exception:
                        raw_txt = ""
                    plain_txt = ot.strip_origin_rich_text(raw_txt).strip()
                    sh_flag = _grobj_is_shown(go, gnm, fallback=bool(plain_txt))
                    fsize_v: Optional[float] = None
                    angle_v: Optional[int] = None
                    color_v: Optional[int] = None
                    try:
                        tr_go = go.Theme
                        angle_v = int(tr_go.GetIntValue("Angle"))
                        color_v = int(tr_go.GetIntValue("Color"))
                        if getattr(tr_go, "Font", None) is not None:
                            fsize_v = float(tr_go.Font.GetDoubleValue("Size"))
                    except Exception:
                        pass
                    if fsize_v is None:
                        try:
                            lt_fs = oc.lt_float_safe(op, f"{gnm}.fsize")
                            if lt_fs is not None and math.isfinite(lt_fs) and lt_fs > 0:
                                fsize_v = float(lt_fs)
                        except Exception:
                            pass
                    if angle_v is None:
                        angle_v = 90 if gnm in ("YL", "YR") else 0
                    axis_titles_map[gnm] = {
                        "show": sh_flag,
                        "raw_text": raw_txt,
                        "plain_text": plain_txt,
                        "fsize": fsize_v,
                        "angle": angle_v,
                        "color": color_v,
                    }
                    if gnm in ("XB", "YL", "YR", "XT") and sh_flag and plain_txt and not plain_txt.startswith("%(?"):
                        anch_ax, box_ax, ha_ax, va_ax, _du_ax = _query_grobj_anchor_and_box(go, gnm)
                        if anch_ax is not None:
                            phys_ax_pt = max(5.0, float(fsize_v if fsize_v is not None else 22.0) * scale_k)
                            ax_lines = [ln_s for ln_s in raw_txt.splitlines() if ln_s.strip()] or [plain_txt]
                            max_em_ax = max((ls.estimate_origin_rich_text_em(ln_s) for ln_s in ax_lines), default=1.0)
                            unrot_w = max(1.2, (max_em_ax + 0.15) * phys_ax_pt * unit_to_pct_w)
                            line_h_ax = max(1.4, phys_ax_pt * 1.22 * cap_to_pct_h)
                            unrot_h = max(line_h_ax, len(ax_lines) * line_h_ax)
                            ang_mod = int(round(angle_v)) % 180
                            rad = math.radians(ang_mod)
                            w_in_ax = (unrot_w / 100.0) * eff_pw_in
                            h_in_ax = (unrot_h / 100.0) * eff_ph_in
                            rot_w_in = abs(w_in_ax * math.cos(rad)) + abs(h_in_ax * math.sin(rad))
                            rot_h_in = abs(w_in_ax * math.sin(rad)) + abs(h_in_ax * math.cos(rad))
                            est_ax_w = (rot_w_in / eff_pw_in) * 100.0
                            est_ax_h = (rot_h_in / eff_ph_in) * 100.0
                            eff_ha = int(ha_ax) if ha_ax in (0, 1, 2) else 1
                            eff_va = int(va_ax) if va_ax in (0, 1, 2) else 1
                            if 75 <= ang_mod <= 105:
                                ax0, ax1 = anch_ax[0] - 0.5 * est_ax_w, anch_ax[0] + 0.5 * est_ax_w
                                ay0, ay1 = anch_ax[1] - 0.5 * est_ax_h, anch_ax[1] + 0.5 * est_ax_h
                            else:
                                ax0 = (
                                    anch_ax[0]
                                    if eff_ha == 0
                                    else (anch_ax[0] - est_ax_w if eff_ha == 2 else anch_ax[0] - 0.5 * est_ax_w)
                                )
                                ax1 = ax0 + est_ax_w
                                ay0 = (
                                    anch_ax[1]
                                    if eff_va == 0
                                    else (anch_ax[1] - est_ax_h if eff_va == 2 else anch_ax[1] - 0.5 * est_ax_h)
                                )
                                ay1 = ay0 + est_ax_h
                            visual_objects.append(
                                {
                                    "name": gnm,
                                    "kind": "axis_title",
                                    "layer_num": lay_num,
                                    "plain_text": plain_txt,
                                    "fsize_pt": round(phys_ax_pt, 2),
                                    "angle_deg": int(angle_v),
                                    "box_frame": box_ax,
                                    "is_interior": False,
                                    "anchor_page_pct": [round(anch_ax[0], 3), round(anch_ax[1], 3)],
                                    "bbox_page_pct": [round(ax0, 3), round(ay0, 3), round(ax1, 3), round(ay1, 3)],
                                }
                            )
                    continue

                # Custom non-underscore text GraphObjects (`Callout*`, `Note*`, `PnlTitle*`, `Tag*`, `PeakLbl*`, etc.),
                # explicitly excluding vector line/arrow/circuit art (`PeakArr*`, `Circ*`, `Line*`, etc.)
                if _VISUAL_VECTOR_EXCLUDE_RE.match(gnm):
                    continue
                if gnm_up in ("TIMESTAMP", "PAGEINFO", "LAYERINFO", "DATAINFO"):
                    continue
                try:
                    raw_c = str(getattr(go, "Text", "") or "")
                except Exception:
                    raw_c = ""
                plain_c = ot.strip_origin_rich_text(raw_c).strip()
                if not plain_c or plain_c.startswith("%(?"):
                    continue
                if not _grobj_is_shown(go, gnm, fallback=True):
                    continue
                anch_c, box_c, ha_c, va_c, _du_c = _query_grobj_anchor_and_box(go, gnm)
                if anch_c is None:
                    continue
                fs_c: Optional[float] = None
                ang_c = 0
                try:
                    tr_c = go.Theme
                    ang_c = int(tr_c.GetIntValue("Angle"))
                    if getattr(tr_c, "Font", None) is not None:
                        fs_c = float(tr_c.Font.GetDoubleValue("Size"))
                except Exception:
                    pass
                if fs_c is None:
                    try:
                        lt_cfs = oc.lt_float_safe(op, f"{gnm}.fsize")
                        if lt_cfs is not None and math.isfinite(lt_cfs) and lt_cfs > 0:
                            fs_c = float(lt_cfs)
                    except Exception:
                        pass
                phys_c_pt = max(5.0, float(fs_c if fs_c is not None else 16.0) * scale_k)
                c_lines = [ln_s for ln_s in raw_c.splitlines() if ln_s.strip()] or [plain_c]
                max_em_c = max((ls.estimate_origin_rich_text_em(ln_s) for ln_s in c_lines), default=0.8)
                unrot_cw = max(1.0, (max_em_c + 0.12) * phys_c_pt * unit_to_pct_w)
                line_hc = max(1.3, phys_c_pt * 1.20 * cap_to_pct_h)
                unrot_ch = max(line_hc, len(c_lines) * line_hc)
                ang_cm = int(round(ang_c)) % 180
                rad_c = math.radians(ang_cm)
                cw_in = (unrot_cw / 100.0) * eff_pw_in
                ch_in = (unrot_ch / 100.0) * eff_ph_in
                rcw_in = abs(cw_in * math.cos(rad_c)) + abs(ch_in * math.sin(rad_c))
                rch_in = abs(cw_in * math.sin(rad_c)) + abs(ch_in * math.cos(rad_c))
                est_cw = (rcw_in / eff_pw_in) * 100.0
                est_ch = (rch_in / eff_ph_in) * 100.0
                eff_cha = int(ha_c) if ha_c in (0, 1, 2) else 0
                eff_cva = int(va_c) if va_c in (0, 1, 2) else 0
                cx0 = (
                    anch_c[0]
                    if eff_cha == 0
                    else (anch_c[0] - est_cw if eff_cha == 2 else anch_c[0] - 0.5 * est_cw)
                )
                cx1 = cx0 + est_cw
                cy0 = (
                    anch_c[1]
                    if eff_cva == 0
                    else (anch_c[1] - est_ch if eff_cva == 2 else anch_c[1] - 0.5 * est_ch)
                )
                cy1 = cy0 + est_ch
                gnm_low = gnm.lower()
                if gnm_low.startswith(("tag", "pnltag")) or re.fullmatch(r"\(?[a-zA-Z]\)?", plain_c):
                    c_kind = "panel_tag"
                elif gnm_low.startswith("peaklbl"):
                    c_kind = "peak_label"
                elif gnm_low.startswith("pnltitle"):
                    c_kind = "panel_title"
                else:
                    c_kind = "text"
                visual_objects.append(
                    {
                        "name": gnm,
                        "kind": c_kind,
                        "layer_num": lay_num,
                        "plain_text": plain_c,
                        "fsize_pt": round(phys_c_pt, 2),
                        "angle_deg": int(ang_c),
                        "box_frame": box_c,
                        "is_interior": (
                            (l_pct <= 0.5 * (cx0 + cx1) <= l_pct + w_pct)
                            and (t_pct <= 0.5 * (cy0 + cy1) <= t_pct + h_pct)
                        ),
                        "anchor_page_pct": [round(anch_c[0], 3), round(anch_c[1], 3)],
                        "bbox_page_pct": [round(cx0, 3), round(cy0, 3), round(cx1, 3), round(cy1, 3)],
                    }
                )
        except Exception:
            pass
        if ax_x["from"] is not None and ax_x["to"] is not None:
            xlim = [float(ax_x["from"]), float(ax_x["to"])]
            x_scale = str(ax_x["scale"] or "linear")
        else:
            xlim = []
            x_scale = "linear"

        ax_y = axes_map["y"]
        if ax_y["from"] is not None and ax_y["to"] is not None:
            ylim = [float(ax_y["from"]), float(ax_y["to"])]
            y_scale = str(ax_y["scale"] or "linear")
        else:
            ylim = []
            y_scale = "linear"

        x_invert = bool(len(xlim) == 2 and xlim[0] > xlim[1])
        y_invert = bool(len(ylim) == 2 and ylim[0] > ylim[1])
        x_lo, x_hi = (min(xlim), max(xlim)) if len(xlim) == 2 else (None, None)
        y_lo, y_hi = (min(ylim), max(ylim)) if len(ylim) == 2 else (None, None)

        plots_out: List[Dict[str, Any]] = []
        plist = gl.plot_list()
        # Single-snapshot column-slice cache to avoid re-fetching shared X columns across N bands.
        _snap_num_cache: Dict[Tuple[str, str, int, Any], List[Optional[float]]] = {}
        _snap_raw_cache: Dict[Tuple[str, str, int, Any], List[Any]] = {}

        def _cached_numeric_slice(wks_obj: Any, bk_k: str, sh_k: str, col_i: int, rwin: Any) -> List[Optional[float]]:
            ck = (bk_k, sh_k, int(col_i), tuple(rwin) if isinstance(rwin, (list, tuple)) else rwin)
            if ck in _snap_num_cache:
                return _snap_num_cache[ck]
            vals_c = _extract_numeric_slice(wks_obj, col_i, rwin)
            _snap_num_cache[ck] = vals_c
            return vals_c

        def _cached_raw_slice(wks_obj: Any, bk_k: str, sh_k: str, col_i: int, rwin: Any) -> List[Any]:
            ck = (bk_k, sh_k, int(col_i), tuple(rwin) if isinstance(rwin, (list, tuple)) else rwin)
            if ck in _snap_raw_cache:
                return _snap_raw_cache[ck]
            vals_c = _extract_raw_slice(wks_obj, col_i, rwin)
            _snap_raw_cache[ck] = vals_c
            return vals_c
        # OriginExt can expose Count but no iterable DataPlots on a freshly rendered page.
        # Recover bindings by indexed Origin C ranges, without indexing the failing COM collection.
        n_plots = len(plist)
        if visual_qa:
            n_plots = max(n_plots, int(gl.obj.DataPlots.Count))
        for p_idx in range(n_plots):
            p_name = ds_name = ""
            if len(plist) == n_plots:
                dp = plist[p_idx]
                try:
                    p_name = str(dp.obj.GetName() or "")
                except Exception:
                    p_name = ""
                try:
                    ds_name = str(dp.obj.GetDatasetName() or p_name)
                except Exception:
                    ds_name = p_name
            try:
                p_type_code = int(gl.get_int(f"plot{p_idx + 1}.type"))
            except Exception:
                p_type_code = 0

            rng_info = oc.query_dataplot_range_strings(op, gp.name, idx, p_idx)
            parsed = _parse_origin_plot_range(
                rng_info.get("plain", ""),
                non_auto_str=rng_info.get("non_auto_rows", ""),
                dataset_name=ds_name,
            )

            mat_info = _find_matrix_book_and_sheet(
                op,
                parsed["book"],
                parsed["sheet"],
                ds_name,
                rng_info.get("plain", ""),
                p_type_code,
            )

            qa_geometry = {}
            if mat_info["is_matrix"]:
                data_kind = "matrix"
                is_err_plot = False
                actual_book = mat_info["book"]
                actual_sheet = mat_info["sheet"]
                x_sn, y_sn, err_sns = None, None, []
                valid_pts = int(mat_info["valid_count"])
                x_bounds = mat_info["x_bounds"]
                y_bounds = mat_info["y_bounds"]
                clipped_x, clipped_y = 0, 0
                if mat_info["found"]:
                    broken = bool(valid_pts == 0)
                    binding_status = "broken" if broken else "ok"
                elif parsed["book"]:
                    broken = True
                    binding_status = "broken"
                else:
                    broken = False
                    binding_status = "unknown"
            else:
                actual_book = parsed["book"]
                wks = _find_exact_sheet(op, parsed["book"] or "", parsed["sheet"] or "")
                actual_sheet = wks.name if wks is not None else parsed["sheet"]
                y_sn, y_ci = _resolve_col_short_name_and_idx(wks, parsed["y_col"])
                x_sn, x_ci = _resolve_col_short_name_and_idx(wks, parsed["x_col"])
                if x_ci < 0 and wks is not None and y_ci >= 0 and x_sn != "#":
                    x_sn_auto, x_ci_auto = _find_left_x_col(wks, y_ci)
                    if x_ci_auto >= 0:
                        x_sn, x_ci = x_sn_auto, x_ci_auto

                err_sns = []
                for ec in parsed["err_cols"]:
                    esn, _ = _resolve_col_short_name_and_idx(wks, ec)
                    if esn:
                        err_sns.append(esn)

                is_err_plot = bool(err_sns)
                if not is_err_plot and parsed["x_col"] is None and wks is not None and y_ci >= 0:
                    try:
                        y_desig_code = int(wks.obj[y_ci].GetType())
                        if y_desig_code in (2, 6):
                            is_err_plot = True
                    except Exception:
                        pass

                bk_cache_k = str(actual_book or "")
                sh_cache_k = str(actual_sheet or "")
                y_vals = _cached_numeric_slice(wks, bk_cache_k, sh_cache_k, y_ci, parsed["fixed_row_window"])
                if x_ci >= 0:
                    x_vals = _cached_numeric_slice(wks, bk_cache_k, sh_cache_k, x_ci, parsed["fixed_row_window"])
                elif y_vals:
                    r_off = int(parsed["fixed_row_window"][0]) if parsed["fixed_row_window"] else 1
                    x_vals = [float(r_off + k) for k in range(len(y_vals))]
                else:
                    x_vals = []

                # Retain gaps and exact row alignment only in the transient render audit.
                n_pair = min(len(x_vals), len(y_vals)) if (x_vals and y_vals) else 0
                if visual_qa and n_pair and not is_err_plot and is_2d_cart and p_type_code in (0, 200, 201, 202):
                    qa_geometry = {"x": x_vals[:n_pair], "y": y_vals[:n_pair],
                                   "connect": None if not p_type_code else p_type_code != 201}
                fin_x: List[float] = []
                fin_y: List[float] = []
                for k in range(n_pair):
                    xv, yv = x_vals[k], y_vals[k]
                    if xv is not None and yv is not None:
                        fin_x.append(xv)
                        fin_y.append(yv)

                valid_pts = len(fin_y)
                if (
                    valid_pts == 0
                    and x_ci >= 0
                    and y_vals
                    and not any(v is not None for v in x_vals)
                    and any(v is not None for v in y_vals)
                ):
                    raw_x = _cached_raw_slice(wks, bk_cache_k, sh_cache_k, x_ci, parsed["fixed_row_window"])
                    n_cat_x = min(len(raw_x), len(y_vals))
                    for k in range(n_cat_x):
                        rx, yv = raw_x[k], y_vals[k]
                        if yv is not None and not _is_missing_cell(rx) and str(rx).strip() != "":
                            fin_y.append(yv)
                    valid_pts = len(fin_y)
                elif (
                    valid_pts == 0
                    and y_ci >= 0
                    and x_vals
                    and not any(v is not None for v in y_vals)
                    and any(v is not None for v in x_vals)
                ):
                    raw_y = _cached_raw_slice(wks, bk_cache_k, sh_cache_k, y_ci, parsed["fixed_row_window"])
                    n_cat_y = min(len(x_vals), len(raw_y))
                    for k in range(n_cat_y):
                        xv, ry = x_vals[k], raw_y[k]
                        if xv is not None and not _is_missing_cell(ry) and str(ry).strip() != "":
                            fin_x.append(xv)
                    valid_pts = len(fin_x)

                x_bounds = [min(fin_x), max(fin_x)] if fin_x else None
                y_bounds = [min(fin_y), max(fin_y)] if fin_y else None

                clipped_x = 0
                clipped_y = 0
                if fin_x and x_lo is not None and x_hi is not None and not is_err_plot:
                    x_tol = max(1e-9, 1e-7 * max(abs(x_hi - x_lo), abs(x_lo), abs(x_hi), 1.0))
                    clipped_x = sum(1 for v in fin_x if v < (x_lo - x_tol) or v > (x_hi + x_tol))
                if fin_y and y_lo is not None and y_hi is not None and not is_err_plot:
                    y_tol = max(1e-9, 1e-7 * max(abs(y_hi - y_lo), abs(y_lo), abs(y_hi), 1.0))
                    clipped_y = sum(1 for v in fin_y if v < (y_lo - y_tol) or v > (y_hi + y_tol))

                if wks is not None:
                    data_kind = "worksheet"
                    broken = bool((y_ci < 0 or valid_pts == 0) and not is_err_plot)
                    binding_status = "broken" if broken else "ok"
                elif parsed["book"]:
                    data_kind = "worksheet"
                    broken = not is_err_plot
                    binding_status = "broken" if broken else "ok"
                else:
                    data_kind = "unknown"
                    broken = False
                    binding_status = "unknown"

            plots_out.append(
                {
                    "plot_index": p_idx,
                    "plot_num": p_idx + 1,
                    "name": p_name,
                    "dataset_name": ds_name,
                    **qa_geometry,
                    "plot_type_code": p_type_code,
                    "is_error_bar": is_err_plot,
                    "data_kind": data_kind,
                    "binding_status": binding_status,
                    "range_string": rng_info.get("plain", ""),
                    "range_with_rows": rng_info.get("with_rows", ""),
                    "fixed_row_window": parsed["fixed_row_window"],
                    "book": actual_book,
                    "sheet": actual_sheet,
                    "x_col": x_sn,
                    "y_col": y_sn,
                    "err_cols": err_sns,
                    "valid_point_count": valid_pts,
                    "x_data_bounds": x_bounds,
                    "y_data_bounds": y_bounds,
                    "clipped_x_count": clipped_x,
                    "clipped_y_count": clipped_y,
                    "broken": broken,
                }
            )

        is_typo_overlay = bool(
            plots_out
            and abs(rect_in[0]) <= 0.02
            and abs(rect_in[1]) <= 0.02
            and abs(rect_in[2] - pw_in) <= 0.05
            and abs(rect_in[3] - ph_in) <= 0.05
            and all(str(pt.get("sheet") or "").lower() == "anchors" for pt in plots_out)
        )
        if is_typo_overlay:
            for pt in plots_out:
                pt["data_kind"] = "generated"
                pt["binding_status"] = "ok"
                pt["broken"] = False

        layers_out.append(
            {
                "layer_index": idx,
                "layer_num": lay_num,
                "unit_code": u_code,
                "rect_in": list(rect_in),
                "rect_page_pct": rect_page_pct,
                "rect_verified": rect_verified,
                "is_2d_cartesian": is_2d_cart,
                "is_typography_overlay": is_typo_overlay,
                "plot_count": len(plots_out),
                "primary_plot_count": sum(1 for pt in plots_out if not pt["is_error_bar"]),
                "object_count": obj_count,
                "axis_titles": axis_titles_map,
                "legend": legend_snap,
                "has_color_scale": has_color_scale,
                "visual_objects": visual_objects,
                "axes": axes_map,
                "xlim": xlim,
                "ylim": ylim,
                "x_scale": x_scale,
                "y_scale": y_scale,
                "x_invert": x_invert,
                "y_invert": y_invert,
                "plots": plots_out,
            }
        )

    return {
        "graph_name": gp.name,
        "long_name": str(getattr(gp, "lname", "") or ""),
        "folder": folder,
        "page_units": raw_units,
        "page_width": round(raw_w, 6),
        "page_height": round(raw_h, 6),
        "page_width_in": round(pw_in, 6),
        "page_height_in": round(ph_in, 6),
        "layer_count": len(layers_out),
        "layers": layers_out,
    }


def _has_valid_origin_project_magic(proj_path: Path, *, min_size_bytes: int = 3) -> bool:
    """
    Fast binary magic-header precheck before `op.open(...)`:
    Passing a non-Origin file (e.g. arbitrary bytes or a Git LFS pointer) to `op.open(...)` causes
    `Origin64.exe` to pop a hidden modal UI MessageBox that blocks `WM_CLOSE` / `op.exit()`.
    Valid Origin `.opju`/`.opj` projects begin with `b"CPY"` (`CPYUA` / `CPYA` / `CPY`).
    """
    ext_low = proj_path.suffix.lower()
    if ext_low not in (".opju", ".opj"):
        return False
    try:
        if int(proj_path.stat().st_size) < int(min_size_bytes):
            return False
        with open(proj_path, "rb") as fh:
            head8 = fh.read(8)
    except OSError:
        return False
    return head8.startswith(b"CPY")


def open_working_project(
    op: Any,
    working_path: Path,
    *,
    readonly: bool = False,
) -> None:
    """Open an Origin `.opju`/`.opj` project file strictly and verify load succeeded."""
    wp = Path(working_path).resolve()
    if not wp.exists() or not wp.is_file():
        raise FileNotFoundError(f"ERR_SOURCE_NOT_FOUND: Origin project file not found: {wp}")
    if not _has_valid_origin_project_magic(wp, min_size_bytes=3):
        raise RuntimeError(
            f"ERR_REOPEN_VERIFY_FAILED: Origin failed to open project '{wp}' (invalid magic header, readonly={readonly})."
            if readonly
            else f"ERR_SOURCE_BUSY: Origin failed to open working project '{wp}' (invalid magic header)."
        )
    ok = op.open(str(wp), readonly=bool(readonly), asksave=False)
    if not ok:
        raise RuntimeError(
            f"ERR_REOPEN_VERIFY_FAILED: Origin failed to open project '{wp}' (readonly={readonly})."
            if readonly
            else f"ERR_SOURCE_BUSY: Origin failed to open working project '{wp}'."
        )


def path_aliases_any(candidate: Path, forbidden_paths: Sequence[str | Path]) -> Optional[Path]:
    """Return the first forbidden path aliased by `candidate` (case-folded path equality or `os.path.samefile`)."""
    cand_res = Path(candidate).resolve()
    cand_norm = os.path.normcase(str(cand_res))
    for fp in forbidden_paths:
        if not fp:
            continue
        forb_res = Path(fp).resolve()
        if cand_norm == os.path.normcase(str(forb_res)):
            return forb_res
        if cand_res.exists() and forb_res.exists():
            try:
                if os.path.samefile(cand_res, forb_res):
                    return forb_res
            except OSError:
                pass
    return None


_path_aliases_any = path_aliases_any


def save_working_project(
    op: Any,
    working_path: str | Path,
    *,
    forbidden_paths: Sequence[str | Path] = (),
    allow_locked_rename: bool = False,
    strict_verify: bool = True,
    pre_save_hook: Optional[Callable[[Any], None]] = None,
) -> str:
    """
    Canonical project saver unifying generated `.opju` saves (`allow_locked_rename=True`) and
    copy-first working-project saves (`strict_verify=True`, `forbidden_paths=...`) with version-aware
    `.opju`/`.opj` format redirection, source-alias protection, and live capability recording.
    """
    if pre_save_hook is not None:
        pre_save_hook(op)

    out_p = Path(working_path).resolve()
    caps = oc.get_session_capabilities()
    if not caps.supports_opju and out_p.suffix.lower() == ".opju":
        out_p = out_p.with_suffix(".opj")
        oc.record_compat_warning(
            f"{caps.release_name} (< 9.5) does not support .opju; saved legacy .opj at {out_p.name}."
        )
    elif not caps.supports_save_opj and out_p.suffix.lower() == ".opj":
        out_p = out_p.with_suffix(".opju")
        oc.record_compat_warning(
            f"{caps.release_name} (>= 2023) does not support saving legacy .opj; redirected to {out_p.name}."
        )

    if forbidden_paths:
        aliased = path_aliases_any(out_p, forbidden_paths)
        if aliased is not None:
            raise ValueError(
                f"ERR_SOURCE_ALIAS: Refused saving working project '{out_p}' because it aliases "
                f"protected source project '{aliased}'."
            )

    out_p.parent.mkdir(parents=True, exist_ok=True)
    if allow_locked_rename and out_p.exists():
        try:
            with open(out_p, "r+b"):
                pass
        except PermissionError:
            stamp = time.strftime("%H%M%S")
            out_p = out_p.with_name(f"{out_p.stem}_unlocked_{stamp}{out_p.suffix}")

    try:
        ok = op.save(str(out_p))
    except Exception as exc:
        oc.record_session_diagnostic(
            oc.format_origin_failure_report(exc, stage="save", operation="op.save", caps=caps)
        )
        raise

    verified_disk = out_p.exists() and out_p.stat().st_size >= 512
    if strict_verify and (not ok or not verified_disk):
        err_sv = RuntimeError(f"ERR_REOPEN_VERIFY_FAILED: Failed to save working project '{out_p}'.")
        oc.record_session_diagnostic(
            oc.format_origin_failure_report(err_sv, stage="save", operation="op.save", caps=caps)
        )
        raise err_sv

    if verified_disk:
        cap_k = "save_opju" if out_p.suffix.lower() == ".opju" else "save_opj"
        kind_lbl = "working project" if strict_verify else "project"
        oc.mark_capability_live(
            cap_k,
            state="available",
            detail=f"Saved verified {out_p.suffix.lower()} {kind_lbl} '{out_p.name}' ({out_p.stat().st_size} B).",
        )
    return str(out_p)


def _index_operation_locked_columns(
    operations: Sequence[Dict[str, Any]],
) -> Dict[Tuple[str, str, str], List[int]]:
    """Parse operation `outputs` strings into `(book_lower, sheet_lower, col_lower) -> [uid, ...]`."""
    locked: Dict[Tuple[str, str, str], List[int]] = {}
    for op_item in operations:
        uid = int(op_item.get("uid") or 0)
        outputs = str(op_item.get("outputs") or "")
        for seg in re.split(r"[;\r\n]+", outputs):
            seg = seg.strip()
            if not seg:
                continue
            m = re.match(r'^\[([^\]]+)\]"?([^"!]+)"?!(.*)$', seg)
            if not m:
                continue
            bk = m.group(1).strip().strip('"').lower()
            sh = m.group(2).strip().strip('"').lower()
            rest = re.sub(r"\[[^\]]*\]\s*$", "", m.group(3).strip()).strip().strip("()")
            for part in re.split(r",(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", rest):
                c_tok, _ = _clean_range_col_token(part)
                if c_tok:
                    key = (bk, sh, c_tok.lower())
                    locked.setdefault(key, [])
                    if uid not in locked[key]:
                        locked[key].append(uid)
    return locked


def snapshot_origin_project(
    op: Any,
    target_sheets: Optional[Sequence[Tuple[str, str]]] = None,
) -> Dict[str, Any]:
    """
    Capture a JSON-serializable snapshot of the open Origin project:
      - `workbooks`: sheets & columns (short name, L/U/C, designation, formula, cell formulas,
        row bounds, finite/NaN counts, min/max, operation output locks, Data Connector flag)
      - `operations`: all Project.Operations (UID, recalc mode, dirty/invalid state, inputs/outputs)
      - `graphs`: all GraphPages across PE folders (layer inch rects, object counts, axes, plot bindings & clipping)
    """
    prev_pe = ""
    try:
        prev_pe = str(op.pe.cd() or "")
    except Exception:
        pass

    target_set = {(str(b), str(s)) for b, s in (target_sheets or ())}
    operations = oc.query_project_operations(op)
    locked_map = _index_operation_locked_columns(operations)

    workbooks_out: Dict[str, Dict[str, Any]] = {}
    try:
        for wb in op.pages("w"):
            bname = wb.name
            try:
                bfolder = str(op.pe.search(bname, 0) or "/")
            except Exception:
                bfolder = "/"
            sheets_dict: Dict[str, Dict[str, Any]] = {}
            for s_idx, wks in enumerate(wb):
                sname = wks.name
                try:
                    has_dc = str(wks.has_DC() or "")
                except Exception:
                    has_dc = ""
                try:
                    sh_rows = int(wks.rows)
                except Exception:
                    sh_rows = 0
                n_sh_cols = _safe_wks_cols(wks)
                try:
                    sh_shape = [int(wks.shape[0]), int(wks.shape[1])]
                except Exception:
                    sh_shape = [sh_rows, n_sh_cols]

                is_target_sheet = (not target_set) or ((bname, sname) in target_set)
                cols_list: List[Dict[str, Any]] = []
                for ci in range(n_sh_cols):
                    colobj = wks.obj[ci]
                    sn = str(colobj.GetName() or "")
                    ln = str(colobj.GetLongName() or "")
                    un = str(colobj.GetUnits() or "")
                    cm = str(colobj.GetComments() or "")
                    desig = _ORIGIN_COL_TYPE_TO_DESIGNATION.get(int(colobj.GetType()), "Unknown")
                    try:
                        formula = str(colobj.GetStrProp("formula") or "").strip()
                    except Exception:
                        formula = ""

                    bounds_error = False
                    try:
                        r1, r2 = wks.obj.GetBounds(ci, ci)
                        first_r, last_r = int(r1), int(r2)
                    except Exception:
                        bounds_error = True
                        first_r, last_r = -1, -1
                    row_cnt = (last_r + 1) if last_r >= 0 else 0

                    cell_f_rows: List[int] = []
                    if row_cnt > 0 and (is_target_sheet or row_cnt <= 500):
                        cell_f_rows = oc.query_column_cell_formulas(
                            op, bname, s_idx, ci, max(0, first_r), last_r, wks_obj=wks.obj
                        )

                    vals_raw = wks.to_list(ci) if row_cnt > 0 else []
                    fin_nums: List[float] = []
                    valid_cnt = 0
                    nan_cnt = 0
                    for v in vals_raw[:row_cnt]:
                        if _is_missing_cell(v):
                            nan_cnt += 1
                        else:
                            valid_cnt += 1
                            try:
                                fv = float(v)
                                if math.isfinite(fv):
                                    fin_nums.append(fv)
                            except (TypeError, ValueError):
                                pass

                    op_uids: List[int] = []
                    for cand_c in (sn.lower(), ln.lower(), str(ci + 1)):
                        if not cand_c:
                            continue
                        for cand_s in (sname.lower(), str(s_idx + 1)):
                            for u in locked_map.get((bname.lower(), cand_s, cand_c), ()):
                                if u not in op_uids:
                                    op_uids.append(u)

                    cols_list.append(
                        {
                            "index": ci,
                            "short_name": sn,
                            "long_name": ln,
                            "units": un,
                            "comments": cm,
                            "designation": desig,
                            "formula": formula,
                            "has_cell_formula": bool(cell_f_rows),
                            "cell_formula_rows": cell_f_rows,
                            "row_count": row_cnt,
                            "bounds_error": bounds_error,
                            "first_row": first_r,
                            "last_row": last_r,
                            "finite_count": len(fin_nums),
                            "valid_count": valid_cnt,
                            "nan_count": nan_cnt,
                            "min_val": min(fin_nums) if fin_nums else None,
                            "max_val": max(fin_nums) if fin_nums else None,
                            "locked_by_op": bool(op_uids),
                            "locked_op_uids": op_uids,
                            "connector_locked": bool(has_dc),
                        }
                    )

                sheets_dict[sname] = {
                    "book": bname,
                    "sheet": sname,
                    "index": s_idx,
                    "rows": sh_rows,
                    "shape": sh_shape,
                    "has_dc": has_dc,
                    "columns": cols_list,
                }
            workbooks_out[bname] = {
                "name": bname,
                "long_name": str(getattr(wb, "lname", "") or ""),
                "folder": bfolder,
                "sheets": sheets_dict,
            }

        graphs_out: Dict[str, Dict[str, Any]] = {}
        for gp in op.pages("g"):
            graphs_out[gp.name] = snapshot_graph_bindings(op, gp)
    finally:
        if prev_pe:
            try:
                op.pe.cd(prev_pe)
            except Exception:
                pass

    return {
        "workbooks": workbooks_out,
        "operations": operations,
        "graphs": graphs_out,
    }


def prepare_working_opju_copy(
    source_opju: str | Path,
    output_dir: str | Path,
    *,
    output_opju_name: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Copy-first safety boundary for `update_existing`:
    Hash `source_opju`, verify target path is NOT an alias/samefile/hardlink,
    clone `source_opju` -> `working_opju` inside `output_dir`, and verify identical SHA-256.
    """
    src = Path(source_opju)
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"ERR_SOURCE_NOT_FOUND: Source Origin project not found: {src}")
    ext = src.suffix.lower()
    if ext not in (".opju", ".opj"):
        raise ValueError(
            f"ERR_SOURCE_NOT_FOUND: Unsupported Origin project extension {ext!r} for '{src}'; expected .opju or .opj."
        )

    src_resolved = src.resolve()
    try:
        st = os.stat(src_resolved)
        source_sha256 = tc.sha256_file(src_resolved)
    except OSError as exc:
        raise PermissionError(
            f"ERR_SOURCE_BUSY: Unable to read source Origin project '{src_resolved}': {exc}"
        ) from exc

    out_p = Path(output_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    if output_opju_name and str(output_opju_name).strip():
        fname = Path(str(output_opju_name).strip()).name
        if Path(fname).suffix.lower() not in (".opju", ".opj"):
            fname = f"{fname}{ext}"
        working = (out_p / fname).resolve()
    else:
        working = (out_p / f"{src_resolved.stem}_updated{ext}").resolve()

    alias_candidates = (
        working,
        working.with_suffix(".opju").resolve(),
        working.with_suffix(".opj").resolve(),
    )
    for cand_w in alias_candidates:
        if path_aliases_any(cand_w, (src_resolved,)) is not None:
            raise ValueError(
                f"ERR_SOURCE_ALIAS: Working project path '{working}' (or its .opju/.opj redirect target '{cand_w}') "
                f"aliases source project '{src_resolved}'."
            )

    try:
        shutil.copy2(src_resolved, working)
    except OSError as exc:
        raise PermissionError(
            f"ERR_SOURCE_BUSY: Failed to copy source project '{src_resolved}' to '{working}': {exc}"
        ) from exc

    try:
        if os.path.samefile(src_resolved, working):
            raise ValueError(
                f"ERR_SOURCE_ALIAS: Working copy '{working}' resolved to same file as '{src_resolved}'."
            )
    except OSError:
        pass

    copied_sha = tc.sha256_file(working)
    if copied_sha != source_sha256:
        raise RuntimeError(
            f"ERR_SOURCE_BUSY: Working copy hash mismatch after copy ({copied_sha} != {source_sha256})."
        )

    return {
        "source_opju": str(src_resolved),
        "working_opju": str(working),
        "source_sha256": source_sha256,
        "source_stat": {
            "st_dev": int(st.st_dev),
            "st_ino": int(st.st_ino),
            "st_size": int(st.st_size),
            "st_mtime_ns": int(st.st_mtime_ns),
        },
    }


def apply_worksheet_column_updates(
    op: Any,
    bindings_plan: Sequence[Dict[str, Any]],
    *,
    formula_policy: str = "protect",
) -> Dict[str, Any]:
    """
    Transactionally preflight ALL target books/sheets/columns BEFORE mutating any cell, then
    apply bounded column updates preserving column metadata (`L`/`U`/`C`/designation) and
    clearing trailing rows ONLY in target columns (never shrinking `wks.rows`).
    """
    f_policy = str(formula_policy or "protect").strip().lower()
    if f_policy not in ("protect", "skip", "overwrite"):
        raise ValueError(f"Unsupported formula_policy {formula_policy!r}; expected 'protect', 'skip', or 'overwrite'.")

    operations = oc.query_project_operations(op)
    locked_map = _index_operation_locked_columns(operations)

    planned_ops: List[Dict[str, Any]] = []
    warnings_out: List[Dict[str, str]] = []
    updated_sheets_set: List[Tuple[str, str]] = []

    for _b_idx, binding in enumerate(bindings_plan):
        book_name = str(binding.get("book") or "").strip()
        sheet_name = str(binding.get("sheet") or "").strip()
        source_key = str(binding.get("source") or "")
        raw_strategy = str(binding.get("strategy") or "replace_truncate").strip().lower()
        strategy = "replace_exact" if raw_strategy == "replace" else raw_strategy
        if strategy not in ("replace_truncate", "replace_exact"):
            raise ValueError(
                f"Unsupported update strategy {binding.get('strategy')!r}; expected 'replace_truncate' or 'replace_exact'."
            )
        preserve_meta = bool(binding.get("preserve_metadata", True)) and (not bool(binding.get("update_metadata", False)))

        wb = op.find_book("w", book_name) if book_name else None
        if wb is None:
            raise KeyError(f"ERR_WORKSHEET_NOT_FOUND: Workbook '{book_name}' not found in project.")
        wks = None
        sheet_idx = -1
        for si, cand_wks in enumerate(wb):
            if cand_wks.name == sheet_name:
                wks = cand_wks
                sheet_idx = si
                break
        if wks is None:
            raise KeyError(
                f"ERR_WORKSHEET_NOT_FOUND: Worksheet '[{book_name}]{sheet_name}' not found in project."
            )

        try:
            has_dc = bool(wks.has_DC())
        except Exception:
            has_dc = False

        if (book_name, sheet_name) not in updated_sheets_set:
            updated_sheets_set.append((book_name, sheet_name))

        for c_item in (binding.get("columns") or ()):
            raw_target = c_item.get("target")
            if not isinstance(raw_target, str) or not raw_target.strip():
                raise ValueError(
                    f"ERR_COLUMN_NOT_FOUND: Target column in '[{book_name}]{sheet_name}' must be a non-empty short-name string, got {raw_target!r}."
                )
            target_sn = raw_target.strip()
            from_ref = c_item.get("from")
            raw_vals = c_item.get("values")
            if raw_vals is None:
                raise ValueError(
                    f"ERR_MISSING_VALUE: Resolved values missing for target column '[{book_name}]{sheet_name}!{target_sn}'."
                )
            miss_pol = str(c_item.get("missing") or binding.get("missing") or "error")
            prep_vals, is_num, new_valid_len = _prepare_origin_column_values(raw_vals, missing=miss_pol)

            col_idx = -1
            n_upd_cols = _safe_wks_cols(wks)
            for ci in range(n_upd_cols):
                try:
                    if str(wks.obj[ci].GetName() or "") == target_sn:
                        col_idx = ci
                        break
                except Exception:
                    continue
            if col_idx < 0:
                raise KeyError(
                    f"ERR_COLUMN_NOT_FOUND: Target column '{target_sn}' not found in '[{book_name}]{sheet_name}'."
                )

            colobj = wks.obj[col_idx]
            old_ln = str(colobj.GetLongName() or "")
            old_un = str(colobj.GetUnits() or "")
            old_cm = str(colobj.GetComments() or "")
            old_type = int(colobj.GetType())
            old_desig_letter = _DESIGNATION_TO_LETTER.get(
                _ORIGIN_COL_TYPE_TO_DESIGNATION.get(old_type, "Y").upper(), "Y"
            )
            try:
                formula = str(colobj.GetStrProp("formula") or "").strip()
            except Exception:
                formula = ""
            try:
                old_r1, old_r2 = wks.obj.GetBounds(col_idx, col_idx)
                old_first_r, old_last_r = int(old_r1), int(old_r2)
            except Exception:
                old_first_r, old_last_r = -1, -1
            old_row_count = (old_last_r + 1) if old_last_r >= 0 else 0

            old_raw = wks.to_list(col_idx) if old_row_count > 0 else []
            old_valid_len = sum(1 for v in old_raw[:old_row_count] if not _is_missing_cell(v))

            cell_f_rows = (
                oc.query_column_cell_formulas(op, book_name, sheet_idx, col_idx, max(0, old_first_r), old_last_r, wks_obj=wks.obj)
                if old_row_count > 0
                else []
            )

            op_uids: List[int] = []
            for cand_c in (target_sn.lower(), old_ln.lower(), str(col_idx + 1)):
                if not cand_c:
                    continue
                for cand_s in (sheet_name.lower(), str(sheet_idx + 1)):
                    for u in locked_map.get((book_name.lower(), cand_s, cand_c), ()):
                        if u not in op_uids:
                            op_uids.append(u)

            was_formula = bool(formula or cell_f_rows)
            was_locked = bool(op_uids or has_dc)
            is_protected = was_formula or was_locked
            obj_id = f"[{book_name}]{sheet_name}!{target_sn}"

            action = "update"
            if is_protected:
                if f_policy == "protect":
                    raise RuntimeError(
                        f"ERR_FORMULA_COLUMN_PROTECTED: Target column '{obj_id}' is protected "
                        f"(formula={formula!r}, cell_formula_rows={cell_f_rows}, op_uids={op_uids}, has_dc={has_dc})."
                    )
                if f_policy == "skip":
                    action = "skip"
                    warnings_out.append(
                        {
                            "code": "WARN_FORMULA_COLUMN_SKIPPED",
                            "object_id": obj_id,
                            "detail": (
                                f"Skipped protected column '{obj_id}' under formula_policy='skip' "
                                f"(formula={formula!r}, op_uids={op_uids}, has_dc={has_dc})."
                            ),
                        }
                    )
                else:
                    warnings_out.append(
                        {
                            "code": "WARN_FORMULA_COLUMN_OVERWRITTEN",
                            "object_id": obj_id,
                            "detail": (
                                f"Overwriting protected column '{obj_id}' under explicit formula_policy='overwrite' "
                                f"(previous formula={formula!r})."
                            ),
                        }
                    )

            if action == "update" and strategy == "replace_exact":
                if len(prep_vals) != old_row_count:
                    raise ValueError(
                        f"ERR_ROW_COUNT_MISMATCH: Column '{obj_id}' has {old_row_count} rows, "
                        f"but update supplied {len(prep_vals)} rows under strategy='replace_exact'."
                    )

            planned_ops.append(
                {
                    "action": action,
                    "wks": wks,
                    "book": book_name,
                    "sheet": sheet_name,
                    "sheet_index": sheet_idx,
                    "target": target_sn,
                    "col_index": col_idx,
                    "source": source_key,
                    "from_col": from_ref,
                    "strategy": strategy,
                    "preserve_metadata": preserve_meta,
                    "prepared_values": prep_vals,
                    "is_numeric": is_num,
                    "new_row_count": len(prep_vals),
                    "new_valid_len": new_valid_len,
                    "old_row_count": old_row_count,
                    "old_valid_len": old_valid_len,
                    "old_meta": {
                        "long_name": old_ln,
                        "units": old_un,
                        "comments": old_cm,
                        "designation_letter": old_desig_letter,
                    },
                    "was_formula": was_formula,
                    "was_locked": was_locked,
                    "has_col_formula": bool(formula),
                }
            )

    updated_columns: List[Dict[str, Any]] = []
    skipped_columns: List[Dict[str, Any]] = []

    for p_op in planned_ops:
        if p_op["action"] == "skip":
            skipped_columns.append(
                {
                    "book": p_op["book"],
                    "sheet": p_op["sheet"],
                    "target": p_op["target"],
                    "col_index": p_op["col_index"],
                    "source": p_op["source"],
                    "from_col": p_op["from_col"],
                    "strategy": p_op["strategy"],
                    "status": "skipped",
                    "skipped": True,
                    "skip_reason": "formula" if p_op["was_formula"] else "locked",
                    "old_row_count": p_op["old_row_count"],
                    "old_valid_len": p_op["old_valid_len"],
                    "new_row_count": p_op["old_row_count"],
                    "new_valid_len": p_op["old_valid_len"],
                    "truncated_rows": 0,
                    "trailing_cleared_verified": True,
                    "metadata_preserved": True,
                    "was_formula": p_op["was_formula"],
                    "was_locked": p_op["was_locked"],
                }
            )
            continue

        wks = p_op["wks"]
        ci = int(p_op["col_index"])
        new_vals = p_op["prepared_values"]
        new_len = len(new_vals)
        old_len = int(p_op["old_row_count"])

        if f_policy == "overwrite" and p_op["has_col_formula"]:
            try:
                wks.set_formula(ci, "")
            except Exception:
                pass

        wks.from_list(ci, new_vals, start=0)

        truncated_rows = 0
        trailing_verified = True
        if p_op["strategy"] == "replace_truncate" and old_len > new_len:
            truncated_rows = old_len - new_len
            oc_trunc_ok = oc.truncate_worksheet_column(
                op, p_op["book"], int(p_op["sheet_index"]), ci, new_len
            )
            if not oc_trunc_ok:
                clear_fill = [float("nan")] * truncated_rows if p_op["is_numeric"] else [""] * truncated_rows
                wks.from_list(ci, clear_fill, start=new_len)
                try:
                    wks.lt_exec(f"range _so_tr = col({ci + 1}); _so_tr.SetSize({new_len});")
                except Exception:
                    pass
            try:
                _nr1, nr2 = wks.obj.GetBounds(ci, ci)
                rb_list = wks.to_list(ci)
                trailing_non_missing = [v for v in rb_list[new_len:] if not _is_missing_cell(v)]
                trailing_verified = (int(nr2) < new_len) and (len(trailing_non_missing) == 0)
            except Exception:
                trailing_verified = len(wks.to_list(ci)) <= new_len

        meta_preserved = True
        if p_op["preserve_metadata"]:
            colobj = wks.obj[ci]
            om = p_op["old_meta"]
            try:
                if str(colobj.GetLongName() or "") != om["long_name"]:
                    colobj.SetLongName(om["long_name"])
                if str(colobj.GetUnits() or "") != om["units"]:
                    colobj.SetUnits(om["units"])
                if str(colobj.GetComments() or "") != om["comments"]:
                    colobj.SetComments(om["comments"])
                wks.obj.SetColDesignations(om["designation_letter"], 0, ci, ci)
                meta_preserved = (
                    str(colobj.GetLongName() or "") == om["long_name"]
                    and str(colobj.GetUnits() or "") == om["units"]
                    and str(colobj.GetComments() or "") == om["comments"]
                )
            except Exception:
                meta_preserved = False

        updated_columns.append(
            {
                "book": p_op["book"],
                "sheet": p_op["sheet"],
                "target": p_op["target"],
                "col_index": ci,
                "source": p_op["source"],
                "from_col": p_op["from_col"],
                "strategy": p_op["strategy"],
                "status": "updated",
                "old_row_count": old_len,
                "old_valid_len": p_op["old_valid_len"],
                "new_row_count": new_len,
                "new_valid_len": p_op["new_valid_len"],
                "truncated_rows": truncated_rows,
                "trailing_cleared_verified": trailing_verified,
                "metadata_preserved": meta_preserved,
                "was_formula": p_op["was_formula"],
                "was_locked": p_op["was_locked"],
            }
        )

    updated_books = {b for b, _s in updated_sheets_set}
    updated_pairs = {(b.lower(), s.lower()) for b, s in updated_sheets_set}
    affected_graphs: List[str] = []
    for gp in op.pages("g"):
        g_snap = snapshot_graph_bindings(op, gp)
        is_aff = False
        for ly in g_snap["layers"]:
            for pt in ly["plots"]:
                pb = str(pt.get("book") or "").lower()
                ps = str(pt.get("sheet") or "").lower()
                if (pb, ps) in updated_pairs or (pb and any(pb == ub.lower() for ub in updated_books)):
                    is_aff = True
                    break
            if is_aff:
                break
        if is_aff:
            affected_graphs.append(gp.name)

    return {
        "formula_policy": f_policy,
        "updated_sheets": [[b, s] for b, s in updated_sheets_set],
        "updated_columns": updated_columns,
        "skipped_columns": skipped_columns,
        "affected_graphs": affected_graphs,
        "recalc_policy": "pending",
        "recalc_ran_uids": [],
        "warnings": warnings_out,
    }


def execute_safe_opju_writeback(
    source_opju: str | Path,
    working_opju: str | Path,
    *,
    expected_sha256: Optional[str],
    preflight_sha256: str,
    audit: Dict[str, Any],
    allow_clipped_writeback: bool = False,
    allow_fixed_row_window_writeback: bool = False,
    allow_fixed_window_writeback: bool = False,
) -> Dict[str, Any]:
    """
    Opt-in gated atomic writeback of verified `working_opju` -> `source_opju`:
      1. Mandatory 64-hex `expected_sha256` matching preflight AND live source hash.
      2. Full audit pass (0 blocking errors, 0 unwaived fixed-row-window warnings, 0 unwaived clipping).
      3. Identical extension (refuses `.opj` -> `.opju` overwrite with `ERR_WRITEBACK_EXT_MISMATCH`).
      4. Mandatory verified timestamped backup `<stem>.bak_<YYYYMMDD_HHMMSS><ext>`.
      5. Same-volume sibling staging copy + live hash re-check + atomic `os.replace`.
    """
    for _b_nm, _b_val in (
        ("allow_clipped_writeback", allow_clipped_writeback),
        ("allow_fixed_row_window_writeback", allow_fixed_row_window_writeback),
        ("allow_fixed_window_writeback", allow_fixed_window_writeback),
    ):
        if not isinstance(_b_val, bool):
            raise TypeError(
                f"ERR_INVALID_CONFIG: Writeback safety flag '{_b_nm}' must be a boolean, got {type(_b_val).__name__} ({_b_val!r})."
            )

    src = Path(source_opju).resolve()
    work = Path(working_opju).resolve()
    res: Dict[str, Any] = {
        "enabled": True,
        "performed": False,
        "source_path": str(src),
        "working_path": str(work),
        "backup_path": None,
        "backup_sha256": None,
        "pre_swap_sha256": None,
        "post_swap_sha256": None,
        "error_code": None,
        "detail": "",
    }

    exp_hash = str(expected_sha256 or "").strip()
    if not re.fullmatch(r"[0-9a-f]{64}", exp_hash):
        res["error_code"] = "ERR_WRITEBACK_HASH_REQUIRED"
        res["detail"] = "writeback.enabled=true requires a 64-char lowercase hex expected_sha256."
        return res

    if src.suffix.lower() != work.suffix.lower():
        res["error_code"] = "ERR_WRITEBACK_EXT_MISMATCH"
        res["detail"] = (
            f"Refused writeback: working file extension {work.suffix!r} differs from source {src.suffix!r}; "
            "verified working copy is preserved."
        )
        return res

    if audit.get("passed") is not True or len(audit.get("blocking_errors") or ()) > 0:
        res["error_code"] = "ERR_WRITEBACK_AUDIT_FAILED"
        res["detail"] = "Refused writeback: project update audit did not pass cleanly."
        return res

    waive_fixed_window = bool(allow_fixed_row_window_writeback or allow_fixed_window_writeback)
    if not waive_fixed_window:
        for w in (audit.get("warnings") or ()):
            w_code = str(w.get("code") or w.get("level") or "") if isinstance(w, dict) else str(w)
            if "WARN_FIXED_PLOT_ROW_WINDOW" in w_code:
                res["error_code"] = "ERR_WRITEBACK_AUDIT_FAILED"
                res["detail"] = (
                    "Refused writeback: WARN_FIXED_PLOT_ROW_WINDOW detected "
                    "(set allow_fixed_row_window_writeback=true to waive)."
                )
                return res

    clip_items = [
        c
        for c in (audit.get("clipping_report") or ())
        if isinstance(c, dict) and (int(c.get("clipped_x_count", 0)) > 0 or int(c.get("clipped_y_count", 0)) > 0)
    ]
    if clip_items and not allow_clipped_writeback:
        res["error_code"] = "ERR_AXIS_CLIPPED_AFTER_UPDATE"
        res["detail"] = (
            f"Refused writeback: {len(clip_items)} plot(s) clipped after update "
            "(set allow_clipped_writeback=true to override)."
        )
        return res

    try:
        live_sha = tc.sha256_file(src)
    except OSError as exc:
        res["error_code"] = "ERR_WRITEBACK_SOURCE_LOCKED"
        res["detail"] = f"Source file unreadable before writeback: {exc}"
        return res

    res["pre_swap_sha256"] = live_sha
    if exp_hash != preflight_sha256 or live_sha != exp_hash:
        res["error_code"] = "ERR_SOURCE_MODIFIED_CONCURRENTLY"
        res["detail"] = (
            f"Source SHA-256 mismatch (expected={exp_hash}, preflight={preflight_sha256}, live={live_sha}); "
            "concurrent modification detected."
        )
        return res

    try:
        with open(src, "r+b"):
            pass
    except OSError as exc:
        res["error_code"] = "ERR_WRITEBACK_SOURCE_LOCKED"
        res["detail"] = f"Source file '{src}' is locked by another process: {exc}"
        return res

    stamp = time.strftime("%Y%m%d_%H%M%S")
    bak_path = src.with_name(f"{src.stem}.bak_{stamp}{src.suffix}")
    idx_b = 1
    while bak_path.exists():
        bak_path = src.with_name(f"{src.stem}.bak_{stamp}_{idx_b}{src.suffix}")
        idx_b += 1

    try:
        shutil.copy2(src, bak_path)
        bak_sha = tc.sha256_file(bak_path)
        if bak_sha != live_sha:
            raise RuntimeError(f"Backup hash mismatch ({bak_sha} != {live_sha})")
        res["backup_path"] = str(bak_path.resolve())
        res["backup_sha256"] = bak_sha
    except Exception as exc:
        res["error_code"] = "ERR_WRITEBACK_SOURCE_LOCKED"
        res["detail"] = f"Failed to create verified backup '{bak_path}': {exc}"
        return res

    working_sha = tc.sha256_file(work)
    tmp_swap = src.with_name(f".{src.stem}.__sciorigin_swap_{os.getpid()}_{int(time.time() * 1000)}{src.suffix}")
    try:
        shutil.copy2(work, tmp_swap)
        if tc.sha256_file(tmp_swap) != working_sha:
            raise RuntimeError("Staging swap copy SHA-256 verification failed.")
        if tc.sha256_file(src) != exp_hash:
            res["error_code"] = "ERR_SOURCE_MODIFIED_CONCURRENTLY"
            res["detail"] = "Source file changed immediately prior to atomic replace."
            return res
        os.replace(tmp_swap, src)
    except PermissionError as exc:
        res["error_code"] = "ERR_WRITEBACK_SOURCE_LOCKED"
        res["detail"] = f"Atomic replace refused (source locked): {exc}"
        return res
    except OSError as exc:
        res["error_code"] = "ERR_WRITEBACK_SOURCE_LOCKED"
        res["detail"] = f"Atomic replace failed: {exc}"
        return res
    finally:
        if tmp_swap.exists():
            try:
                tmp_swap.unlink()
            except OSError:
                pass

    post_sha = tc.sha256_file(src)
    res["post_swap_sha256"] = post_sha
    res["performed"] = bool(post_sha == working_sha)
    if not res["performed"]:
        res["error_code"] = "ERR_WRITEBACK_AUDIT_FAILED"
        res["detail"] = f"Post-swap hash mismatch ({post_sha} != {working_sha})."
    else:
        res["detail"] = f"Atomic writeback succeeded with verified backup '{bak_path.name}'."
    return res


# ---------------------------------------------------------------------------
# Cross-OPJU LayoutPage Composition & Reopen Verification Primitives
# ---------------------------------------------------------------------------


def _physical_file_identity(path: Path) -> Tuple[Any, ...]:
    """Return a stable physical file identity key `(st_dev, st_ino)` or normalized resolved path."""
    rp = path.resolve()
    try:
        st = os.stat(rp)
        if st.st_ino:
            return ("stat", int(st.st_dev), int(st.st_ino))
    except OSError:
        pass
    return ("path", os.path.normcase(str(rp)))


def list_project_pages_bfs(op: Any, work_dir: str | Path) -> List[Dict[str, Any]]:
    """
    Enumerate all pages across every Project Explorer folder via Origin C BFS, sorted
    deterministically by `(pe_folder_ci, name_ci)`.
    """
    return oc.run_compose_bfs_pages(op, work_dir)


def dump_layout_page_state(
    op: Any,
    layout_name: str,
    work_dir: str | Path,
    *,
    pe_folder: str = "/",
    overlap_pairs: Sequence[Sequence[str]] = (),
) -> Dict[str, Any]:
    """
    Read back complete LayoutPage geometry, live-linked `oc_type_id == 18` graph targets,
    and LabTalk tag typography (`font`, `bold`, `size_pt`, `color`, `attach`) for `opju_snapshot['layouts']`.
    """
    if pe_folder and pe_folder != "/":
        try:
            oc.set_lt_str_safe(op, "__so_ld_cd$", str(pe_folder))
            op.lt_exec('pe_cd "%(__so_ld_cd$)";')
        except Exception:
            pass
    else:
        try:
            op.lt_exec("pe_cd /;")
        except Exception:
            pass

    op.lt_exec(f'win -a "{layout_name}";')
    raw = oc.compose_layout_dump_raw(op, layout_name, work_dir)
    objs_out: List[Dict[str, Any]] = []
    for o in raw.get("objects") or ():
        rec = dict(o)
        oname = str(rec.get("name") or "")
        oc_tid = int(rec.get("oc_type_id") or -1)
        if oc_tid == 2 and oname:
            font_v = ""
            bold_v: Optional[bool] = rec.get("bold") if isinstance(rec.get("bold"), bool) else None
            size_v: Optional[float] = None
            color_v: Optional[str] = None
            try:
                op.lt_exec(f'string __so_tf$ = ""; __so_tf$ = {oname}.font$;')
                fn_s = oc.get_lt_str_safe(op, "__so_tf$").strip()
                if fn_s and not fn_s.startswith(f"{oname}."):
                    font_v = fn_s
            except Exception:
                pass
            try:
                fs_raw = oc.lt_float_safe(op, f"{oname}.fsize")
                if math.isfinite(fs_raw) and 0.0 < fs_raw < 500.0:
                    size_v = round(fs_raw, 3)
            except Exception:
                pass
            if bold_v is None:
                try:
                    bd_raw = oc.lt_float_safe(op, f"{oname}.bold")
                    if math.isfinite(bd_raw):
                        bold_v = bool(int(round(bd_raw)) != 0)
                except Exception:
                    pass
            try:
                cl_raw = oc.lt_float_safe(op, f"{oname}.color")
                if math.isfinite(cl_raw):
                    color_v = oc.decode_origin_color_hex(cl_raw, zero_hex="#000000")
            except Exception:
                pass
            rec["font"] = font_v
            rec["bold"] = bold_v
            rec["size_pt"] = size_v
            rec["color"] = color_v
        elif rec.get("kind") == "tag":
            rec.setdefault("font", "Arial")
            rec.setdefault("bold", True)
            rec.setdefault("size_pt", None)
            rec.setdefault("color", "#000000")
        else:
            rec.setdefault("font", None)
            rec.setdefault("bold", None)
            rec.setdefault("size_pt", None)
            rec.setdefault("color", None)
        objs_out.append(rec)

    norm_pairs = [
        [str(p[0]), str(p[1])]
        for p in (overlap_pairs or ())
        if isinstance(p, (list, tuple)) and len(p) == 2
    ]
    return {
        "name": str(raw.get("name") or layout_name),
        "pe_folder": str(pe_folder or "/"),
        "page_unit": raw.get("page_unit"),
        "width_lu": int(raw.get("width_lu") or 0),
        "height_lu": int(raw.get("height_lu") or 0),
        "objects": objs_out,
        "overlap_pairs": norm_pairs,
    }


def deduplicate_and_stage_compose_sources(
    panels: Sequence[Dict[str, Any]],
    stage_dir: str | Path,
) -> Dict[str, Any]:
    """
    Deduplicate physical `source_opju` inputs by `(st_dev, st_ino)` / resolved path, copy each
    unique source `.opju`/`.opj` into private `stage_dir`, and verify copy SHA-256 == source SHA-256
    BEFORE OriginPro ever opens or appends it.
    """
    sd = Path(stage_dir).resolve()
    sd.mkdir(parents=True, exist_ok=True)

    by_ident: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    ordered_sources: List[Dict[str, Any]] = []
    panel_to_source_id: Dict[str, str] = {}
    image_hashes: Dict[str, str] = {}

    for p in panels:
        pid = str(p.get("panel_id") or "").strip()
        kind = str(p.get("kind") or "").strip().lower()
        if kind == "opju_graph":
            raw_src = p.get("source_opju")
            if not raw_src:
                raise ValueError(f"ERR_COMPOSE_SOURCE: Panel '{pid}' missing source_opju.")
            src_p = Path(str(raw_src)).resolve()
            if not src_p.exists() or not src_p.is_file():
                raise FileNotFoundError(f"ERR_COMPOSE_SOURCE: Source project not found: {src_p}")
            if src_p.suffix.lower() not in (".opju", ".opj"):
                raise ValueError(
                    f"ERR_COMPOSE_SOURCE: Panel '{pid}' source_opju must be .opju/.opj, got {src_p.suffix!r}."
                )
            prune_v = p.get("prune_unselected_graphs", True)
            if not isinstance(prune_v, bool):
                raise ValueError(
                    f"ERR_COMPOSE_CONFIG: Panel '{pid}' prune_unselected_graphs must be strict bool, got {prune_v!r}."
                )
            ident = _physical_file_identity(src_p)
            if ident in by_ident:
                rec = by_ident[ident]
                if bool(rec["prune_unselected_graphs"]) != bool(prune_v):
                    raise ValueError(
                        f"ERR_COMPOSE_CONFIG: Conflicting prune_unselected_graphs settings on shared source '{src_p}'."
                    )
                rec["panel_ids"].append(pid)
                panel_to_source_id[pid] = rec["source_id"]
            else:
                s_idx = len(ordered_sources) + 1
                source_id = f"S{s_idx:02d}"
                sha_before = tc.sha256_file(src_p)
                safe_stem = re.sub(r"[^A-Za-z0-9_]+", "_", src_p.stem).strip("_")[:18] or "Src"
                staged_copy = sd / f"{source_id}_{safe_stem}{src_p.suffix.lower()}"
                shutil.copy2(src_p, staged_copy)
                copy_sha = tc.sha256_file(staged_copy)
                if copy_sha != sha_before:
                    raise RuntimeError(
                        f"ERR_COMPOSE_SOURCE: Staged temp copy hash mismatch for '{src_p}'."
                    )
                rec = {
                    "source_id": source_id,
                    "kind": "opju_graph",
                    "original_path": str(src_p),
                    "staged_path": str(staged_copy),
                    "sha256_before": sha_before,
                    "pe_subfolder": f"{source_id}_{safe_stem}",
                    "prune_unselected_graphs": bool(prune_v),
                    "panel_ids": [pid],
                }
                by_ident[ident] = rec
                ordered_sources.append(rec)
                panel_to_source_id[pid] = source_id
        elif kind == "image":
            raw_img = p.get("source_image")
            if not raw_img:
                raise ValueError(f"ERR_COMPOSE_IMAGE: Panel '{pid}' missing source_image.")
            img_p = Path(str(raw_img)).resolve()
            if not img_p.exists() or not img_p.is_file():
                raise FileNotFoundError(f"ERR_COMPOSE_IMAGE: Image file not found: {img_p}")
            image_hashes[pid] = tc.sha256_file(img_p)

    return {
        "sources": ordered_sources,
        "panel_to_source_id": panel_to_source_id,
        "image_hashes": image_hashes,
        "all_source_opju_paths": [s["original_path"] for s in ordered_sources],
    }


def _relative_pe_suffix(full_folder: str, anchor_folder_name: str) -> str:
    """Extract normalized relative folder suffix under `/Panels/<anchor_folder_name>/`."""
    parts = [seg for seg in str(full_folder or "").strip("/").split("/") if seg]
    anchor_ci = str(anchor_folder_name or "").strip().lower()
    for idx, seg in enumerate(parts):
        if seg.lower() == anchor_ci:
            return "/".join(parts[idx + 1 :]).lower()
    return "/".join(parts[1:]).lower() if len(parts) > 1 else ""


def import_staged_opju_into_pe_folder(
    op: Any,
    staged_copy_path: str | Path,
    pe_subfolder_name: str,
    work_dir: str | Path,
    *,
    pre_import_graphs: Optional[Sequence[Dict[str, Any]]] = None,
    bfs_fn: Callable[[Any, str | Path], List[Dict[str, Any]]] = list_project_pages_bfs,
) -> Dict[str, Any]:
    """
    Append `staged_copy_path` into isolated Project Explorer subfolder `/Panels/<pe_subfolder_name>`
    using `pe_mkdir` + `pe_cd` + `doc -a`, diff project-wide BFS pages before/after, and map each
    original pre-import graph deterministically to its imported (possibly auto-renamed) GraphPage.
    """
    sp = Path(staged_copy_path).resolve()
    if not sp.exists() or not sp.is_file():
        raise FileNotFoundError(f"ERR_COMPOSE_IMPORT: Staged source project missing: {sp}")
    safe_sub = re.sub(r"[^A-Za-z0-9_]+", "_", str(pe_subfolder_name or "Src")).strip("_")[:28] or "Src"

    before_pages = bfs_fn(op, work_dir)
    before_keys = {(int(p["oc_type"]), str(p["name"]).lower()) for p in before_pages}

    op.lt_exec("pe_cd /;")
    op.lt_exec('pe_mkdir "Panels" cd:=1;')
    op.lt_exec(f'pe_mkdir "{safe_sub}" cd:=1;')
    oc.set_lt_str_safe(op, "__so_comp_app$", str(sp))
    op.lt_exec('doc -a "%(__so_comp_app$)";')
    try:
        op.lt_exec("del -vs __so_comp_app$;")
    except Exception:
        pass

    after_pages = bfs_fn(op, work_dir)
    added_pages = [
        p for p in after_pages if (int(p["oc_type"]), str(p["name"]).lower()) not in before_keys
    ]
    added_graphs = [p for p in added_pages if int(p["oc_type"]) == 3]
    added_wks = [p for p in added_pages if int(p["oc_type"]) == 2]
    added_mat = [p for p in added_pages if int(p["oc_type"]) == 1]

    graph_map: Dict[str, Dict[str, Any]] = {}
    if pre_import_graphs:
        if len(added_graphs) != len(pre_import_graphs):
            raise RuntimeError(
                f"ERR_COMPOSE_IMPORT: Expected {len(pre_import_graphs)} imported GraphPage(s) from '{sp.name}', "
                f"got {len(added_graphs)} ({[g['name'] for g in added_graphs]})."
            )
        remaining = list(added_graphs)
        unmatched_src: List[Dict[str, Any]] = []
        for sg in pre_import_graphs:
            s_name = str(sg["name"])
            s_rel = _relative_pe_suffix(str(sg.get("pe_folder") or ""), "")
            hit_idx = None
            for r_i, ag in enumerate(remaining):
                a_rel = _relative_pe_suffix(str(ag.get("pe_folder") or ""), safe_sub)
                if ag["name"].lower() == s_name.lower() and (a_rel == s_rel or not s_rel):
                    hit_idx = r_i
                    break
            if hit_idx is not None:
                matched = remaining.pop(hit_idx)
                graph_map[s_name] = matched
            else:
                unmatched_src.append(dict(sg))
        still_unmatched: List[Dict[str, Any]] = []
        for sg in unmatched_src:
            s_name = str(sg["name"])
            hit_idx = next((r_i for r_i, ag in enumerate(remaining) if ag["name"].lower() == s_name.lower()), None)
            if hit_idx is not None:
                graph_map[s_name] = remaining.pop(hit_idx)
            else:
                still_unmatched.append(sg)
        for sg in still_unmatched:
            s_name = str(sg["name"])
            s_rel = _relative_pe_suffix(str(sg.get("pe_folder") or ""), "")
            hit_idx = next(
                (
                    r_i
                    for r_i, ag in enumerate(remaining)
                    if _relative_pe_suffix(str(ag.get("pe_folder") or ""), safe_sub) == s_rel
                ),
                0 if remaining else None,
            )
            if hit_idx is not None:
                graph_map[s_name] = remaining.pop(hit_idx)
    else:
        for ag in added_graphs:
            graph_map[str(ag["name"])] = ag

    return {
        "import_folder": f"/Panels/{safe_sub}/",
        "added_pages_count": len(added_pages),
        "added_graphs": added_graphs,
        "added_workbooks": [w["name"] for w in added_wks],
        "added_matrices": [m["name"] for m in added_mat],
        "graph_map": {k: v["name"] for k, v in graph_map.items()},
        "graph_details_by_orig": graph_map,
    }


def inspect_opju_project(
    source_path: str | Path,
    *,
    session_fn: Callable[[], Any],
    open_fn: Callable[..., None] = open_working_project,
    snapshot_fn: Callable[..., Dict[str, Any]] = snapshot_origin_project,
    bfs_fn: Callable[[Any, str | Path], List[Dict[str, Any]]] = list_project_pages_bfs,
) -> Dict[str, Any]:
    """
    Copy `source_path` (`.opju`/`.opj`) to an isolated temporary directory, open it read-only
    inside `session_fn()`, and return SHA-256 + full workbook/operation/graph/layout inventory.
    NEVER opens or modifies the original file.
    """
    src = Path(source_path)
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"ERR_SOURCE_NOT_FOUND: Origin project not found: {src}")
    if src.suffix.lower() not in (".opju", ".opj"):
        raise ValueError(
            f"ERR_SOURCE_NOT_FOUND: Expected .opju or .opj file, got {src.suffix!r} for '{src}'."
        )

    with tempfile.TemporaryDirectory(prefix="sciorigin_inspect_") as td:
        td_path = Path(td)
        copy_info = prepare_working_opju_copy(src, td_path, output_opju_name=f"inspect_copy{src.suffix.lower()}")
        with session_fn() as op:
            open_fn(op, Path(copy_info["working_opju"]), readonly=True)
            snap = snapshot_fn(op)
            bfs_pages: List[Dict[str, Any]] = []
            layouts_inv: List[Dict[str, Any]] = []
            try:
                bfs_pages = bfs_fn(op, td_path)
            except Exception:
                bfs_pages = []

            raw_g = snap.get("graphs") or {}
            raw_g_items: List[Dict[str, Any]] = (
                [
                    {**v, "graph_name": str(v.get("graph_name") or k)}
                    for k, v in raw_g.items()
                    if isinstance(v, dict)
                ]
                if isinstance(raw_g, dict)
                else [dict(v) for v in raw_g if isinstance(v, dict)]
            )
            existing_by_ci = {str(g.get("graph_name") or "").lower(): dict(g) for g in raw_g_items}
            ordered_graphs: List[Dict[str, Any]] = []
            bfs_graphs = [p for p in bfs_pages if int(p.get("oc_type") or 0) == 3]
            if bfs_graphs:
                for g_idx, bp in enumerate(bfs_graphs):
                    gn = str(bp.get("name") or "")
                    g_fld = str(bp.get("pe_folder") or "/")
                    rec = existing_by_ci.get(gn.lower())
                    if rec is None:
                        try:
                            oc.set_lt_str_safe(op, "__so_icd$", g_fld)
                            op.lt_exec('pe_cd "%(__so_icd$)";')
                            gp_sub = op.find_graph(gn)
                            rec = snapshot_graph_bindings(op, gp_sub) if gp_sub is not None else {"graph_name": gn, "layers": []}
                        except Exception:
                            rec = {"graph_name": gn, "layers": []}
                    rec = dict(rec)
                    rec.setdefault("graph_name", gn)
                    rec["pe_folder"] = g_fld
                    rec["graph_index"] = g_idx
                    ordered_graphs.append(rec)
                try:
                    op.lt_exec("pe_cd /; del -vs __so_icd$;")
                except Exception:
                    pass
            else:
                for g_idx, g_rec in enumerate(
                    sorted(raw_g_items, key=lambda x: str(x.get("graph_name") or "").lower())
                ):
                    rec = dict(g_rec)
                    rec.setdefault("pe_folder", str(rec.get("folder") or "/"))
                    rec["graph_index"] = g_idx
                    ordered_graphs.append(rec)

            graphs_dict: Dict[str, Dict[str, Any]] = {}
            for rec in ordered_graphs:
                g_key = str(rec.get("graph_name") or f"Graph_{rec.get('graph_index', len(graphs_dict))}")
                graphs_dict[g_key] = rec

            for bp_l in [p for p in bfs_pages if int(p.get("oc_type") or 0) == 11]:
                lnm = str(bp_l.get("name") or "")
                lfld = str(bp_l.get("pe_folder") or "/")
                try:
                    layouts_inv.append(dump_layout_page_state(op, lnm, td_path, pe_folder=lfld))
                except Exception:
                    layouts_inv.append({"name": lnm, "pe_folder": lfld, "objects": []})

            caps_dict = oc.get_session_capabilities().to_dict()

    return {
        "source_path": copy_info["source_opju"],
        "source_sha256": copy_info["source_sha256"],
        "project_format": src.suffix.lower(),
        "workbooks": snap["workbooks"],
        "operations": snap["operations"],
        "graphs": graphs_dict,
        "graphs_ordered": ordered_graphs,
        "layouts": layouts_inv,
        "origin_compat": caps_dict,
    }


# ---------------------------------------------------------------------------
# Shared Readonly-Reopen & Snapshot Verification Helpers (Mock-Seam Preserving)
# ---------------------------------------------------------------------------


def reopen_project_readonly(
    op: Any,
    saved_opju: str | Path,
    *,
    open_fn: Callable[..., None] = open_working_project,
) -> Path:
    """Reopen `saved_opju` strictly read-only inside the active session using `open_fn` (supports `mock.patch.object`)."""
    p = Path(saved_opju)
    open_fn(op, p, readonly=True)
    return p


def verify_graph_layers_unbroken(
    expected_graph: Dict[str, Any],
    reopened_graph: Optional[Dict[str, Any]],
    *,
    check_object_count: bool = False,
    check_bindings_and_axes: bool = False,
    require_positive_points: bool = False,
) -> Tuple[bool, Optional[str]]:
    """
    Compare an expected pre-save/after-update graph snapshot against its reopened snapshot.
    Returns `(ok, failure_detail)`.
    """
    if reopened_graph is None:
        return False, "Reopened graph snapshot is missing."
    if reopened_graph.get("layer_count") != expected_graph.get("layer_count"):
        return (
            False,
            f"ERR_REOPEN_VERIFY_FAILED: Layer count changed on reopen "
            f"({expected_graph.get('layer_count')} -> {reopened_graph.get('layer_count')}).",
        )

    for ly_exp, ly_re in zip(expected_graph.get("layers") or [], reopened_graph.get("layers") or []):
        if ly_re.get("plot_count") != ly_exp.get("plot_count"):
            return (
                False,
                f"ERR_REOPEN_VERIFY_FAILED: Layer {ly_exp.get('layer_num')} plot count changed on reopen "
                f"({ly_exp.get('plot_count')} -> {ly_re.get('plot_count')}).",
            )
        if check_object_count and ly_re.get("object_count") != ly_exp.get("object_count"):
            return (
                False,
                f"ERR_REOPEN_VERIFY_FAILED: Layer {ly_exp.get('layer_num')} object count changed on reopen "
                f"({ly_exp.get('object_count')} -> {ly_re.get('object_count')}).",
            )

        plots_exp = list(ly_exp.get("plots") or [])
        plots_re = list(ly_re.get("plots") or [])
        if require_positive_points:
            for pt_exp, pt_re in zip(plots_exp, plots_re):
                if not pt_exp.get("is_error_bar"):
                    if pt_re.get("broken") or int(pt_re.get("valid_point_count") or 0) <= 0:
                        return (
                            False,
                            f"ERR_REOPEN_VERIFY_FAILED: Layer {ly_exp.get('layer_num')} plot {pt_exp.get('plot_num')} "
                            f"broken after reopen (range={pt_re.get('range_string')!r}, valid_pts={pt_re.get('valid_point_count')}).",
                        )
        elif any(pt.get("broken") for pt in plots_re):
            return False, f"ERR_REOPEN_VERIFY_FAILED: Broken plot detected on layer {ly_exp.get('layer_num')} after reopen."

        if check_bindings_and_axes:
            non_err_a = [pt for pt in plots_exp if not pt.get("is_error_bar")]
            non_err_r = [pt for pt in plots_re if not pt.get("is_error_bar")]
            if len(non_err_a) != len(non_err_r):
                return False, "ERR_REOPEN_VERIFY_FAILED: Non-error-bar plot count drifted on reopen."
            for pt_a, pt_r in zip(non_err_a, non_err_r):
                sig_a = (
                    str(pt_a.get("book") or ""),
                    str(pt_a.get("sheet") or ""),
                    str(pt_a.get("x_col") or ""),
                    str(pt_a.get("y_col") or ""),
                    str(pt_a.get("data_kind") or ""),
                )
                sig_r = (
                    str(pt_r.get("book") or ""),
                    str(pt_r.get("sheet") or ""),
                    str(pt_r.get("x_col") or ""),
                    str(pt_r.get("y_col") or ""),
                    str(pt_r.get("data_kind") or ""),
                )
                if sig_a != sig_r:
                    return False, f"ERR_REOPEN_VERIFY_FAILED: Plot binding drifted on reopen ({sig_a} -> {sig_r})."
            if bool(ly_exp.get("is_typography_overlay")) != bool(ly_re.get("is_typography_overlay")):
                return (
                    False,
                    f"ERR_REOPEN_VERIFY_FAILED: Layer {ly_exp.get('layer_num')} is_typography_overlay flag changed on reopen.",
                )
            if ly_exp.get("is_typography_overlay"):
                for lim_k in ("xlim", "ylim"):
                    la = ly_exp.get(lim_k)
                    lr = ly_re.get(lim_k)
                    if (
                        not isinstance(la, (list, tuple))
                        or not isinstance(lr, (list, tuple))
                        or len(la) != 2
                        or len(lr) != 2
                        or abs(float(la[0]) - float(lr[0])) > 1e-6
                        or abs(float(la[1]) - float(lr[1])) > 1e-6
                    ):
                        return (
                            False,
                            f"ERR_REOPEN_VERIFY_FAILED: Overlay layer {ly_exp.get('layer_num')} {lim_k} drifted on reopen ({la} -> {lr}).",
                        )
                ra_in = ly_exp.get("rect_in")
                rr_in = ly_re.get("rect_in")
                if (
                    isinstance(ra_in, (list, tuple))
                    and len(ra_in) == 4
                    and (
                        not isinstance(rr_in, (list, tuple))
                        or len(rr_in) != 4
                        or max(abs(float(x) - float(y)) for x, y in zip(ra_in, rr_in)) > 1e-3
                    )
                ):
                    return (
                        False,
                        f"ERR_REOPEN_VERIFY_FAILED: Overlay layer {ly_exp.get('layer_num')} rect_in drifted on reopen ({ra_in} -> {rr_in}).",
                    )
            else:
                axes_a = ly_exp.get("axes") if isinstance(ly_exp.get("axes"), dict) else {}
                axes_r = ly_re.get("axes") if isinstance(ly_re.get("axes"), dict) else {}
                for ax_nm in ("x", "y"):
                    ax_a = axes_a.get(ax_nm) if isinstance(axes_a.get(ax_nm), dict) else {}
                    ax_r = axes_r.get(ax_nm) if isinstance(axes_r.get(ax_nm), dict) else {}
                    sc_a, sc_r = ax_a.get("scale"), ax_r.get("scale")
                    if sc_a is not None and sc_r is not None and str(sc_a) != str(sc_r):
                        return False, f"ERR_REOPEN_VERIFY_FAILED: Axis '{ax_nm}' scale drifted on reopen ({sc_a} -> {sc_r})."
                    inv_a, inv_r = ax_a.get("invert"), ax_r.get("invert")
                    if inv_a is not None and inv_r is not None and bool(inv_a) != bool(inv_r):
                        return False, f"ERR_REOPEN_VERIFY_FAILED: Axis '{ax_nm}' invert drifted on reopen ({inv_a} -> {inv_r})."

    return True, None


def verify_updated_columns_on_reopen(
    updated_columns: Sequence[Dict[str, Any]],
    reopen_snapshot: Dict[str, Any],
) -> bool:
    """Verify every updated worksheet column persisted its exact `new_row_count` on readonly reopen."""
    re_wbs = reopen_snapshot.get("workbooks") or {}
    for uc in updated_columns or ():
        sh_re = ((re_wbs.get(uc["book"]) or {}).get("sheets") or {}).get(uc["sheet"])
        if sh_re is None:
            return False
        c_re = next((c for c in sh_re.get("columns") or [] if c["short_name"] == uc["target"]), None)
        if c_re is None or int(c_re.get("row_count", -1)) != int(uc["new_row_count"]):
            return False
    return True


def format_graph_snap_for_compose(
    snap: Dict[str, Any],
    *,
    graph_name: str,
    pe_folder: str,
) -> Dict[str, Any]:
    """Normalize `snapshot_graph_bindings` output into `opju_snapshot['graphs']` with plot/broken counts."""
    layers = list(snap.get("layers") or []) if isinstance(snap, dict) else []
    total_plots = 0
    valid_plots = 0
    for ly in layers:
        for pl in (ly.get("plots") or ()):
            total_plots += 1
            if pl.get("book") or pl.get("data_kind") == "matrix":
                valid_plots += 1
    out = dict(snap) if isinstance(snap, dict) else {}
    out["graph_name"] = str(out.get("graph_name") or graph_name)
    out["pe_folder"] = str(pe_folder or "/")
    out["plot_count"] = int(total_plots)
    out["valid_bound_plots"] = int(valid_plots)
    out["broken_plots"] = int(max(0, total_plots - valid_plots))
    return out


def capture_compose_graphs_snapshot(
    op: Any,
    imported_graph_records: Sequence[Dict[str, Any]],
    *,
    folder_by_graph: Optional[Dict[str, str]] = None,
    snapshot_graph_fn: Callable[[Any, Any], Dict[str, Any]] = snapshot_graph_bindings,
    strict_missing: bool = False,
) -> List[Dict[str, Any]]:
    """Capture binding snapshots for all imported compose GraphPages across PE folders."""
    graph_snaps: List[Dict[str, Any]] = []
    for ig in imported_graph_records:
        gn = str(ig["graph_name"])
        gf = (folder_by_graph or {}).get(gn.lower(), str(ig["pe_folder"]))
        oc.set_lt_str_safe(op, "__so_rcd$", gf)
        op.lt_exec('pe_cd "%(__so_rcd$)";')
        gp_cur = op.find_graph(gn)
        if gp_cur is None and strict_missing:
            try:
                op.lt_exec("del -vs __so_rcd$;")
            except Exception:
                pass
            raise RuntimeError(
                f"ERR_COMPOSE_REOPEN: Imported GraphPage '{gn}' not found in '{gf}' after readonly reopen."
            )
        g_b = snapshot_graph_fn(op, gp_cur) if gp_cur is not None else {}
        graph_snaps.append(format_graph_snap_for_compose(g_b, graph_name=gn, pe_folder=gf))
    try:
        op.lt_exec("del -vs __so_rcd$;")
    except Exception:
        pass
    return graph_snaps


# ---------------------------------------------------------------------------
# v9.2.2 Read-Only Local Template / Theme / Project Style & Structure Inspector
# & First-Time User Config Scaffolders (Path A & Path B)
# ---------------------------------------------------------------------------
_PROBE_FONT_CANDIDATES: Tuple[str, ...] = (
    "Times New Roman",
    "Arial",
    "Calibri",
    "Helvetica",
    "Cambria",
    "Georgia",
    "Verdana",
    "Tahoma",
    "Segoe UI",
    "Courier New",
    "Symbol",
    "SimSun",
    "SimHei",
    "Microsoft YaHei",
    "KaiTi",
    "FangSong",
    "DengXian",
)

_INLINE_FONT_RE = re.compile(r"\\f:([^(\r\n\\]+)\(")
_INLINE_PCT_RE = re.compile(r"\\p(\d{2,3})\(")


def _build_runtime_font_id_map(op: Any) -> Dict[int, str]:
    """Build a session mapping from Origin LabTalk integer font IDs (`font('Name')`) to font family names."""
    fmap: Dict[int, str] = {}
    for fam in _PROBE_FONT_CANDIDATES:
        try:
            raw_v = oc.lt_float_safe(op, f'font("{fam}")')
            if math.isfinite(raw_v):
                fid = int(round(raw_v))
                if fid > 0 and fid not in fmap:
                    fmap[fid] = fam
        except Exception:
            continue
    return fmap


def _inspect_origin_rich_text_style(raw_text: str) -> Dict[str, Any]:
    """Detect inline Origin rich-text font family (`\\f:Name(...)`), bold (`\\b(...)`), scale (`\\pNNN(...)`), and multi-column swatches."""
    s = str(raw_text or "")
    fonts: List[str] = []
    for m in _INLINE_FONT_RE.finditer(s):
        fn = m.group(1).strip()
        if fn and fn not in fonts:
            fonts.append(fn)
    pcts = [int(m.group(1)) for m in _INLINE_PCT_RE.finditer(s)]
    has_bold = "\\b(" in s
    lines = [ln for ln in s.replace("\r\n", "\n").replace("\r", "\n").split("\n") if ln.strip()]
    has_horiz_swatches = any(len(re.findall(r"\\l\(\s*\d+(?:\.\d+)?\s*\)", ln)) >= 2 for ln in lines)
    return {
        "inline_fonts": fonts,
        "has_inline_bold": has_bold,
        "inline_pct_scales": pcts,
        "has_horiz_swatches": has_horiz_swatches,
        "line_count": len(lines),
    }


def _col_idx_to_short_letters(idx_0based: int) -> str:
    """Convert 0-based column index (`0 -> 'A'`, `25 -> 'Z'`, `26 -> 'AA'`) to Origin worksheet short name."""
    n = int(idx_0based)
    out = ""
    while True:
        out = chr(ord("A") + (n % 26)) + out
        n = n // 26 - 1
        if n < 0:
            break
    return out


def _extract_axis_label_and_unit_hint(raw_text: str, default_label: str) -> Tuple[str, str]:
    """Extract human-readable axis label and trailing unit from Origin axis title text (ignoring `%(?X)` placeholders)."""
    plain = ot.strip_origin_rich_text(str(raw_text or "")).strip()
    if not plain or "%(" in plain:
        return (default_label, "")
    m_paren = re.match(r"^(.*?)\s*[\(\[（]([^()\[\]（）]{1,24})[\)\]）]\s*$", plain)
    if m_paren and m_paren.group(1).strip():
        return (m_paren.group(1).strip(), m_paren.group(2).strip())
    if " / " in plain:
        lhs, rhs = plain.rsplit(" / ", 1)
        if lhs.strip() and 1 <= len(rhs.strip()) <= 20:
            return (lhs.strip(), rhs.strip())
    return (plain, "")


def _read_layer_plots_style(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
) -> List[Dict[str, Any]]:
    """Read plot types, RGB colors, line widths (pt), symbol shapes/sizes, and fill/bar shading on an active layer."""
    activate_layer(op, gp, layer_num_1based)
    plist = gl.plot_list()
    plots_meta: List[Dict[str, Any]] = []
    for p_idx, dp in enumerate(plist):
        pn = p_idx + 1
        try:
            ptype = int(gl.get_int(f"plot{pn}.type"))
        except Exception:
            ptype = 0

        dp_rgb_hex: Optional[str] = None
        try:
            c_prop = dp.color
            if isinstance(c_prop, (tuple, list)) and len(c_prop) >= 3:
                dp_rgb_hex = ot.rgb_to_hex(int(c_prop[0]), int(c_prop[1]), int(c_prop[2]))
            elif isinstance(c_prop, str) and c_prop.strip():
                dp_rgb_hex = ot.normalize_hex(c_prop)
        except Exception:
            dp_rgb_hex = None

        gl.lt_exec(
            f"range __so_rp = [{gp.name}]{int(layer_num_1based)}!{pn}; "
            "get __so_rp -c __so_pc; get __so_rp -cl __so_pcl; get __so_rp -cf __so_pcf; "
            "get __so_rp -w __so_pw; get __so_rp -k __so_pk; get __so_rp -z __so_pz; get __so_rp -d __so_pd;"
        )

        def _lt_v(vname: str, dflt: float = -1.0) -> float:
            val = oc.lt_float_safe(op, vname)
            return val if math.isfinite(val) else dflt

        lt_c_hex = oc.decode_origin_color_hex(_lt_v("__so_pc"))
        lt_cl_hex = oc.decode_origin_color_hex(_lt_v("__so_pcl"))
        lt_cf_hex = oc.decode_origin_color_hex(_lt_v("__so_pcf"))
        w_units = _lt_v("__so_pw", 0.0)
        lw_pt = round(w_units / 500.0, 2) if w_units > 0.0 else None
        sym_k = int(round(_lt_v("__so_pk", 0.0)))
        sym_z = round(_lt_v("__so_pz", 0.0), 2)
        line_d = int(round(_lt_v("__so_pd", 0.0)))

        fill_hex: Optional[str] = None
        border_hex: Optional[str] = None
        border_w_pt: Optional[float] = None
        shading_mode: Optional[int] = None
        sym_edge_hex: Optional[str] = None
        try:
            dp_raw = getattr(dp, "obj", None)
            dp_theme = getattr(dp_raw, "Theme", None) if dp_raw is not None else None
            if dp_theme is not None:
                if lw_pt is None:
                    line_node = getattr(dp_theme, "Line", None)
                    if line_node is not None:
                        tw_pt = float(line_node.GetDoubleValue("Width"))
                        if math.isfinite(tw_pt) and tw_pt > 0.0:
                            lw_pt = round(tw_pt, 2)
                sym_node = getattr(dp_theme, "Symbol", None)
                if sym_node is not None:
                    sym_edge_hex = oc.decode_origin_color_hex(sym_node.GetIntValue("EdgeColor"))
                pat_node = getattr(dp_theme, "Pattern", None)
                if pat_node is not None:
                    fill_node = getattr(pat_node, "Fill", None)
                    if fill_node is not None:
                        fill_hex = oc.decode_origin_color_hex(fill_node.GetIntValue("FillColor"))
                        shading_mode = int(fill_node.GetIntValue("ShadingMode"))
                    bdr_node = getattr(pat_node, "Border", None)
                    if bdr_node is not None:
                        border_hex = oc.decode_origin_color_hex(bdr_node.GetIntValue("Color"))
                        bw_raw = float(bdr_node.GetDoubleValue("Width"))
                        if math.isfinite(bw_raw) and bw_raw > 0:
                            border_w_pt = round(bw_raw, 2)
        except Exception:
            pass

        is_bar_like = ptype in (203, 213, 215, 219) or (fill_hex is not None and ptype not in (200, 201, 202))
        primary_color = (
            (fill_hex or lt_cf_hex or dp_rgb_hex or lt_c_hex)
            if is_bar_like
            else (dp_rgb_hex or sym_edge_hex or lt_cl_hex or lt_c_hex or fill_hex)
        )
        plots_meta.append(
            {
                "plot": pn,
                "plot_type": ptype,
                "primary_color": primary_color,
                "line_color": dp_rgb_hex or lt_cl_hex or lt_c_hex,
                "fill_color": fill_hex or lt_cf_hex,
                "border_color": border_hex,
                "border_width_pt": border_w_pt,
                "shading_mode": shading_mode,
                "line_width_pt": lw_pt,
                "line_style_code": line_d,
                "symbol_code": sym_k,
                "symbol_size_pt": sym_z if sym_z > 0 else None,
            }
        )
    try:
        op.lt_exec("del -vs __so_pc; del -vs __so_pcl; del -vs __so_pcf; del -vs __so_pw; del -vs __so_pk; del -vs __so_pz; del -vs __so_pd;")
    except Exception:
        pass
    return plots_meta


def _extract_live_graph_style_profile(
    op: Any,
    gp: Any,
    *,
    probed_plots_by_layer: Optional[Dict[int, List[Dict[str, Any]]]] = None,
    offline_palette_fallback: Optional[Sequence[str]] = None,
    font_id_map: Optional[Dict[int, str]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[str]]:
    """
    Extract normalized `extracted_style`, per-layer structural details, and `unmapped_features`
    from a live Origin `GraphPage` (handling `layer.fixed` scale compensation & inline rich-text overrides).
    """
    fmap = font_id_map if font_id_map is not None else _build_runtime_font_id_map(op)
    pw_in, ph_in, _, _, _ = _page_dimensions_inches(gp)
    n_layers = len(gp)
    layers_detail: List[Dict[str, Any]] = []
    unmapped: List[str] = []
    inferred_notes: List[str] = []

    layer1_rect: Optional[Tuple[float, float, float, float]] = None
    for idx in range(n_layers):
        gl = gp[idx]
        ln = idx + 1
        activate_layer(op, gp, ln)
        _, rect_in, _ = _layer_rect_inches_verified(op, gp, ln, pw_in, ph_in, layer1_rect_in=layer1_rect)
        if idx == 0:
            layer1_rect = rect_in

        def _lt_num(expr: str, dflt: float = 0.0) -> float:
            v = oc.lt_float_safe(op, expr)
            return v if math.isfinite(v) else dflt

        fixed = int(round(_lt_num("layer.fixed", 0.0)))
        factor = float(_lt_num("layer.factor", 1.0))
        if factor <= 0.0:
            factor = 1.0
        scale_k = (
            factor
            if fixed == 1
            else (ot.compute_origin_layer_scale(rect_in[2], rect_in[3], pw_in, ph_in) * factor)
        )
        if scale_k <= 0.05:
            scale_k = 1.0

        x_show = int(round(_lt_num("layer.x.showAxes", 1.0)))
        y_show = int(round(_lt_num("layer.y.showAxes", 1.0)))
        x_ticks = int(round(_lt_num("layer.x.ticks", 5.0)))
        y_ticks = int(round(_lt_num("layer.y.ticks", 5.0)))
        x2_ticks = int(round(_lt_num("layer.x2.ticks", 0.0)))
        y2_ticks = int(round(_lt_num("layer.y2.ticks", 0.0)))
        x_thick = round(max(0.25, _lt_num("layer.x.thickness", 1.5)), 2)
        y_thick = round(max(0.25, _lt_num("layer.y.thickness", x_thick)), 2)
        x_min_cnt = max(0, int(round(_lt_num("layer.x.minorTicks", 1.0))))
        y_min_cnt = max(0, int(round(_lt_num("layer.y.minorTicks", 1.0))))
        lbl_fid = int(round(_lt_num("layer.x.label.font", 1.0)))
        lbl_pt_raw = _lt_num("layer.x.label.pt", 18.0)
        lbl_pt_phys = round(max(5.0, lbl_pt_raw * scale_k), 1)
        lbl_bold = bool(int(round(_lt_num("layer.x.label.bold", 0.0))) != 0)
        x_col_hex = oc.decode_origin_color_hex(_lt_num("layer.x.color", 1.0)) or "#111111"
        is_3d = bool(int(round(_lt_num("layer.is3D", 0.0))) != 0)
        if is_3d:
            unmapped.append(f"Layer {ln} uses 3D coordinate projection (`layer.is3D=1`); prefer Path B `render_template` for exact 3D reuse.")

        ax_x_snap = _read_single_axis_snapshot(gl, "x")
        ax_y_snap = _read_single_axis_snapshot(gl, "y")

        gobjs_info: Dict[str, Dict[str, Any]] = {}
        try:
            for go in gl.obj.GraphObjects:
                raw_gnm = str(getattr(go, "Name", "") or "")
                gnm = "Legend" if raw_gnm.lower() == "legend" else raw_gnm.upper()
                if gnm not in ("XB", "YL", "YR", "XT", "Legend"):
                    continue
                raw_t = str(getattr(go, "Text", "") or "")
                f_id = int(round(_lt_num(f"{raw_gnm}.font", float(lbl_fid))))
                fs_raw = _lt_num(f"{raw_gnm}.fsize", 22.0)
                bd_prop = bool(int(round(_lt_num(f"{raw_gnm}.bold", 0.0))) != 0)
                bg_code = int(round(_lt_num(f"{raw_gnm}.background", 0.0)))
                box_code = int(round(_lt_num(f"{raw_gnm}.box", 0.0)))
                rt_meta = _inspect_origin_rich_text_style(raw_t)
                pct_pos = oc.query_grobj_page_pct(op, gp.name, idx, raw_gnm)
                gobjs_info[gnm] = {
                    "raw_text": raw_t,
                    "plain_text": ot.strip_origin_rich_text(raw_t).strip(),
                    "font_id": f_id,
                    "font_name": (rt_meta["inline_fonts"][0] if rt_meta["inline_fonts"] else fmap.get(f_id)),
                    "fsize_raw": fs_raw,
                    "pt_physical": round(max(5.0, fs_raw * scale_k), 1),
                    "bold_prop": bd_prop,
                    "has_inline_bold": rt_meta["has_inline_bold"],
                    "effective_bold": bool(bd_prop or rt_meta["has_inline_bold"]),
                    "background": bg_code,
                    "box": box_code,
                    "has_horiz_swatches": rt_meta["has_horiz_swatches"],
                    "page_pct": pct_pos,
                }
        except Exception:
            pass

        live_plots = _read_layer_plots_style(op, gp, gl, ln)
        eff_plots = live_plots if live_plots else list((probed_plots_by_layer or {}).get(ln) or ())

        layers_detail.append(
            {
                "layer": ln,
                "rect_in": [round(v, 4) for v in rect_in],
                "fixed_scale": fixed == 1,
                "scale_factor_k": round(scale_k, 4),
                "show_axes_xy": [x_show, y_show],
                "ticks_x_y_x2_y2": [x_ticks, y_ticks, x2_ticks, y2_ticks],
                "thickness_xy_pt": [x_thick, y_thick],
                "minor_ticks_xy": [x_min_cnt, y_min_cnt],
                "x_scale": ax_x_snap.get("scale") or "linear",
                "y_scale": ax_y_snap.get("scale") or "linear",
                "x_limits": [ax_x_snap["from"], ax_x_snap["to"]] if ax_x_snap["from"] is not None else None,
                "y_limits": [ax_y_snap["from"], ax_y_snap["to"]] if ax_y_snap["from"] is not None else None,
                "tick_font_id": lbl_fid,
                "tick_font_name": fmap.get(lbl_fid, "Arial" if lbl_fid == 1 else None),
                "tick_label_pt": lbl_pt_phys,
                "tick_bold": lbl_bold,
                "ink_color": x_col_hex,
                "grobjs": gobjs_info,
                "plots": eff_plots,
                "bound_plot_count": len(live_plots),
                "effective_plot_count": len(eff_plots),
            }
        )

    if n_layers > 1:
        unmapped.append(
            f"Source has {n_layers} layers (e.g. dual-Y overlay or multi-panel); Path A transfers its visual style across all 44 modes, while Path B `render_template` preserves exact multi-layer topology."
        )

    if not layers_detail:
        return ({}, [], unmapped)

    L1 = layers_detail[0]
    g1 = L1["grobjs"]
    xb_g = g1.get("XB") or {}
    yl_g = g1.get("YL") or {}
    leg_g = g1.get("Legend") or {}

    # Font family resolution: explicit inline `\f:Name(...)` on XB/YL/Legend > mapped font_id > Arial (for id==1)
    inline_fam = xb_g.get("font_name") or yl_g.get("font_name") or leg_g.get("font_name")
    axis_fid_fam = L1.get("tick_font_name")
    if inline_fam and L1["tick_font_id"] == 1 and inline_fam != "Arial":
        resolved_font = str(inline_fam)
        inferred_notes.append(f"Detected inline rich-text font override `\\f:{resolved_font}(...)` on axis titles.")
    else:
        resolved_font = str(axis_fid_fam or inline_fam or "Arial")

    # Bold resolution: tick label bold OR both/primary axis title bold (property or inline `\b(...)`)
    title_bold = bool(xb_g.get("effective_bold") or yl_g.get("effective_bold"))
    resolved_bold = bool(L1["tick_bold"] or title_bold)
    if not L1["tick_bold"] and (xb_g.get("has_inline_bold") or yl_g.get("has_inline_bold")):
        inferred_notes.append("Promoted inline rich-text `\\b(...)` on axis titles to `font_weight='bold'`.")

    ax_pt = float(xb_g.get("pt_physical") or yl_g.get("pt_physical") or round(L1["tick_label_pt"] * 1.18, 1))
    tk_pt = float(L1["tick_label_pt"])
    lg_pt = float(leg_g.get("pt_physical") or tk_pt)

    # Frame & ticks: check whether Layer 2 is a linked right/top border overlay (`show_axes_xy == [2, 2]`)
    has_linked_top_right_layer = any(
        ly["layer"] > 1 and (ly["show_axes_xy"][0] in (2, 3) or ly["show_axes_xy"][1] in (2, 3))
        for ly in layers_detail[1:]
    )
    is_open_l = (L1["show_axes_xy"] == [1, 1]) and not has_linked_top_right_layer
    axis_frame = "open_l" if is_open_l else "box"

    # Decode tick direction & minor ticks (prefer Y ticks if X ticks are hidden/major-only categorical)
    x_tk_mask, y_tk_mask, x2_tk_mask, y2_tk_mask = L1["ticks_x_y_x2_y2"]
    ref_mask = y_tk_mask if (x_tk_mask == 0 or (not (x_tk_mask & 12) and (y_tk_mask & 12))) else x_tk_mask
    tick_dir, mask_has_minor = ot.decode_origin_tick_bitmask(ref_mask)
    minor_lin = int(L1["minor_ticks_xy"][1] if x_tk_mask == 0 else max(L1["minor_ticks_xy"])) if mask_has_minor else 0
    mirror_ticks = bool(
        axis_frame == "box"
        and not has_linked_top_right_layer
        and (x2_tk_mask > 0 or y2_tk_mask > 0)
    )

    # Legend style, box & horizontal multi-column detection
    leg_box = bool(leg_g.get("background", 0) == 1 or leg_g.get("box", 0) == 1)
    leg_layout = "horizontal" if leg_g.get("has_horiz_swatches") else "auto"
    leg_style = "corner_upper_left"
    leg_pct = leg_g.get("page_pct")
    if isinstance(leg_pct, (list, tuple)) and len(leg_pct) >= 2 and pw_in > 0 and ph_in > 0:
        l_in, t_in, w_in, h_in = L1["rect_in"]
        cx_l = (l_in + 0.5 * w_in) / pw_in * 100.0
        cy_l = (t_in + 0.5 * h_in) / ph_in * 100.0
        is_right = float(leg_pct[0]) > cx_l
        is_low = float(leg_pct[1]) > cy_l
        if is_right and is_low:
            leg_style = "corner_lower_right"
        elif is_right:
            leg_style = "corner_upper_right"
        elif is_low:
            leg_style = "corner_lower_left"

    # Aggregate plot colors, line width, symbol size, bar/deconv profiles
    all_plots = [p for ly in layers_detail for p in ly["plots"]]
    palette_seen: List[str] = []
    lw_candidates: List[float] = []
    sym_sizes: List[float] = []
    bar_plots: List[Dict[str, Any]] = []
    fill_curve_colors: List[str] = []

    for p in all_plots:
        pc = p.get("primary_color")
        if pc:
            hx = ot.normalize_hex(pc)
            if hx not in palette_seen:
                palette_seen.append(hx)
        if p.get("line_width_pt") and float(p["line_width_pt"]) > 0:
            lw_candidates.append(float(p["line_width_pt"]))
        if p.get("symbol_size_pt") and float(p["symbol_size_pt"]) > 0:
            sym_sizes.append(float(p["symbol_size_pt"]))
        if p.get("plot_type") in (203, 213, 215, 219):
            bar_plots.append(p)
        elif p.get("fill_color") and p["fill_color"] not in ("#000000", "#010101", "#FFFFFF"):
            fill_curve_colors.append(ot.normalize_hex(p["fill_color"]))

    non_mono_live = [c for c in palette_seen if c not in ("#000000", "#010101", "#FFFFFF", "#515151")]
    if len(non_mono_live) < 2 and offline_palette_fallback:
        palette_final = [ot.normalize_hex(c) for c in offline_palette_fallback if c]
        if palette_final:
            inferred_notes.append("Adopted embedded ColorList palette from theme XML storage.")
    else:
        palette_final = palette_seen

    curve_lw = round(float(statistics.median(lw_candidates)), 2) if lw_candidates else None
    marker_sz = round(float(statistics.median(sym_sizes)), 2) if sym_sizes else None

    bar_profile: Optional[Dict[str, Any]] = None
    if bar_plots:
        b0 = bar_plots[0]
        sh_mode = b0.get("shading_mode")
        b0_fill_u = str(b0.get("fill_color") or "").strip().upper()
        # `pastel_fill_mix` is series-color weight (`0.0` = white/hollow, `0.36` = pastel, `1.0` = solid series color)
        is_hollow_white = (sh_mode == 0) and (b0_fill_u in ("#FFFFFF", "NONE"))
        bar_profile = {
            "enable_vertical_gradient": bool(sh_mode is not None and int(sh_mode) != 0),
            "edge_color": b0.get("border_color") or L1["ink_color"],
            "edge_linewidth_pt": b0.get("border_width_pt") or min(1.5, L1["thickness_xy_pt"][0]),
            "pastel_fill_mix": (0.0 if is_hollow_white else 1.0) if (sh_mode == 0) else 0.36,
        }

    deconv_profile: Optional[Dict[str, Any]] = None
    if len(fill_curve_colors) >= 3 and len(all_plots) >= 4:
        deconv_profile = {
            "raw_scatter": all_plots[0].get("primary_color") or "#404040",
            "components": fill_curve_colors[:8],
            "baseline": all_plots[-1].get("line_color") or "#222222",
        }

    bl_in, bt_in, bw_in, bh_in = [float(v) for v in L1["rect_in"]]
    eff_pw_st = max(pw_in, 1e-6)
    eff_ph_st = max(ph_in, 1e-6)
    margins_pct_ext = {
        "left": round(max(0.0, (bl_in / eff_pw_st) * 100.0), 2),
        "right": round(max(0.0, ((pw_in - (bl_in + bw_in)) / eff_pw_st) * 100.0), 2),
        "top": round(max(0.0, (bt_in / eff_ph_st) * 100.0), 2),
        "bottom": round(max(0.0, ((ph_in - (bt_in + bh_in)) / eff_ph_st) * 100.0), 2),
    }
    union_plot_in2 = _compute_rects_union_area([ly["rect_in"] for ly in layers_detail])
    plot_area_ratio_ext = round(min(1.0, max(0.0, union_plot_in2 / max(pw_in * ph_in, 1e-6))), 4)
    frame_aspect_ext = round(bw_in / max(bh_in, 1e-6), 4)
    geometry_metrics_ext = {
        "plot_area_ratio": plot_area_ratio_ext,
        "margins_pct": margins_pct_ext,
        "frame_aspect_ratio": frame_aspect_ext,
    }

    box_lw_ext = float(L1["thickness_xy_pt"][0] or 1.5)
    eff_clw_ext = float(curve_lw) if (curve_lw is not None and curve_lw > 0.0) else round(box_lw_ext * 1.45, 2)
    line_to_box_ext = round(eff_clw_ext / max(box_lw_ext, 0.1), 4)
    sym_to_line_ext = (
        round(float(marker_sz) / max(eff_clw_ext, 0.1), 4)
        if (marker_sz is not None and marker_sz > 0.0)
        else None
    )
    tick_to_title_ext = round(float(tk_pt) / max(float(ax_pt), 1.0), 4)
    stroke_ratios_ext = {
        "line_to_box_ratio": line_to_box_ext,
        "symbol_to_line_ratio": sym_to_line_ext,
        "tick_to_title_font_ratio": tick_to_title_ext,
    }

    if not leg_g:
        leg_bg_mode = "none"
    else:
        bg_c = int(leg_g.get("background", 0) or 0)
        bx_c = int(leg_g.get("box", 0) or 0)
        if bg_c == 1 or bx_c == 1:
            leg_bg_mode = "framed_box"
        elif bg_c == 2:
            leg_bg_mode = "shadow_box"
        elif bg_c == 3:
            leg_bg_mode = "opaque_whiteout"
        elif bg_c == 4:
            leg_bg_mode = "opaque_blackout"
        else:
            leg_bg_mode = "transparent"

    style_fidelity_summary_ext = {
        "font_family": resolved_font,
        "font_weight": "bold" if resolved_bold else "regular",
        "axis_frame": axis_frame,
        "tick_direction": tick_dir,
        "plot_area_ratio": plot_area_ratio_ext,
        "frame_aspect_ratio": frame_aspect_ext,
        "margins_pct": margins_pct_ext,
        "line_to_box_ratio": line_to_box_ext,
        "symbol_to_line_ratio": sym_to_line_ext,
        "tick_to_title_font_ratio": tick_to_title_ext,
        "legend_background_mode": leg_bg_mode,
        "palette_color_count": len(palette_final),
    }

    extracted_style: Dict[str, Any] = {
        "font_family": resolved_font,
        "font_weight": "bold" if resolved_bold else "regular",
        "axis_title_pt": ax_pt,
        "tick_label_pt": tk_pt,
        "legend_pt": lg_pt,
        "axis_frame": axis_frame,
        "tick_direction": tick_dir,
        "mirror_ticks": mirror_ticks,
        "minor_ticks_linear": minor_lin,
        "box_lw_pt": L1["thickness_xy_pt"][0],
        "ink_color": L1["ink_color"],
        "curve_lw_pt": curve_lw,
        "marker_size_pt": marker_sz,
        "legend_box": leg_box,
        "legend_layout": leg_layout,
        "legend_style": leg_style,
        "legend_background_mode": leg_bg_mode,
        "series_palette": palette_final,
        "canvas_in": {
            "page_w_in": round(pw_in, 4),
            "page_h_in": round(ph_in, 4),
            "box_left_in": L1["rect_in"][0],
            "box_top_in": L1["rect_in"][1],
            "box_w_in": L1["rect_in"][2],
            "box_h_in": L1["rect_in"][3],
        },
        "geometry_metrics": geometry_metrics_ext,
        "stroke_ratios": stroke_ratios_ext,
        "style_fidelity_summary": style_fidelity_summary_ext,
        "inferred_notes": inferred_notes,
    }
    if bar_profile is not None:
        extracted_style["bar_style"] = bar_profile
    if deconv_profile is not None:
        extracted_style["deconv_colors"] = deconv_profile

    return (extracted_style, layers_detail, unmapped)


def _create_dummy_probe_workbook(op: Any, n_series: int = 6) -> Any:
    """Create an in-memory 5-row multi-series XY worksheet for awakening unbound template/theme plot slots."""
    wb = op.new_book("w", lname="SciOriginProbe")
    wks = wb[0]
    xs = [1.0, 2.0, 3.0, 4.0, 5.0]
    wks.from_list(0, xs, lname="X", axis="X")
    for s_i in range(1, n_series + 1):
        wks.from_list(s_i, [float(s_i) * v for v in xs], lname=f"Series_{s_i}", axis="Y")
    return wb


def _build_first_time_user_guidance(
    *,
    kind: str,
    source_display: str,
    layer_count: int = 1,
    has_3d_or_complex: bool = False,
) -> Dict[str, Any]:
    """Build actionable Path A vs Path B routing advice for first-time users and AI agents."""
    q_src = f'"{source_display}"'
    path_a_cmd = f"extract-style {q_src} -o custom_style.json --paper-style-out paper_style.json"
    if kind in ("origin_template", "origin_theme"):
        path_b_cmd = f"init-template render_template --from {q_src} --data <your_data.csv> -o task_config.json"
        prefer = (
            "Path B (`render_template`)"
            if (layer_count > 1 or has_3d_or_complex)
            else "Path A (`extract-style` for any of 44 modes) or Path B (`render_template` for exact 1:1 template reuse)"
        )
    elif kind == "origin_project":
        path_b_cmd = f"init-template update_existing --from {q_src} --data <your_new_data.csv> -o task_config.json"
        prefer = "Path A (`extract-style` to plot new chart types in this project's style) or Path B (`update_existing` to refresh worksheet data in place)"
    else:
        path_b_cmd = None
        prefer = "Path A (`extract-style` to turn this palette into `style_preset` / `paper_style`)"
    return {
        "recommended_preference": prefer,
        "path_a_style_profile_cmd": path_a_cmd,
        "path_b_structural_config_cmd": path_b_cmd,
    }


def inspect_origin_template_or_theme(
    source_path: str | Path,
    *,
    session_fn: Callable[[], Any],
    graph_selector: Optional[str | int] = None,
    skip_origin: bool = False,
    base_dir: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Copy-first, zero-mutation inspector for local Origin assets:
      - `.pal` / `.opu`: offline RIFF / JASC / XML palette extraction
      - `.oth`: offline XML Base64 ColorList extraction + live probe-graph `ApplyFormat` style readback
      - `.otpu` / `.otp`: copy-first template opening, `cloneable` test, unbound `plot:=?` slot awakening,
        layer/axis/rich-text/color style extraction
      - `.opju` / `.opj`: copy-first project inventory + target graph visual style extraction
    NEVER opens or modifies the user's original file in place.
    """
    resolved = oc.resolve_local_origin_asset(
        source_path,
        base_dir=base_dir,
        expected_exts=(".otpu", ".otp", ".oth", ".pal", ".opu", ".opju", ".opj"),
    )
    if resolved is None or not resolved.is_file():
        raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Origin template/theme/palette/project not found: {source_path}")

    ext = resolved.suffix.lower()
    file_sha = tc.sha256_file(resolved)

    # 1. Pure palette (`.pal` / `.opu`) — always 100% offline
    if ext in (".pal", ".opu"):
        pal_info = ot.read_origin_pal_file(resolved)
        pal_info["source_sha256"] = file_sha
        pal_info["probe_mode"] = "offline_palette"
        pal_info["recommended_adaptation"] = _build_first_time_user_guidance(
            kind="origin_palette",
            source_display=resolved.name,
        )
        return pal_info

    # 2. Graph Theme (`.oth`)
    if ext == ".oth":
        off_oth = ot.extract_oth_color_lists_offline(resolved)
        if skip_origin:
            est_style: Dict[str, Any] = {
                "series_palette": off_oth["primary_palette"],
                "inferred_notes": ["Offline XML parse (--skip-origin); run without --skip-origin on Windows OriginPro to extract full typography/axis/stroke dimensions."],
            }
            if off_oth["inline_font_hints"]:
                est_style["font_family"] = off_oth["inline_font_hints"][0]
            return {
                "status": "ok",
                "kind": "origin_theme",
                "probe_mode": "offline_xml",
                "source_path": str(resolved),
                "source_sha256": file_sha,
                "name": resolved.name,
                "stem": resolved.stem,
                "offline_xml": off_oth,
                "extracted_style": est_style,
                "unmapped_features": [],
                "recommended_adaptation": _build_first_time_user_guidance(
                    kind="origin_theme",
                    source_display=resolved.name,
                ),
            }

        with tempfile.TemporaryDirectory(prefix="sciorigin_oth_insp_") as td:
            copied_oth = Path(td) / f"probe_theme{ext}"
            shutil.copy2(resolved, copied_oth)
            with session_fn() as op:
                fmap = _build_runtime_font_id_map(op)
                wb_p = _create_dummy_probe_workbook(op, n_series=6)
                gp_p = op.new_graph(template="ORIGIN", lname="ThemeInspect")
                activate_layer(op, gp_p, 1)
                op.lt_exec(f"plotxy iy:=[{wb_p.name}]1!(1,2:7) plot:=202 ogl:=[{gp_p.name}]1!;")
                gp_p[0].lt_exec("legend -r;")
                receipt = oc.apply_graph_theme_file(op, gp_p, copied_oth)
                ext_style, layers_det, unmapped = _extract_live_graph_style_profile(
                    op,
                    gp_p,
                    offline_palette_fallback=off_oth["primary_palette"],
                    font_id_map=fmap,
                )
        return {
            "status": "ok",
            "kind": "origin_theme",
            "probe_mode": "origin_live",
            "source_path": str(resolved),
            "source_sha256": file_sha,
            "name": resolved.name,
            "stem": resolved.stem,
            "theme_receipt": {
                "method": receipt.method,
                "applied": receipt.applied,
                "warnings": list(receipt.warnings),
            },
            "offline_xml": off_oth,
            "layer_count": len(layers_det),
            "layers": layers_det,
            "extracted_style": ext_style,
            "unmapped_features": unmapped,
            "recommended_adaptation": _build_first_time_user_guidance(
                kind="origin_theme",
                source_display=resolved.name,
                layer_count=len(layers_det),
            ),
        }

    # 3. Graph Template (`.otpu` / `.otp`)
    if ext in (".otpu", ".otp"):
        if skip_origin:
            return {
                "status": "ok",
                "kind": "origin_template",
                "probe_mode": "offline_header",
                "source_path": str(resolved),
                "source_sha256": file_sha,
                "name": resolved.name,
                "stem": resolved.stem,
                "size_bytes": resolved.stat().st_size,
                "extracted_style": {},
                "unmapped_features": [
                    "Binary .otpu/.otp template inspection requires live Windows OriginPro (rerun without --skip-origin)."
                ],
                "recommended_adaptation": _build_first_time_user_guidance(
                    kind="origin_template",
                    source_display=resolved.name,
                ),
            }

        with tempfile.TemporaryDirectory(prefix="sciorigin_tpl_insp_") as td:
            copied_tpl = Path(td) / f"probe_tpl{ext}"
            shutil.copy2(resolved, copied_tpl)
            with session_fn() as op:
                fmap = _build_runtime_font_id_map(op)
                wb_p = _create_dummy_probe_workbook(op, n_series=6)
                wks_p = wb_p[0]

                # Step A: test whether template is `cloneable` (and whether 1-layer cloneable expands dynamically via `B:end`)
                tpl_kind = "standard"
                cloneable_dynamic = False
                gp_clone: Optional[Any] = None
                try:
                    gp_clone = oc.plot_cloneable_exact(op, wks_p, copied_tpl, lname="CloneProbe")
                    tpl_kind = "cloneable"
                except Exception:
                    gp_clone = None
                    tpl_kind = "standard"

                # Step B: open raw template for untouched layer/axis/text metadata
                gp_raw = oc.open_graph_template_exact(op, copied_tpl, lname="RawInspect")
                probed_plots: Dict[int, List[Dict[str, Any]]] = {}

                if gp_clone is not None:
                    for i_c in range(len(gp_clone)):
                        probed_plots[i_c + 1] = _read_layer_plots_style(op, gp_clone, gp_clone[i_c], i_c + 1)
                    if len(gp_clone) == 1 and len(probed_plots.get(1, ())) == 6:
                        try:
                            wb_p1 = _create_dummy_probe_workbook(op, n_series=1)
                            gp_c1 = oc.plot_cloneable_exact(op, wb_p1[0], copied_tpl, lname="CloneProbe1")
                            if len(gp_c1) == 1 and len(gp_c1[0].plot_list()) == 1:
                                cloneable_dynamic = True
                        except Exception:
                            cloneable_dynamic = False
                else:
                    # Awaken unbound plot holders on an isolated second copy via `plotxy ... plot:=?`
                    gp_slot = oc.open_graph_template_exact(op, copied_tpl, lname="SlotProbe")
                    n_l_slot = len(gp_slot)
                    for i_s in range(n_l_slot):
                        ln_s = i_s + 1
                        activate_layer(op, gp_slot, ln_s)
                        existing_p = gp_slot[i_s].plot_list()
                        if not existing_p:
                            col_end = 7 if n_l_slot == 1 else min(7, 2 + i_s)
                            col_start = 2 if n_l_slot == 1 else min(7, 2 + i_s)
                            iy_rng = f"(1,{col_start}:{col_end})" if col_end > col_start else f"(1,{col_start})"
                            try:
                                op.lt_exec(f"plotxy iy:=[{wb_p.name}]1!{iy_rng} plot:=? ogl:=[{gp_slot.name}]{ln_s}!;")
                            except Exception:
                                pass
                        probed_plots[ln_s] = _read_layer_plots_style(op, gp_slot, gp_slot[i_s], ln_s)

                ext_style, layers_det, unmapped = _extract_live_graph_style_profile(
                    op,
                    gp_raw,
                    probed_plots_by_layer=probed_plots,
                    font_id_map=fmap,
                )

        plots_per_layer = [
            (
                ly["bound_plot_count"]
                if (tpl_kind == "cloneable" and ly["bound_plot_count"] > 0)
                else max(1, int(ly.get("bound_plot_count") or 1))
            )
            for ly in layers_det
        ]
        if tpl_kind == "cloneable" and gp_clone is not None:
            if cloneable_dynamic and len(layers_det) == 1:
                plots_per_layer = [1]
            else:
                plots_per_layer = [max(1, len(probed_plots.get(i + 1, ()))) for i in range(len(layers_det))]

        has_complex = any("3D" in u for u in unmapped)
        return {
            "status": "ok",
            "kind": "origin_template",
            "probe_mode": "origin_live",
            "source_path": str(resolved),
            "source_sha256": file_sha,
            "name": resolved.name,
            "stem": resolved.stem,
            "template_kind": tpl_kind,
            "cloneable_dynamic": bool(cloneable_dynamic),
            "layer_count": len(layers_det),
            "plots_per_layer_hint": plots_per_layer,
            "layers": layers_det,
            "extracted_style": ext_style,
            "unmapped_features": unmapped,
            "recommended_adaptation": _build_first_time_user_guidance(
                kind="origin_template",
                source_display=resolved.name,
                layer_count=len(layers_det),
                has_3d_or_complex=has_complex,
            ),
        }

    # 4. Existing Origin Project (`.opju` / `.opj`)
    if ext in (".opju", ".opj"):
        if skip_origin:
            raise RuntimeError(
                "ERR_ORIGIN_REQUIRED: Inspecting .opju/.opj requires live Windows OriginPro (cannot use --skip-origin)."
            )
        with tempfile.TemporaryDirectory(prefix="sciorigin_proj_style_") as td:
            td_path = Path(td)
            copy_info = prepare_working_opju_copy(resolved, td_path, output_opju_name=f"inspect_style{ext}")
            with session_fn() as op:
                open_working_project(op, Path(copy_info["working_opju"]), readonly=True)
                fmap = _build_runtime_font_id_map(op)
                proj_snap = snapshot_origin_project(op)
                bfs_pages: List[Dict[str, Any]] = []
                try:
                    bfs_pages = list_project_pages_bfs(op, td_path)
                except Exception:
                    bfs_pages = []

                bfs_graphs = [p for p in bfs_pages if int(p.get("oc_type") or 0) == 3]
                target_gp: Optional[Any] = None
                target_folder = "/"
                if graph_selector is not None and str(graph_selector).strip() != "":
                    sel_s = str(graph_selector).strip()
                    if sel_s.isdigit() and bfs_graphs:
                        g_i = int(sel_s)
                        if 0 <= g_i < len(bfs_graphs):
                            bp = bfs_graphs[g_i]
                            target_folder = str(bp.get("pe_folder") or "/")
                            oc.set_lt_str_safe(op, "__so_scd$", target_folder)
                            op.lt_exec('pe_cd "%(__so_scd$)";')
                            target_gp = op.find_graph(str(bp["name"]))
                    if target_gp is None:
                        for bp in bfs_graphs:
                            if str(bp.get("name") or "").lower() == sel_s.lower():
                                target_folder = str(bp.get("pe_folder") or "/")
                                oc.set_lt_str_safe(op, "__so_scd$", target_folder)
                                op.lt_exec('pe_cd "%(__so_scd$)";')
                                target_gp = op.find_graph(str(bp["name"]))
                                break
                        if target_gp is None:
                            target_gp = op.find_graph(sel_s)
                    if target_gp is None:
                        raise ValueError(f"ERR_GRAPH_NOT_FOUND: Graph {graph_selector!r} not found in '{resolved.name}'.")
                else:
                    if bfs_graphs:
                        bp0 = bfs_graphs[0]
                        target_folder = str(bp0.get("pe_folder") or "/")
                        oc.set_lt_str_safe(op, "__so_scd$", target_folder)
                        op.lt_exec('pe_cd "%(__so_scd$)";')
                        target_gp = op.find_graph(str(bp0["name"]))
                    if target_gp is None:
                        all_gps = list(op.pages("g"))
                        target_gp = all_gps[0] if all_gps else None

                try:
                    op.lt_exec("pe_cd /; del -vs __so_scd$;")
                except Exception:
                    pass

                ext_style_p: Dict[str, Any] = {}
                layers_det_p: List[Dict[str, Any]] = []
                unmapped_p: List[str] = []
                selected_gname: Optional[str] = None
                if target_gp is not None:
                    selected_gname = str(target_gp.name)
                    if target_folder and target_folder != "/":
                        oc.set_lt_str_safe(op, "__so_scd2$", target_folder)
                        op.lt_exec('pe_cd "%(__so_scd2$)";')
                    ext_style_p, layers_det_p, unmapped_p = _extract_live_graph_style_profile(
                        op, target_gp, font_id_map=fmap
                    )
                    try:
                        op.lt_exec("pe_cd /; del -vs __so_scd2$;")
                    except Exception:
                        pass

        return {
            "status": "ok",
            "kind": "origin_project",
            "probe_mode": "origin_live",
            "source_path": copy_info["source_opju"],
            "source_sha256": copy_info["source_sha256"],
            "name": resolved.name,
            "stem": resolved.stem,
            "project_format": ext,
            "selected_graph": selected_gname,
            "layer_count": len(layers_det_p),
            "layers": layers_det_p,
            "extracted_style": ext_style_p,
            "unmapped_features": unmapped_p,
            "workbooks": proj_snap["workbooks"],
            "operations": proj_snap["operations"],
            "graphs": proj_snap["graphs"],
            "recommended_adaptation": _build_first_time_user_guidance(
                kind="origin_project",
                source_display=resolved.name,
                layer_count=len(layers_det_p),
            ),
        }

    raise ValueError(
        f"ERR_UNSUPPORTED_ORIGIN_ASSET: Unsupported file extension {ext!r} for '{resolved}'; "
        "expected .otpu, .otp, .oth, .pal, .opu, .opju, or .opj."
    )


def scaffold_render_template_config(
    source_path: str | Path,
    *,
    data_path: Optional[str | Path] = None,
    output_dir: str = "./out_template",
    session_fn: Callable[[], Any],
    skip_origin: bool = False,
    base_dir: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Path B1 Config Generator: Inspect an existing local `.otpu`/`.otp` template or `.oth` theme
    (plus optional CSV/TSV/Excel `--data` table) and generate a structurally matched, ready-to-run
    `render_template` JSON task configuration.
    """
    insp = inspect_origin_template_or_theme(
        source_path,
        session_fn=session_fn,
        skip_origin=skip_origin,
        base_dir=base_dir,
    )
    kind = insp.get("kind")
    if kind not in ("origin_template", "origin_theme"):
        raise ValueError(
            f"ERR_CONFIG_VALIDATION: `init-template render_template --from` expects a .otpu/.otp template or .oth theme "
            f"(got {kind!r} from '{source_path}'). For .opju/.opj projects, use `init-template update_existing --from` or `extract-style`."
        )

    src_abs = str(insp["source_path"])
    stem = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", str(insp.get("stem") or "Template")).strip("_") or "Template"
    layers = list(insp.get("layers") or [])
    n_layers = max(1, len(layers))
    tpl_kind = str(insp.get("template_kind") or "standard") if kind == "origin_template" else "theme_only"
    cloneable_dynamic = bool(insp.get("cloneable_dynamic", False)) if tpl_kind == "cloneable" else False
    ppl_hint: List[int] = list(insp.get("plots_per_layer_hint") or [1] * n_layers)
    while len(ppl_hint) < n_layers:
        ppl_hint.append(1)

    # Optional real data table column discovery
    real_cols: List[str] = []
    data_src_str = "path/to/your_data.csv"
    if data_path is not None and str(data_path).strip():
        res_data = tc.resolve_asset_path(str(data_path).strip(), base_dir)
        if res_data is None or not res_data.is_file():
            raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Data file not found: {data_path}")
        data_src_str = str(res_data)
        tbl = tc.load_strict_table({"source": str(res_data), "header_row": 0}, base_dir=base_dir, missing="keep")
        real_cols = [str(c) for c in (tbl.get("columns") or [])]

    ppl_use: List[int] = (
        [1] * n_layers
        if (tpl_kind == "cloneable" and cloneable_dynamic and n_layers == 1)
        else [max(1, int(cnt)) for cnt in ppl_hint[:n_layers]]
    )
    total_y_needed = sum(ppl_use)
    if real_cols:
        avail_y = len(real_cols) - 1
        if tpl_kind == "cloneable" and not cloneable_dynamic:
            if avail_y != total_y_needed:
                raise ValueError(
                    f"ERR_CONFIG_VALIDATION: Fixed-slot cloneable template '{insp.get('name') or source_path}' "
                    f"requires exactly {total_y_needed} Y column(s) (plots_per_layer={ppl_use}, "
                    f"{1 + total_y_needed} columns total including X), but data table '{data_path}' provides "
                    f"{max(0, avail_y)} Y column(s) ({len(real_cols)} column(s): {real_cols}). "
                    "Supply a matching table, switch template.kind to 'standard', or use Path A `extract-style`."
                )
        else:
            if avail_y < max(1, n_layers):
                raise ValueError(
                    f"ERR_CONFIG_VALIDATION: Data table '{data_path}' has {len(real_cols)} column(s) ({real_cols}), "
                    f"providing {max(0, avail_y)} Y column(s), but {n_layers}-layer {tpl_kind} template "
                    f"'{insp.get('name') or source_path}' requires at least 1 X column + {max(1, n_layers)} Y column(s) "
                    f"({1 + max(1, n_layers)} columns total)."
                )
            if n_layers == 1:
                # Single-layer standard / dynamic-cloneable / theme_only templates bind all supplied Y columns 1-to-1
                ppl_use = [avail_y]
            else:
                # Multi-layer standard template: adjust per-layer counts so every supplied Y column binds 1-to-1 without duplication or truncation
                while sum(ppl_use) > avail_y:
                    max_idx = max(range(n_layers), key=lambda idx_l: ppl_use[idx_l])
                    if ppl_use[max_idx] <= 1:
                        break
                    ppl_use[max_idx] -= 1
                if sum(ppl_use) < avail_y:
                    ppl_use[0] += avail_y - sum(ppl_use)
        ppl_hint = list(ppl_use)
        total_y_needed = sum(ppl_hint)
    else:
        ppl_hint = list(ppl_use)
        total_y_needed = sum(ppl_hint)

    L1_g = (layers[0].get("grobjs") if layers else None) or {}
    x_lbl_def, x_unit_def = _extract_axis_label_and_unit_hint((L1_g.get("XB") or {}).get("raw_text", ""), "X")

    x_source: Any = real_cols[0] if real_cols else "x_col"
    sheet_cols: List[Dict[str, Any]] = [
        {
            "id": "A",
            "source": x_source,
            "designation": "X",
            "long_name": str(x_source) if real_cols else x_lbl_def,
            "units": x_unit_def,
        }
    ]

    bindings: List[Dict[str, Any]] = []
    y_cursor = 0
    for l_idx in range(n_layers):
        ln = l_idx + 1
        ly_obj = layers[l_idx] if l_idx < len(layers) else {}
        ly_g = ly_obj.get("grobjs") or {}
        y_gobj_key = "YR" if (ln > 1 and "YR" in ly_g and (ly_obj.get("show_axes_xy") or [1, 1])[1] == 2) else "YL"
        y_lbl_h, y_unit_h = _extract_axis_label_and_unit_hint((ly_g.get(y_gobj_key) or {}).get("raw_text", ""), f"Y{ln}")
        ly_plots = list(ly_obj.get("plots") or [])
        n_p_lay = max(1, int(ppl_hint[l_idx]))

        for p_i in range(n_p_lay):
            y_cursor += 1
            cid = _col_idx_to_short_letters(y_cursor)
            if real_cols:
                if y_cursor >= len(real_cols):
                    break
                y_src: Any = real_cols[y_cursor]
                y_lname = str(y_src)
            else:
                y_src = f"y_col_{y_cursor}" if total_y_needed > 1 else "y_col"
                y_lname = f"{y_lbl_h}_{p_i + 1}" if n_p_lay > 1 else y_lbl_h

            sheet_cols.append(
                {
                    "id": cid,
                    "source": y_src,
                    "designation": "Y",
                    "long_name": y_lname,
                    "units": y_unit_h,
                }
            )
            pt_hint: Any = "?"
            if kind == "origin_theme":
                pt_hint = 202
            elif p_i < len(ly_plots) and int(ly_plots[p_i].get("plot_type") or 0) > 0:
                pt_hint = int(ly_plots[p_i]["plot_type"])
            elif ly_plots and int(ly_plots[-1].get("plot_type") or 0) > 0:
                pt_hint = int(ly_plots[-1]["plot_type"])

            bindings.append(
                {
                    "layer": ln,
                    "plot": p_i + 1,
                    "sheet": "Data1",
                    "x": "A",
                    "y": cid,
                    "plot_type": "?" if tpl_kind == "cloneable" else pt_hint,
                }
            )

    cfg_out: Dict[str, Any] = {
        "mode": "render_template",
        "title": f"{stem}_Figure",
        "output_dir": output_dir,
        "template": (
            {"path": src_abs, "kind": tpl_kind, "legacy_path": None}
            if kind == "origin_template"
            else None
        ),
        "theme": src_abs if kind == "origin_theme" else None,
        "preserve_template_style": True,
        "rescale": "auto",
        "missing": "error",
        "data": {
            "sheets": [
                {
                    "id": "Data1",
                    "table": {"source": data_src_str, "header_row": 0},
                    "columns": sheet_cols,
                }
            ]
        },
        "bindings": bindings,
        "export": {
            "formats": ["tif", "pdf"],
            "dpi": 300,
            "compression": "lzw",
            "crop": "tight_in_page",
            "build_opju": True,
        },
        "verify_reopen": True,
    }
    if tpl_kind == "cloneable":
        cfg_out["plots_per_layer"] = ppl_hint[:n_layers]
    return cfg_out


def is_snapshot_column_protected(col_rec: Dict[str, Any]) -> bool:
    """
    SSOT predicate for whether a `snapshot_origin_project` worksheet column record is protected
    under `formula_policy='protect'` (column formula, cell formulas, analysis operation lock, or Data Connector).
    """
    return bool(
        col_rec.get("formula")
        or col_rec.get("has_cell_formula")
        or col_rec.get("locked")
        or col_rec.get("is_locked")
        or col_rec.get("operation_lock")
        or col_rec.get("locked_by_op")
        or col_rec.get("locked_op_uids")
        or col_rec.get("connector_lock")
        or col_rec.get("connector_locked")
    )


def scaffold_update_existing_config(
    source_opju: str | Path,
    *,
    data_path: Optional[str | Path] = None,
    output_dir: str = "./out_updated",
    session_fn: Callable[[], Any],
    skip_origin: bool = False,
    base_dir: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Path B2 Config Generator: Inspect an existing `.opju`/`.opj` project (plus optional new CSV/Excel
    `--data` table) and generate a copy-first `update_existing` JSON task config with non-formula
    column bindings and exact `expected_sha256`.
    """
    resolved_proj = oc.resolve_local_origin_asset(
        source_opju,
        base_dir=base_dir,
        expected_exts=(".opju", ".opj"),
    )
    if resolved_proj is None or not resolved_proj.is_file():
        raise FileNotFoundError(f"ERR_SOURCE_NOT_FOUND: Origin project not found: {source_opju}")
    if skip_origin:
        raise RuntimeError(
            f"ERR_ORIGIN_REQUIRED: Cannot scaffold update_existing from '{resolved_proj.name}' with --skip-origin; "
            "binary .opju/.opj worksheet inspection requires a live OriginPro COM session."
        )

    snap = inspect_opju_project(resolved_proj, session_fn=session_fn)
    stem = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", resolved_proj.stem).strip("_") or "Project"

    real_cols: List[str] = []
    data_src_str = "path/to/new_data.csv"
    if data_path is not None and str(data_path).strip():
        res_data = tc.resolve_asset_path(str(data_path).strip(), base_dir)
        if res_data is None or not res_data.is_file():
            raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Data file not found: {data_path}")
        data_src_str = str(res_data)
        tbl = tc.load_strict_table({"source": str(res_data), "header_row": 0}, base_dir=base_dir, missing="keep")
        real_cols = [str(c) for c in (tbl.get("columns") or [])]

    # Prefer the first worksheet referenced by an active graph plot; fall back to the first workbook sheet
    plotted_pairs: List[Tuple[str, str]] = []
    for g_rec in (snap.get("graphs_ordered") or ()):
        for ly in (g_rec.get("layers") or ()):
            for pl in (ly.get("plots") or ()):
                bk = str(pl.get("book") or "").strip()
                sh = str(pl.get("sheet") or "").strip()
                if bk and sh and (bk, sh) not in plotted_pairs:
                    plotted_pairs.append((bk, sh))

    wbs = snap.get("workbooks") or {}
    wb_entries: List[Tuple[str, Dict[str, Any]]] = (
        [(str(k), v) for k, v in wbs.items() if isinstance(v, dict)]
        if isinstance(wbs, dict)
        else [(str(v.get("book") or v.get("name") or ""), v) for v in wbs if isinstance(v, dict)]
    )
    target_book = "Book1"
    target_sheet = "Sheet1"
    editable_cols: List[str] = []

    def _iter_sheets_of(wb_rec: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
        raw_shs = wb_rec.get("sheets") or {}
        if isinstance(raw_shs, dict):
            return [(str(sk), sv) for sk, sv in raw_shs.items() if isinstance(sv, dict)]
        return [(str(sv.get("sheet") or sv.get("name") or ""), sv) for sv in raw_shs if isinstance(sv, dict)]

    total_inspected_cols = 0

    def _find_sheet_cols(bk_name: str, sh_name: str) -> Optional[List[str]]:
        nonlocal total_inspected_cols
        for b_key, wb_rec in wb_entries:
            b_nm = str(wb_rec.get("book") or wb_rec.get("name") or b_key)
            if b_nm.lower() != bk_name.lower():
                continue
            for s_key, sh_rec in _iter_sheets_of(wb_rec):
                s_nm = str(sh_rec.get("sheet") or sh_rec.get("name") or s_key)
                if s_nm.lower() == sh_name.lower():
                    if sh_rec.get("has_dc"):
                        raw_dc_cols = sh_rec.get("columns") or ()
                        total_inspected_cols += len(raw_dc_cols.values() if isinstance(raw_dc_cols, dict) else raw_dc_cols)
                        return []
                    cols_ok: List[str] = []
                    raw_cols = sh_rec.get("columns") or ()
                    col_items = raw_cols.values() if isinstance(raw_cols, dict) else raw_cols
                    for c_rec in col_items:
                        if not isinstance(c_rec, dict):
                            continue
                        total_inspected_cols += 1
                        if is_snapshot_column_protected(c_rec):
                            continue
                        sn = str(c_rec.get("short_name") or "").strip()
                        if sn:
                            cols_ok.append(sn)
                    return cols_ok
        return None

    for bk_c, sh_c in plotted_pairs:
        found_c = _find_sheet_cols(bk_c, sh_c)
        if found_c:
            target_book, target_sheet, editable_cols = bk_c, sh_c, found_c
            break

    if not editable_cols and wb_entries:
        for b_key, wb_rec in wb_entries:
            b_nm = str(wb_rec.get("book") or wb_rec.get("name") or b_key or "Book1")
            for s_key, sh_rec in _iter_sheets_of(wb_rec):
                s_nm = str(sh_rec.get("sheet") or sh_rec.get("name") or s_key or "Sheet1")
                found_any = _find_sheet_cols(b_nm, s_nm)
                if found_any:
                    target_book, target_sheet, editable_cols = b_nm, s_nm, found_any
                    break
            if editable_cols:
                break

    if not editable_cols:
        if total_inspected_cols > 0:
            raise ValueError(
                f"ERR_FORMULA_COLUMN_PROTECTED: Project '{resolved_proj.name}' has no writable non-formula / non-locked "
                f"worksheet columns across {total_inspected_cols} inspected column(s) (all columns are locked by formulas, "
                "analysis operations, or Data Connectors). Unlock or supply a raw input worksheet before scaffolding."
            )
        editable_cols = ["A", "B"]

    max_map = min(len(editable_cols), len(real_cols)) if real_cols else min(len(editable_cols), 4)
    col_mappings: List[Dict[str, Any]] = []
    for idx_m in range(max(1, max_map)):
        tgt_sn = editable_cols[idx_m]
        src_col = real_cols[idx_m] if (real_cols and idx_m < len(real_cols)) else f"col_{tgt_sn}"
        col_mappings.append({"target": tgt_sn, "from": src_col})

    return {
        "mode": "update_existing",
        "title": f"{stem}_Updated",
        "source_opju": str(snap["source_path"]),
        "output_dir": output_dir,
        "output_opju_name": f"{stem}_updated.opju",
        "formula_policy": "protect",
        "missing": "error",
        "recalc": {"policy": "auto_only"},
        "rescale": "preserve",
        "clipping": "warn",
        "data": {
            "run": {"source": data_src_str, "header_row": 0}
        },
        "bindings": [
            {
                "book": target_book,
                "sheet": target_sheet,
                "source": "run",
                "strategy": "replace_truncate",
                "preserve_metadata": True,
                "columns": col_mappings,
            }
        ],
        "graphs": "affected",
        "verify_reopen": True,
        "writeback": {
            "enabled": False,
            "expected_sha256": snap["source_sha256"],
            "allow_clipped_writeback": False,
        },
    }


# ---------------------------------------------------------------------------
# Content-Hash Delivery Ownership, Transactional Staging/Deploy/Rollback & Native Triage
# ---------------------------------------------------------------------------

_PROTECTED_DELIVERABLE_EXTS = frozenset({".opju", ".opj", ".tif", ".tiff", ".png", ".pdf", ".svg", ".eps"})
_PROTECTED_RAW_DATA_EXTS = frozenset({".xlsx", ".xls", ".csv", ".tsv", ".json", ".txt"})
_STAGEABLE_DELIVERABLE_EXTS = frozenset({".opju", ".opj", ".tif", ".tiff", ".png", ".pdf", ".svg", ".eps", ".xlsx", ".xls", ".json", ".csv", ".tsv", ".txt"})
_SAFE_BATCH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_RESERVED_LEDGER_DIRS = frozenset({"_staging", "_backups", "__pycache__"})
_DELIVERY_LOCK_FILENAME = ".sciorigin_delivery.lock"
_AUDIT_EXCLUDE_DIR_NAMES = frozenset({"_staging", "_backups", "_qa_previews", "__pycache__", "旧版", "历史原始工程", "_3d创新方案预览", "原始数据"})
_FORBIDDEN_OVERLAY_BOOK_RE = re.compile(r"(_Typography_Overlay|Anchors|ColorBar64)", re.IGNORECASE)
_NONNATIVE_SCRIPT_OBJ_RE = re.compile(r"^(hm_|imm13c_|sh13c_|cl_|fl_|lbV|CustLeg|LDR_)", re.IGNORECASE)
_EMBEDDED_IMAGE_OBJ_RE = re.compile(r"^(CVIMG|EMF|BMP|IMG|PIC)", re.IGNORECASE)
_CUSTOM_VECTOR_OBJ_RE = re.compile(r"^(Line|Arrow|Polyline|Polygon|Curv|Circ|CalloutLine|Rect|Oval)", re.IGNORECASE)


def validate_safe_batch_id(raw_batch_id: Any) -> str:
    """Strictly validate a batch identifier against path traversal, drive separators, and shell hazards."""
    if not isinstance(raw_batch_id, str):
        raise ValueError(f"ERR_INVALID_BATCH_ID: batch_id must be a string, got {type(raw_batch_id).__name__}.")
    s = raw_batch_id.strip()
    if not s or ".." in s or not _SAFE_BATCH_ID_RE.fullmatch(s):
        raise ValueError(
            f"ERR_INVALID_BATCH_ID: Invalid batch_id {raw_batch_id!r}; use 1..80 alphanumeric, dot, underscore, or hyphen characters (no '..' or path separators)."
        )
    return s


def is_symlink_or_junction(path_obj: str | Path) -> bool:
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


def assert_no_symlink_lineage(
    raw_path: str | Path,
    *,
    base_dir: Optional[str | Path] = None,
    label: str = "directory",
) -> Path:
    """
    Normalize `raw_path` lexically via `os.path.abspath` (WITHOUT dereferencing symlinks/junctions)
    and assert that no existing ancestor or leaf component is a symlink or NTFS junction.
    """
    p_in = Path(str(raw_path).strip())
    if not p_in.is_absolute() and base_dir is not None:
        abs_s = os.path.abspath(os.path.join(str(base_dir), str(p_in)))
    else:
        abs_s = os.path.abspath(str(p_in))
    abs_p = Path(abs_s)
    chain: List[Path] = []
    cur = abs_p
    while True:
        chain.append(cur)
        par = cur.parent
        if par == cur:
            break
        cur = par
    for seg in reversed(chain):
        if is_symlink_or_junction(seg):
            raise ValueError(f"ERR_SYMLINK_REJECTED: Symlink or junction in {label} is forbidden: {seg}")
    return abs_p


def _assert_dir_not_symlink(dir_p: Path, label: str = "directory") -> None:
    if is_symlink_or_junction(dir_p):
        raise ValueError(f"ERR_SYMLINK_REJECTED: Symlink or junction {label} is forbidden: {dir_p}")


def _assert_tree_no_symlinks(root_dir: Path, label: str = "directory") -> None:
    """Recursively verify an existing directory tree contains zero symlink or junction dirs/files."""
    assert_no_symlink_lineage(root_dir, label=label)
    if not root_dir.exists():
        return
    for cur_root, dirnames, filenames in os.walk(str(root_dir), topdown=True, followlinks=False):
        cur_p = Path(cur_root)
        _assert_dir_not_symlink(cur_p, label=label)
        for dn in dirnames:
            _assert_dir_not_symlink(cur_p / dn, label=f"{label} subdirectory")
        for fn in filenames:
            _assert_dir_not_symlink(cur_p / fn, label=f"{label} file")


_DELIVERY_LOCK_GUARD = threading.Lock()
_DELIVERY_THREAD_RLOCKS: Dict[str, threading.RLock] = {}
_DELIVERY_TLS = threading.local()
_PRESERVED_STAGE_BASELINES: Dict[str, Dict[str, Dict[str, Any]]] = {}
_WIN_RESERVED_DEVICE_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "COM1",
        "COM2",
        "COM3",
        "COM4",
        "COM5",
        "COM6",
        "COM7",
        "COM8",
        "COM9",
        "LPT1",
        "LPT2",
        "LPT3",
        "LPT4",
        "LPT5",
        "LPT6",
        "LPT7",
        "LPT8",
        "LPT9",
    }
)


def _get_delivery_thread_rlock(lock_key: str) -> threading.RLock:
    with _DELIVERY_LOCK_GUARD:
        rlk = _DELIVERY_THREAD_RLOCKS.get(lock_key)
        if rlk is None:
            rlk = threading.RLock()
            _DELIVERY_THREAD_RLOCKS[lock_key] = rlk
        return rlk


@contextlib.contextmanager
def delivery_dir_lock(target_dir: str | Path, *, timeout_sec: float = 10.0) -> Iterator[Path]:
    """
    Re-entrant, OS kernel FD-backed exclusive lock on `<target_dir>/.sciorigin_delivery.lock`.

    Uses `msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)` on Windows and `fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)`
    on POSIX, keeping `fd` open for the duration of the `with` block and NEVER unlinking the lock file on release
    (eliminating stale-lock PID races and unlink-vs-reopen races).
    """
    tgt_abs = assert_no_symlink_lineage(target_dir, label="target_dir")
    tgt_abs.mkdir(parents=True, exist_ok=True)
    tgt_res = tgt_abs.resolve()
    lock_key = os.path.normcase(str(tgt_res))

    held_counts: Optional[Dict[str, int]] = getattr(_DELIVERY_TLS, "held_counts", None)
    if held_counts is None:
        held_counts = {}
        _DELIVERY_TLS.held_counts = held_counts

    cur_depth = held_counts.get(lock_key, 0)
    if cur_depth > 0:
        held_counts[lock_key] = cur_depth + 1
        try:
            yield tgt_res
        finally:
            next_d = held_counts.get(lock_key, 1) - 1
            if next_d <= 0:
                held_counts.pop(lock_key, None)
            else:
                held_counts[lock_key] = next_d
        return

    wait_budget = max(0.2, float(timeout_sec))
    deadline = time.monotonic() + wait_budget
    lock_p = tgt_abs / _DELIVERY_LOCK_FILENAME
    _assert_dir_not_symlink(lock_p, label="delivery_lock")

    rlk = _get_delivery_thread_rlock(lock_key)
    if not rlk.acquire(timeout=wait_budget):
        raise RuntimeError(
            f"ERR_DELIVERY_LOCKED: Target directory '{tgt_abs}' is locked by another active SciOrigin operation ({lock_p})."
        )
    fd_lock: Optional[int] = None
    os_locked = False
    try:
        while True:
            _assert_dir_not_symlink(lock_p, label="delivery_lock")
            if fd_lock is None:
                try:
                    fd_lock = os.open(str(lock_p), os.O_CREAT | os.O_RDWR, 0o666)
                except OSError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(
                            f"ERR_DELIVERY_LOCKED: Target directory '{tgt_abs}' is locked by another active SciOrigin operation ({lock_p})."
                        )
                    time.sleep(0.05)
                    continue
            try:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(fd_lock, 0, os.SEEK_SET)
                    msvcrt.locking(fd_lock, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os_locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        f"ERR_DELIVERY_LOCKED: Target directory '{tgt_abs}' is locked by another active SciOrigin operation ({lock_p})."
                    )
                time.sleep(0.05)

        held_counts[lock_key] = 1
        yield tgt_res
    finally:
        held_counts.pop(lock_key, None)
        if os_locked and fd_lock is not None:
            try:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(fd_lock, 0, os.SEEK_SET)
                    msvcrt.locking(fd_lock, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd_lock, fcntl.LOCK_UN)
            except OSError:
                pass
        if fd_lock is not None:
            try:
                os.close(fd_lock)
            except OSError:
                pass
        rlk.release()


def _resolve_confined_nonsymlink_path(
    root_dir: Path,
    rel_path: Any,
    *,
    allow_reserved_top: bool = False,
) -> Path:
    """Resolve `rel_path` strictly inside `root_dir`, rejecting absolute/drive paths, `..`, lock files, and any symlink/junction component."""
    assert_no_symlink_lineage(root_dir, label="root_dir")
    if not isinstance(rel_path, str):
        raise ValueError(f"ERR_PATH_TRAVERSAL: rel_path must be a string, got {rel_path!r}.")
    raw_r = rel_path.strip()
    if not raw_r or ":" in raw_r or raw_r.startswith(("/", "\\")):
        raise ValueError(f"ERR_PATH_TRAVERSAL: Absolute or drive-prefixed rel_path {rel_path!r} is forbidden.")
    norm_r = raw_r.replace("\\", "/")
    parts = norm_r.split("/")
    if any(pt in ("", ".", "..") for pt in parts):
        raise ValueError(f"ERR_PATH_TRAVERSAL: Traversal or empty segment in rel_path {rel_path!r} is forbidden.")
    if any(pt.lower() == _DELIVERY_LOCK_FILENAME.lower() for pt in parts):
        raise ValueError(f"ERR_PATH_TRAVERSAL: Reserved delivery lock file in rel_path {rel_path!r} is forbidden.")
    if (not allow_reserved_top) and parts[0].lower() in _RESERVED_LEDGER_DIRS:
        raise ValueError(f"ERR_PATH_TRAVERSAL: Reserved ledger directory in rel_path {rel_path!r} is forbidden.")
    root_res = root_dir.resolve()
    cur = root_dir
    for pt in parts:
        cur = cur / pt
        if is_symlink_or_junction(cur):
            raise ValueError(f"ERR_SYMLINK_REJECTED: Symlink or junction path component forbidden: {cur}")
    try:
        cur.resolve().relative_to(root_res)
    except ValueError as exc:
        raise ValueError(f"ERR_PATH_TRAVERSAL: Resolved path '{cur}' escapes '{root_res}'.") from exc
    return cur


def sanitize_delivery_file_stem(raw_name: Any, default: str = "Dataset_Figure") -> str:
    """
    Sanitize an arbitrary user title / sample_name / sample_id into a safe single-segment filename stem
    (zero `/`, `\\`, `..`, `:`, control characters, or Windows reserved device names).
    """
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]+', "_", str(raw_name if raw_name is not None else "").strip())
    cleaned = re.sub(r"\.{2,}", "_", cleaned)
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._ ")
    if not cleaned:
        return default
    dev_head = cleaned.split(".", 1)[0].upper()
    if dev_head in _WIN_RESERVED_DEVICE_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def allocate_unique_file_stem(
    raw_name: Any,
    used_stems_ci: set[str],
    *,
    default: str = "Dataset_Figure",
) -> str:
    """
    Sanitize `raw_name` into a safe single-segment filename stem and disambiguate case-insensitive
    collisions within a single run (`"A B"` -> `"A_B"`, `"A_B"` -> `"A_B_2"`).
    """
    base_stem = sanitize_delivery_file_stem(raw_name, default=default)
    cand = base_stem
    idx = 2
    while cand.lower() in used_stems_ci:
        cand = f"{base_stem}_{idx}"
        idx += 1
    used_stems_ci.add(cand.lower())
    return cand


def _sanitize_unicode_file_stem(raw_name: str) -> str:
    """Mirror `origin_native_ops._sanitize_file_stem` / `sanitize_delivery_file_stem` (Unicode-preserving + whitespace -> `_`)."""
    return sanitize_delivery_file_stem(raw_name, default="")


def _is_valid_sciorigin_quality_audit(aud_p: Path) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """Verify `aud_p` is a regular non-symlink file containing a valid SciOrigin `quality_audit.json` object."""
    if is_symlink_or_junction(aud_p) or not aud_p.is_file():
        return False, None
    try:
        obj = json.loads(aud_p.read_text(encoding="utf-8"))
        if isinstance(obj, dict) and isinstance(obj.get("deliverable_hashes"), dict):
            return True, obj
    except Exception:
        pass
    return False, None


def _load_owned_deliverable_hashes(out_dir: Path) -> Dict[str, str]:
    """Read `deliverable_hashes` from `out_dir/quality_audit.json` (lowercased relative key -> sha256)."""
    ok_aud, obj = _is_valid_sciorigin_quality_audit(out_dir / "quality_audit.json")
    if not ok_aud or obj is None:
        return {}
    dh = obj.get("deliverable_hashes")
    if isinstance(dh, dict):
        return {
            str(k).replace("\\", "/").lower(): str(v).strip().lower()
            for k, v in dh.items()
            if isinstance(k, str) and isinstance(v, str) and k and v
        }
    return {}


def snapshot_dir_file_signatures(out_dir: str | Path) -> Dict[str, Tuple[int, int, str]]:
    """Snapshot `{rel_posix: (mtime_ns, size_bytes, sha256)}` of active deliverables (including `_qa_previews/*`) before `run`."""
    p_abs = assert_no_symlink_lineage(out_dir, label="output_dir")
    if not p_abs.is_dir():
        return {}
    p_res = p_abs.resolve()
    sigs: Dict[str, Tuple[int, int, str]] = {}
    for rel_p, fp in _iter_active_tree_files(p_res):
        if rel_p in ("quality_audit.json", _DELIVERY_LOCK_FILENAME):
            continue
        st = fp.stat()
        sigs[rel_p] = (int(st.st_mtime_ns), int(st.st_size), tc.sha256_file(fp))
    return sigs


_QA_PREVIEW_OWNED_EXTS = frozenset({".jpg", ".jpeg", ".png", ".tif", ".tiff"})


def sync_emitted_deliverable_hashes(
    out_dir: str | Path,
    pre_run_sigs: Mapping[str, Tuple[int, int, str]],
    run_payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """
    Stamp EVERY regular file newly created or updated during `run` (including `*_repro_config.json`,
    `_qa_previews/*`, `原始数据/Source_Data_*.xlsx`, batch summaries, and nested `原始数据/<sample>/*.xlsx`) into
    `out_dir/quality_audit.json["deliverable_hashes"]`, without adopting untouched pre-existing files.
    """
    import json as _json

    p_abs = assert_no_symlink_lineage(out_dir, label="output_dir")
    if not p_abs.is_dir():
        return {}
    p_res = p_abs.resolve()
    aud_p = _resolve_confined_nonsymlink_path(p_res, "quality_audit.json")
    if not aud_p.is_file():
        return {}
    aud_obj = _json.loads(aud_p.read_text(encoding="utf-8"))
    if not isinstance(aud_obj, dict):
        return {}
    dh: Dict[str, str] = dict(aud_obj.get("deliverable_hashes") or {})
    ci_existing = {str(k).replace("\\", "/").lower(): str(k) for k in dh.keys()}

    for rel_p, fp in _iter_active_tree_files(p_res):
        if rel_p in ("quality_audit.json", _DELIVERY_LOCK_FILENAME):
            continue
        ext_low = fp.suffix.lower()
        is_qa_rel = rel_p.startswith("_qa_previews/")
        if is_qa_rel:
            if ext_low not in _QA_PREVIEW_OWNED_EXTS:
                continue
        elif ext_low not in _STAGEABLE_DELIVERABLE_EXTS:
            continue
        st = fp.stat()
        cur_sha = tc.sha256_file(fp)
        prev_sig = pre_run_sigs.get(rel_p)
        was_written = (prev_sig is None) or (
            int(st.st_mtime_ns) != prev_sig[0] or int(st.st_size) != prev_sig[1] or cur_sha != prev_sig[2]
        )
        if was_written:
            rel_low = rel_p.lower()
            key_use = ci_existing.get(rel_low, rel_p)
            dh[key_use] = cur_sha
            ci_existing[rel_low] = key_use

    aud_obj["deliverable_hashes"] = dh
    tmp_aud = p_res / f"._sciorigin_dh_{os.getpid()}.json"
    try:
        tmp_aud.write_text(_json.dumps(aud_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_aud, aud_p)
    finally:
        if tmp_aud.exists():
            try:
                tmp_aud.unlink()
            except OSError:
                pass
    if isinstance(run_payload, dict) and isinstance(run_payload.get("quality_audit"), dict):
        run_payload["quality_audit"]["deliverable_hashes"] = dh
    return dh


_SAMPLE_NAME_DRIVEN_MODES = frozenset({"deconvolve", "raw_preview", "replot_deconv", "model_sensitivity"})
_DOMAIN_DEFAULT_TITLES: Dict[str, Tuple[str, ...]] = {
    "deconvolve": ("Sample",),
    "raw_preview": ("Sample",),
    "replot_deconv": ("Sample",),
    "model_sensitivity": ("Sample", "CandidateModels"),
    "batch_deconvolve": ("Batch_Deconvolution", "Batch_Deconv"),
    "waterfall": ("Waterfall_Comparison", "Multi_Spectrum_Waterfall"),
    "eis_nyquist": ("EIS_Nyquist", "Nyquist"),
    "bet_pore": ("BET_Pore_Analysis", "BET"),
    "particle_size": ("Particle_Size_Distribution", "PSD"),
    "epr_analysis": ("EPR_Spectrum", "EPR"),
    "conductivity_bar": ("Conductivity_Comparison", "Conductivity"),
    "xy_trend": ("XY_Trend",),
    "composite_figure": ("Paper_Composite_Figure", "Composite_Figure"),
    "batch_from_excel": ("Batch_Excel",),
}


def _predict_config_output_stems(cfg: Dict[str, Any], mode: str) -> Tuple[set[str], bool, bool]:
    """
    Predict normalized lowercase output filename stems for `run`, plus fail-closed flags:
      `(pred_stems, match_any_unowned_all, match_any_unowned_raster)`.
    """
    stems: set[str] = set()

    def _add_stem(raw_s: Any, *, strip_project_ext: bool = False) -> None:
        s = str(raw_s or "").strip()
        if not s:
            return
        # Never strip `.pdf`/`.png`/`.tif` from `title` (e.g. `title: "Figure.pdf"` writes `Figure.pdf.opju`);
        # only strip `.opju`/`.opj` when reading an explicit project filename (`output_opju_name`).
        if strip_project_ext and s.lower().endswith((".opju", ".opj")):
            s = s[: -5 if s.lower().endswith(".opju") else -4]
        if not s:
            return
        stems.add(s.lower())
        s_uni = _sanitize_unicode_file_stem(s)
        if s_uni:
            stems.add(s_uni.lower())
        s_fs = re.sub(r'[<>:"/\\|?*]+', "_", s).strip(" ._")
        if s_fs:
            stems.add(s_fs.lower())
        s_ascii = re.sub(r"[^A-Za-z0-9_.-]+", "_", s).strip("_")
        if s_ascii:
            stems.add(s_ascii.lower())

    has_title = bool(str(cfg.get("title") or "").strip())
    has_sample = bool(str(cfg.get("sample_name") or "").strip())
    has_out_opju = bool(str(cfg.get("output_opju_name") or "").strip())
    has_out_stem = bool(str(cfg.get("output_stem") or "").strip())

    _add_stem(cfg.get("title"))
    _add_stem(cfg.get("project_title"))
    _add_stem(cfg.get("sample_name"))
    _add_stem(cfg.get("output_stem"))
    raw_out_opju = cfg.get("output_opju_name")
    _add_stem(raw_out_opju, strip_project_ext=True)
    if raw_out_opju is not None and str(raw_out_opju).strip():
        out_opju_base = Path(str(raw_out_opju).strip().replace("\\", "/")).name
        _add_stem(out_opju_base, strip_project_ext=True)
    _add_stem(cfg.get("layout_name"))

    if isinstance(cfg.get("samples"), list):
        used_pred_samples: set[str] = set()
        for idx_ps, s_item in enumerate(cfg["samples"]):
            if isinstance(s_item, dict):
                raw_sid_p = s_item.get("id") or s_item.get("sample_id") or s_item.get("name") or s_item.get("sample_name")
                _add_stem(raw_sid_p)
                if raw_sid_p is not None and str(raw_sid_p).strip():
                    _add_stem(allocate_unique_file_stem(raw_sid_p, used_pred_samples, default=f"Sample_{idx_ps + 1}"))

    match_any_unowned_all = False
    match_any_unowned_raster = False

    if mode == "render_template":
        if not has_title:
            _add_stem("SciOrigin_Template")
        if isinstance(cfg.get("template"), dict):
            tpl_p = cfg["template"].get("path")
            if isinstance(tpl_p, str) and tpl_p.strip() and not has_title and not has_out_opju:
                _add_stem(Path(tpl_p).stem)
    elif mode == "compose_figure":
        # `compose_figure` ALWAYS defaults `file_stem` to `ComposeFig` when `title` is omitted (even if `layout_name` is set)
        if not has_title:
            _add_stem("ComposeFig")
    elif mode == "update_existing":
        if isinstance(cfg.get("source_opju"), str) and cfg["source_opju"].strip() and not has_out_opju:
            _add_stem(f"{Path(cfg['source_opju']).stem}_updated")
        if not has_title:
            match_any_unowned_raster = True
    elif mode in _DOMAIN_DEFAULT_TITLES:
        if mode in _SAMPLE_NAME_DRIVEN_MODES and not has_sample:
            for d_st in _DOMAIN_DEFAULT_TITLES[mode]:
                _add_stem(d_st)
            match_any_unowned_all = True
        elif mode not in _SAMPLE_NAME_DRIVEN_MODES and not has_title:
            for d_st in _DOMAIN_DEFAULT_TITLES[mode]:
                _add_stem(d_st)
            match_any_unowned_all = True
    else:
        if not has_title and not has_out_stem:
            _add_stem(f"SciOrigin_{mode}")
            _add_stem("Dataset_Figure")
            match_any_unowned_all = True

    if not stems:
        match_any_unowned_all = True

    return stems, match_any_unowned_all, match_any_unowned_raster


def _stem_matches_predicted(candidate_stem_low: str, pred_stems: set[str]) -> bool:
    """Match exact stem or any derived multi-panel/sub-deliverable suffix (`{stem}_{suffix}` / `{stem}-{suffix}`)."""
    if candidate_stem_low in pred_stems:
        return True
    for ps in pred_stems:
        if ps and (candidate_stem_low.startswith(f"{ps}_") or candidate_stem_low.startswith(f"{ps}-")):
            return True
    return False


def _raw_stem_matches_predicted(candidate_stem_low: str, pred_stems: set[str]) -> bool:
    """Match `原始数据/` workbooks including prefix-wrapped stems like `全部样品_<stem>_分峰统计总表.xlsx`."""
    if _stem_matches_predicted(candidate_stem_low, pred_stems):
        return True
    c_wrapped = f"_{candidate_stem_low.replace('-', '_')}_"
    for ps in pred_stems:
        if not ps:
            continue
        ps_norm = ps.replace("-", "_")
        if f"_{ps_norm}_" in c_wrapped:
            return True
    return False


def _collect_declared_readonly_inputs(cfg: Mapping[str, Any], base_dir: Path, config_path: Optional[Path]) -> set[Path]:
    """Collect resolved read-only input asset paths declared in `cfg` so input data/configs sitting in `out_dir` are not misclassified."""
    inputs: set[Path] = set()
    if config_path is not None and config_path.exists():
        inputs.add(config_path.resolve())

    def _try_add(raw_v: Any) -> None:
        if isinstance(raw_v, str) and raw_v.strip() and not raw_v.strip().startswith("<"):
            try:
                rp = tc.resolve_asset_path(raw_v, base_dir)
                if rp is not None and rp.is_file():
                    inputs.add(rp.resolve())
            except Exception:
                pass

    for k_sc in ("input_file", "matrix_file", "file_path", "file", "isotherm_file", "psd_file", "reference_image", "paper_style", "style_preset"):
        _try_add(cfg.get(k_sc))
    if isinstance(cfg.get("data"), dict):
        d_blk = cfg["data"]
        _try_add(d_blk.get("source"))
        for dv in d_blk.values():
            if isinstance(dv, dict):
                _try_add(dv.get("source") or dv.get("file"))
    for k_lst in ("files", "replicates"):
        if isinstance(cfg.get(k_lst), list):
            for it_f in cfg[k_lst]:
                _try_add(it_f)
    for k_obj in ("template", "theme"):
        if isinstance(cfg.get(k_obj), dict):
            _try_add(cfg[k_obj].get("path"))
    if isinstance(cfg.get("panels"), list):
        for pnl in cfg["panels"]:
            if isinstance(pnl, dict):
                _try_add(pnl.get("source_opju"))
                _try_add(pnl.get("image_path"))
    return inputs


def evaluate_delivery_target_guard(
    cfg: Dict[str, Any],
    mode: str,
    out_dir: str | Path,
    *,
    config_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Content-addressed fail-closed overwrite guard for `run`:
      - Rejects symlink/junction `out_dir` or internal components BEFORE `.resolve()`.
      - Empty/non-existent `out_dir` -> allowed.
      - Existing deliverable matching `out_dir/quality_audit.json["deliverable_hashes"]` -> allowed.
      - Recursively scans `out_dir` (including `*_repro_config.json`, `原始数据/Source_Data_*.xlsx`,
        batch summary workbooks, and nested `原始数据/<sample>/*.xlsx`) and blocks any unowned or
        GUI-modified target deliverable with `ERR_TARGET_EXISTS_PROTECTED`.
    """
    base_d = Path(str(cfg.get("_config_dir") or ".")).resolve()
    out_abs = assert_no_symlink_lineage(out_dir, base_dir=base_d, label="output_dir")
    out_p = out_abs.resolve()
    if not out_p.is_dir():
        return {"blocked": False, "protected_files": [], "sibling_warning": None}

    owned_map = _load_owned_deliverable_hashes(out_p)
    pred_stems, match_any_all, match_any_raster = _predict_config_output_stems(cfg, mode)
    wb_cfg = cfg.get("writeback") if isinstance(cfg.get("writeback"), dict) else {}
    wb_enabled = bool(wb_cfg.get("enabled") is True)
    cfg_p_obj = Path(config_path).resolve() if config_path is not None else None
    readonly_inputs = _collect_declared_readonly_inputs(cfg, base_d, cfg_p_obj)
    src_opju_abs: Optional[Path] = None
    if isinstance(cfg.get("source_opju"), str) and cfg["source_opju"].strip():
        try:
            cand_src = tc.resolve_asset_path(cfg["source_opju"], base_d)
            if cand_src is not None and cand_src.is_file():
                src_opju_abs = cand_src.resolve()
        except Exception:
            src_opju_abs = None

    protected_collisions: List[Dict[str, str]] = []
    unowned_siblings: List[str] = []

    aud_cand = out_p / "quality_audit.json"
    if aud_cand.exists() and not is_symlink_or_junction(aud_cand):
        ok_aud_g, _ = _is_valid_sciorigin_quality_audit(aud_cand)
        if not ok_aud_g:
            protected_collisions.append(
                {
                    "file": str(aud_cand),
                    "rel_path": "quality_audit.json",
                    "sha256": tc.sha256_file(aud_cand) if aud_cand.is_file() else "",
                    "reason": "corrupt_or_unowned_quality_audit",
                }
            )

    for rel_disp, child in _iter_active_tree_files(out_p):
        if rel_disp in ("quality_audit.json", _DELIVERY_LOCK_FILENAME):
            continue
        ext = child.suffix.lower()
        rel_parts = rel_disp.split("/")
        is_raw_sub = rel_parts[0] == "原始数据"
        is_qa_sub = rel_parts[0] == "_qa_previews"
        if is_qa_sub:
            if ext not in _QA_PREVIEW_OWNED_EXTS:
                continue
        elif is_raw_sub:
            if ext not in _PROTECTED_RAW_DATA_EXTS:
                continue
        else:
            is_root_repro_or_data = ext in _PROTECTED_RAW_DATA_EXTS and (
                child.name.lower().endswith("_repro_config.json") or len(rel_parts) > 1
            )
            if ext not in _PROTECTED_DELIVERABLE_EXTS and not is_root_repro_or_data:
                continue

        rel_key = rel_disp.lower()
        cur_sha = tc.sha256_file(child)
        rec_sha = owned_map.get(rel_key)
        if rec_sha and rec_sha == cur_sha.lower():
            continue  # Untouched pipeline-authored output: safe for iterative re-run

        child_res = child.resolve()
        if (
            not is_raw_sub
            and not is_qa_sub
            and ext in (".opju", ".opj")
            and not wb_enabled
            and src_opju_abs is not None
            and child_res == src_opju_abs
            and not _stem_matches_predicted(child.stem.lower(), pred_stems - {src_opju_abs.stem.lower()})
            and mode == "update_existing"
        ):
            continue

        # Note: for dotted titles like `Figure.pdf`, `Figure.pdf.opju` has `Path.stem == "Figure.pdf"`
        c_stem = child.name[: -len(ext)].lower() if ext else child.stem.lower()
        c_stem_no_repro = c_stem[: -len("_repro_config")] if c_stem.endswith("_repro_config") else c_stem
        c_stem_no_src = c_stem[len("source_data_") :] if c_stem.startswith("source_data_") else c_stem
        c_stem_no_qa = c_stem
        for qa_suf in ("_offline_preview", "_diff_1to1", "_preview"):
            if c_stem_no_qa.endswith(qa_suf):
                c_stem_no_qa = c_stem_no_qa[: -len(qa_suf)]
                break
        is_raster_or_pdf = (
            (not is_raw_sub)
            and (not is_qa_sub)
            and ext in _PROTECTED_DELIVERABLE_EXTS
            and ext not in (".opju", ".opj")
        )

        raw_sub_collides = is_raw_sub and (
            len(rel_parts) >= 3
            or _raw_stem_matches_predicted(c_stem, pred_stems)
            or _raw_stem_matches_predicted(c_stem_no_src, pred_stems)
            or any(
                tok in c_stem
                for tok in ("summary_data", "rawdata", "sourcedata", "source_data", "汇总", "代表谱", "batch_deconv")
            )
        )
        qa_sub_collides = is_qa_sub and (c_stem in pred_stems or c_stem_no_qa in pred_stems)
        if is_qa_sub:
            stem_collides = qa_sub_collides
        elif is_raw_sub:
            stem_collides = raw_sub_collides
        else:
            stem_collides = (
                match_any_all
                or (match_any_raster and is_raster_or_pdf)
                or _stem_matches_predicted(c_stem, pred_stems)
                or _stem_matches_predicted(c_stem_no_repro, pred_stems)
                or _stem_matches_predicted(c_stem_no_src, pred_stems)
            )
        if not stem_collides:
            if child_res in readonly_inputs:
                continue
            if (not is_raw_sub) and (not is_qa_sub) and ext in (".opju", ".opj") and (src_opju_abs is None or child_res != src_opju_abs):
                unowned_siblings.append(rel_disp)
            continue

        # Do not block if `child` is strictly a declared read-only input (e.g. `data.csv`) that cannot be emitted by this mode
        if child_res in readonly_inputs and ext in (".csv", ".tsv") and not is_raw_sub and not is_qa_sub:
            continue

        reason = "modified_since_pipeline_run" if rec_sha else "pre_existing_unowned_file"
        protected_collisions.append(
            {
                "file": str(child),
                "rel_path": rel_disp,
                "sha256": cur_sha,
                "reason": reason,
            }
        )

    sibling_warn: Optional[Dict[str, str]] = None
    if unowned_siblings and not owned_map:
        sibling_warn = {
            "level": "WARN_UNOWNED_SIBLING_OPJU_IN_DIR",
            "region": "output_dir",
            "detail": (
                f"Target directory '{out_p}' already contains {len(unowned_siblings)} non-pipeline Origin project(s) "
                f"({', '.join(unowned_siblings[:3])}); prefer `run --stage` when batch-upgrading live figure folders."
            ),
        }

    if protected_collisions:
        names_str = ", ".join(it["rel_path"] for it in protected_collisions[:5])
        return {
            "blocked": True,
            "error_code": "ERR_TARGET_EXISTS_PROTECTED",
            "protected_files": protected_collisions,
            "detail": (
                f"Refusing to silently overwrite {len(protected_collisions)} existing non-pipeline or GUI-edited "
                f"deliverable(s) in '{out_p}': {names_str}. Pass `--stage` to render into `_staging/<batch_id>/` "
                "with automatic 1:1 visual diff, or pass `--overwrite` to snapshot a recoverable backup before replacing."
            ),
            "sibling_warning": sibling_warn,
        }

    return {"blocked": False, "protected_files": [], "sibling_warning": sibling_warn}


def _generate_batch_id(explicit_batch_id: Optional[str] = None) -> str:
    if explicit_batch_id is not None and str(explicit_batch_id).strip() != "":
        return validate_safe_batch_id(explicit_batch_id)
    if explicit_batch_id is not None and isinstance(explicit_batch_id, str) and explicit_batch_id == "":
        raise ValueError("ERR_INVALID_BATCH_ID: batch_id cannot be an empty string.")
    return f"batch_{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}_{uuid.uuid4().hex[:6]}"


def _validate_and_extract_prior_stage_dir(stage_dir: Path) -> Dict[str, Any]:
    """
    Non-destructively validate an existing `_staging/<batch_id>/` directory BEFORE rendering:
      - Rejects symlinks/junctions anywhere in `stage_dir`.
      - If `stage_dir` is empty, returns clean initial metadata.
      - If `stage_dir` is non-empty, requires a valid `stage_manifest.json` (`ERR_STAGE_MANIFEST_CORRUPT`
        on invalid JSON/schema) and rejects any unowned extra files or manually modified staged deliverables
        (`ERR_TARGET_EXISTS_PROTECTED`), without deleting or modifying any file on disk.
    """
    _assert_tree_no_symlinks(stage_dir, label="stage_dir")
    existing_rels: List[str] = []
    for cur_root, _dnames, fnames in os.walk(str(stage_dir), topdown=True, followlinks=False):
        cur_p = Path(cur_root)
        for fn in sorted(fnames):
            fp = cur_p / fn
            existing_rels.append(fp.relative_to(stage_dir).as_posix())

    if not existing_rels:
        return {
            "initial_target_baselines": {},
            "protected_source_paths": [],
            "prev_quality_passed": True,
        }

    manifest_p = stage_dir / "stage_manifest.json"
    if not manifest_p.is_file():
        raise ValueError(
            f"ERR_TARGET_EXISTS_PROTECTED: Staging directory '{stage_dir}' already contains unowned file(s) "
            f"({', '.join(existing_rels[:5])}) without stage_manifest.json; specify a fresh `--batch-id`."
        )
    try:
        old_m = json.loads(manifest_p.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(
            f"ERR_STAGE_MANIFEST_CORRUPT: Existing stage_manifest.json in '{stage_dir}' is invalid JSON: {exc}"
        ) from exc
    if not isinstance(old_m, dict) or not isinstance(old_m.get("deliverables"), list):
        raise ValueError(
            f"ERR_STAGE_MANIFEST_CORRUPT: Existing stage_manifest.json in '{stage_dir}' is missing 'deliverables' list."
        )

    owned_staged_shas: Dict[str, str] = {}
    preserved_base: Dict[str, Dict[str, Any]] = {}
    init_map = old_m.get("initial_target_baselines")
    if isinstance(init_map, dict):
        for rk, rv in init_map.items():
            if isinstance(rk, str) and isinstance(rv, dict) and "target_existed_at_stage" in rv:
                preserved_base[rk] = {
                    "target_existed_at_stage": bool(rv["target_existed_at_stage"]),
                    "target_sha256_at_stage": rv.get("target_sha256_at_stage"),
                }
    for it in old_m["deliverables"]:
        if not isinstance(it, dict) or not isinstance(it.get("rel_path"), str) or not isinstance(it.get("staged_sha256"), str):
            raise ValueError(
                f"ERR_STAGE_MANIFEST_CORRUPT: Malformed deliverable entry in '{manifest_p}'."
            )
        rp_k = it["rel_path"].replace("\\", "/")
        owned_staged_shas[rp_k.lower()] = it["staged_sha256"].strip().lower()
        if "target_existed_at_stage" in it:
            preserved_base.setdefault(
                rp_k,
                {
                    "target_existed_at_stage": bool(it["target_existed_at_stage"]),
                    "target_sha256_at_stage": it.get("target_sha256_at_stage"),
                },
            )

    stg_qa_dh: Dict[str, str] = {}
    stg_aud_p = stage_dir / "quality_audit.json"
    if stg_aud_p.exists():
        ok_qa_stg, parsed_stg_aud = _is_valid_sciorigin_quality_audit(stg_aud_p)
        if not ok_qa_stg or parsed_stg_aud is None:
            raise ValueError(
                f"ERR_STAGE_MANIFEST_CORRUPT: Existing quality_audit.json in '{stage_dir}' is corrupt."
            )
        stg_qa_dh = {
            str(k).replace("\\", "/").lower(): str(v).strip().lower()
            for k, v in (parsed_stg_aud.get("deliverable_hashes") or {}).items()
            if isinstance(k, str) and isinstance(v, str)
        }
    owned_diff_names = {
        Path(str(dp)).name.lower()
        for dp in (old_m.get("diff_images") or [])
        if isinstance(dp, str) and str(dp).strip()
    }

    unowned_or_edited: List[str] = []
    for rel_f in existing_rels:
        if rel_f in ("stage_manifest.json", "preview_grid.jpg", "diff_grid.jpg", "quality_audit.json"):
            continue
        if rel_f.startswith("_qa_previews/"):
            fn_low = Path(rel_f).name.lower()
            if fn_low in owned_diff_names and fn_low.endswith("_diff_1to1.jpg"):
                continue
            exp_qa_sha = stg_qa_dh.get(rel_f.lower())
            if exp_qa_sha and tc.sha256_file(stage_dir / rel_f).lower() == exp_qa_sha:
                continue
            unowned_or_edited.append(rel_f)
            continue
        exp_stg_sha = owned_staged_shas.get(rel_f.lower())
        if not exp_stg_sha or tc.sha256_file(stage_dir / rel_f).lower() != exp_stg_sha:
            unowned_or_edited.append(rel_f)

    if unowned_or_edited:
        raise ValueError(
            f"ERR_TARGET_EXISTS_PROTECTED: Staging directory '{stage_dir}' contains unowned or manually modified "
            f"file(s) ({', '.join(unowned_or_edited[:5])}); specify a fresh `--batch-id`."
        )

    prot_srcs = [
        str(p).strip()
        for p in (old_m.get("protected_source_paths") or [])
        if isinstance(p, str) and str(p).strip()
    ]
    return {
        "initial_target_baselines": preserved_base,
        "protected_source_paths": prot_srcs,
        "prev_quality_passed": bool(old_m.get("quality_passed", True)),
    }


def prepare_staging_batch_dir(
    target_out_dir: str | Path,
    *,
    batch_id: Optional[str] = None,
) -> Tuple[str, Path]:
    """
    Non-destructively validate or create `<target_out_dir>/_staging/<batch_id>/`:
      - Rejects symlinks/junctions, corrupt prior `stage_manifest.json` (`ERR_STAGE_MANIFEST_CORRUPT`),
        and unowned/edited files in an existing `stage_dir` (`ERR_TARGET_EXISTS_PROTECTED`).
      - NEVER deletes files from an existing `stage_dir` before rendering succeeds.
    """
    tgt_abs = assert_no_symlink_lineage(target_out_dir, label="target_out_dir")
    tgt = tgt_abs.resolve()
    bid = _generate_batch_id(batch_id)
    stg_root = tgt / "_staging"
    if stg_root.exists():
        _assert_dir_not_symlink(stg_root, label="_staging")
    stage_dir = stg_root / bid
    if stage_dir.exists():
        prior_state = _validate_and_extract_prior_stage_dir(stage_dir)
        stg_key = os.path.normcase(str(stage_dir.resolve()))
        if prior_state["initial_target_baselines"]:
            _PRESERVED_STAGE_BASELINES[stg_key] = dict(prior_state["initial_target_baselines"])
    else:
        stage_dir.mkdir(parents=True, exist_ok=True)
    return bid, stage_dir


def prepare_staging_transaction_workspace(
    target_out_dir: str | Path,
    *,
    batch_id: Optional[str] = None,
) -> Tuple[str, Path, Path, Dict[str, Any]]:
    """
    Prepare a non-destructive `--stage` transaction workspace `<target_out_dir>/_staging/.tx_stage_<pid>_<uuid>/`
    while validating any existing `_staging/<batch_id>/` up front WITHOUT mutating or wiping it.
    """
    tgt_abs = assert_no_symlink_lineage(target_out_dir, label="target_out_dir")
    tgt = tgt_abs.resolve()
    bid = _generate_batch_id(batch_id)
    stg_root = tgt / "_staging"
    if stg_root.exists():
        _assert_dir_not_symlink(stg_root, label="_staging")
    final_stage_dir = stg_root / bid
    if final_stage_dir.exists():
        prior_state = _validate_and_extract_prior_stage_dir(final_stage_dir)
    else:
        prior_state = {
            "initial_target_baselines": {},
            "protected_source_paths": [],
            "prev_quality_passed": True,
        }
    stg_root.mkdir(parents=True, exist_ok=True)
    work_stage_dir = stg_root / f".tx_stage_{os.getpid()}_{uuid.uuid4().hex[:10]}"
    work_stage_dir.mkdir(parents=False, exist_ok=False)
    return bid, work_stage_dir, final_stage_dir, prior_state


def _collect_run_deliverable_relpaths(run_dir: Path) -> List[str]:
    """Collect relative POSIX paths of primary deliverables produced inside `run_dir` (rejecting symlinks/junctions)."""
    _assert_tree_no_symlinks(run_dir, label="run_dir")
    rels: List[str] = []
    for p in sorted(run_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(run_dir)
        top_part = rel.parts[0].lower()
        if top_part in ("_staging", "_backups", "_qa_previews", "__pycache__"):
            continue
        if rel.name in (
            "stage_manifest.json",
            "backup_manifest.json",
            "deploy_receipt.json",
            "preview_grid.jpg",
            "diff_grid.jpg",
            _DELIVERY_LOCK_FILENAME,
        ):
            continue
        if p.suffix.lower() in _STAGEABLE_DELIVERABLE_EXTS:
            rels.append(rel.as_posix())
    return rels


def build_1to1_visual_diff_image(
    reference_raster: str | Path,
    candidate_raster: str | Path,
    out_jpg_path: str | Path,
    *,
    max_long_edge_px: int = 1024,
    jpeg_quality: int = 80,
) -> Dict[str, Any]:
    """
    Compose a lightweight (`<= 1024 px` long edge) side-by-side 1:1 visual comparison sheet
    (`Left: Reference/Before | Right: Candidate/After`) and report resolution & aspect ratio deltas.
    """
    import io as _io
    from PIL import Image, ImageDraw

    ref_p = Path(reference_raster).resolve()
    cand_p = Path(candidate_raster).resolve()
    out_p = Path(out_jpg_path).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(_io.BytesIO(ref_p.read_bytes())) as im_r, Image.open(_io.BytesIO(cand_p.read_bytes())) as im_c:
        rgb_r = im_r.convert("RGB")
        rgb_c = im_c.convert("RGB")
        rw, rh = rgb_r.size
        cw, ch = rgb_c.size

        slot_w = max(240, (int(max_long_edge_px) - 36) // 2)
        slot_h = max(200, int(max_long_edge_px) - 64)
        thumb_r = rgb_r.copy()
        thumb_c = rgb_c.copy()
        thumb_r.thumbnail((slot_w, slot_h), Image.Resampling.LANCZOS)
        thumb_c.thumbnail((slot_w, slot_h), Image.Resampling.LANCZOS)

        hdr_h = 26
        pad = 12
        canvas_w = pad * 3 + slot_w * 2
        canvas_h = hdr_h + pad * 2 + max(thumb_r.height, thumb_c.height)
        canvas = Image.new("RGB", (canvas_w, canvas_h), (248, 249, 251))
        draw = ImageDraw.Draw(canvas)
        draw.text((pad + 4, 6), f"BEFORE / REF ({rw}x{rh})", fill=(40, 48, 60))
        draw.text((pad * 2 + slot_w + 4, 6), f"AFTER / NEW ({cw}x{ch})", fill=(24, 92, 170))
        draw.line([(pad + slot_w + pad // 2, 4), (pad + slot_w + pad // 2, canvas_h - 4)], fill=(210, 214, 222), width=1)

        ry_off = hdr_h + pad + (max(thumb_r.height, thumb_c.height) - thumb_r.height) // 2
        cy_off = hdr_h + pad + (max(thumb_r.height, thumb_c.height) - thumb_c.height) // 2
        canvas.paste(thumb_r, (pad + (slot_w - thumb_r.width) // 2, ry_off))
        canvas.paste(thumb_c, (pad * 2 + slot_w + (slot_w - thumb_c.width) // 2, cy_off))

        tmp_p = out_p.parent / f"_sciorigin_diff_{os.getpid()}_{int(time.time() * 1000)}.jpg"
        try:
            canvas.save(tmp_p, format="JPEG", quality=int(jpeg_quality), optimize=True)
            os.replace(tmp_p, out_p)
        finally:
            if tmp_p.exists():
                try:
                    tmp_p.unlink()
                except OSError:
                    pass

    ref_ar = rw / max(float(rh), 1.0)
    cand_ar = cw / max(float(ch), 1.0)
    ar_delta_pct = round(abs(cand_ar - ref_ar) / max(ref_ar, 1e-6) * 100.0, 2)
    return {
        "diff_image": str(out_p),
        "reference_path": str(ref_p),
        "candidate_path": str(cand_p),
        "reference_size_px": [rw, rh],
        "candidate_size_px": [cw, ch],
        "aspect_delta_pct": ar_delta_pct,
    }


def _stitch_batch_grid_jpeg(image_paths: Sequence[Path], out_jpg: Path, *, max_width_px: int = 1024) -> Optional[str]:
    """Stitch 1..N preview or 1:1 diff JPEGs into a compact vertical/2-column contact sheet (`<= 1024 px`)."""
    import io as _io
    from PIL import Image

    valid = [p for p in image_paths if p.is_file()]
    if not valid:
        return None
    is_wide_pairs = all("_diff_1to1" in p.name for p in valid)
    ncols = 1 if (is_wide_pairs or len(valid) == 1) else 2
    nrows = math.ceil(len(valid) / ncols)
    pad = 10
    cell_w = (max_width_px - pad * (ncols + 1)) // ncols
    cell_h = 260 if is_wide_pairs else 320
    thumbs: List[Any] = []
    for vp in valid:
        with Image.open(_io.BytesIO(vp.read_bytes())) as im:
            rgb = im.convert("RGB")
            rgb.thumbnail((cell_w, cell_h), Image.Resampling.LANCZOS)
            thumbs.append(rgb)
    row_heights = [
        max((thumbs[r * ncols + c].height for c in range(ncols) if r * ncols + c < len(thumbs)), default=120)
        for r in range(nrows)
    ]
    tot_h = pad * (nrows + 1) + sum(row_heights)
    sheet = Image.new("RGB", (max_width_px, tot_h), (255, 255, 255))
    y_cur = pad
    for r in range(nrows):
        rh = row_heights[r]
        for c in range(ncols):
            idx = r * ncols + c
            if idx >= len(thumbs):
                break
            th = thumbs[idx]
            x_cur = pad + c * (cell_w + pad) + (cell_w - th.width) // 2
            sheet.paste(th, (x_cur, y_cur + (rh - th.height) // 2))
        y_cur += rh + pad
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_jpg, format="JPEG", quality=80, optimize=True)
    return str(out_jpg)


def maybe_build_1to1_visual_diff(
    cfg: Dict[str, Any],
    run_payload: Dict[str, Any],
    *,
    exec_out_dir: Path,
    target_out_dir: Path,
    base_dir: Path,
    skip_origin: bool = False,
    session_fn: Optional[Callable[[], Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Locate a reference raster (`cfg["reference_image"]`, pre-existing raster in `target_out_dir`,
    or read-only `source_opju` snapshot matching `graph_name`) and emit `_qa_previews/<stem>_diff_1to1.jpg`.
    """
    figs = run_payload.get("figures") if isinstance(run_payload.get("figures"), dict) else {}
    cand_str = figs.get("png") or figs.get("tif") or figs.get("qa_preview_jpg")
    if not cand_str or not Path(str(cand_str)).is_file():
        qa_dir_cand = exec_out_dir / "_qa_previews"
        if qa_dir_cand.is_dir():
            first_prev = next(iter(sorted(p for p in qa_dir_cand.glob("*_preview.jpg") if p.is_file())), None)
            cand_str = str(first_prev) if first_prev else None
    if not cand_str or not Path(str(cand_str)).is_file():
        return None
    cand_p = Path(str(cand_str)).resolve()
    raw_cand_stem = cand_p.stem
    if raw_cand_stem.endswith("_preview"):
        stem = raw_cand_stem[:-8]
    elif raw_cand_stem.endswith("_offline_preview"):
        stem = raw_cand_stem[:-16]
    else:
        stem = raw_cand_stem
    cand_stems_lookup = [raw_cand_stem] if raw_cand_stem == stem else [raw_cand_stem, stem]

    ref_raster: Optional[Path] = None
    if isinstance(cfg.get("reference_image"), str) and cfg["reference_image"].strip():
        rp = tc.resolve_asset_path(cfg["reference_image"], base_dir)
        if rp.is_file():
            ref_raster = rp.resolve()

    if ref_raster is None and exec_out_dir.resolve() != target_out_dir.resolve() and target_out_dir.is_dir():
        for sub_d in (target_out_dir, target_out_dir / "终稿图"):
            if not sub_d.is_dir():
                continue
            for st_lk in cand_stems_lookup:
                for ext_r in (".tif", ".tiff", ".png", ".jpg"):
                    p_try = sub_d / f"{st_lk}{ext_r}"
                    if p_try.is_file():
                        ref_raster = p_try.resolve()
                        break
                if ref_raster is not None:
                    break
            if ref_raster is not None:
                break

    tmp_opju_dir: Optional[tempfile.TemporaryDirectory[str]] = None
    try:
        if ref_raster is None and isinstance(cfg.get("source_opju"), str) and cfg["source_opju"].strip():
            src_opju_p = tc.resolve_asset_path(cfg["source_opju"], base_dir)
            if src_opju_p.is_file():
                for sub_s in (src_opju_p.parent, src_opju_p.parent / "终稿图"):
                    if not sub_s.is_dir():
                        continue
                    for st_try in (stem, src_opju_p.stem):
                        for ext_s in (".tif", ".tiff", ".png"):
                            ps_try = sub_s / f"{st_try}{ext_s}"
                            if ps_try.is_file() and ps_try.resolve() != cand_p:
                                ref_raster = ps_try.resolve()
                                break
                        if ref_raster is not None:
                            break
                    if ref_raster is not None:
                        break
                if ref_raster is None and (not skip_origin) and session_fn is not None:
                    if not _has_valid_origin_project_magic(src_opju_p, min_size_bytes=64):
                        return None
                    tmp_opju_dir = tempfile.TemporaryDirectory(prefix="sciorigin_refsnap_")
                    tmp_root = Path(tmp_opju_dir.name)
                    work_cp = tmp_root / src_opju_p.name
                    shutil.copy2(src_opju_p, work_cp)
                    req_gn = str(cfg.get("graph_name") or "").strip()
                    with session_fn() as op:
                        op.new()
                        if not bool(op.open(str(work_cp), readonly=True, asksave=False)):
                            return None
                        gpages = list(op.pages("g"))
                        gp_sel = None
                        if req_gn:
                            for g_it in gpages:
                                if str(g_it.name).lower() == req_gn.lower() or str(getattr(g_it, "lname", "") or "").lower() == req_gn.lower():
                                    gp_sel = g_it
                                    break
                        if gp_sel is None and gpages:
                            gp_sel = gpages[0]
                        if gp_sel is not None:
                            snap_res = oc.safe_expgraph_tif_and_png(
                                op,
                                gp_sel,
                                tmp_root,
                                "ref_before",
                                tif_dpi=200,
                                margin_mode=3,
                                export_tif=False,
                                export_png=True,
                                record_receipt=False,
                            )
                            if snap_res.get("png") and Path(snap_res["png"]).is_file():
                                ref_raster = Path(snap_res["png"]).resolve()

        if ref_raster is None or ref_raster.resolve() == cand_p:
            return None

        out_diff = exec_out_dir / "_qa_previews" / f"{stem}_diff_1to1.jpg"
        diff_info = build_1to1_visual_diff_image(ref_raster, cand_p, out_diff)
        if isinstance(cfg.get("source_opju"), str) and cfg["source_opju"].strip() and str(ref_raster).startswith(tempfile.gettempdir()):
            diff_info["reference_path"] = str(tc.resolve_asset_path(cfg["source_opju"], base_dir))
            diff_info["reference_kind"] = "source_opju_live_snapshot"
        else:
            diff_info["reference_kind"] = "raster_file"
        return diff_info
    except Exception:
        return None
    finally:
        if tmp_opju_dir is not None:
            try:
                tmp_opju_dir.cleanup()
            except Exception:
                pass


def finalize_staged_batch_run(
    *,
    target_out_dir: Path,
    stage_dir: Path,
    batch_id: str,
    run_payload: Dict[str, Any],
    prior_state: Optional[Dict[str, Any]] = None,
    protected_source_paths: Sequence[str | Path] = (),
    logical_stage_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Record staged deliverables, SHA-256 hashes, preserved drift baselines, protected sources, and contact-sheet grids into `stage_manifest.json`."""
    tgt_res = target_out_dir.resolve()
    stg_res = stage_dir.resolve()
    logical_res = logical_stage_dir.resolve() if logical_stage_dir is not None else stg_res
    stg_key = os.path.normcase(str(stg_res))
    logical_key = os.path.normcase(str(logical_res))
    manifest_p = stg_res / "stage_manifest.json"
    preserved_base: Dict[str, Dict[str, Any]] = dict(
        _PRESERVED_STAGE_BASELINES.pop(stg_key, None)
        or _PRESERVED_STAGE_BASELINES.pop(logical_key, None)
        or {}
    )
    merged_prot_srcs: List[str] = []
    seen_prot_ci: set[str] = set()

    def _add_prot_src(raw_ps: Any) -> None:
        if raw_ps is None:
            return
        s_ps = str(raw_ps).strip()
        if not s_ps:
            return
        abs_ps = str(Path(s_ps).resolve())
        k_ci = os.path.normcase(abs_ps)
        if k_ci not in seen_prot_ci:
            seen_prot_ci.add(k_ci)
            merged_prot_srcs.append(abs_ps)

    for p_in in protected_source_paths:
        _add_prot_src(p_in)

    existing_items: Dict[str, Dict[str, Any]] = {}
    prev_passed = True
    if isinstance(prior_state, dict):
        for rk, rv in (prior_state.get("initial_target_baselines") or {}).items():
            if isinstance(rk, str) and isinstance(rv, dict) and "target_existed_at_stage" in rv:
                preserved_base.setdefault(
                    rk,
                    {
                        "target_existed_at_stage": bool(rv["target_existed_at_stage"]),
                        "target_sha256_at_stage": rv.get("target_sha256_at_stage"),
                    },
                )
        for ps_old in (prior_state.get("protected_source_paths") or []):
            _add_prot_src(ps_old)

    if manifest_p.is_file():
        try:
            old_m = json.loads(manifest_p.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ValueError(
                f"ERR_STAGE_MANIFEST_CORRUPT: Existing stage_manifest.json in '{stg_res}' is corrupt: {exc}"
            ) from exc
        if not isinstance(old_m, dict):
            raise ValueError(f"ERR_STAGE_MANIFEST_CORRUPT: Existing stage_manifest.json in '{stg_res}' is not an object.")
        prev_passed = bool(old_m.get("quality_passed", True))
        for ps_m in (old_m.get("protected_source_paths") or []):
            _add_prot_src(ps_m)
        init_map = old_m.get("initial_target_baselines")
        if isinstance(init_map, dict):
            for rk, rv in init_map.items():
                if isinstance(rk, str) and isinstance(rv, dict) and "target_existed_at_stage" in rv:
                    preserved_base.setdefault(
                        rk,
                        {
                            "target_existed_at_stage": bool(rv["target_existed_at_stage"]),
                            "target_sha256_at_stage": rv.get("target_sha256_at_stage"),
                        },
                    )
        for it in (old_m.get("deliverables") or []):
            if isinstance(it, dict) and isinstance(it.get("rel_path"), str):
                existing_items[it["rel_path"]] = it
                if "target_existed_at_stage" in it:
                    preserved_base.setdefault(
                        it["rel_path"],
                        {
                            "target_existed_at_stage": bool(it["target_existed_at_stage"]),
                            "target_sha256_at_stage": it.get("target_sha256_at_stage"),
                        },
                    )

    bid_valid = validate_safe_batch_id(batch_id)
    for rel_p in _collect_run_deliverable_relpaths(stg_res):
        if rel_p == "quality_audit.json":
            continue
        stg_fp = _resolve_confined_nonsymlink_path(stg_res, rel_p)
        tgt_fp = _resolve_confined_nonsymlink_path(tgt_res, rel_p)
        prev_rec = preserved_base.get(rel_p) or existing_items.get(rel_p)
        if isinstance(prev_rec, dict) and "target_existed_at_stage" in prev_rec:
            # Preserve initial batch drift baseline across multi-run staging into the same batch_id
            tgt_exists = bool(prev_rec["target_existed_at_stage"])
            tgt_sha_base = prev_rec.get("target_sha256_at_stage")
        else:
            tgt_exists = tgt_fp.is_file()
            tgt_sha_base = tc.sha256_file(tgt_fp) if tgt_exists else None
            preserved_base[rel_p] = {
                "target_existed_at_stage": tgt_exists,
                "target_sha256_at_stage": tgt_sha_base,
            }
        existing_items[rel_p] = {
            "rel_path": rel_p,
            "staged_sha256": tc.sha256_file(stg_fp),
            "size_bytes": int(stg_fp.stat().st_size),
            "target_existed_at_stage": tgt_exists,
            "target_sha256_at_stage": tgt_sha_base,
        }

    qa_dir = stg_res / "_qa_previews"
    prev_imgs = sorted(qa_dir.glob("*_preview.jpg")) if qa_dir.is_dir() else []
    diff_imgs = sorted(qa_dir.glob("*_diff_1to1.jpg")) if qa_dir.is_dir() else []
    prev_grid_raw = _stitch_batch_grid_jpeg(prev_imgs, stg_res / "preview_grid.jpg") if prev_imgs else None
    diff_grid_raw = _stitch_batch_grid_jpeg(diff_imgs, stg_res / "diff_grid.jpg") if diff_imgs else None
    prev_grid = str(logical_res / "preview_grid.jpg") if prev_grid_raw else None
    diff_grid = str(logical_res / "diff_grid.jpg") if diff_grid_raw else None
    diff_imgs_logical = [str(logical_res / p.relative_to(stg_res)) for p in diff_imgs]

    cur_ok = str(run_payload.get("status") or "").strip().lower() == "success"
    manifest_obj: Dict[str, Any] = {
        "schema_version": 1,
        "batch_id": bid_valid,
        "target_dir": str(tgt_res),
        "stage_dir": str(logical_res),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "quality_passed": bool(prev_passed and cur_ok),
        "deliverable_count": len(existing_items),
        "deliverables": [existing_items[k] for k in sorted(existing_items.keys())],
        "initial_target_baselines": preserved_base,
        "protected_source_paths": merged_prot_srcs,
        "preview_grid": prev_grid,
        "diff_grid": diff_grid,
        "diff_images": diff_imgs_logical,
    }
    tmp_man = stg_res / f"._sciorigin_stgman_{os.getpid()}.json"
    try:
        tmp_man.write_text(json.dumps(manifest_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_man, manifest_p)
    finally:
        if tmp_man.exists():
            try:
                tmp_man.unlink()
            except OSError:
                pass
    return {
        "staged": True,
        "batch_id": bid_valid,
        "target_dir": str(tgt_res),
        "stage_dir": str(logical_res),
        "manifest_file": str(logical_res / "stage_manifest.json"),
        "deliverable_count": len(existing_items),
        "preview_grid": prev_grid,
        "diff_grid": diff_grid,
        "deploy_hint": f'run_pipeline.py deploy "{tgt_res}" --batch-id {bid_valid}',
    }


def commit_staged_batch_workspace(
    *,
    target_out_dir: Path,
    work_stage_dir: Path,
    final_stage_dir: Path,
    batch_id: str,
    run_payload: Dict[str, Any],
    prior_state: Optional[Dict[str, Any]] = None,
    protected_source_paths: Sequence[str | Path] = (),
) -> Dict[str, Any]:
    """
    Finalize `stage_manifest.json` and contact-sheet grids INSIDE `.tx_stage_*` FIRST, then
    atomically swap the complete staged workspace into `_staging/<batch_id>/`.
    If `work_stage_dir` never reaches commit (validation/render error), `final_stage_dir` stays untouched.
    """
    work_res = assert_no_symlink_lineage(work_stage_dir, label="work_stage_dir").resolve()
    final_res = assert_no_symlink_lineage(final_stage_dir, label="stage_dir").resolve()
    _assert_tree_no_symlinks(work_res, label="work_stage_dir")

    aud_work = work_res / "quality_audit.json"
    if aud_work.is_file():
        aud_w_obj = json.loads(aud_work.read_text(encoding="utf-8"))
        if isinstance(aud_w_obj, dict):
            rewrite_sandbox_paths_in_payload(aud_w_obj, sandbox_dir=work_res, target_out_dir=final_res)
            aud_work.write_text(json.dumps(aud_w_obj, ensure_ascii=False, indent=2), encoding="utf-8")
            run_payload["quality_audit"] = aud_w_obj

    rewrite_sandbox_paths_in_payload(run_payload, sandbox_dir=work_res, target_out_dir=final_res)

    stage_info = finalize_staged_batch_run(
        target_out_dir=target_out_dir,
        stage_dir=work_res,
        logical_stage_dir=final_res,
        batch_id=batch_id,
        run_payload=run_payload,
        prior_state=prior_state,
        protected_source_paths=protected_source_paths,
    )
    _assert_tree_no_symlinks(work_res, label="work_stage_dir")

    old_swap: Optional[Path] = None
    if final_res.exists():
        _assert_tree_no_symlinks(final_res, label="stage_dir")
        old_swap = final_res.parent / f".tx_stage_old_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        os.replace(final_res, old_swap)
    try:
        os.replace(work_res, final_res)
    except BaseException:
        if old_swap is not None and old_swap.exists() and (not final_res.exists()):
            try:
                os.replace(old_swap, final_res)
            except OSError:
                pass
        raise
    if old_swap is not None and old_swap.exists():
        shutil.rmtree(old_swap, ignore_errors=True)

    if (final_res / "quality_audit.json").is_file():
        run_payload["quality_audit_file"] = str(final_res / "quality_audit.json")

    return stage_info


_REPRO_SCALAR_PATH_KEYS = frozenset(
    {
        "input_file",
        "matrix_file",
        "file_path",
        "file",
        "isotherm_file",
        "psd_file",
        "reference_image",
        "source_opju",
        "source_image",
    }
)
_REPRO_LIST_PATH_KEYS = frozenset({"files", "replicates"})
_REPRO_NESTED_DICT_KEYS = frozenset({"left_y", "right_y", "main", "inset", "sub_spec", "side_panel", "data", "spec", "table"})
_REPRO_NESTED_LIST_KEYS = frozenset(
    {"panels", "layers", "insets", "tracks", "series", "curves", "samples", "groups", "datasets", "sheets"}
)


def _is_repro_placeholder(raw: str) -> bool:
    s = raw.strip()
    return (not s) or s.startswith("<") or ("<REQUIRED" in s.upper())


def _reanchor_single_path_str(raw_path: str, src_dir: Path, dst_dir: Path) -> str:
    s = raw_path.strip()
    if _is_repro_placeholder(s):
        return raw_path
    p = Path(s)
    if p.is_absolute():
        abs_p = p.resolve()
    else:
        abs_p = Path(os.path.abspath(os.path.join(str(src_dir.resolve()), s)))
    try:
        rel_str = os.path.relpath(str(abs_p), str(dst_dir.resolve()))
        return Path(rel_str).as_posix()
    except ValueError:
        return abs_p.as_posix()


def _reanchor_repro_node_in_place(
    node: Any,
    src_dir: Path,
    dst_dir: Path,
    *,
    prefix: str = "",
) -> None:
    if not isinstance(node, dict):
        return
    for k in _REPRO_SCALAR_PATH_KEYS:
        val = node.get(k)
        if isinstance(val, str) and val.strip() and not _is_repro_placeholder(val):
            node[k] = _reanchor_single_path_str(val, src_dir, dst_dir)

    pf_val = node.get("preset_file")
    if isinstance(pf_val, str) and pf_val.strip() and not _is_repro_placeholder(pf_val):
        pf_s = pf_val.strip()
        pf_p = Path(pf_s)
        is_bare_builtin_preset = (
            (not pf_p.is_absolute())
            and ("/" not in pf_s)
            and ("\\" not in pf_s)
            and (not pf_s.startswith("."))
            and (ot.PRESET_DIR / pf_p).exists()
            and not (src_dir / pf_p).exists()
        )
        if not is_bare_builtin_preset and (
            pf_p.is_absolute() or "/" in pf_s or "\\" in pf_s or pf_s.startswith(".") or (src_dir / pf_p).exists()
        ):
            node["preset_file"] = _reanchor_single_path_str(pf_s, src_dir, dst_dir)

    if prefix == "":
        # Keep `"output_dir": "./origin_native_out"` and bare built-in style preset aliases untouched
        ps_raw = node.get("paper_style")
        if isinstance(ps_raw, str) and ps_raw.strip() and not _is_repro_placeholder(ps_raw):
            ps_s = ps_raw.strip()
            ps_p = Path(ps_s)
            if ps_p.is_absolute() or "/" in ps_s or "\\" in ps_s or ps_s.startswith(".") or (src_dir / ps_p).exists():
                node["paper_style"] = _reanchor_single_path_str(ps_s, src_dir, dst_dir)
        elif isinstance(ps_raw, dict):
            bt_key = "base_theme" if ps_raw.get("base_theme") else "style_preset"
            bt_val = ps_raw.get(bt_key)
            if isinstance(bt_val, str) and bt_val.strip() and bt_val.strip() not in ot.BUILTIN_STYLE_ALIASES:
                try:
                    bt_target, bt_builtin = ot.resolve_theme_file_source(bt_val, src_dir)
                    if not bt_builtin:
                        ps_raw[bt_key] = _reanchor_single_path_str(str(bt_target), src_dir, dst_dir)
                except Exception:
                    if "/" in bt_val or "\\" in bt_val or bt_val.strip().startswith("."):
                        ps_raw[bt_key] = _reanchor_single_path_str(bt_val, src_dir, dst_dir)

        sp_raw = node.get("style_preset")
        if isinstance(sp_raw, str) and sp_raw.strip() and sp_raw.strip() not in ot.BUILTIN_STYLE_ALIASES:
            sp_s = sp_raw.strip()
            try:
                sp_target, sp_builtin = ot.resolve_theme_file_source(sp_s, src_dir)
                if not sp_builtin:
                    node["style_preset"] = _reanchor_single_path_str(str(sp_target), src_dir, dst_dir)
            except Exception:
                if "/" in sp_s or "\\" in sp_s or sp_s.startswith("."):
                    node["style_preset"] = _reanchor_single_path_str(sp_s, src_dir, dst_dir)

        tpl_raw = node.get("template")
        if isinstance(tpl_raw, str) and tpl_raw.strip() and not _is_repro_placeholder(tpl_raw):
            node["template"] = _reanchor_single_path_str(tpl_raw, src_dir, dst_dir)
        elif isinstance(tpl_raw, dict):
            for tk in ("path", "legacy_path"):
                tv = tpl_raw.get(tk)
                if isinstance(tv, str) and tv.strip() and not _is_repro_placeholder(tv):
                    tpl_raw[tk] = _reanchor_single_path_str(tv, src_dir, dst_dir)

        thm_raw = node.get("theme")
        if isinstance(thm_raw, str) and thm_raw.strip() and not _is_repro_placeholder(thm_raw):
            node["theme"] = _reanchor_single_path_str(thm_raw, src_dir, dst_dir)
        elif isinstance(thm_raw, dict):
            thv = thm_raw.get("path")
            if isinstance(thv, str) and thv.strip() and not _is_repro_placeholder(thv):
                thm_raw["path"] = _reanchor_single_path_str(thv, src_dir, dst_dir)

    if prefix == "data" or prefix.endswith(".data") or ".data." in f".{prefix}." or prefix.endswith(".table"):
        src_val = node.get("source")
        if isinstance(src_val, str) and src_val.strip() and not _is_repro_placeholder(src_val):
            node["source"] = _reanchor_single_path_str(src_val, src_dir, dst_dir)
        if prefix == "data" or prefix.endswith(".data"):
            for dk_sub, dv_sub in node.items():
                if dk_sub not in _REPRO_NESTED_DICT_KEYS and dk_sub not in _REPRO_NESTED_LIST_KEYS and isinstance(dv_sub, dict):
                    _reanchor_repro_node_in_place(dv_sub, src_dir, dst_dir, prefix=f"{prefix}.{dk_sub}")

    for lk in _REPRO_LIST_PATH_KEYS:
        lv = node.get(lk)
        if isinstance(lv, list):
            node[lk] = [
                _reanchor_single_path_str(it, src_dir, dst_dir)
                if (isinstance(it, str) and it.strip() and not _is_repro_placeholder(it))
                else it
                for it in lv
            ]
    for dk in _REPRO_NESTED_DICT_KEYS:
        sub = node.get(dk)
        if isinstance(sub, dict):
            _reanchor_repro_node_in_place(sub, src_dir, dst_dir, prefix=(f"{prefix}.{dk}" if prefix else dk))
    for lst_k in _REPRO_NESTED_LIST_KEYS:
        sub_l = node.get(lst_k)
        if isinstance(sub_l, list):
            for idx, item in enumerate(sub_l):
                if isinstance(item, dict):
                    _reanchor_repro_node_in_place(
                        item, src_dir, dst_dir, prefix=(f"{prefix}.{lst_k}[{idx}]" if prefix else f"{lst_k}[{idx}]")
                    )


def reanchor_repro_config_bytes(src_path: Path, *, src_dir: Path, dst_dir: Path) -> bytes:
    """
    Re-anchor relative input/style asset paths inside `*_repro_config.json` from `src_dir`
    (`_staging/<bid>` or `.tx_work_*` sandbox) to `dst_dir` (`target_dir`) before deployment.
    """
    src_res = src_dir.resolve()
    dst_res = dst_dir.resolve()
    if src_res == dst_res:
        return src_path.read_bytes()
    try:
        repro_obj = json.loads(src_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"ERR_DEPLOY_INTEGRITY: Invalid JSON in '{src_path.name}': {exc}") from exc
    if not isinstance(repro_obj, dict):
        raise ValueError(f"ERR_DEPLOY_INTEGRITY: '{src_path.name}' root must be a JSON object.")
    _reanchor_repro_node_in_place(repro_obj, src_res, dst_res)
    return (json.dumps(repro_obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


_UNDO_FAILURE_SENTINEL = "_PRESERVE_RECOVERY_ON_UNDO_FAILURE.json"


def create_delivery_sandbox_dir(target_out_dir: str | Path) -> Path:
    """Create a fresh empty private transaction sandbox `<target_out_dir>/_staging/.tx_work_<pid>_<uuid>/`."""
    tgt_abs = assert_no_symlink_lineage(target_out_dir, label="target_out_dir")
    tgt_res = tgt_abs.resolve()
    stg_root = tgt_res / "_staging"
    if stg_root.exists():
        _assert_dir_not_symlink(stg_root, label="_staging")
    stg_root.mkdir(parents=True, exist_ok=True)
    sandbox_dir = stg_root / f".tx_work_{os.getpid()}_{uuid.uuid4().hex[:10]}"
    sandbox_dir.mkdir(parents=False, exist_ok=False)
    return sandbox_dir


def rewrite_sandbox_paths_in_payload(obj: Any, *, sandbox_dir: Path, target_out_dir: Path) -> Any:
    """Recursively rewrite any `sandbox_dir` path strings (values and dict keys) in `obj` to `target_out_dir`."""
    sb_res = sandbox_dir.resolve()
    tgt_res = target_out_dir.resolve()
    sb_native = str(sb_res)
    tgt_native = str(tgt_res)
    sb_posix = sb_res.as_posix()
    tgt_posix = tgt_res.as_posix()
    sb_marker = sb_res.name
    is_win = os.name == "nt"
    pat_native = re.compile(re.escape(sb_native), re.IGNORECASE) if is_win else None
    pat_posix = re.compile(re.escape(sb_posix), re.IGNORECASE) if is_win else None

    def _rw_str(s: str) -> str:
        if sb_marker not in s and (not is_win or sb_marker.lower() not in s.lower()):
            return s
        out_s = s
        if is_win:
            assert pat_native is not None and pat_posix is not None
            if sb_native.lower() in out_s.lower():
                out_s = pat_native.sub(lambda _m: tgt_native, out_s)
            if sb_posix.lower() in out_s.lower():
                out_s = pat_posix.sub(lambda _m: tgt_posix, out_s)
        else:
            if sb_native in out_s:
                out_s = out_s.replace(sb_native, tgt_native)
            if sb_posix in out_s:
                out_s = out_s.replace(sb_posix, tgt_posix)
        return out_s

    def _walk(val: Any) -> Any:
        if isinstance(val, str):
            return _rw_str(val)
        if isinstance(val, list):
            return [_walk(it) for it in val]
        if isinstance(val, tuple):
            return tuple(_walk(it) for it in val)
        if isinstance(val, dict):
            return {(_rw_str(k) if isinstance(k, str) else k): _walk(v) for k, v in val.items()}
        return val

    res_obj = _walk(obj)
    if isinstance(obj, dict) and isinstance(res_obj, dict):
        obj.clear()
        obj.update(res_obj)
        return obj
    return res_obj


def _read_verified_untouched_owned_hashes(target_out_dir: Path) -> Dict[str, str]:
    """Load `deliverable_hashes` from `target_out_dir/quality_audit.json` whose on-disk bytes still match."""
    aud_p = target_out_dir / "quality_audit.json"
    if is_symlink_or_junction(aud_p) or not aud_p.is_file():
        return {}
    try:
        prev_aud = json.loads(aud_p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    prev_dh = prev_aud.get("deliverable_hashes") if isinstance(prev_aud, dict) else None
    if not isinstance(prev_dh, dict):
        return {}
    kept: Dict[str, str] = {}
    for rel_k, old_sha in prev_dh.items():
        if not isinstance(rel_k, str) or not isinstance(old_sha, str) or not rel_k or not old_sha:
            continue
        try:
            cand_p = _resolve_confined_nonsymlink_path(target_out_dir, rel_k)
        except ValueError:
            continue
        if cand_p.is_file():
            try:
                if tc.sha256_file(cand_p).lower() == old_sha.strip().lower():
                    kept[rel_k] = old_sha.strip().lower()
            except OSError:
                pass
    return kept


def promote_sandbox_run_to_target(
    *,
    sandbox_dir: Path,
    target_out_dir: Path,
    run_payload: Dict[str, Any],
    overwrite: bool = False,
    backup_info: Optional[Dict[str, Any]] = None,
    batch_id: Optional[str] = None,
    writeback_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Atomically verify and promote a successful sandbox execution (`sandbox_dir` -> `target_out_dir`)
    under `delivery_dir_lock(target_out_dir)`:
      - Re-anchors relative paths in `*_repro_config.json` to `target_out_dir` BEFORE computing final SHA-256.
      - For normal `run` (`not overwrite`): checks `target_out_dir/quality_audit.json` validity plus EVERY
        emitted deliverable & `_qa_previews/*` `rel_path` against `_load_owned_deliverable_hashes(target_out_dir)`.
        If ANY target collides with an unowned/modified file, aborts with `ERR_TARGET_EXISTS_PROTECTED` and
        ZERO target/source_opju mutation. On mid-loop `OSError`, rolls back already-swapped files to preserve
        all-or-nothing atomicity.
      - Executes any deferred `update_existing` `writeback` ONLY after target collision prechecks pass and
        BEFORE promoting deliverables (aborting cleanly if writeback fails).
      - For `run --overwrite`: creates `_backups/<batch_id>/` + write-ahead `in_progress` `deploy_receipt.json`
        right before file promotion, updates partial state on mid-promotion `OSError`, and finalizes `deployed`.
    """
    sb_res = assert_no_symlink_lineage(sandbox_dir, label="sandbox_dir").resolve()
    tgt_res = assert_no_symlink_lineage(target_out_dir, label="target_out_dir").resolve()
    _assert_tree_no_symlinks(sb_res, label="sandbox_dir")

    with delivery_dir_lock(tgt_res):
        pending_wb = run_payload.pop("_pending_writeback", None)
        deliverable_rels = [r for r in _collect_run_deliverable_relpaths(sb_res) if r != "quality_audit.json"]
        qa_preview_rels: List[str] = []
        sb_qa_dir = sb_res / "_qa_previews"
        if sb_qa_dir.is_dir():
            for p_qa in sorted(sb_qa_dir.rglob("*")):
                if p_qa.is_file():
                    qa_preview_rels.append(p_qa.relative_to(sb_res).as_posix())

        sb_aud_p = _resolve_confined_nonsymlink_path(sb_res, "quality_audit.json")
        sb_aud_obj: Dict[str, Any] = {}
        if sb_aud_p.is_file():
            loaded_sb_aud = json.loads(sb_aud_p.read_text(encoding="utf-8"))
            if isinstance(loaded_sb_aud, dict):
                sb_aud_obj = loaded_sb_aud

        prepared_repro_bytes: Dict[str, bytes] = {}
        final_shas: Dict[str, str] = {}
        for rel_p in deliverable_rels:
            sfp = _resolve_confined_nonsymlink_path(sb_res, rel_p)
            _resolve_confined_nonsymlink_path(tgt_res, rel_p)
            if rel_p.lower().endswith("_repro_config.json"):
                rb = reanchor_repro_config_bytes(sfp, src_dir=sb_res, dst_dir=tgt_res)
                prepared_repro_bytes[rel_p] = rb
                final_shas[rel_p] = hashlib.sha256(rb).hexdigest()
            else:
                final_shas[rel_p] = tc.sha256_file(sfp)

        qa_shas: Dict[str, str] = {}
        for rel_qa in qa_preview_rels:
            sqp = _resolve_confined_nonsymlink_path(sb_res, rel_qa)
            _resolve_confined_nonsymlink_path(tgt_res, rel_qa)
            qa_shas[rel_qa] = tc.sha256_file(sqp)

        aud_tgt = _resolve_confined_nonsymlink_path(tgt_res, "quality_audit.json")
        all_promote_rels = [*deliverable_rels, *qa_preview_rels]

        if not overwrite:
            protected_collisions: List[Dict[str, str]] = []
            if aud_tgt.exists():
                ok_aud_t, _ = _is_valid_sciorigin_quality_audit(aud_tgt)
                if not ok_aud_t:
                    protected_collisions.append(
                        {
                            "file": str(aud_tgt),
                            "rel_path": "quality_audit.json",
                            "sha256": tc.sha256_file(aud_tgt) if aud_tgt.is_file() else "",
                            "reason": "corrupt_or_unowned_quality_audit",
                        }
                    )
            owned_map = _load_owned_deliverable_hashes(tgt_res)
            for rel_p in all_promote_rels:
                dst_p = _resolve_confined_nonsymlink_path(tgt_res, rel_p)
                if dst_p.exists():
                    cur_sha = tc.sha256_file(dst_p)
                    rec_sha = owned_map.get(rel_p.lower())
                    if not (rec_sha and rec_sha == cur_sha.lower()):
                        protected_collisions.append(
                            {
                                "file": str(dst_p),
                                "rel_path": rel_p,
                                "sha256": cur_sha,
                                "reason": "modified_since_pipeline_run" if rec_sha else "pre_existing_unowned_file",
                            }
                        )
            if protected_collisions:
                names_str = ", ".join(it["rel_path"] for it in protected_collisions[:5])
                return {
                    "promoted": False,
                    "blocked": True,
                    "error_code": "ERR_TARGET_EXISTS_PROTECTED",
                    "protected_files": protected_collisions,
                    "detail": (
                        f"Refusing to silently overwrite {len(protected_collisions)} existing non-pipeline or GUI-edited "
                        f"deliverable(s) in '{tgt_res}': {names_str}. Pass `--stage` to render into `_staging/<batch_id>/` "
                        "with automatic 1:1 visual diff, or pass `--overwrite` to snapshot a recoverable backup before replacing."
                    ),
                }

        created_ow_bdir = False
        if overwrite and backup_info is None:
            backup_info = snapshot_pre_overwrite_backup(tgt_res, batch_id=batch_id)
            created_ow_bdir = True

        preserved_dh = _read_verified_untouched_owned_hashes(tgt_res)
        emitted_sha_map = {**final_shas, **qa_shas}
        merged_dh: Dict[str, str] = dict(preserved_dh)
        ci_dh = {str(k).replace("\\", "/").lower(): str(k) for k in merged_dh.keys()}
        for rel_p, sha_v in emitted_sha_map.items():
            k_dh = ci_dh.get(rel_p.lower(), rel_p)
            merged_dh[k_dh] = sha_v
            ci_dh[rel_p.lower()] = k_dh

        rewrite_sandbox_paths_in_payload(sb_aud_obj, sandbox_dir=sb_res, target_out_dir=tgt_res)
        sb_aud_obj["deliverable_hashes"] = merged_dh
        sb_aud_bytes = json.dumps(sb_aud_obj, ensure_ascii=False, indent=2).encode("utf-8")
        expected_aud_dep_sha = hashlib.sha256(sb_aud_bytes).hexdigest()

        for rel_rp, rp_bytes in prepared_repro_bytes.items():
            (_resolve_confined_nonsymlink_path(sb_res, rel_rp)).write_bytes(rp_bytes)

        bdir: Optional[Path] = None
        bid_ow: Optional[str] = None
        backed_by_rel: Dict[str, Dict[str, Any]] = {}
        ow_entries: List[Dict[str, Any]] = []
        if overwrite and isinstance(backup_info, dict):
            bdir = assert_no_symlink_lineage(str(backup_info["backup_dir"]), label="backup_dir").resolve()
            bid_ow = validate_safe_batch_id(str(backup_info["batch_id"]))
            backed_by_rel = {str(it["rel_path"]): it for it in (backup_info.get("backed_up_files") or [])}
            all_ow_rels = sorted(set(backed_by_rel.keys()) | set(emitted_sha_map.keys()))
            for rel_p in all_ow_rels:
                if rel_p in backed_by_rel:
                    pre_sha_v = backed_by_rel[rel_p]["pre_deploy_sha256"]
                    ow_entries.append(
                        {
                            "rel_path": rel_p,
                            "existed_before_deploy": True,
                            "pre_deploy_sha256": pre_sha_v,
                            "deployed_sha256": emitted_sha_map.get(rel_p, pre_sha_v),
                        }
                    )
                else:
                    ow_entries.append(
                        {
                            "rel_path": rel_p,
                            "existed_before_deploy": False,
                            "pre_deploy_sha256": None,
                            "deployed_sha256": emitted_sha_map[rel_p],
                        }
                    )
            # Write-ahead `in_progress` receipt update listing ALL target entries & expected audit SHA BEFORE the first `os.replace`
            rec_p_wa = bdir / "deploy_receipt.json"
            tmp_wa = bdir / f"._sciorigin_warec_{os.getpid()}.json"
            try:
                tmp_wa.write_text(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "batch_id": bid_ow,
                            "kind": "overwrite_backup",
                            "status": "in_progress",
                            "target_dir": str(tgt_res),
                            "backup_dir": str(bdir),
                            "deployed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "rolled_back": False,
                            "had_prior_quality_audit": bool(backup_info.get("had_prior_quality_audit", False)),
                            "prior_quality_audit_sha256": backup_info.get("prior_quality_audit_sha256"),
                            "audit_deployed_sha256": expected_aud_dep_sha,
                            "entries": ow_entries,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                os.replace(tmp_wa, rec_p_wa)
            finally:
                if tmp_wa.exists():
                    try:
                        tmp_wa.unlink()
                    except OSError:
                        pass

        need_tx_undo = (not overwrite) or isinstance(pending_wb, dict)
        tx_undo_dir = sb_res / "_tx_undo"
        prior_existed_rels: set[str] = set()
        had_prior_aud_file = aud_tgt.is_file()
        if need_tx_undo:
            tx_undo_dir.mkdir(parents=True, exist_ok=True)
            for rel_p in all_promote_rels:
                dst_p = _resolve_confined_nonsymlink_path(tgt_res, rel_p)
                if dst_p.is_file():
                    undo_p = tx_undo_dir / rel_p
                    undo_p.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dst_p, undo_p)
                    prior_existed_rels.add(rel_p)
            if had_prior_aud_file:
                shutil.copy2(aud_tgt, tx_undo_dir / "__prior_quality_audit.json")

        tmp_aud = tgt_res / f"._sciorigin_promaud_{os.getpid()}.json"
        tmp_aud.write_bytes(sb_aud_bytes)
        swapped_rels: List[str] = []
        created_dirs: List[Path] = []
        aud_promoted = False

        def _write_partial_ow_error_receipt(active_swapped: set[str]) -> None:
            if bdir is None or bid_ow is None or not isinstance(backup_info, dict):
                return
            partial_entries: List[Dict[str, Any]] = []
            for ent_o in ow_entries:
                rp_o = str(ent_o["rel_path"])
                ex_o = bool(ent_o["existed_before_deploy"])
                fp_o = _resolve_confined_nonsymlink_path(tgt_res, rp_o)
                actual_sha = tc.sha256_file(fp_o) if fp_o.is_file() else None
                if not ex_o and (rp_o not in active_swapped or actual_sha is None):
                    continue
                partial_entries.append(
                    {
                        "rel_path": rp_o,
                        "existed_before_deploy": ex_o,
                        "pre_deploy_sha256": ent_o.get("pre_deploy_sha256"),
                        "deployed_sha256": actual_sha,
                    }
                )
            cur_aud_sha_err = tc.sha256_file(aud_tgt) if aud_tgt.is_file() else None
            rec_p_err = bdir / "deploy_receipt.json"
            tmp_err = bdir / f"._sciorigin_errrec_{os.getpid()}.json"
            try:
                tmp_err.write_text(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "batch_id": bid_ow,
                            "kind": "overwrite_backup",
                            "status": "interrupted_or_error",
                            "target_dir": str(tgt_res),
                            "backup_dir": str(bdir),
                            "deployed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "rolled_back": False,
                            "had_prior_quality_audit": bool(backup_info.get("had_prior_quality_audit", False)),
                            "prior_quality_audit_sha256": backup_info.get("prior_quality_audit_sha256"),
                            "audit_deployed_sha256": cur_aud_sha_err,
                            "entries": partial_entries,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                os.replace(tmp_err, rec_p_err)
            except OSError:
                pass
            finally:
                if tmp_err.exists():
                    try:
                        tmp_err.unlink()
                    except OSError:
                        pass

        def _rollback_target_via_tx_undo(cause_desc: str, cause_exc: Optional[BaseException] = None) -> None:
            if tmp_aud.exists():
                try:
                    tmp_aud.unlink()
                except OSError:
                    pass
            undo_errors: List[str] = []
            for rel_rb in reversed(swapped_rels):
                dst_rb = _resolve_confined_nonsymlink_path(tgt_res, rel_rb)
                if rel_rb in prior_existed_rels:
                    undo_src = tx_undo_dir / rel_rb
                    try:
                        os.replace(undo_src, dst_rb)
                    except OSError:
                        try:
                            shutil.copy2(undo_src, dst_rb)
                        except OSError as exc_u:
                            undo_errors.append(f"restore {rel_rb}: {exc_u}")
                elif dst_rb.exists():
                    try:
                        dst_rb.unlink()
                    except OSError as exc_u:
                        undo_errors.append(f"unlink {rel_rb}: {exc_u}")
            if aud_promoted:
                undo_aud_p = tx_undo_dir / "__prior_quality_audit.json"
                if had_prior_aud_file and undo_aud_p.is_file():
                    try:
                        os.replace(undo_aud_p, aud_tgt)
                    except OSError:
                        try:
                            shutil.copy2(undo_aud_p, aud_tgt)
                        except OSError as exc_ua:
                            undo_errors.append(f"restore quality_audit.json: {exc_ua}")
                elif (not had_prior_aud_file) and aud_tgt.exists():
                    try:
                        aud_tgt.unlink()
                    except OSError as exc_ua:
                        undo_errors.append(f"unlink quality_audit.json: {exc_ua}")
            for cd in reversed(created_dirs):
                try:
                    if cd.is_dir() and not any(cd.iterdir()):
                        cd.rmdir()
                except OSError:
                    pass
            if undo_errors:
                sentinel_p = sb_res / _UNDO_FAILURE_SENTINEL
                try:
                    sentinel_p.write_text(
                        json.dumps(
                            {
                                "cause": cause_desc,
                                "target_out_dir": str(tgt_res),
                                "tx_undo_dir": str(tx_undo_dir),
                                "undo_errors": undo_errors,
                            },
                            ensure_ascii=False,
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
                except OSError:
                    pass
                if overwrite:
                    _write_partial_ow_error_receipt(set(swapped_rels))
                err_rt = RuntimeError(
                    f"ERR_PROMOTION_ROLLBACK_FAILED: {cause_desc}; automatic rollback encountered "
                    f"{len(undo_errors)} error(s) ({'; '.join(undo_errors)}). Recovery backup preserved at '{tx_undo_dir}'."
                )
                if cause_exc is not None:
                    raise err_rt from cause_exc
                raise err_rt

        # 1. Promote `target_out_dir` deliverables + `quality_audit.json` FIRST
        try:
            for rel_p in all_promote_rels:
                src_p = _resolve_confined_nonsymlink_path(sb_res, rel_p)
                dst_p = _resolve_confined_nonsymlink_path(tgt_res, rel_p)
                cur_par = dst_p.parent
                missing_pars: List[Path] = []
                while cur_par != tgt_res and not cur_par.exists():
                    missing_pars.append(cur_par)
                    cur_par = cur_par.parent
                for mp in reversed(missing_pars):
                    mp.mkdir(parents=False, exist_ok=True)
                    created_dirs.append(mp)
                os.replace(src_p, dst_p)
                swapped_rels.append(rel_p)
            os.replace(tmp_aud, aud_tgt)
            aud_promoted = True
        except BaseException as prom_exc:
            if tmp_aud.exists():
                try:
                    tmp_aud.unlink()
                except OSError:
                    pass
            if not overwrite:
                _rollback_target_via_tx_undo(f"Target deliverable promotion failed ({prom_exc})", prom_exc)
            else:
                _write_partial_ow_error_receipt(set(swapped_rels))
            raise

        # 2. Execute deferred `update_existing` `writeback` LAST; roll back `target_out_dir` via `_tx_undo` if writeback fails
        if isinstance(pending_wb, dict):
            eff_wb_fn = writeback_fn or execute_safe_opju_writeback
            raw_wb_work = Path(pending_wb["working_opju"]).resolve()
            try:
                wb_work_rel = raw_wb_work.relative_to(sb_res)
                promoted_wb_work_p = _resolve_confined_nonsymlink_path(tgt_res, wb_work_rel.as_posix())
            except ValueError:
                promoted_wb_work_p = raw_wb_work
            try:
                wb_res = eff_wb_fn(
                    pending_wb["source_opju"],
                    promoted_wb_work_p,
                    expected_sha256=pending_wb.get("expected_sha256"),
                    preflight_sha256=pending_wb["preflight_sha256"],
                    audit=pending_wb["audit"],
                    allow_clipped_writeback=bool(pending_wb.get("allow_clipped_writeback", False)),
                    allow_fixed_row_window_writeback=bool(pending_wb.get("allow_fixed_row_window_writeback", False)),
                )
            except BaseException as wb_exc:
                _rollback_target_via_tx_undo(f"Deferred writeback raised exception ({wb_exc})", wb_exc)
                if created_ow_bdir and bdir is not None and bdir.exists():
                    shutil.rmtree(bdir, ignore_errors=True)
                    try:
                        if bdir.parent.is_dir() and not any(bdir.parent.iterdir()):
                            bdir.parent.rmdir()
                    except OSError:
                        pass
                raise

            run_payload["writeback"] = wb_res
            if not wb_res.get("performed"):
                wb_code = str(wb_res.get("error_code") or "ERR_WRITEBACK_AUDIT_FAILED")
                wb_detail = str(wb_res.get("detail") or "Writeback failed during commit.")
                _rollback_target_via_tx_undo(f"Deferred writeback refused ({wb_code}: {wb_detail})")
                if created_ow_bdir and bdir is not None and bdir.exists():
                    shutil.rmtree(bdir, ignore_errors=True)
                    try:
                        if bdir.parent.is_dir() and not any(bdir.parent.iterdir()):
                            bdir.parent.rmdir()
                    except OSError:
                        pass
                err_wb = {"level": wb_code, "code": wb_code, "region": "Writeback", "detail": wb_detail}
                run_payload["status"] = "error"
                run_payload["error_code"] = wb_code
                run_payload["native_verified"] = False
                run_payload["opju"] = None
                try:
                    run_payload["source_unchanged"] = (
                        tc.sha256_file(Path(pending_wb["source_opju"])) == str(pending_wb["preflight_sha256"])
                    )
                except OSError:
                    run_payload["source_unchanged"] = False
                if isinstance(sb_aud_obj.get("findings"), list):
                    sb_aud_obj["findings"].append(err_wb)
                    sb_aud_obj["finding_count"] = len(sb_aud_obj["findings"])
                    sb_aud_obj["passed_semantic_audit"] = False
                sb_aud_obj["deliverable_hashes"] = dict(preserved_dh)
                rewrite_sandbox_paths_in_payload(run_payload, sandbox_dir=sb_res, target_out_dir=tgt_res)
                run_payload["quality_audit"] = sb_aud_obj
                run_payload["quality_audit_file"] = str(aud_tgt) if aud_tgt.is_file() else None
                return {
                    "promoted": False,
                    "blocked": False,
                    "writeback_failed": True,
                    "error_code": wb_code,
                }
            run_payload["source_unchanged"] = False

        aud_dep_sha = tc.sha256_file(aud_tgt)
        rewrite_sandbox_paths_in_payload(run_payload, sandbox_dir=sb_res, target_out_dir=tgt_res)
        run_payload["quality_audit"] = sb_aud_obj
        run_payload["quality_audit_file"] = str(aud_tgt)

        ow_receipt_info: Optional[Dict[str, Any]] = None
        if overwrite and bdir is not None and bid_ow is not None and isinstance(backup_info, dict):
            rec_p_fin = bdir / "deploy_receipt.json"
            tmp_fin = bdir / f"._sciorigin_finrec_{os.getpid()}.json"
            try:
                tmp_fin.write_text(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "batch_id": bid_ow,
                            "kind": "overwrite_backup",
                            "status": "deployed",
                            "target_dir": str(tgt_res),
                            "backup_dir": str(bdir),
                            "deployed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "rolled_back": False,
                            "had_prior_quality_audit": bool(backup_info.get("had_prior_quality_audit", False)),
                            "prior_quality_audit_sha256": backup_info.get("prior_quality_audit_sha256"),
                            "audit_deployed_sha256": aud_dep_sha,
                            "entries": ow_entries,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                os.replace(tmp_fin, rec_p_fin)
            finally:
                if tmp_fin.exists():
                    try:
                        tmp_fin.unlink()
                    except OSError:
                        pass
            ow_receipt_info = {
                "batch_id": bid_ow,
                "backup_dir": str(bdir),
                "receipt_file": str(rec_p_fin),
                "rollback_hint": f'run_pipeline.py rollback "{tgt_res}" --batch-id {bid_ow}',
            }

        return {
            "promoted": True,
            "blocked": False,
            "promoted_files": deliverable_rels,
            "overwrite_receipt": ow_receipt_info,
        }


def sync_non_success_sandbox_audit_to_target(
    *,
    sandbox_dir: Path,
    target_out_dir: Path,
    run_payload: Dict[str, Any],
    overwrite: bool = False,
) -> None:
    """
    On non-success (`preflight_only` or `error`) sandbox runs, NEVER promote partial deliverables and
    NEVER overwrite an existing `target_out_dir/quality_audit.json` on failed runs (even under `--overwrite`,
    since no backup receipt was committed). Only writes `quality_audit.json` into `target_out_dir` when no
    `quality_audit.json` exists yet (or on non-overwrite `preflight_only` over a valid SciOrigin audit ledger).
    """
    sb_res = assert_no_symlink_lineage(sandbox_dir, label="sandbox_dir").resolve()
    tgt_res = assert_no_symlink_lineage(target_out_dir, label="target_out_dir").resolve()
    with delivery_dir_lock(tgt_res):
        preserved_dh = _read_verified_untouched_owned_hashes(tgt_res)
        rewrite_sandbox_paths_in_payload(run_payload, sandbox_dir=sb_res, target_out_dir=tgt_res)
        sb_aud_p = sb_res / "quality_audit.json"
        aud_tgt = _resolve_confined_nonsymlink_path(tgt_res, "quality_audit.json")
        st_low = str(run_payload.get("status") or "").strip().lower()
        can_write_aud = False
        if sb_aud_p.is_file():
            if not aud_tgt.exists():
                can_write_aud = True
            elif st_low == "preflight_only" and (not overwrite) and _is_valid_sciorigin_quality_audit(aud_tgt)[0]:
                can_write_aud = True
        if sb_aud_p.is_file():
            try:
                sb_aud_obj = json.loads(sb_aud_p.read_text(encoding="utf-8"))
                if isinstance(sb_aud_obj, dict):
                    rewrite_sandbox_paths_in_payload(sb_aud_obj, sandbox_dir=sb_res, target_out_dir=tgt_res)
                    sb_aud_obj["deliverable_hashes"] = preserved_dh
                    run_payload["quality_audit"] = sb_aud_obj
                    if can_write_aud:
                        tmp_aud = tgt_res / f"._sciorigin_erraud_{os.getpid()}.json"
                        try:
                            tmp_aud.write_text(json.dumps(sb_aud_obj, ensure_ascii=False, indent=2), encoding="utf-8")
                            os.replace(tmp_aud, aud_tgt)
                        finally:
                            if tmp_aud.exists():
                                try:
                                    tmp_aud.unlink()
                                except OSError:
                                    pass
                        run_payload["quality_audit_file"] = str(aud_tgt)
                    else:
                        run_payload["quality_audit_file"] = None
            except Exception:
                pass


def _iter_active_tree_files(root_dir: Path) -> List[Tuple[str, Path]]:
    """List all regular non-symlink/non-junction files under `root_dir`, excluding `_staging/`, `_backups/`, `__pycache__/`, lock, and temp `.*` files."""
    assert_no_symlink_lineage(root_dir, label="target_dir")
    if not root_dir.is_dir():
        return []
    found: List[Tuple[str, Path]] = []

    def _walk(cur_d: Path) -> None:
        for entry in sorted(cur_d.iterdir()):
            rel = entry.relative_to(root_dir)
            if rel.parts[0].lower() in _RESERVED_LEDGER_DIRS:
                continue
            if entry.name == _DELIVERY_LOCK_FILENAME or entry.name.startswith(("._sciorigin_", "_sciorigin_")):
                continue
            if is_symlink_or_junction(entry):
                raise ValueError(f"ERR_SYMLINK_REJECTED: Symlink or junction inside target directory is forbidden: {entry}")
            if entry.is_dir():
                _walk(entry)
            elif entry.is_file():
                found.append((rel.as_posix(), entry))

    _walk(root_dir)
    return found


def snapshot_pre_overwrite_backup(
    target_out_dir: str | Path,
    protected_files: Sequence[Dict[str, str]] = (),
    *,
    batch_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Full write-ahead directory backup before `run --overwrite`:
      - Rejects reusing an existing backup `batch_id` so earlier backups can NEVER be overwritten.
      - Snapshots EVERY regular file in `target_out_dir` (including sibling `.tif`/`.pdf`, `原始数据/**`,
        and `quality_audit.json` hash ledger) so `rollback` never leaves torn v1/v2 deliverables.
      - Immediately writes an initial recoverable `deploy_receipt.json` (`status: 'in_progress'`) before
        `run` mutates anything, so even a hard-killed (`SIGKILL`) or crashed run rolls back cleanly.
    """
    import json as _json

    _ = protected_files
    tgt_abs = assert_no_symlink_lineage(target_out_dir, label="target_out_dir")
    tgt_res = tgt_abs.resolve()
    bid = (
        _generate_batch_id(batch_id)
        if batch_id is not None
        else f"ow_{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}_{uuid.uuid4().hex[:6]}"
    )
    with delivery_dir_lock(tgt_res):
        bk_root = tgt_res / "_backups"
        if bk_root.exists():
            _assert_dir_not_symlink(bk_root, label="_backups")
        bdir = bk_root / bid
        if bdir.exists():
            raise ValueError(
                f"ERR_BATCH_ALREADY_EXISTS: Backup batch '{bid}' already exists at '{bdir}'; specify a new `--batch-id` so prior backups are preserved."
            )
        files_dir = bdir / "files"
        files_dir.mkdir(parents=True, exist_ok=False)

        pre_existing_snapshot: Dict[str, str] = {}
        backed_up: List[Dict[str, Any]] = []
        initial_entries: List[Dict[str, Any]] = []
        had_prior_audit = False
        prior_audit_sha: Optional[str] = None

        for rel_p, src_p in _iter_active_tree_files(tgt_res):
            dst_p = _resolve_confined_nonsymlink_path(files_dir, rel_p)
            dst_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_p, dst_p)
            sha_v = tc.sha256_file(dst_p)
            pre_existing_snapshot[rel_p] = sha_v
            if rel_p == "quality_audit.json":
                had_prior_audit = True
                prior_audit_sha = sha_v
                continue
            backed_up.append(
                {
                    "rel_path": rel_p,
                    "existed_before_deploy": True,
                    "pre_deploy_sha256": sha_v,
                }
            )
            initial_entries.append(
                {
                    "rel_path": rel_p,
                    "existed_before_deploy": True,
                    "pre_deploy_sha256": sha_v,
                    "deployed_sha256": sha_v,
                }
            )

        b_manifest: Dict[str, Any] = {
            "schema_version": 1,
            "kind": "overwrite_backup",
            "batch_id": bid,
            "target_dir": str(tgt_res),
            "backup_dir": str(bdir),
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "had_prior_quality_audit": had_prior_audit,
            "prior_quality_audit_sha256": prior_audit_sha,
            "pre_existing_tree": pre_existing_snapshot,
            "backed_up_files": backed_up,
        }
        (bdir / "backup_manifest.json").write_text(_json.dumps(b_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        (bdir / "deploy_receipt.json").write_text(
            _json.dumps(
                {
                    "schema_version": 1,
                    "batch_id": bid,
                    "kind": "overwrite_backup",
                    "status": "in_progress",
                    "target_dir": str(tgt_res),
                    "backup_dir": str(bdir),
                    "deployed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "rolled_back": False,
                    "had_prior_quality_audit": had_prior_audit,
                    "prior_quality_audit_sha256": prior_audit_sha,
                    "audit_deployed_sha256": prior_audit_sha,
                    "entries": initial_entries,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return b_manifest


def finalize_overwrite_deploy_receipt(
    *,
    target_out_dir: Path,
    backup_info: Dict[str, Any],
    run_payload: Optional[Dict[str, Any]] = None,
    emitted_rels: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Finalize `deploy_receipt.json` across backed-up and explicitly emitted files (always safe in `finally`)."""
    tgt_abs = assert_no_symlink_lineage(target_out_dir, label="target_out_dir")
    tgt_res = tgt_abs.resolve()
    bdir = assert_no_symlink_lineage(str(backup_info["backup_dir"]), label="backup_dir").resolve()
    bid = validate_safe_batch_id(str(backup_info["batch_id"]))
    with delivery_dir_lock(tgt_res):
        backed_by_rel = {str(it["rel_path"]): it for it in (backup_info.get("backed_up_files") or [])}
        cur_files_map = {rel_p: fp for rel_p, fp in _iter_active_tree_files(tgt_res)}

        aud_cur_p = cur_files_map.pop("quality_audit.json", None)
        aud_dep_sha = tc.sha256_file(aud_cur_p) if (aud_cur_p is not None and aud_cur_p.is_file()) else None

        if emitted_rels is not None:
            tracked_new_rels = {str(r) for r in emitted_rels if str(r) != "quality_audit.json"}
        else:
            tracked_new_rels = set(cur_files_map.keys())
        all_rels = sorted(set(backed_by_rel.keys()) | tracked_new_rels)
        entries: List[Dict[str, Any]] = []
        for rel_p in all_rels:
            cur_fp = cur_files_map.get(rel_p)
            cur_sha = tc.sha256_file(cur_fp) if (cur_fp is not None and cur_fp.is_file()) else None
            if rel_p in backed_by_rel:
                entries.append(
                    {
                        "rel_path": rel_p,
                        "existed_before_deploy": True,
                        "pre_deploy_sha256": backed_by_rel[rel_p]["pre_deploy_sha256"],
                        "deployed_sha256": cur_sha,
                    }
                )
            else:
                if cur_sha is None:
                    continue
                entries.append(
                    {
                        "rel_path": rel_p,
                        "existed_before_deploy": False,
                        "pre_deploy_sha256": None,
                        "deployed_sha256": cur_sha,
                    }
                )

        run_ok = isinstance(run_payload, dict) and str(run_payload.get("status") or "").strip().lower() == "success"
        receipt = {
            "schema_version": 1,
            "batch_id": bid,
            "kind": "overwrite_backup",
            "status": "deployed" if run_ok else "interrupted_or_error",
            "target_dir": str(tgt_res),
            "backup_dir": str(bdir),
            "deployed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "rolled_back": False,
            "had_prior_quality_audit": bool(backup_info.get("had_prior_quality_audit", False)),
            "prior_quality_audit_sha256": backup_info.get("prior_quality_audit_sha256"),
            "audit_deployed_sha256": aud_dep_sha,
            "entries": entries,
        }
        rec_p = bdir / "deploy_receipt.json"
        tmp_rec = bdir / f"._sciorigin_rec_{os.getpid()}.json"
        try:
            tmp_rec.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_rec, rec_p)
        finally:
            if tmp_rec.exists():
                try:
                    tmp_rec.unlink()
                except OSError:
                    pass
    return {
        "batch_id": bid,
        "backup_dir": str(bdir),
        "receipt_file": str(rec_p),
        "rollback_hint": f'run_pipeline.py rollback "{tgt_res}" --batch-id {bid}',
    }


def _resolve_batch_subdir(
    target_or_sub: str | Path,
    container_name: str,
    marker_filename: str,
    batch_id: Optional[str] = None,
) -> Tuple[Path, Path]:
    """
    Resolve confined `<target_dir>/<container_name>/<batch_id>` and MANDATORY `expected_target_dir`,
    rejecting symlinks/junctions, out-of-tree manifests, and path traversal in `batch_id`.
    """
    p_abs = assert_no_symlink_lineage(target_or_sub, label="target_path")
    p = p_abs.resolve()

    if p.is_file() and p.name == marker_filename:
        bdir_cand = p.parent
        if bdir_cand.parent.name != container_name:
            raise ValueError(
                f"ERR_PATH_TRAVERSAL: Manifest '{p}' must reside inside '<target_dir>/{container_name}/<batch_id>/', got '{bdir_cand}'."
            )
        validate_safe_batch_id(bdir_cand.name)
        if batch_id is not None:
            bid_req = validate_safe_batch_id(batch_id)
            if bdir_cand.name != bid_req:
                raise ValueError(f"ERR_INVALID_BATCH_ID: Requested batch_id {bid_req!r} != marker directory {bdir_cand.name!r}.")
        expected_tgt = bdir_cand.parent.parent.resolve()
        return bdir_cand, expected_tgt

    if p.is_dir() and (p / marker_filename).is_file():
        if p.parent.name != container_name:
            raise ValueError(
                f"ERR_PATH_TRAVERSAL: Batch directory '{p}' must reside inside '<target_dir>/{container_name}/<batch_id>/'."
            )
        validate_safe_batch_id(p.name)
        if batch_id is not None:
            bid_req = validate_safe_batch_id(batch_id)
            if p.name != bid_req:
                raise ValueError(f"ERR_INVALID_BATCH_ID: Requested batch_id {bid_req!r} != batch directory {p.name!r}.")
        expected_tgt = p.parent.parent.resolve()
        return p, expected_tgt

    if p.is_dir() and p.name == container_name:
        cont = p
        expected_tgt = p.parent.resolve()
    else:
        cont = p / container_name
        expected_tgt = p.resolve()

    _assert_dir_not_symlink(cont, label=container_name)
    if not cont.is_dir():
        raise FileNotFoundError(
            f"ERR_BATCH_NOT_FOUND: No '{container_name}' ledger directory found under '{p}'."
        )
    if batch_id is not None:
        bid_req = validate_safe_batch_id(batch_id)
        cand = cont / bid_req
        _assert_dir_not_symlink(cand, label="batch_dir")
        try:
            cand.resolve().relative_to(cont.resolve())
        except ValueError as exc:
            raise ValueError(f"ERR_PATH_TRAVERSAL: Batch '{bid_req}' escapes '{cont}'.") from exc
        if not (cand / marker_filename).is_file():
            raise FileNotFoundError(
                f"ERR_BATCH_NOT_FOUND: Batch {bid_req!r} missing '{marker_filename}' under '{cont}'."
            )
        return cand, expected_tgt

    batches = sorted(
        d for d in cont.iterdir()
        if (not is_symlink_or_junction(d)) and d.is_dir() and (d / marker_filename).is_file()
    )
    if not batches:
        raise FileNotFoundError(f"ERR_BATCH_NOT_FOUND: No valid batch with '{marker_filename}' found in '{cont}'.")
    if len(batches) > 1:
        ids = [d.name for d in batches]
        raise ValueError(
            f"ERR_BATCH_AMBIGUOUS: Multiple batches exist in '{cont}' ({ids}); specify `--batch-id <id>` explicitly."
        )
    validate_safe_batch_id(batches[0].name)
    return batches[0], expected_tgt


def _resolve_expected_target_for_batch_lock(
    target_or_sub: str | Path,
    container_name: str,
    marker_filename: str,
) -> Path:
    """Locate `expected_target_dir` without TOCTOU manifest parsing so `delivery_dir_lock` wraps full batch resolution."""
    p_abs = assert_no_symlink_lineage(target_or_sub, label="target_path")
    p = p_abs.resolve()
    if p.is_file() and p.name == marker_filename:
        bdir_cand = p.parent
        if bdir_cand.parent.name != container_name:
            raise ValueError(
                f"ERR_PATH_TRAVERSAL: Manifest '{p}' must reside inside '<target_dir>/{container_name}/<batch_id>/', got '{bdir_cand}'."
            )
        validate_safe_batch_id(bdir_cand.name)
        return bdir_cand.parent.parent.resolve()
    if p.is_dir() and (p / marker_filename).is_file():
        if p.parent.name != container_name:
            raise ValueError(
                f"ERR_PATH_TRAVERSAL: Batch directory '{p}' must reside inside '<target_dir>/{container_name}/<batch_id>/'."
            )
        validate_safe_batch_id(p.name)
        return p.parent.parent.resolve()
    if p.is_dir() and p.name == container_name:
        return p.parent.resolve()
    cont = p / container_name
    _assert_dir_not_symlink(cont, label=container_name)
    if not cont.is_dir():
        raise FileNotFoundError(f"ERR_BATCH_NOT_FOUND: No '{container_name}' ledger directory found under '{p}'.")
    return p.resolve()


def deploy_staged_batch(
    target_or_stage_dir: str | Path,
    *,
    batch_id: Optional[str] = None,
    allow_failed_audit: bool = False,
) -> Dict[str, Any]:
    """
    Atomically promote a staged batch (`_staging/<batch_id>/stage_manifest.json`) into `target_dir`
    strictly inside `delivery_dir_lock(target_dir)`:
      1. Acquires `delivery_dir_lock(expected_tgt)` BEFORE parsing `stage_manifest.json` (zero TOCTOU),
         confining `batch_id`, `target_dir`, every `rel_path`, `protected_source_paths` (`ERR_SOURCE_ALIAS`),
         `quality_passed`, staged SHA-256, and zero target drift.
      2. Writes a fresh pre-deploy backup (`_backups/<batch_id>/files/`) + write-ahead `deploy_receipt.json`
         (`status: 'in_progress'`) BEFORE the first `os.replace`, updating partial state on mid-promotion `OSError`.
      3. Atomically promotes staged files, updates `quality_audit.json["deliverable_hashes"]`,
         and finalizes `deploy_receipt.json` (`status: 'deployed'`).
    """
    import json as _json

    lock_tgt = _resolve_expected_target_for_batch_lock(target_or_stage_dir, "_staging", "stage_manifest.json")
    with delivery_dir_lock(lock_tgt):
        stg_dir, expected_tgt = _resolve_batch_subdir(target_or_stage_dir, "_staging", "stage_manifest.json", batch_id=batch_id)
        _assert_tree_no_symlinks(stg_dir, label="stage_dir")
        try:
            manifest = _json.loads((stg_dir / "stage_manifest.json").read_text(encoding="utf-8"))
        except Exception as exc_sm:
            raise ValueError(
                f"ERR_STAGE_MANIFEST_CORRUPT: Failed to parse stage_manifest.json in '{stg_dir}': {exc_sm}"
            ) from exc_sm
        if not isinstance(manifest, dict):
            raise ValueError(f"ERR_STAGE_MANIFEST_CORRUPT: stage_manifest.json in '{stg_dir}' must be a JSON object.")
        bid = validate_safe_batch_id(str(manifest["batch_id"]))
        if bid != stg_dir.name:
            raise ValueError(f"ERR_INVALID_BATCH_ID: Manifest batch_id {bid!r} != stage folder {stg_dir.name!r}.")
        tgt_abs = assert_no_symlink_lineage(str(manifest["target_dir"]), label="manifest.target_dir")
        tgt_dir = tgt_abs.resolve()
        if tgt_dir != expected_tgt:
            raise ValueError(
                f"ERR_PATH_TRAVERSAL: Manifest target_dir '{tgt_dir}' does not match confined parent '{expected_tgt}'."
            )
        items = list(manifest.get("deliverables") or [])
        if not items:
            raise ValueError(f"ERR_DEPLOY_EMPTY: Stage manifest in '{stg_dir}' lists 0 deliverables.")
        if (not bool(manifest.get("quality_passed", False))) and (not allow_failed_audit):
            raise ValueError(
                f"ERR_DEPLOY_AUDIT_FAILED: Staged batch '{bid}' did not pass quality audit; inspect preview/audit "
                "or pass `--allow-failed-audit` to force deployment."
            )

        protected_srcs = [
            Path(str(ps)).resolve()
            for ps in (manifest.get("protected_source_paths") or [])
            if isinstance(ps, str) and str(ps).strip()
        ]

        # 1. Verify confinement, non-symlink paths, protected source immutability, staged integrity, target drift, AND audit JSON parseability BEFORE mutating disk
        prepared_repro_bytes: Dict[str, bytes] = {}
        final_deployed_shas: Dict[str, str] = {}
        for it in items:
            rel_p = str(it["rel_path"])
            sfp = _resolve_confined_nonsymlink_path(stg_dir, rel_p)
            tfp = _resolve_confined_nonsymlink_path(tgt_dir, rel_p)
            if protected_srcs:
                cand_check_list = [tfp.resolve()]
                if tfp.suffix.lower() in (".opju", ".opj"):
                    cand_check_list.extend([tfp.resolve().with_suffix(".opju"), tfp.resolve().with_suffix(".opj")])
                for cand_tfp in cand_check_list:
                    aliased_src = path_aliases_any(cand_tfp, protected_srcs)
                    if aliased_src is not None:
                        raise ValueError(
                            f"ERR_SOURCE_ALIAS: Refusing to deploy staged deliverable '{tfp}' onto protected source asset '{aliased_src}'."
                        )
            if not sfp.is_file():
                raise FileNotFoundError(f"ERR_DEPLOY_INTEGRITY: Staged deliverable missing: {sfp}")
            cur_s_sha = tc.sha256_file(sfp)
            if cur_s_sha != str(it["staged_sha256"]):
                raise ValueError(
                    f"ERR_DEPLOY_INTEGRITY: Staged deliverable '{rel_p}' SHA-256 drifted "
                    f"(expected {it['staged_sha256']}, got {cur_s_sha})."
                )
            if bool(it.get("target_existed_at_stage")):
                if not tfp.is_file():
                    raise ValueError(
                        f"ERR_DEPLOY_TARGET_DRIFT: Target file '{tfp}' was deleted after staging; "
                        "re-stage against the current target directory before deploying."
                    )
                if it.get("target_sha256_at_stage") and tc.sha256_file(tfp) != str(it["target_sha256_at_stage"]):
                    raise ValueError(
                        f"ERR_DEPLOY_TARGET_DRIFT: Target file '{tfp}' was modified after staging; "
                        "re-stage against the updated target before deploying."
                    )
            elif tfp.is_file():
                raise ValueError(
                    f"ERR_DEPLOY_TARGET_DRIFT: Target file '{tfp}' appeared after staging; "
                    "re-stage against the updated target before deploying."
                )
            if rel_p.lower().endswith("_repro_config.json"):
                rb = reanchor_repro_config_bytes(sfp, src_dir=stg_dir, dst_dir=tgt_dir)
                prepared_repro_bytes[rel_p] = rb
                final_deployed_shas[rel_p] = hashlib.sha256(rb).hexdigest()
            else:
                final_deployed_shas[rel_p] = str(it["staged_sha256"])

        aud_tgt = _resolve_confined_nonsymlink_path(tgt_dir, "quality_audit.json")
        had_prior_audit = aud_tgt.is_file()
        old_aud_parsed: Optional[Dict[str, Any]] = None
        if had_prior_audit:
            try:
                old_aud_cand = _json.loads(aud_tgt.read_text(encoding="utf-8"))
                if not isinstance(old_aud_cand, dict) or not isinstance(old_aud_cand.get("deliverable_hashes"), dict):
                    raise ValueError("target quality_audit.json is not a valid SciOrigin ledger object")
                old_aud_parsed = old_aud_cand
            except Exception as exc_ta:
                raise ValueError(
                    f"ERR_DEPLOY_LEDGER_CORRUPT: Existing target quality_audit.json in '{tgt_dir}' is corrupt: {exc_ta}"
                ) from exc_ta

        aud_stg = _resolve_confined_nonsymlink_path(stg_dir, "quality_audit.json")
        base_aud_obj: Dict[str, Any] = {}
        if aud_stg.is_file():
            try:
                loaded_stg_aud = _json.loads(aud_stg.read_text(encoding="utf-8"))
                if not isinstance(loaded_stg_aud, dict):
                    raise ValueError("staged quality_audit.json root is not a JSON object")
                base_aud_obj = loaded_stg_aud
            except Exception as exc_sa:
                raise ValueError(
                    f"ERR_DEPLOY_INTEGRITY: Staged quality_audit.json in '{stg_dir}' is corrupt: {exc_sa}"
                ) from exc_sa
            rewrite_sandbox_paths_in_payload(base_aud_obj, sandbox_dir=stg_dir, target_out_dir=tgt_dir)

        # 2. Write-ahead pre-deploy backup + write-ahead `deploy_receipt.json` (`in_progress`) BEFORE promotion
        bk_root = tgt_dir / "_backups"
        if bk_root.exists():
            _assert_dir_not_symlink(bk_root, label="_backups")
        bdir = bk_root / bid
        if bdir.exists():
            raise ValueError(
                f"ERR_BATCH_ALREADY_EXISTS: Backup batch '{bid}' already exists at '{bdir}'; stage with a fresh `--batch-id`."
            )
        bfiles = bdir / "files"
        bfiles.mkdir(parents=True, exist_ok=False)

        prior_audit_sha: Optional[str] = None
        if had_prior_audit:
            aud_bk = _resolve_confined_nonsymlink_path(bfiles, "quality_audit.json")
            shutil.copy2(aud_tgt, aud_bk)
            prior_audit_sha = tc.sha256_file(aud_bk)

        receipt_entries: List[Dict[str, Any]] = []
        for it in items:
            rel_p = str(it["rel_path"])
            dst_p = _resolve_confined_nonsymlink_path(tgt_dir, rel_p)
            if dst_p.is_file():
                bk_p = _resolve_confined_nonsymlink_path(bfiles, rel_p)
                bk_p.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst_p, bk_p)
                pre_sha: Optional[str] = tc.sha256_file(bk_p)
                existed = True
            else:
                pre_sha = None
                existed = False
            receipt_entries.append(
                {
                    "rel_path": rel_p,
                    "existed_before_deploy": existed,
                    "pre_deploy_sha256": pre_sha,
                    "deployed_sha256": final_deployed_shas[rel_p],
                }
            )

        merged_dh: Dict[str, str] = {}
        if old_aud_parsed is not None and isinstance(old_aud_parsed.get("deliverable_hashes"), dict):
            merged_dh.update({str(k): str(v) for k, v in old_aud_parsed["deliverable_hashes"].items()})
        ci_dh = {str(k).replace("\\", "/").lower(): str(k) for k in merged_dh.keys()}
        for ent in receipt_entries:
            rp_s = str(ent["rel_path"])
            k_dh = ci_dh.get(rp_s.lower(), rp_s)
            merged_dh[k_dh] = str(ent["deployed_sha256"])
            ci_dh[rp_s.lower()] = k_dh
        base_aud_obj["deliverable_hashes"] = merged_dh
        new_aud_bytes = _json.dumps(base_aud_obj, ensure_ascii=False, indent=2).encode("utf-8")
        expected_aud_dep_sha = hashlib.sha256(new_aud_bytes).hexdigest()

        (bdir / "backup_manifest.json").write_text(
            _json.dumps(
                {
                    "schema_version": 1,
                    "kind": "staged_deploy_backup",
                    "batch_id": bid,
                    "target_dir": str(tgt_dir),
                    "stage_dir": str(stg_dir),
                    "backup_dir": str(bdir),
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "had_prior_quality_audit": had_prior_audit,
                    "prior_quality_audit_sha256": prior_audit_sha,
                    "entries": receipt_entries,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        rec_p = bdir / "deploy_receipt.json"
        rec_p.write_text(
            _json.dumps(
                {
                    "schema_version": 1,
                    "batch_id": bid,
                    "kind": "staged_deploy",
                    "status": "in_progress",
                    "target_dir": str(tgt_dir),
                    "stage_dir": str(stg_dir),
                    "backup_dir": str(bdir),
                    "deployed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "rolled_back": False,
                    "had_prior_quality_audit": had_prior_audit,
                    "prior_quality_audit_sha256": prior_audit_sha,
                    "audit_deployed_sha256": expected_aud_dep_sha,
                    "entries": receipt_entries,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        # 3. Atomic promotion into target_dir + atomic `quality_audit.json` update
        promoted: List[str] = []
        tmp_aud_dep = tgt_dir / f"._sciorigin_depaud_{os.getpid()}.json"
        try:
            for it in items:
                rel_p = str(it["rel_path"])
                src_p = _resolve_confined_nonsymlink_path(stg_dir, rel_p)
                dst_p = _resolve_confined_nonsymlink_path(tgt_dir, rel_p)
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                tmp_dst = dst_p.parent / f"._sciorigin_dep_{os.getpid()}_{dst_p.name}"
                try:
                    if rel_p in prepared_repro_bytes:
                        tmp_dst.write_bytes(prepared_repro_bytes[rel_p])
                    else:
                        shutil.copy2(src_p, tmp_dst)
                    os.replace(tmp_dst, dst_p)
                    promoted.append(rel_p)
                finally:
                    if tmp_dst.exists():
                        try:
                            tmp_dst.unlink()
                        except OSError:
                            pass

            tmp_aud_dep.write_bytes(new_aud_bytes)
            os.replace(tmp_aud_dep, aud_tgt)
        except BaseException:
            if tmp_aud_dep.exists():
                try:
                    tmp_aud_dep.unlink()
                except OSError:
                    pass
            cur_aud_err = tc.sha256_file(aud_tgt) if aud_tgt.is_file() else None
            promoted_set = set(promoted)
            partial_dep_entries: List[Dict[str, Any]] = []
            for ent_d in receipt_entries:
                rp_d = str(ent_d["rel_path"])
                ex_d = bool(ent_d["existed_before_deploy"])
                fp_d = _resolve_confined_nonsymlink_path(tgt_dir, rp_d)
                actual_dep_sha = tc.sha256_file(fp_d) if fp_d.is_file() else None
                if not ex_d and (rp_d not in promoted_set or actual_dep_sha is None):
                    continue
                partial_dep_entries.append(
                    {
                        "rel_path": rp_d,
                        "existed_before_deploy": ex_d,
                        "pre_deploy_sha256": ent_d.get("pre_deploy_sha256"),
                        "deployed_sha256": actual_dep_sha,
                    }
                )
            tmp_err_dep = bdir / f"._sciorigin_deperr_{os.getpid()}.json"
            try:
                tmp_err_dep.write_text(
                    _json.dumps(
                        {
                            "schema_version": 1,
                            "batch_id": bid,
                            "kind": "staged_deploy",
                            "status": "interrupted_or_error",
                            "target_dir": str(tgt_dir),
                            "stage_dir": str(stg_dir),
                            "backup_dir": str(bdir),
                            "deployed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "rolled_back": False,
                            "had_prior_quality_audit": had_prior_audit,
                            "prior_quality_audit_sha256": prior_audit_sha,
                            "audit_deployed_sha256": cur_aud_err,
                            "entries": partial_dep_entries,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                os.replace(tmp_err_dep, rec_p)
            except OSError:
                pass
            finally:
                if tmp_err_dep.exists():
                    try:
                        tmp_err_dep.unlink()
                    except OSError:
                        pass
            raise

        aud_dep_sha = tc.sha256_file(aud_tgt)

        tmp_rec_dep = bdir / f"._sciorigin_deprec_{os.getpid()}.json"
        try:
            tmp_rec_dep.write_text(
                _json.dumps(
                    {
                        "schema_version": 1,
                        "batch_id": bid,
                        "kind": "staged_deploy",
                        "status": "deployed",
                        "target_dir": str(tgt_dir),
                        "stage_dir": str(stg_dir),
                        "backup_dir": str(bdir),
                        "deployed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "rolled_back": False,
                        "had_prior_quality_audit": had_prior_audit,
                        "prior_quality_audit_sha256": prior_audit_sha,
                        "audit_deployed_sha256": aud_dep_sha,
                        "entries": receipt_entries,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.replace(tmp_rec_dep, rec_p)
        finally:
            if tmp_rec_dep.exists():
                try:
                    tmp_rec_dep.unlink()
                except OSError:
                    pass

    return {
        "status": "success",
        "action": "deploy",
        "batch_id": bid,
        "target_dir": str(tgt_dir),
        "backup_dir": str(bdir),
        "receipt_file": str(rec_p),
        "promoted_count": len(promoted),
        "promoted_files": promoted,
    }


def rollback_deployed_batch(
    target_or_backup_dir: str | Path,
    *,
    batch_id: Optional[str] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """
    Losslessly roll back a deployed, interrupted, or `--overwrite` batch under `delivery_dir_lock`:
      - Confines `batch_id`, `target_dir` (must match enclosing `<target_dir>/_backups/<batch_id>`),
        and every `rel_path` (rejecting traversal & symlinks/junctions).
      - Protects post-deploy manual GUI edits (`ERR_ROLLBACK_POST_DEPLOY_MODIFIED`) while allowing clean
        recovery of interrupted (`status != 'deployed'`) `deploy` or hard-killed `run --overwrite` batches.
      - Pre-validates and prepares `quality_audit.json` restoration BEFORE mutating disk (never swallowing
        ledger errors), restores pre-existing files, and quarantines newly created files.
    """
    import json as _json

    lock_tgt_rb = _resolve_expected_target_for_batch_lock(target_or_backup_dir, "_backups", "deploy_receipt.json")
    with delivery_dir_lock(lock_tgt_rb):
        bdir, expected_tgt = _resolve_batch_subdir(target_or_backup_dir, "_backups", "deploy_receipt.json", batch_id=batch_id)
        _assert_tree_no_symlinks(bdir, label="backup_dir")
        rec_p = bdir / "deploy_receipt.json"
        receipt = _json.loads(rec_p.read_text(encoding="utf-8"))
        bid = validate_safe_batch_id(str(receipt["batch_id"]))
        if bid != bdir.name:
            raise ValueError(f"ERR_INVALID_BATCH_ID: Receipt batch_id {bid!r} != backup folder {bdir.name!r}.")
        tgt_abs = assert_no_symlink_lineage(str(receipt["target_dir"]), label="receipt.target_dir")
        tgt_dir = tgt_abs.resolve()
        if tgt_dir != expected_tgt:
            raise ValueError(
                f"ERR_PATH_TRAVERSAL: Receipt target_dir '{tgt_dir}' does not match confined parent '{expected_tgt}'."
            )
        if bool(receipt.get("rolled_back", False)) and not force:
            raise ValueError(f"ERR_ALREADY_ROLLED_BACK: Batch '{bid}' was already rolled back.")

        entries = [dict(e) for e in (receipt.get("entries") or []) if isinstance(e, dict)]
        bfiles = bdir / "files"
        if bfiles.exists():
            _assert_dir_not_symlink(bfiles, label="backup_files_dir")

        # 1. Pre-flight check: confinement, retry-idempotent post-deploy GUI edit protection, backup integrity, AND audit ledger parseability
        modified_post_deploy: List[str] = []
        for ent in entries:
            rel_p = str(ent["rel_path"])
            if rel_p == "quality_audit.json":
                continue
            cur_p = _resolve_confined_nonsymlink_path(tgt_dir, rel_p)
            existed_before = bool(ent.get("existed_before_deploy"))
            raw_dep = ent.get("deployed_sha256")
            raw_pre = ent.get("pre_deploy_sha256")
            dep_sha = raw_dep.strip().lower() if isinstance(raw_dep, str) and raw_dep.strip() else None
            pre_sha = raw_pre.strip().lower() if isinstance(raw_pre, str) and raw_pre.strip() else None

            if (not existed_before) and (dep_sha is None or ent.get("promoted") is False):
                continue

            if cur_p.is_file():
                cur_sha = tc.sha256_file(cur_p).lower()
                has_known_sha = (dep_sha is not None) or (existed_before and pre_sha is not None)
                is_unmodified = (dep_sha is not None and cur_sha == dep_sha) or (
                    existed_before and pre_sha is not None and cur_sha == pre_sha
                )
                if has_known_sha and not is_unmodified:
                    modified_post_deploy.append(rel_p)

            if existed_before:
                bk_p = _resolve_confined_nonsymlink_path(bfiles, rel_p)
                if not bk_p.is_file():
                    raise FileNotFoundError(f"ERR_ROLLBACK_BACKUP_MISSING: Backup file missing: {bk_p}")
                if pre_sha and tc.sha256_file(bk_p).lower() != pre_sha:
                    raise ValueError(f"ERR_ROLLBACK_BACKUP_CORRUPT: Backup SHA-256 mismatch for '{bk_p}'.")

        if modified_post_deploy and not force:
            raise ValueError(
                f"ERR_ROLLBACK_POST_DEPLOY_MODIFIED: Refusing to overwrite {len(modified_post_deploy)} file(s) "
                f"modified after deployment ({', '.join(modified_post_deploy[:5])}); pass `--force` only if you "
                "intend to discard those post-deploy manual edits."
            )

        # Pre-validate backed-up `quality_audit.json` SHA-256 integrity (raw bytes — never require JSON syntax on raw user backup)
        aud_tgt = _resolve_confined_nonsymlink_path(tgt_dir, "quality_audit.json")
        had_prior_aud = bool(receipt.get("had_prior_quality_audit", False))
        aud_bk = _resolve_confined_nonsymlink_path(bfiles, "quality_audit.json") if bfiles.is_dir() else (bfiles / "quality_audit.json")
        prior_aud_sha_exp = receipt.get("prior_quality_audit_sha256")
        if had_prior_aud:
            if not aud_bk.is_file():
                raise FileNotFoundError(f"ERR_ROLLBACK_BACKUP_MISSING: Prior quality_audit.json backup missing: {aud_bk}")
            if prior_aud_sha_exp and tc.sha256_file(aud_bk) != str(prior_aud_sha_exp):
                raise ValueError(f"ERR_ROLLBACK_BACKUP_CORRUPT: Backup quality_audit.json SHA-256 mismatch: {aud_bk}")

        aud_dep_sha = receipt.get("audit_deployed_sha256")
        cur_tgt_aud_sha = tc.sha256_file(aud_tgt) if aud_tgt.is_file() else None
        cur_aud_matches_deploy = (
            bool(force)
            or (
                cur_tgt_aud_sha is not None
                and isinstance(aud_dep_sha, str)
                and bool(aud_dep_sha)
                and cur_tgt_aud_sha == aud_dep_sha
            )
            or (
                had_prior_aud
                and cur_tgt_aud_sha is not None
                and isinstance(prior_aud_sha_exp, str)
                and bool(prior_aud_sha_exp)
                and cur_tgt_aud_sha == prior_aud_sha_exp
            )
            or ((not had_prior_aud) and cur_tgt_aud_sha is None)
        )
        merged_audit_bytes: Optional[bytes] = None
        audit_action = "none"
        if cur_aud_matches_deploy and had_prior_aud:
            audit_action = "restore_backup"
        elif cur_aud_matches_deploy and (not had_prior_aud):
            audit_action = "quarantine" if aud_tgt.is_file() else "none"
        else:
            if aud_tgt.is_file():
                try:
                    cur_a = _json.loads(aud_tgt.read_text(encoding="utf-8"))
                    if not isinstance(cur_a, dict) or not isinstance(cur_a.get("deliverable_hashes"), dict):
                        raise ValueError("quality_audit.json is not a valid SciOrigin ledger object")
                except Exception as exc_aud:
                    raise ValueError(
                        f"ERR_ROLLBACK_LEDGER_CORRUPT: Failed to parse quality_audit.json during rollback: {exc_aud}"
                    ) from exc_aud
            raise ValueError(
                f"ERR_ROLLBACK_POST_DEPLOY_MODIFIED: Refusing to roll back batch '{bid}' because target "
                "quality_audit.json was modified after deployment; pass `--force` only if you intend to "
                "override post-deploy changes."
            )

        # 2. Execute atomic restore & quarantine ONLY tracked newly added files (`existed_before_deploy == False`)
        quarantine_dir = bdir / "rolled_back_new"
        restored: List[str] = []
        quarantined_new: List[str] = []
        for ent in entries:
            rel_p = str(ent["rel_path"])
            if rel_p == "quality_audit.json":
                continue
            cur_p = _resolve_confined_nonsymlink_path(tgt_dir, rel_p)
            if bool(ent.get("existed_before_deploy")):
                bk_p = _resolve_confined_nonsymlink_path(bfiles, rel_p)
                cur_p.parent.mkdir(parents=True, exist_ok=True)
                tmp_r = cur_p.parent / f"._sciorigin_rb_{os.getpid()}_{cur_p.name}"
                try:
                    shutil.copy2(bk_p, tmp_r)
                    os.replace(tmp_r, cur_p)
                    restored.append(rel_p)
                finally:
                    if tmp_r.exists():
                        try:
                            tmp_r.unlink()
                        except OSError:
                            pass
            elif cur_p.is_file():
                raw_dep_q = ent.get("deployed_sha256")
                dep_sha_q = raw_dep_q.strip().lower() if isinstance(raw_dep_q, str) and raw_dep_q.strip() else None
                if dep_sha_q is None or ent.get("promoted") is False:
                    continue
                if (not force) and tc.sha256_file(cur_p).lower() != dep_sha_q:
                    raise ValueError(
                        f"ERR_ROLLBACK_POST_DEPLOY_MODIFIED: Refusing to quarantine '{rel_p}' modified after deployment."
                    )
                q_dst = _resolve_confined_nonsymlink_path(quarantine_dir, rel_p)
                q_dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(cur_p, q_dst)
                quarantined_new.append(rel_p)

        # 3. Execute pre-validated `quality_audit.json` restoration / synchronization
        if audit_action == "restore_backup":
            tmp_aud = tgt_dir / f"._sciorigin_rbaud_{os.getpid()}.json"
            try:
                shutil.copy2(aud_bk, tmp_aud)
                os.replace(tmp_aud, aud_tgt)
            finally:
                if tmp_aud.exists():
                    try:
                        tmp_aud.unlink()
                    except OSError:
                        pass
        elif audit_action == "quarantine" and aud_tgt.is_file():
            q_aud = _resolve_confined_nonsymlink_path(quarantine_dir, "quality_audit.json")
            q_aud.parent.mkdir(parents=True, exist_ok=True)
            os.replace(aud_tgt, q_aud)
        elif audit_action == "write_merged" and merged_audit_bytes is not None:
            tmp_aud = tgt_dir / f"._sciorigin_rbaud_{os.getpid()}.json"
            try:
                tmp_aud.write_bytes(merged_audit_bytes)
                os.replace(tmp_aud, aud_tgt)
            finally:
                if tmp_aud.exists():
                    try:
                        tmp_aud.unlink()
                    except OSError:
                        pass

        receipt["rolled_back"] = True
        receipt["status"] = "rolled_back"
        receipt["rolled_back_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        tmp_rec_rb = bdir / f"._sciorigin_rbrec_{os.getpid()}.json"
        try:
            tmp_rec_rb.write_text(_json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_rec_rb, rec_p)
        finally:
            if tmp_rec_rb.exists():
                try:
                    tmp_rec_rb.unlink()
                except OSError:
                    pass

    return {
        "status": "success",
        "action": "rollback",
        "batch_id": bid,
        "target_dir": str(tgt_dir),
        "restored_count": len(restored),
        "restored_files": restored,
        "quarantined_new_count": len(quarantined_new),
        "quarantined_new_files": quarantined_new,
    }


def _audit_tiff_files_offline(tif_paths: Sequence[Path], root_ref: Path) -> Tuple[int, List[Dict[str, Any]]]:
    """Verify `.tif`/`.tiff` publication deliverables meet `300+ DPI + 24-bit RGB + LZW`."""
    import io as _io
    from PIL import Image

    ok_cnt = 0
    issues: List[Dict[str, Any]] = []
    for tp in tif_paths:
        try:
            rel_s = tp.resolve().relative_to(root_ref.resolve()).as_posix()
        except ValueError:
            rel_s = tp.name
        try:
            with Image.open(_io.BytesIO(tp.read_bytes())) as im:
                dpi = im.info.get("dpi", (0.0, 0.0))
                dx, dy = float(dpi[0] or 0.0), float(dpi[1] or 0.0)
                comp = str(im.info.get("compression", "")).lower()
                if im.mode != "RGB" or dx < 298.0 or dy < 298.0 or "lzw" not in comp:
                    issues.append(
                        {
                            "file": rel_s,
                            "mode": im.mode,
                            "dpi": [round(dx, 1), round(dy, 1)],
                            "compression": comp,
                        }
                    )
                else:
                    ok_cnt += 1
        except Exception as exc:
            issues.append({"file": rel_s, "error": str(exc)})
    return ok_cnt, issues


def audit_opju_project_or_dir(
    target_path: str | Path,
    *,
    session_fn: Optional[Callable[[], Any]] = None,
    skip_origin: bool = False,
    strict: bool = False,
) -> Dict[str, Any]:
    """
    Read-only native health & pre-redraw triage auditor for a single `.opju`/`.opj` or a figure directory tree:
      - Detects legacy fake-overlay workbooks (`_Typography_Overlay`/`Anchors`/`ColorBar64`),
        non-live `Legend` objects (missing `\\l(`), drifted 2D `attach=0` axis titles (via
        `layout_solver.axis_data_to_frac`), and scripted fake labels (`hm_*`/`CustLeg`/`cl_*`).
      - Distinguishes legitimate embedded micrographs (layers with real `DataPlots` or 3D/vector art)
        from pasted curve images (`0` `DataPlots`), and flags 3D OpenGL (`layer.is3D == 1`) or
        custom-drawn vector art (`Line*`/`Circ*`/`CalloutLine*`) so valuable manual projects are NEVER
        blindly downgraded by generic 2D redraws.
      - Emits per-project `triage_action`: `'native_clean' | 'manual_preserve' | 'surgical_update' | 'safe_redraw'`.
    """
    tgt = Path(target_path).resolve()
    if not tgt.exists():
        raise FileNotFoundError(f"ERR_FILE_NOT_FOUND: Audit target does not exist: {tgt}")

    def _is_active_path(p: Path, base: Path) -> bool:
        try:
            rel_parts = p.relative_to(base).parts
        except ValueError:
            rel_parts = p.parts
        return not any(pt.lower() in _AUDIT_EXCLUDE_DIR_NAMES for pt in rel_parts)

    if tgt.is_file():
        if tgt.suffix.lower() not in (".opju", ".opj"):
            raise ValueError(f"ERR_CONFIG_VALIDATION: audit-opju file target must be .opju or .opj, got {tgt.name!r}")
        opjus = [tgt]
        sib_tifs = sorted(p for p in tgt.parent.glob("*.tif*") if p.is_file())
        root_ref = tgt.parent
    else:
        opjus = sorted(
            p for p in tgt.rglob("*")
            if p.is_file() and p.suffix.lower() in (".opju", ".opj") and _is_active_path(p, tgt)
        )
        sib_tifs = sorted(
            p for p in tgt.rglob("*")
            if p.is_file() and p.suffix.lower() in (".tif", ".tiff") and _is_active_path(p, tgt)
        )
        root_ref = tgt

    tif_ok, tif_issues = _audit_tiff_files_offline(sib_tifs, root_ref)
    all_tif_clean = len(tif_issues) == 0

    if skip_origin or not opjus:
        st_off = "error" if (strict and not all_tif_clean) else "success"
        return {
            "status": st_off,
            "execution_mode": "offline_preview" if skip_origin else "origin_native",
            "target": str(tgt),
            "all_tif_clean": all_tif_clean,
            "all_clean": bool(all_tif_clean and (not opjus)),
            "opju_total": len(opjus),
            "opju_audited": 0,
            "opju_native_clean": 0,
            "triage_counts": {},
            "projects": [],
            "tif_total": len(sib_tifs),
            "tif_pass": tif_ok,
            "tif_issues": tif_issues,
            "note": "Origin COM project audit skipped (--skip-origin)." if (skip_origin and opjus) else None,
        }

    if session_fn is None:
        raise RuntimeError("ERR_ORIGIN_SESSION_REQUIRED: audit_opju_project_or_dir requires session_fn when skip_origin=False.")

    projects_rep: List[Dict[str, Any]] = []
    triage_counts: Dict[str, int] = {
        "native_clean": 0,
        "manual_preserve": 0,
        "surgical_update": 0,
        "safe_redraw": 0,
        "open_error": 0,
    }
    clean_cnt = 0

    with session_fn() as op:
        for opj_p in opjus:
            try:
                rel_opj = opj_p.resolve().relative_to(root_ref.resolve()).as_posix()
            except ValueError:
                rel_opj = opj_p.name

            if not _has_valid_origin_project_magic(opj_p, min_size_bytes=64):
                triage_counts["open_error"] = triage_counts.get("open_error", 0) + 1
                projects_rep.append(
                    {
                        "file": rel_opj,
                        "graph_count": 0,
                        "dataplot_count": 0,
                        "has_3d_layer": False,
                        "has_custom_vector_art": False,
                        "has_embedded_micrograph_inset": False,
                        "issues": ["opju_open_failed"],
                        "triage_action": "open_error",
                    }
                )
                continue

            with tempfile.TemporaryDirectory(prefix="sciorigin_aud_") as tmp_d:
                cp_p = Path(tmp_d) / opj_p.name
                shutil.copy2(opj_p, cp_p)
                op.new()
                try:
                    ok_open = bool(op.open(str(cp_p), readonly=True, asksave=False))
                except TypeError as exc_te:
                    if "asksave" in str(exc_te):
                        try:
                            ok_open = bool(op.open(str(cp_p), readonly=True))
                        except Exception:
                            ok_open = False
                    else:
                        ok_open = False
                except Exception:
                    ok_open = False

                if not ok_open:
                    triage_counts["open_error"] = triage_counts.get("open_error", 0) + 1
                    projects_rep.append(
                        {
                            "file": rel_opj,
                            "graph_count": 0,
                            "dataplot_count": 0,
                            "has_3d_layer": False,
                            "has_custom_vector_art": False,
                            "has_embedded_micrograph_inset": False,
                            "issues": ["opju_open_failed"],
                            "triage_action": "open_error",
                        }
                    )
                    continue

                fake_books: List[str] = []
                for wb in op.pages("w"):
                    for nm in (wb.name, getattr(wb, "lname", "") or ""):
                        if _FORBIDDEN_OVERLAY_BOOK_RE.search(str(nm)):
                            fake_books.append(str(nm))
                            break

                graphs = list(op.pages("g"))
                issues: List[str] = [f"legacy_overlay_book:{b}" for b in fake_books]
                if not graphs:
                    issues.append("no_graph_page")

                has_3d_any = False
                has_custom_vec_any = False
                has_embedded_photo_with_data = False
                has_pasted_curve_image_only = False
                total_dataplots = 0

                for gp in graphs:
                    for l_idx in range(len(gp)):
                        gl = gp[l_idx]
                        activate_layer(op, gp, l_idx + 1)
                        is3d_v = oc.lt_float_safe(op, "layer.is3D")
                        is_3d = bool(is3d_v is not None and math.isfinite(is3d_v) and int(round(is3d_v)) == 1)
                        if is_3d:
                            has_3d_any = True

                        n_dp = 0
                        try:
                            n_dp = int(gl.obj.DataPlots.Count)
                        except Exception:
                            try:
                                n_dp = len(gl.plot_list())
                            except Exception:
                                n_dp = 0
                        total_dataplots += n_dp

                        xf = oc.lt_float_safe(op, "layer.x.from")
                        xt = oc.lt_float_safe(op, "layer.x.to")
                        yf = oc.lt_float_safe(op, "layer.y.from")
                        yt = oc.lt_float_safe(op, "layer.y.to")
                        xtype = oc.lt_float_safe(op, "layer.x.type")
                        ytype = oc.lt_float_safe(op, "layer.y.type")
                        xlog = bool(xtype is not None and math.isfinite(xtype) and int(round(xtype)) == 2)
                        ylog = bool(ytype is not None and math.isfinite(ytype) and int(round(ytype)) == 2)
                        is_2d_cart_aud = (not is_3d) and oc.is_2d_cartesian_layer(op, gp.name, l_idx)
                        valid_2d_scale = (
                            is_2d_cart_aud
                            and ls.has_valid_axis_span(xf, xt, is_log=xlog)
                            and ls.has_valid_axis_span(yf, yt, is_log=ylog)
                        )

                        for go in list(gl.obj.GraphObjects):
                            gnm = str(getattr(go, "Name", "") or "").strip()
                            if not gnm or gnm.startswith("_"):
                                continue
                            if _NONNATIVE_SCRIPT_OBJ_RE.search(gnm):
                                issues.append(f"non_native_label:{gp.name}/L{l_idx + 1}/{gnm}")
                                continue
                            if _CUSTOM_VECTOR_OBJ_RE.search(gnm):
                                has_custom_vec_any = True
                            if _EMBEDDED_IMAGE_OBJ_RE.search(gnm):
                                if n_dp == 0 and (not is_3d):
                                    has_pasted_curve_image_only = True
                                    issues.append(f"pasted_image_without_dataplot:{gp.name}/L{l_idx + 1}/{gnm}")
                                else:
                                    has_embedded_photo_with_data = True
                                    issues.append(f"clipboard_or_embedded_image:{gp.name}/L{l_idx + 1}/{gnm}")
                                continue

                            sh = oc.lt_float_safe(op, f"{gnm}.show")
                            if sh is None or not math.isfinite(sh) or int(round(sh)) == 0:
                                continue
                            if gnm.lower() == "legend":
                                txt = str(getattr(go, "Text", "") or "")
                                if "\\l(" not in txt:
                                    issues.append(f"non_live_legend:{gp.name}/L{l_idx + 1}")
                            elif valid_2d_scale and gnm in ("XB", "YL", "YR", "XT"):
                                att = oc.lt_float_safe(op, f"{gnm}.attach")
                                att_i = int(round(att)) if (att is not None and math.isfinite(att)) else 0
                                if att_i == 0:
                                    vx = oc.lt_float_safe(op, f"{gnm}.x")
                                    vy = oc.lt_float_safe(op, f"{gnm}.y")
                                    if vx is not None and vy is not None and math.isfinite(vx) and math.isfinite(vy):
                                        fx = ls.axis_data_to_frac(float(vx), float(xf), float(xt), is_log=xlog)
                                        fy = ls.axis_data_to_frac(float(vy), float(yf), float(yt), is_log=ylog)
                                        if not (-1.2 <= fx <= 2.2 and -1.2 <= fy <= 2.2):
                                            issues.append(
                                                f"drifted_axis_title:{gp.name}/L{l_idx + 1}/{gnm}=({fx:.2f},{fy:.2f})"
                                            )

                if not issues:
                    clean_cnt += 1
                    triage = "manual_preserve" if (has_3d_any or has_custom_vec_any or has_embedded_photo_with_data) else "native_clean"
                elif has_3d_any or has_custom_vec_any or has_embedded_photo_with_data:
                    triage = "surgical_update"
                elif fake_books or has_pasted_curve_image_only or total_dataplots == 0:
                    triage = "safe_redraw"
                else:
                    triage = "surgical_update"

                triage_counts[triage] = triage_counts.get(triage, 0) + 1
                projects_rep.append(
                    {
                        "file": rel_opj,
                        "graph_count": len(graphs),
                        "dataplot_count": total_dataplots,
                        "has_3d_layer": has_3d_any,
                        "has_custom_vector_art": has_custom_vec_any,
                        "has_embedded_micrograph_inset": has_embedded_photo_with_data,
                        "issues": issues,
                        "triage_action": triage,
                    }
                )

    all_clean = bool(all_tif_clean and (clean_cnt == len(projects_rep)))
    return {
        "status": "error" if (strict and not all_clean) else "success",
        "execution_mode": "origin_native",
        "target": str(tgt),
        "all_tif_clean": all_tif_clean,
        "all_clean": all_clean,
        "opju_total": len(opjus),
        "opju_audited": len(projects_rep),
        "opju_native_clean": clean_cnt,
        "triage_counts": triage_counts,
        "projects": projects_rep,
        "tif_total": len(sib_tifs),
        "tif_pass": tif_ok,
        "tif_issues": tif_issues,
    }


# ---------------------------------------------------------------------------
# Edit Workspace: crash-safe revision ledger, plans & request receipts
# ---------------------------------------------------------------------------
# A workspace is a self-contained directory that owns immutable `.opju` revision snapshots:
#   workspace.json                      atomic current-revision pointer + revision ledger
#   revisions/<rev>/project.opju        frozen project bytes (hash-locked in workspace.json)
#   revisions/<rev>/manifest.json       inspection inventory, refs, digests, preview hashes
#   revisions/<rev>/previews/*.jpg|png  per-graph thumbnails for before/after review
#   staging/<stage_key>/                in-progress candidates (never treated as committed)
#   plans/<plan_id>.json                inspected edit plans bound to one base revision
#   requests/_rq_<hash>.json            idempotency receipts for apply/undo (legacy `<request_id>.json` read-compatible)
# The original user project is only ever read once (copied into `r0`); nothing here mutates it.

EDIT_WS_SCHEMA_VERSION = 1
_EDIT_WS_PROJECT_NAME = "project.opju"
_EDIT_WS_REV_RE = re.compile(r"^r[0-9]{1,6}$")
_EDIT_WS_REQ_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_EDIT_WS_PLAN_RE = re.compile(r"^pl-[0-9a-f]{16}$")
_EDIT_WS_STAGE_RE = re.compile(r"^r[0-9]{1,6}(?:___[0-9a-f]{16}(?:_t[1-9][0-9]{0,2})?)?$")


def edit_ws_stage_key(
    rev_id: str,
    request_id: Optional[str] = None,
    *,
    attempt: Optional[int] = None,
) -> str:
    """Collision-free, Windows-safe, per-attempt immutable staging key."""
    rev = edit_ws_validate_revision_id(rev_id)
    if not request_id:
        return rev
    rid = edit_ws_validate_request_id(request_id)
    h = hashlib.sha256(rid.encode("utf-8")).hexdigest()[:16]
    if attempt is not None:
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1 or attempt > 999:
            raise ValueError(f"ERR_INVALID_STAGE: attempt must be an int in 1..999, got {attempt!r}.")
        return f"{rev}___{h}_t{attempt}"
    return f"{rev}___{h}"


def edit_ws_request_filename(request_id: str) -> str:
    """Collision-free, case-preserving, Windows-safe receipt filename (leading `_` is disjoint from legacy `<rid>.json`)."""
    rid = edit_ws_validate_request_id(request_id)
    return f"_rq_{hashlib.sha256(rid.encode('utf-8')).hexdigest()[:16]}.json"


def edit_ws_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def edit_ws_validate_revision_id(raw_rev: Any) -> str:
    if not isinstance(raw_rev, str) or not _EDIT_WS_REV_RE.fullmatch(raw_rev.strip()):
        raise ValueError(f"ERR_INVALID_REVISION: Revision id must look like 'r0'..'r999999', got {raw_rev!r}.")
    return raw_rev.strip()


def edit_ws_validate_request_id(raw_req: Any) -> str:
    if not isinstance(raw_req, str) or not _EDIT_WS_REQ_RE.fullmatch(raw_req.strip()):
        raise ValueError(
            f"ERR_INVALID_REQUEST_ID: request_id must be 1..64 chars of [A-Za-z0-9._-], got {raw_req!r}."
        )
    return raw_req.strip()


def edit_ws_validate_workspace_id(raw_ws: Any) -> str:
    if not isinstance(raw_ws, str) or not _EDIT_WS_REQ_RE.fullmatch(raw_ws.strip()) or raw_ws.strip().endswith("."):
        raise ValueError(
            f"ERR_INVALID_WORKSPACE: workspace_id must be 1..64 chars of [A-Za-z0-9._-] without trailing '.', got {raw_ws!r}."
        )
    return raw_ws.strip()


def edit_ws_validate_plan_id(raw_plan: Any) -> str:
    if not isinstance(raw_plan, str) or not _EDIT_WS_PLAN_RE.fullmatch(raw_plan.strip()):
        raise ValueError(f"ERR_INVALID_PLAN: plan_id must look like 'pl-<16 hex>', got {raw_plan!r}.")
    return raw_plan.strip()


def edit_ws_paths(ws_dir: str | Path) -> Dict[str, Path]:
    base = Path(ws_dir).resolve()
    return {
        "root": base,
        "workspace_json": base / "workspace.json",
        "revisions": base / "revisions",
        "staging": base / "staging",
        "plans": base / "plans",
        "requests": base / "requests",
        "pending_commits": base / "pending_commits",
    }


def edit_ws_atomic_write_json(path: str | Path, payload: Any) -> str:
    """Write JSON via temp file + `os.replace` so readers never observe a half-written ledger."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, p)
    return tc.sha256_file(p)


def edit_ws_read_json(path: str | Path, *, label: str = "JSON") -> Dict[str, Any]:
    p = Path(path)
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"ERR_WORKSPACE_MISSING: {label} not found: {p}") from exc
    except (OSError, ValueError) as exc:
        raise ValueError(f"ERR_WORKSPACE_CORRUPT: Unable to read {label} '{p}': {exc}") from exc
    if not isinstance(obj, dict):
        raise ValueError(f"ERR_WORKSPACE_CORRUPT: {label} '{p}' must contain a JSON object.")
    return obj


def edit_ws_member_path(ws_root: str | Path, rel: str) -> Path:
    """Resolve a workspace-relative path, rejecting traversal, drive prefixes, and symlink components."""
    root = Path(ws_root).resolve()
    if not isinstance(rel, str) or not rel.strip():
        raise ValueError("ERR_PATH_TRAVERSAL: Workspace-relative path must be a non-empty string.")
    r = rel.replace("\\", "/").strip()
    if ":" in r or r.startswith("/") or any(seg in ("", ".", "..") for seg in r.split("/")):
        raise ValueError(f"ERR_PATH_TRAVERSAL: Invalid workspace-relative path {rel!r}.")
    cur = root
    for seg in r.split("/"):
        cur = cur / seg
        if is_symlink_or_junction(cur):
            raise ValueError(f"ERR_SYMLINK_REJECTED: Symlink or junction in workspace path: {cur}")
    try:
        cur.resolve().relative_to(root)
    except ValueError as exc:
        raise ValueError(f"ERR_PATH_TRAVERSAL: Path '{rel}' escapes workspace '{root}'.") from exc
    return cur


@contextlib.contextmanager
def edit_ws_lock(ws_dir: str | Path, *, timeout_sec: float = 5.0) -> Iterator[Path]:
    """Exclusive OS-kernel lock on a workspace root; raises `ERR_WORKSPACE_BUSY` instead of hanging forever."""
    root = assert_no_symlink_lineage(ws_dir, label="edit_workspace")
    if not (root / "workspace.json").is_file():
        raise FileNotFoundError(f"ERR_WORKSPACE_MISSING: No workspace.json under '{root}'.")
    try:
        with delivery_dir_lock(root, timeout_sec=timeout_sec) as locked_root:
            yield locked_root
    except RuntimeError as exc:
        if "ERR_DELIVERY_LOCKED" in str(exc):
            raise RuntimeError(f"ERR_WORKSPACE_BUSY: Workspace '{root}' is busy with another operation.") from exc
        raise


def edit_ws_create(
    ws_dir: str | Path,
    source_project: str | Path,
    *,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Create an empty (un-inspected) workspace ledger pointing at `source_project` (read-only use)."""
    src = assert_no_symlink_lineage(source_project, label="source_project")
    if not src.is_file():
        raise FileNotFoundError(f"ERR_SOURCE_NOT_FOUND: Origin project not found: {src}")
    if src.suffix.lower() not in (".opju", ".opj"):
        raise ValueError(f"ERR_SOURCE_NOT_FOUND: Expected .opju or .opj project, got '{src.suffix}' for '{src}'.")
    root = assert_no_symlink_lineage(ws_dir, label="edit_workspace")
    root.mkdir(parents=True, exist_ok=True)
    with delivery_dir_lock(root, timeout_sec=5.0):
        paths = edit_ws_paths(root)
        ws_id = edit_ws_validate_workspace_id(workspace_id if workspace_id is not None else root.name)
        if paths["workspace_json"].exists():
            return edit_ws_load(root, verify_files=False)
        for key in ("revisions", "staging", "plans", "requests", "pending_commits"):
            paths[key].mkdir(parents=True, exist_ok=True)
        ws = {
            "schema_version": EDIT_WS_SCHEMA_VERSION,
            "workspace_id": ws_id,
            "workspace_uuid": uuid.uuid4().hex,
            "source": {
                "path": str(src),
                "sha256": tc.sha256_file(src),
                "size": int(src.stat().st_size),
            },
            "created_at": edit_ws_now_iso(),
            "updated_at": edit_ws_now_iso(),
            "current_revision": None,
            "next_revision": 0,
            "revisions": {},
        }
        edit_ws_atomic_write_json(paths["workspace_json"], ws)
        return ws


def edit_ws_verify_preview_files(
    ws_root: str | Path,
    rev_id: str,
    previews: Dict[str, Any],
) -> None:
    """Verify every recorded preview image for `rev_id` exists, stays inside the workspace, and matches its SHA-256."""
    edit_ws_validate_revision_id(rev_id)
    root = Path(ws_root).resolve()
    for gname, pv in (previews or {}).items():
        if not isinstance(pv, dict):
            continue
        rel = pv.get("preview_rel")
        if not rel:
            continue
        ws_rel = str(rel) if str(rel).replace("\\", "/").startswith("revisions/") else f"revisions/{rev_id}/{rel}"
        p = edit_ws_member_path(root, ws_rel)
        if not p.is_file():
            raise FileNotFoundError(
                f"ERR_RECEIPT_ARTIFACTS_MISSING: Preview file for '{gname}' in {rev_id} is missing: {ws_rel}"
            )
        rec_sha = str(pv.get("preview_sha256") or "")
        if rec_sha:
            actual = tc.sha256_file(p)
            if actual != rec_sha:
                raise ValueError(
                    f"ERR_REVISION_TAMPERED: Preview file for '{gname}' in {rev_id} no longer matches hash ledger "
                    f"({actual} != {rec_sha})."
                )


def _edit_ws_collect_preview_hashes(staged_dir: Path, manifest: Dict[str, Any]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for gname, pv in (manifest.get("previews") or {}).items():
        if not isinstance(pv, dict):
            continue
        rel = pv.get("preview_rel")
        if not rel:
            continue
        p = edit_ws_member_path(staged_dir, str(rel))
        if not p.is_file():
            raise FileNotFoundError(
                f"ERR_RECEIPT_ARTIFACTS_MISSING: Staged preview for '{gname}' is missing before promotion: {rel}"
            )
        actual_sha = tc.sha256_file(p)
        rec_sha = str(pv.get("preview_sha256") or "")
        if rec_sha and actual_sha != rec_sha:
            raise ValueError(
                f"ERR_REVISION_TAMPERED: Staged preview for '{gname}' hash mismatch before promotion ({actual_sha} != {rec_sha})."
            )
        out[str(rel).replace("\\", "/")] = actual_sha
    return out


def edit_ws_write_pending_commit(ws_root: str | Path, rev_id: str, seal: Dict[str, Any]) -> Path:
    edit_ws_validate_revision_id(rev_id)
    p = edit_ws_member_path(ws_root, f"pending_commits/{rev_id}.json")
    edit_ws_atomic_write_json(p, seal)
    return p


def edit_ws_load_pending_commit(ws_root: str | Path, rev_id: str) -> Optional[Dict[str, Any]]:
    edit_ws_validate_revision_id(rev_id)
    p = edit_ws_member_path(ws_root, f"pending_commits/{rev_id}.json")
    if not p.is_file():
        return None
    return edit_ws_read_json(p, label=f"pending commit seal {rev_id}")


def edit_ws_clear_pending_commit(ws_root: str | Path, rev_id: str) -> None:
    edit_ws_validate_revision_id(rev_id)
    p = edit_ws_member_path(ws_root, f"pending_commits/{rev_id}.json")
    try:
        if p.is_file():
            p.unlink()
    except OSError:
        pass


def edit_ws_verify_pending_commit_dir(ws_root: str | Path, rev_id: str, seal: Dict[str, Any]) -> Dict[str, Any]:
    """Verify a promoted orphan `revisions/<rev_id>/` strictly against its pre-promotion seal hashes."""
    edit_ws_validate_revision_id(rev_id)
    root = Path(ws_root).resolve()
    proj_p = edit_ws_member_path(root, f"revisions/{rev_id}/{_EDIT_WS_PROJECT_NAME}")
    man_p = edit_ws_member_path(root, f"revisions/{rev_id}/manifest.json")
    if not proj_p.is_file() or not man_p.is_file():
        raise FileNotFoundError(
            f"ERR_WORKSPACE_CORRUPT: Pending commit {rev_id} is missing project.opju or manifest.json."
        )
    exp_proj_sha = str(seal.get("project_sha256") or "")
    exp_man_sha = str(seal.get("manifest_sha256") or "")
    if not exp_proj_sha or not exp_man_sha:
        raise ValueError(f"ERR_WORKSPACE_CORRUPT: Pending commit seal for {rev_id} lacks pre-promotion hashes.")
    act_proj_sha = tc.sha256_file(proj_p)
    if act_proj_sha != exp_proj_sha:
        raise ValueError(
            f"ERR_REVISION_TAMPERED: Orphan revision {rev_id} project.opju hash mismatch against pre-promotion seal "
            f"({act_proj_sha} != {exp_proj_sha})."
        )
    act_man_sha = tc.sha256_file(man_p)
    if act_man_sha != exp_man_sha:
        raise ValueError(
            f"ERR_REVISION_TAMPERED: Orphan revision {rev_id} manifest.json hash mismatch against pre-promotion seal "
            f"({act_man_sha} != {exp_man_sha})."
        )
    for rel, exp_sha in (seal.get("preview_hashes") or {}).items():
        pv_p = edit_ws_member_path(root, f"revisions/{rev_id}/{rel}")
        if not pv_p.is_file():
            raise FileNotFoundError(
                f"ERR_WORKSPACE_CORRUPT: Orphan revision {rev_id} preview '{rel}' is missing."
            )
        act_pv_sha = tc.sha256_file(pv_p)
        if exp_sha and act_pv_sha != str(exp_sha):
            raise ValueError(
                f"ERR_REVISION_TAMPERED: Orphan revision {rev_id} preview '{rel}' hash mismatch against pre-promotion seal."
            )
    manifest = edit_ws_read_json(man_p, label=f"orphan manifest of {rev_id}")
    return {
        "project_sha256": act_proj_sha,
        "manifest_sha256": act_man_sha,
        "manifest": manifest,
    }


def edit_ws_recover_pending_r0(ws_root: str | Path, ws: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    """Recover an initial `r0` snapshot whose directory was promoted before `workspace.json` was updated."""
    if ws.get("revisions"):
        return ws, False
    root = Path(ws_root).resolve()
    rev_dir = edit_ws_paths(root)["revisions"] / "r0"
    seal = edit_ws_load_pending_commit(root, "r0")
    if seal is None:
        if rev_dir.exists():
            raise ValueError(
                "ERR_WORKSPACE_CORRUPT: Unregistered revisions/r0 exists without a pre-promotion seal; "
                "manual inspection or a fresh workspace is required."
            )
        return ws, False
    if not rev_dir.is_dir():
        edit_ws_clear_pending_commit(root, "r0")
        return ws, False
    verified = edit_ws_verify_pending_commit_dir(root, "r0", seal)
    ws.setdefault("revisions", {})["r0"] = {
        "parent": None,
        "request_id": None,
        "plan_id": None,
        "kind": str(seal.get("kind") or "source_snapshot"),
        "project_rel": f"revisions/r0/{_EDIT_WS_PROJECT_NAME}",
        "project_sha256": verified["project_sha256"],
        "manifest_rel": "revisions/r0/manifest.json",
        "manifest_sha256": verified["manifest_sha256"],
        "created_at": str(seal.get("created_at") or edit_ws_now_iso()),
    }
    ws["current_revision"] = "r0"
    ws["next_revision"] = max(int(ws.get("next_revision") or 0), 1)
    ws["updated_at"] = edit_ws_now_iso()
    edit_ws_atomic_write_json(edit_ws_paths(root)["workspace_json"], ws)
    edit_ws_clear_pending_commit(root, "r0")
    return ws, True


def edit_ws_verify_revision_files(ws_root: str | Path, rev_id: str, rec: Dict[str, Any]) -> Dict[str, Any]:
    """Verify a revision's project file and manifest still match the hash ledger."""
    edit_ws_validate_revision_id(rev_id)
    root = Path(ws_root).resolve()
    proj_rel = str(rec.get("project_rel") or f"revisions/{rev_id}/{_EDIT_WS_PROJECT_NAME}")
    man_rel = str(rec.get("manifest_rel") or f"revisions/{rev_id}/manifest.json")
    proj_p = edit_ws_member_path(root, proj_rel)
    if not proj_p.is_file():
        raise FileNotFoundError(f"ERR_REVISION_MISSING: Revision {rev_id} project file is missing: {proj_p}")
    actual_sha = tc.sha256_file(proj_p)
    recorded_sha = str(rec.get("project_sha256") or "")
    if recorded_sha and actual_sha != recorded_sha:
        raise ValueError(
            f"ERR_REVISION_TAMPERED: Revision {rev_id} project file '{proj_p.name}' no longer matches the hash ledger "
            f"({actual_sha} != {recorded_sha}); the revision was modified outside the workspace."
        )
    man_p = edit_ws_member_path(root, man_rel)
    if not man_p.is_file():
        raise FileNotFoundError(f"ERR_REVISION_MISSING: Revision {rev_id} manifest is missing: {man_p}")
    recorded_man_sha = str(rec.get("manifest_sha256") or "")
    if recorded_man_sha and tc.sha256_file(man_p) != recorded_man_sha:
        raise ValueError(
            f"ERR_REVISION_TAMPERED: Revision {rev_id} manifest no longer matches the hash ledger."
        )
    return {"project_path": proj_p, "manifest_path": man_p, "project_sha256": actual_sha}


def edit_ws_load(
    ws_dir: str | Path,
    *,
    verify_files: bool = True,
    verify_revisions: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    paths = edit_ws_paths(ws_dir)
    ws = edit_ws_read_json(paths["workspace_json"], label="workspace.json")
    if ws.get("schema_version") != EDIT_WS_SCHEMA_VERSION:
        raise ValueError(f"ERR_WORKSPACE_CORRUPT: Unsupported workspace schema_version {ws.get('schema_version')!r}.")
    revs = ws.get("revisions")
    if not isinstance(revs, dict):
        raise ValueError("ERR_WORKSPACE_CORRUPT: workspace.json 'revisions' must be an object.")
    cur = ws.get("current_revision")
    if cur is not None and cur not in revs:
        raise ValueError(f"ERR_WORKSPACE_CORRUPT: current_revision {cur!r} is not registered in 'revisions'.")
    if verify_files:
        if verify_revisions is not None:
            to_check = [r for r in dict.fromkeys([*(str(x) for x in verify_revisions if x), *([cur] if cur else [])]) if r in revs]
        else:
            to_check = sorted(revs.keys())
        for rev_id in to_check:
            rec = revs[rev_id]
            if not isinstance(rec, dict):
                raise ValueError(f"ERR_WORKSPACE_CORRUPT: revision record {rev_id!r} must be an object.")
            edit_ws_verify_revision_files(paths["root"], rev_id, rec)
    return ws


def edit_ws_next_revision_id(ws: Dict[str, Any]) -> str:
    return f"r{int(ws.get('next_revision') or 0)}"


def edit_ws_revision_project_path(ws_root: str | Path, ws: Dict[str, Any], rev_id: str) -> Path:
    rec = (ws.get("revisions") or {}).get(rev_id)
    if not isinstance(rec, dict):
        raise ValueError(f"ERR_REVISION_MISSING: Unknown revision {rev_id!r}.")
    return edit_ws_member_path(ws_root, str(rec.get("project_rel") or f"revisions/{rev_id}/{_EDIT_WS_PROJECT_NAME}"))


def edit_ws_read_revision_manifest(ws_root: str | Path, ws: Dict[str, Any], rev_id: str) -> Dict[str, Any]:
    rec = (ws.get("revisions") or {}).get(rev_id)
    if not isinstance(rec, dict):
        raise ValueError(f"ERR_REVISION_MISSING: Unknown revision {rev_id!r}.")
    files = edit_ws_verify_revision_files(ws_root, rev_id, rec)
    return edit_ws_read_json(files["manifest_path"], label=f"manifest of {rev_id}")


def edit_ws_validate_stage_key(raw_key: Any) -> str:
    if not isinstance(raw_key, str) or not _EDIT_WS_STAGE_RE.fullmatch(raw_key.strip()):
        raise ValueError(f"ERR_INVALID_STAGE: Invalid staging key {raw_key!r}.")
    return raw_key.strip()


def edit_ws_purge_staging(ws_root: str | Path, rev_id: Optional[str] = None) -> None:
    staging = edit_ws_member_path(ws_root, "staging")
    if not staging.is_dir():
        return
    if rev_id:
        skey = edit_ws_validate_stage_key(rev_id)
        targets = [edit_ws_member_path(ws_root, f"staging/{skey}")]
    else:
        targets = [edit_ws_member_path(ws_root, f"staging/{p.name}") for p in staging.iterdir()]
    for t in targets:
        if is_symlink_or_junction(t):
            continue
        try:
            if t.is_dir():
                shutil.rmtree(t, ignore_errors=True)
            elif t.exists():
                t.unlink()
        except OSError:
            pass


def edit_ws_stage_project(
    ws_root: str | Path,
    ws: Dict[str, Any],
    base_rev: str,
    new_rev: str,
    *,
    stage_key: Optional[str] = None,
) -> Path:
    """Copy the base revision project into fresh `staging/<stage_key>/project.opju` and verify its hash."""
    edit_ws_validate_revision_id(new_rev)
    skey = edit_ws_validate_stage_key(stage_key if stage_key is not None else new_rev)
    root = Path(ws_root).resolve()
    base_rec = (ws.get("revisions") or {}).get(base_rev)
    if not isinstance(base_rec, dict):
        raise ValueError(f"ERR_REVISION_MISSING: Unknown base revision {base_rev!r}.")
    files = edit_ws_verify_revision_files(root, base_rev, base_rec)
    staged_dir = edit_ws_member_path(root, f"staging/{skey}")
    if staged_dir.exists():
        edit_ws_purge_staging(root, skey)
    staged_dir.mkdir(parents=True, exist_ok=False)
    dest = staged_dir / _EDIT_WS_PROJECT_NAME
    shutil.copy2(files["project_path"], dest)
    try:
        if os.path.samefile(files["project_path"], dest):
            raise ValueError("ERR_SOURCE_ALIAS: Staged copy resolved to the base revision file.")
    except OSError:
        pass
    copied_sha = tc.sha256_file(dest)
    if copied_sha != files["project_sha256"]:
        raise RuntimeError(
            f"ERR_SOURCE_BUSY: Staged copy hash mismatch ({copied_sha} != {files['project_sha256']})."
        )
    return dest


def edit_ws_commit_revision(
    ws_root: str | Path,
    ws: Dict[str, Any],
    *,
    rev_id: str,
    staged_project: str | Path,
    manifest: Dict[str, Any],
    kind: str,
    parent: Optional[str] = None,
    request_id: Optional[str] = None,
    plan_id: Optional[str] = None,
    stage_key: Optional[str] = None,
    set_current: bool = True,
) -> Dict[str, Any]:
    """Freeze a staged candidate into `revisions/<rev_id>/` and atomically advance the ledger."""
    edit_ws_validate_revision_id(rev_id)
    root = Path(ws_root).resolve()
    paths = edit_ws_paths(root)
    staged_proj = assert_no_symlink_lineage(staged_project, label="staged_project")
    if stage_key is not None:
        expected_skey = edit_ws_validate_stage_key(stage_key)
        if request_id:
            req_prefix = edit_ws_stage_key(rev_id, request_id)
            if expected_skey != req_prefix and not expected_skey.startswith(f"{req_prefix}_t"):
                raise ValueError(
                    f"ERR_INVALID_STAGE: stage_key {expected_skey!r} does not match rev {rev_id!r} and request {request_id!r}."
                )
        elif expected_skey != rev_id:
            raise ValueError(f"ERR_INVALID_STAGE: stage_key {expected_skey!r} does not match rev {rev_id!r}.")
    else:
        req_skey = edit_ws_stage_key(rev_id, request_id) if request_id else rev_id
        parent_name = staged_proj.parent.name
        if request_id and (parent_name == req_skey or parent_name.startswith(f"{req_skey}_t")):
            expected_skey = parent_name
        else:
            expected_skey = rev_id
    skey = edit_ws_validate_stage_key(expected_skey)
    staged_dir = edit_ws_member_path(root, f"staging/{skey}")
    if staged_proj.parent != staged_dir.resolve() or not staged_proj.is_file():
        raise ValueError(f"ERR_WORKSPACE_CORRUPT: Staged project '{staged_proj}' must live in '{staged_dir}'.")
    rev_dir = edit_ws_member_path(root, f"revisions/{rev_id}")
    if rev_dir.exists():
        raise RuntimeError(f"ERR_REVISION_EXISTS: Revision {rev_id} already exists in '{rev_dir}'.")
    proj_sha = tc.sha256_file(staged_proj)
    manifest_path = staged_dir / "manifest.json"
    man_sha = edit_ws_atomic_write_json(manifest_path, manifest)
    preview_hashes = _edit_ws_collect_preview_hashes(staged_dir, manifest)
    created_at = edit_ws_now_iso()
    edit_info = manifest.get("edit") if isinstance(manifest.get("edit"), dict) else {}
    edit_ws_write_pending_commit(
        root,
        rev_id,
        {
            "schema_version": EDIT_WS_SCHEMA_VERSION,
            "rev_id": rev_id,
            "parent": parent,
            "kind": str(kind),
            "request_id": request_id,
            "request_digest": edit_info.get("request_digest"),
            "plan_id": plan_id,
            "project_sha256": proj_sha,
            "manifest_sha256": man_sha,
            "preview_hashes": preview_hashes,
            "created_at": created_at,
        },
    )
    os.rename(str(staged_dir), str(rev_dir))
    ws.setdefault("revisions", {})[rev_id] = {
        "parent": parent,
        "request_id": request_id,
        "plan_id": plan_id,
        "kind": str(kind),
        "project_rel": f"revisions/{rev_id}/{_EDIT_WS_PROJECT_NAME}",
        "project_sha256": proj_sha,
        "manifest_rel": f"revisions/{rev_id}/manifest.json",
        "manifest_sha256": man_sha,
        "created_at": created_at,
    }
    if set_current:
        ws["current_revision"] = rev_id
    try:
        rev_num = int(rev_id[1:])
        ws["next_revision"] = max(int(ws.get("next_revision") or 0), rev_num + 1)
    except ValueError:
        pass
    ws["updated_at"] = edit_ws_now_iso()
    edit_ws_atomic_write_json(paths["workspace_json"], ws)
    edit_ws_clear_pending_commit(root, rev_id)
    return ws


def edit_ws_switch_current(ws_root: str | Path, ws: Dict[str, Any], target_rev: str) -> Dict[str, Any]:
    """Atomically repoint `current_revision` after re-verifying the target revision's hashes."""
    edit_ws_validate_revision_id(target_rev)
    recs = ws.get("revisions") or {}
    if target_rev not in recs:
        raise ValueError(f"ERR_REVISION_MISSING: Unknown revision {target_rev!r}.")
    edit_ws_verify_revision_files(Path(ws_root).resolve(), target_rev, recs[target_rev])
    ws["current_revision"] = target_rev
    ws["updated_at"] = edit_ws_now_iso()
    edit_ws_atomic_write_json(edit_ws_paths(ws_root)["workspace_json"], ws)
    return ws


def edit_ws_save_plan(ws_root: str | Path, plan: Dict[str, Any]) -> Path:
    plan_id = edit_ws_validate_plan_id(plan.get("plan_id"))
    out = edit_ws_member_path(ws_root, f"plans/{plan_id}.json")
    edit_ws_atomic_write_json(out, plan)
    return out


def edit_ws_load_plan(ws_root: str | Path, plan_id: str) -> Dict[str, Any]:
    pid = edit_ws_validate_plan_id(plan_id)
    p = edit_ws_member_path(ws_root, f"plans/{pid}.json")
    if not p.is_file():
        raise FileNotFoundError(
            f"ERR_PLAN_NOT_FOUND: Plan {pid!r} does not exist in this workspace; run plan-edit first."
        )
    return edit_ws_read_json(p, label=f"plan {pid}")


def edit_ws_save_request(ws_root: str | Path, request_id: str, receipt: Dict[str, Any]) -> Path:
    fname = edit_ws_request_filename(request_id)
    out = edit_ws_member_path(ws_root, f"requests/{fname}")
    edit_ws_atomic_write_json(out, receipt)
    return out


def edit_ws_load_request(ws_root: str | Path, request_id: str) -> Optional[Dict[str, Any]]:
    rid = edit_ws_validate_request_id(request_id)
    p = edit_ws_member_path(ws_root, f"requests/{edit_ws_request_filename(rid)}")
    if p.is_file():
        return edit_ws_read_json(p, label=f"request receipt {rid}")
    p_legacy = edit_ws_member_path(ws_root, f"requests/{rid}.json")
    if p_legacy.is_file():
        if p_legacy.resolve().name != f"{rid}.json":
            return None
        rec = edit_ws_read_json(p_legacy, label=f"request receipt {rid}")
        if rec.get("request_id") == rid:
            return rec
    return None
