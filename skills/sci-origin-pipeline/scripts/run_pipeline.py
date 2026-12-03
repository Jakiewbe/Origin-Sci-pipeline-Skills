from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import io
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
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
PRESET_DIR = SKILL_ROOT / "presets"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

# Zero-dependency fast path so `doctor` / `check-origin` work even on bare Python 3.10+
# before `numpy` / `pandas` / `originpro` are installed, while rejecting extra arguments before dep imports.
if __name__ == "__main__":
    _raw_argv = sys.argv[1:]
    _has_help = any(f in _raw_argv for f in ("-h", "--help"))
    if _raw_argv in (
        ["doctor"],
        ["check-origin"],
        ["--debug-traceback", "doctor"],
        ["--debug-traceback", "check-origin"],
    ):
        import origin_compat as _oc_fast

        print(json.dumps(_oc_fast.detect_installed_origins(), ensure_ascii=False, indent=2))
        sys.exit(0)
    if (not _has_help) and (
        (len(_raw_argv) > 1 and _raw_argv[0] in ("doctor", "check-origin"))
        or (len(_raw_argv) > 2 and _raw_argv[0] == "--debug-traceback" and _raw_argv[1] in ("doctor", "check-origin"))
    ):
        _doc_cmd = _raw_argv[1] if _raw_argv[0] == "--debug-traceback" else _raw_argv[0]
        _extra = _raw_argv[2:] if _raw_argv[0] == "--debug-traceback" else _raw_argv[1:]
        sys.stderr.write(f"usage: run_pipeline.py {_doc_cmd}\nrun_pipeline.py: error: unrecognized arguments: {' '.join(_extra)}\n")
        sys.exit(2)

try:
    import numpy as np
    import chart_grammar
    import excel_exporter
    import origin_builder
    import origin_compat
    import origin_renderer
    import origin_theme
    import validator
except (ModuleNotFoundError, ImportError) as _exc_dep:
    if __name__ == "__main__":
        if any(f in sys.argv[1:] for f in ("-h", "--help")):
            _sub = next((a for a in sys.argv[1:] if not a.startswith("-")), "")
            print(
                f"usage: run_pipeline.py {_sub + ' ' if _sub else ''}[options]\n"
                "SciOrigin Pipeline CLI (zero-dependency help).\n"
                "Subcommands: doctor, check-origin, list-modes, list-packs, scan, inspect, inspect-opju, init-template, validate, run.\n"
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


def _get_electrochem_transforms() -> Any:
    import electrochem_transforms

    return electrochem_transforms


def _get_fitting() -> Any:
    import fitting

    return fitting


def _get_packs() -> Any:
    import packs

    return packs


def _get_parsers() -> Any:
    import parsers

    return parsers


def _resolve_df_col_name(df: Any, col_ref: int | str) -> Any:
    """Resolve DataFrame column by integer positional index or exact/trimmed name (zero heavy imports)."""
    import numpy as np

    if isinstance(col_ref, (int, np.integer)) and not isinstance(col_ref, bool):
        idx = int(col_ref)
        if idx < 0 or idx >= len(df.columns):
            raise IndexError(f"Column index {idx} out of bounds for DataFrame with {len(df.columns)} columns.")
        return df.columns[idx]
    target = str(col_ref).strip()
    if col_ref in df.columns:
        return col_ref
    if target in df.columns:
        return target
    for c in df.columns:
        if str(c).strip().lower() == target.lower():
            return c
    raise KeyError(f"Column '{col_ref}' not found in DataFrame columns: {list(df.columns)}")


def _read_text_auto_plain(path: Path) -> str:
    """Decode text file across UTF-8 BOM, UTF-8, GB18030, and Latin-1 without importing `parsers`."""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin1", errors="ignore")


def _dedup_stripped_columns_plain(raw_cols: Sequence[Any]) -> List[str]:
    """Strip whitespace from column names while keeping blank (`Unnamed: i`) and duplicate names unique."""
    cleaned: List[str] = []
    seen: Dict[str, int] = {}
    for idx, c in enumerate(raw_cols):
        if c is None or (isinstance(c, float) and np.isnan(c)):
            base = f"Unnamed: {idx}"
        else:
            s = str(c).strip()
            base = s if s else f"Unnamed: {idx}"
        if base in seen:
            seen[base] += 1
            cleaned.append(f"{base}_{seen[base]}")
        else:
            seen[base] = 0
            cleaned.append(base)
    return cleaned


def _drop_empty_unnamed_columns_plain(df: Any) -> Any:
    """Drop columns that are both auto-named `Unnamed:*` and 100% NaN/empty."""
    keep_cols: List[Any] = []
    for col in df.columns:
        col_str = str(col)
        if col_str.startswith("Unnamed:"):
            s = df[col]
            is_all_empty = bool(s.isna().all() or s.astype(str).str.strip().replace("nan", "").eq("").all())
            if is_all_empty:
                continue
        keep_cols.append(col)
    return df.loc[:, keep_cols]


def _load_plain_tabular_sheet(
    file_path: str | Path,
    sheet: int | str = 0,
    header_row: Optional[int] = 0,
) -> Any:
    """
    Lightweight read-only loader for `.csv`/`.tsv`/`.xlsx`/`.xlsm` with full encoding fallback,
    case-insensitive Excel sheet matching, column dedup, and empty-Unnamed stripping without
    importing discipline packs. Falls back to `electrochem_transforms.load_tabular_sheet` for `.xls`/`.txt`/`.dat`.
    """
    import pandas as pd

    p = Path(file_path)
    if not p.exists():
        raise FileNotFoundError(f"Tabular file not found: {p}")
    ext = p.suffix.lower()
    if ext == ".csv":
        txt = _read_text_auto_plain(p)
        df = pd.read_csv(io.StringIO(txt), header=header_row, low_memory=False)
    elif ext == ".tsv":
        txt = _read_text_auto_plain(p)
        df = pd.read_csv(io.StringIO(txt), sep="\t", header=header_row, low_memory=False)
    elif ext in (".xlsx", ".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        try:
            sheet_names = list(wb.sheetnames)
        finally:
            wb.close()

        if isinstance(sheet, int):
            if sheet < 0 or sheet >= len(sheet_names):
                raise IndexError(f"Sheet index {sheet} out of range for {p.name} (sheets: {sheet_names})")
            target_sheet: int | str = sheet_names[sheet]
        else:
            s_req = str(sheet).strip()
            if sheet in sheet_names:
                target_sheet = sheet
            elif s_req in sheet_names:
                target_sheet = s_req
            else:
                matched = next((sn for sn in sheet_names if sn.strip().lower() == s_req.lower()), None)
                if matched is None:
                    raise KeyError(f"Sheet '{sheet}' not found in {p.name}; available sheets: {sheet_names}")
                target_sheet = matched

        df = pd.read_excel(p, sheet_name=target_sheet, header=header_row, engine="openpyxl")
    else:
        return _get_electrochem_transforms().load_tabular_sheet(p, sheet=sheet, header_row=header_row)

    df = df.dropna(how="all").reset_index(drop=True)
    if header_row is not None and len(df.columns) > 0:
        df.columns = _dedup_stripped_columns_plain(list(df.columns))
        df = _drop_empty_unnamed_columns_plain(df)
    return df


_STRICT_MISSING_STR_TOKENS = frozenset({"", "nan", "na", "n/a", "null", "none", "--"})
_STRICT_INF_STR_TOKENS = frozenset({"inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"})


def _sha256_file(path: Path) -> str:
    """Compute lowercase 64-char SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_strict_col_index(columns: Sequence[str], ref: Any) -> int:
    """Resolve column by exact header string (or unique trimmed string) or 0-based non-bool int index."""
    if isinstance(ref, bool):
        raise TypeError("ERR_COLUMN_NOT_FOUND: Column index must be an int or str, not bool.")
    if isinstance(ref, (int, np.integer)):
        idx = int(ref)
        if idx < 0 or idx >= len(columns):
            raise IndexError(
                f"ERR_COLUMN_NOT_FOUND: Column index {idx} out of range for {len(columns)} columns."
            )
        return idx
    if isinstance(ref, str):
        for i, c in enumerate(columns):
            if c == ref:
                return i
        trimmed = ref.strip()
        matches = [i for i, c in enumerate(columns) if c.strip() == trimmed]
        if len(matches) == 1:
            return matches[0]
        raise KeyError(f"ERR_COLUMN_NOT_FOUND: Column {ref!r} not found in {list(columns)}.")
    raise TypeError(
        f"ERR_COLUMN_NOT_FOUND: Column reference must be exact str or 0-based int, got {type(ref).__name__}."
    )


def _select_strict_column(table_dict: Dict[str, Any], col_ref: Any) -> Tuple[str, List[Any]]:
    """Select `(column_name, values)` from a `_load_strict_tabular_table` result."""
    cols = table_dict["columns"]
    idx = _resolve_strict_col_index(cols, col_ref)
    return cols[idx], list(table_dict["by_index"][idx])


def _normalize_strict_cell(val: Any, col_name: str, row_idx: int) -> Tuple[Any, bool]:
    """Classify a single tabular cell into `(value, is_missing)` while rejecting +/-Inf."""
    if val is None:
        return None, True
    if isinstance(val, bool):
        return val, False
    if isinstance(val, (float, np.floating)):
        fv = float(val)
        if math.isinf(fv):
            raise ValueError(
                f"ERR_NON_FINITE_VALUE: Non-finite value {fv!r} in column {col_name!r} at row {row_idx}."
            )
        if math.isnan(fv):
            return None, True
        return fv, False
    if isinstance(val, (int, np.integer)):
        return int(val), False
    if isinstance(val, str):
        s = val.strip()
        s_low = s.lower()
        if s_low in _STRICT_INF_STR_TOKENS:
            raise ValueError(
                f"ERR_NON_FINITE_VALUE: Non-finite token {val!r} in column {col_name!r} at row {row_idx}."
            )
        if s_low in _STRICT_MISSING_STR_TOKENS:
            return None, True
        return val, False
    return val, False


def _finalize_strict_column(
    raw_vals: Sequence[Any],
    col_name: str,
    missing_policy: str,
    *,
    validate_missing: bool,
) -> List[Any]:
    """Validate missing/Inf cells and coerce uniformly numeric columns to finite float while preserving row indices."""
    norm_cells: List[Tuple[Any, bool]] = []
    for r_idx, raw_v in enumerate(raw_vals):
        v, is_miss = _normalize_strict_cell(raw_v, col_name, r_idx)
        if is_miss and validate_missing and missing_policy == "error":
            raise ValueError(
                f"ERR_MISSING_VALUE: Missing or NaN value in column {col_name!r} at row {r_idx}."
            )
        norm_cells.append((v, is_miss))

    non_missing = [v for v, is_miss in norm_cells if not is_miss]
    if not non_missing:
        return [None] * len(norm_cells)

    parsed_floats: List[Optional[float]] = []
    all_numeric = True
    for r_idx, (v, is_miss) in enumerate(norm_cells):
        if is_miss:
            parsed_floats.append(None)
            continue
        if isinstance(v, bool):
            all_numeric = False
            break
        if isinstance(v, (int, float)):
            fv = float(v)
            if not math.isfinite(fv):
                raise ValueError(
                    f"ERR_NON_FINITE_VALUE: Non-finite numeric value {v!r} in column {col_name!r} at row {r_idx}."
                )
            parsed_floats.append(fv)
            continue
        if isinstance(v, str):
            try:
                fv = float(v.strip())
            except ValueError:
                all_numeric = False
                break
            if math.isinf(fv):
                raise ValueError(
                    f"ERR_NON_FINITE_VALUE: Non-finite numeric value {v!r} in column {col_name!r} at row {r_idx}."
                )
            if math.isnan(fv):
                if validate_missing and missing_policy == "error":
                    raise ValueError(
                        f"ERR_MISSING_VALUE: NaN value in column {col_name!r} at row {r_idx}."
                    )
                parsed_floats.append(None)
            else:
                parsed_floats.append(fv)
        else:
            all_numeric = False
            break

    if all_numeric:
        return parsed_floats
    return [None if is_miss else v for v, is_miss in norm_cells]


def _load_strict_tabular_table(
    table_spec: Dict[str, Any],
    *,
    base_dir: Path,
    missing: str = "error",
    selected_columns: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """
    Strict row-preserving zero-discipline-pack tabular loader for `render_template` & `update_existing`.
    Preserves exact row indices (never drops internal empty rows), rejects +/-Inf, enforces
    `missing="error"|"keep"`, and supports file (`.csv`/`.tsv`/`.txt`/`.xlsx`/`.xlsm`/`.xls`)
    or inline `{"columns": {...}}` forms.
    """
    if not isinstance(table_spec, dict):
        raise TypeError(f"Table spec must be a dict, got {type(table_spec).__name__}.")
    miss_policy = str(missing or "error").strip().lower()
    if miss_policy not in ("error", "keep"):
        raise ValueError(f"Unsupported missing policy {missing!r}; expected 'error' or 'keep'.")

    has_source = table_spec.get("source") is not None and str(table_spec.get("source")).strip() != ""
    has_columns = table_spec.get("columns") is not None
    if has_source and has_columns:
        raise ValueError("Table spec must provide either 'source' or 'columns', not both.")
    if not has_source and not has_columns:
        raise ValueError("Table spec requires either 'source' or 'columns'.")

    col_names: List[str] = []
    raw_columns: List[List[Any]] = []
    source_str: Optional[str] = None
    source_sha: Optional[str] = None

    if has_columns:
        cols_obj = table_spec["columns"]
        if not isinstance(cols_obj, dict) or not cols_obj:
            raise ValueError("Inline table 'columns' must be a non-empty dict of column_name -> list.")
        expected_len: Optional[int] = None
        for cname, cvals in cols_obj.items():
            if not isinstance(cname, str) or not cname.strip():
                raise ValueError(f"Inline table column name must be a non-empty string, got {cname!r}.")
            if not isinstance(cvals, (list, tuple)):
                raise TypeError(
                    f"Inline table column {cname!r} must be a list/tuple, got {type(cvals).__name__}."
                )
            if expected_len is None:
                expected_len = len(cvals)
            elif len(cvals) != expected_len:
                raise ValueError(
                    f"Inline table columns must have equal length: {col_names[0]!r} has {expected_len}, "
                    f"{cname!r} has {len(cvals)}."
                )
            col_names.append(cname)
            raw_columns.append(list(cvals))
        if expected_len is None or expected_len <= 0:
            raise ValueError("Inline table must contain at least 1 row (nrows > 0).")
    else:
        raw_src = str(table_spec["source"]).strip()
        cand = Path(raw_src)
        resolved = cand.resolve() if cand.is_absolute() else (Path(base_dir) / cand).resolve()
        if not resolved.exists():
            raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Tabular source file not found: {resolved}")
        source_str = str(resolved)
        source_sha = _sha256_file(resolved)

        header_row = table_spec.get("header_row", 0)
        if header_row is not None:
            if isinstance(header_row, bool) or not isinstance(header_row, int) or header_row < 0:
                raise ValueError(f"header_row must be None or int >= 0, got {header_row!r}.")
        sheet = table_spec.get("sheet", 0)
        if isinstance(sheet, bool):
            raise ValueError("sheet must be an int index or sheet name string, not bool.")

        ext = resolved.suffix.lower()
        if ext in (".csv", ".tsv", ".txt"):
            txt = _read_text_auto_plain(resolved)
            lines = txt.splitlines()
            if not lines:
                raise ValueError(f"Tabular file {resolved.name} is empty.")
            if ext == ".csv":
                rows = list(csv.reader(io.StringIO(txt), delimiter=","))
            elif ext == ".tsv":
                rows = list(csv.reader(io.StringIO(txt), delimiter="\t"))
            else:
                first_non_empty = next((ln for ln in lines if ln.strip()), "")
                if "\t" in first_non_empty:
                    rows = list(csv.reader(io.StringIO(txt), delimiter="\t"))
                elif "," in first_non_empty:
                    rows = list(csv.reader(io.StringIO(txt), delimiter=","))
                else:
                    rows = [re.split(r"\s+", ln.strip()) if ln.strip() else [] for ln in lines]

            if header_row is not None:
                if header_row >= len(rows):
                    raise ValueError(
                        f"header_row={header_row} exceeds total rows ({len(rows)}) in {resolved.name}."
                    )
                hdr_raw = rows[header_row]
                data_rows = rows[header_row + 1 :]
            else:
                hdr_raw = []
                data_rows = rows

            width = max(len(hdr_raw), max((len(r) for r in data_rows), default=0))
            if width == 0 or not data_rows:
                raise ValueError(f"Tabular file {resolved.name} contains no data rows.")
            if header_row is not None:
                padded_hdr = list(hdr_raw) + [None] * (width - len(hdr_raw))
                col_names = _dedup_stripped_columns_plain(padded_hdr)
            else:
                col_names = [f"Col_{i}" for i in range(width)]

            raw_columns = [[] for _ in range(width)]
            for r in data_rows:
                for c_i in range(width):
                    raw_columns[c_i].append(r[c_i] if c_i < len(r) else "")
        elif ext in (".xlsx", ".xlsm"):
            import openpyxl

            wb = openpyxl.load_workbook(resolved, read_only=True, data_only=True)
            try:
                sheet_names = list(wb.sheetnames)
                if isinstance(sheet, int):
                    if sheet < 0 or sheet >= len(sheet_names):
                        raise IndexError(
                            f"Sheet index {sheet} out of range for {resolved.name} (sheets: {sheet_names})."
                        )
                    target_sheet = sheet_names[sheet]
                else:
                    s_req = str(sheet).strip()
                    if sheet in sheet_names:
                        target_sheet = sheet
                    elif s_req in sheet_names:
                        target_sheet = s_req
                    else:
                        matched = next((sn for sn in sheet_names if sn.strip().lower() == s_req.lower()), None)
                        if matched is None:
                            raise KeyError(
                                f"Sheet {sheet!r} not found in {resolved.name}; available: {sheet_names}"
                            )
                        target_sheet = matched
                ws = wb[target_sheet]
                all_rows = [list(r) for r in ws.iter_rows(values_only=True)]
            finally:
                wb.close()

            if not all_rows:
                raise ValueError(f"Worksheet {sheet!r} in {resolved.name} is empty.")
            if header_row is not None:
                if header_row >= len(all_rows):
                    raise ValueError(
                        f"header_row={header_row} exceeds total rows ({len(all_rows)}) in {resolved.name}."
                    )
                hdr_raw = all_rows[header_row]
                data_rows = all_rows[header_row + 1 :]
            else:
                hdr_raw = []
                data_rows = all_rows

            # Trim trailing ghost columns that are completely empty in header AND all data rows
            raw_w = max(len(hdr_raw), max((len(r) for r in data_rows), default=0))
            eff_w = raw_w
            while eff_w > 0:
                ci = eff_w - 1
                hdr_empty = ci >= len(hdr_raw) or hdr_raw[ci] is None or str(hdr_raw[ci]).strip() == ""
                data_empty = all(
                    (ci >= len(r) or r[ci] is None or str(r[ci]).strip() == "") for r in data_rows
                )
                if hdr_empty and data_empty:
                    eff_w -= 1
                else:
                    break
            if eff_w == 0 or not data_rows:
                raise ValueError(f"Worksheet {sheet!r} in {resolved.name} contains no data rows.")
            if header_row is not None:
                padded_hdr = list(hdr_raw[:eff_w]) + [None] * max(0, eff_w - len(hdr_raw))
                col_names = _dedup_stripped_columns_plain(padded_hdr)
            else:
                col_names = [f"Col_{i}" for i in range(eff_w)]
            raw_columns = [[] for _ in range(eff_w)]
            for r in data_rows:
                for c_i in range(eff_w):
                    raw_columns[c_i].append(r[c_i] if c_i < len(r) else None)
        elif ext == ".xls":
            import pandas as pd

            df_xls = pd.read_excel(resolved, sheet_name=sheet, header=header_row, keep_default_na=True)
            if len(df_xls) == 0 or len(df_xls.columns) == 0:
                raise ValueError(f"Worksheet {sheet!r} in {resolved.name} contains no data rows.")
            col_names = (
                _dedup_stripped_columns_plain(list(df_xls.columns))
                if header_row is not None
                else [f"Col_{i}" for i in range(len(df_xls.columns))]
            )
            raw_columns = [df_xls.iloc[:, i].tolist() for i in range(len(col_names))]
        else:
            raise ValueError(
                f"Unsupported strict tabular extension {ext!r} for {resolved.name}; "
                "supported: .csv, .tsv, .txt, .xlsx, .xlsm, .xls."
            )

    selected_idx_set: Optional[set[int]] = None
    if selected_columns is not None:
        selected_idx_set = {_resolve_strict_col_index(col_names, ref) for ref in selected_columns}

    finalized_cols: List[List[Any]] = []
    for c_i, c_nm in enumerate(col_names):
        must_validate_missing = selected_idx_set is None or c_i in selected_idx_set
        finalized_cols.append(
            _finalize_strict_column(
                raw_columns[c_i],
                c_nm,
                miss_policy,
                validate_missing=must_validate_missing,
            )
        )

    nrows = len(finalized_cols[0]) if finalized_cols else 0
    return {
        "columns": list(col_names),
        "data": {col_names[i]: finalized_cols[i] for i in range(len(col_names))},
        "by_index": finalized_cols,
        "nrows": nrows,
        "ncols": len(col_names),
        "source": source_str,
        "source_sha256": source_sha,
        "missing_policy": miss_policy,
    }


def _get_plotter() -> Any:
    """Lazy-import `plotter` ONLY when `--skip-origin` offline fallback is explicitly requested."""
    import plotter

    return plotter


TEMPLATES: Dict[str, Dict[str, Any]] = {
    "raw_preview": {
        "mode": "raw_preview",
        "style_preset": "style_publication_minimal",
        "modality": "XPS",
        "sample_name": "Sample_A",
        "input_file": "path/to/Spectrum.xls",
        "output_dir": "path/to/new_output_folder",
        "regions": ["O1s"],
        "auto_charge_ref": False,
        "build_opju": True,
    },
    "deconvolve": {
        "mode": "deconvolve",
        "style_preset": "style_publication_minimal",
        "modality": "XPS",
        "sample_name": "Sample_A",
        "method_rationale": "State why this preset or inline regions_config matches the sample system and research question.",
        "input_file": "path/to/Avantage_Export.xls",
        "output_dir": "path/to/new_output_folder",
        "preset_file": "<REQUIRED: choose matching preset (e.g. xps_deconvolution_presets.json for C/O/N 1s) or omit and provide inline regions_config>",
        "regions": ["C1s"],
        "auto_charge_ref": True,
    },
    "model_sensitivity": {
        "mode": "model_sensitivity",
        "style_preset": "style_publication_minimal",
        "modality": "XPS",
        "sample_name": "Sample_1",
        "method_rationale": "Compare multiple candidate models on an overlapped region before batch execution.",
        "input_file": "path/to/Avantage_Export.xls",
        "output_dir": "path/to/new_output_folder",
        "preset_file": "xps_deconvolution_presets.json",
        "region": "O1s",
        "auto_charge_ref": True,
        "build_opju": True,
    },
    "replot_deconv": {
        "mode": "replot_deconv",
        "style_preset": "style_publication_minimal",
        "sample_name": "Sample_1",
        "input_file": "path/to/Existing_Fitted_Workbook.xlsx",
        "output_dir": "path/to/new_output_folder",
        "sheets": ["C1s", "O1s"],
        "invert_x": True,
        "build_opju": True,
    },
    "batch_deconvolve": {
        "mode": "batch_deconvolve",
        "style_preset": "style_publication_minimal",
        "modality": "Raman",
        "title": "Batch1_Raman_Cohort",
        "method_rationale": "State why the chosen preset matches all samples in this cohort.",
        "output_dir": "path/to/new_output_folder",
        "preset_file": "<REQUIRED: choose matching preset or provide inline region_config>",
        "region": "FirstOrder",
        "grid_ncols": 3,
        "samples": [
            {"id": "S1", "name": "Sample 1", "replicates": ["S1_spot1.txt", "S1_spot2.txt", "S1_spot3.txt"]},
            {"id": "S2", "name": "Sample 2", "replicates": ["S2_spot1.txt", "S2_spot2.txt", "S2_spot3.txt"]},
        ],
        "comparisons": [{"label": "S2 - S1", "from": "S1", "to": "S2"}],
    },
    "waterfall": {
        "mode": "waterfall",
        "style_preset": "style_publication_minimal",
        "journal_spec": "nature_single_89mm",
        "modality": "XRD",
        "title": "XRD_Waterfall_Comparison",
        "output_dir": "path/to/new_output_folder",
        "x_label": "$2\\theta$ (deg.)",
        "y_label": "Intensity (a.u.)",
        "x_window": [8.0, 72.0],
        "invert_x": False,
        "markers": [{"pos": 13.4, "label": "CF$_x$ (001)"}],
        "reference_sticks": [],
        "series": [{"name": "Sample A", "file": "A.rasx"}],
    },
    "nyquist": {
        "mode": "nyquist",
        "style_preset": "style_publication_minimal",
        "modality": "EIS",
        "title": "EIS_Nyquist",
        "output_dir": "path/to/new_output_folder",
        "add_hf_inset": True,
        "series": [{"name": "Cell 1", "file": "eis_1.txt"}],
    },
    "bet_porosity": {
        "mode": "bet_porosity",
        "style_preset": "style_publication_minimal",
        "title": "BET_and_BJH",
        "output_dir": "path/to/new_output_folder",
        "isotherm_file": "Isotherm.csv",
        "psd_file": "BJH_Adsorption.csv",
        "bet_surface_area_m2_g": 150.0,
    },
    "particle_size": {
        "mode": "particle_size",
        "style_preset": "style_publication_minimal",
        "title": "Mastersizer_PSD",
        "sample_name": "Sample",
        "input_file": "Mastersizer.xls",
        "output_dir": "path/to/new_output_folder",
        "x_limits": [0.5, 200.0],
    },
    "epr_spectrum": {
        "mode": "epr_spectrum",
        "style_preset": "style_publication_minimal",
        "title": "EPR_Derivative",
        "sample_name": "Sample",
        "input_file": "sample_epr.asc",
        "output_dir": "path/to/new_output_folder",
    },
    "conductivity": {
        "mode": "conductivity",
        "style_preset": "style_publication_minimal",
        "title": "Conductivity_vs_Pressure",
        "sample_name": "Sample",
        "input_file": "powder_conductivity.xlsx",
        "output_dir": "path/to/new_output_folder",
        "log_conductivity": True,
    },
    "xy_trend": {
        "mode": "xy_trend",
        "style_preset": "style_publication_minimal",
        "title": "XY_Trend_Comparison",
        "output_dir": "path/to/new_output_folder",
        "x_label": "X",
        "y_label": "Y",
        "log_x": False,
        "log_y": False,
        "invert_x": False,
        "series": [{"name": "Series 1", "file": "data.xlsx", "sheet": 0, "x_col": 0, "y_col": 1}],
    },
    "neware_galvanostatic": {
        "mode": "neware_galvanostatic",
        "style_preset": "style_publication_minimal",
        "title": "Neware_Rate_Discharge",
        "output_dir": "path/to/new_output_folder",
        "capacity_basis": "auto",
        "voltage_cutoff": 1.5,
        "series": [
            {"name": "0.1 C", "file": "cell_0.1C.ndax"},
            {"name": "0.5 C", "file": "cell_0.5C.ndax"},
        ],
    },
    "composite_figure": {
        "mode": "composite_figure",
        "style_preset": "style_publication_minimal",
        "title": "Fig_MultiModal_Characterization",
        "output_dir": "path/to/new_output_folder",
        "ncols": 2,
        "panels": [
            {
                "panel_id": "Panel_a",
                "panel_title": "Panel A",
                "type": "waterfall",
                "modality": "XRD",
                "x_label": "$2\\theta$ (deg.)",
                "x_window": [8, 72],
                "series": [{"name": "Sample A", "file": "A.rasx"}],
            },
            {
                "panel_id": "Panel_b",
                "panel_title": "EIS Nyquist",
                "type": "nyquist",
                "series": [{"name": "Cell #1", "file": "eis.txt"}],
            },
        ],
    },
    "xy_fit_and_band": {
        "mode": "xy_fit_and_band",
        "style_preset": "style_publication_minimal",
        "title": "XY_Fit_With_CI_Band",
        "output_dir": "path/to/new_output_folder",
        "x_label": "X",
        "y_label": "Y",
        "fit_model": "linear",
        "ci_level": 0.95,
        "series": [{"name": "Series 1", "file": "data.xlsx", "x_col": 0, "y_col": 1}],
    },
    "bode_dual_panel": {
        "mode": "bode_dual_panel",
        "style_preset": "style_publication_minimal",
        "title": "EIS_Bode_Plot",
        "output_dir": "path/to/new_output_folder",
        "series": [{"name": "Cell 1", "file": "eis_1.bin"}],
    },
    "stat_distribution": {
        "mode": "stat_distribution",
        "style_preset": "style_publication_minimal",
        "title": "Statistical_Distribution",
        "output_dir": "path/to/new_output_folder",
        "input_file": "summary.xlsx",
        "group_col": "Sample",
        "value_col": "Value",
    },
    "matrix_heatmap": {
        "mode": "matrix_heatmap",
        "style_preset": "style_publication_minimal",
        "title": "Matrix_Heatmap",
        "output_dir": "path/to/new_output_folder",
        "input_file": "matrix_data.xlsx",
    },
    "stat_bar_dot_sig": {
        "mode": "stat_bar_dot_sig",
        "style_preset": "style_publication_minimal",
        "color_scheme": "okabe_ito",
        "locale": "en",
        "title": "Group_Bar_Dot_Significance",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Treatment Group",
        "y_label": "Relative Expression",
        "error_bar": "SD",
        "p_adjust": "fdr_bh",
        "groups": [
            {"name": "Control", "values": [1.02, 0.95, 1.08, 0.99, 1.04]},
            {"name": "Treatment", "values": [1.85, 1.92, 1.76, 2.04, 1.89]},
        ],
    },
    "stat_violin_raincloud": {
        "mode": "stat_violin_raincloud",
        "style_preset": "style_arial_clean",
        "color_scheme": "okabe_ito",
        "locale": "en",
        "title": "Cell_Cluster_Violin_Distribution",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Cluster",
        "y_label": "Normalized Signal",
        "show_stats": True,
        "groups": [
            {"name": "Cluster 1", "values": [2.1, 2.4, 1.9, 2.3, 2.6, 2.2]},
            {"name": "Cluster 2", "values": [3.5, 3.8, 3.2, 3.9, 3.6, 4.1]},
        ],
    },
    "volcano_plot": {
        "mode": "volcano_plot",
        "style_preset": "style_arial_clean",
        "locale": "en",
        "title": "Differential_Expression_Volcano",
        "output_dir": "path/to/new_output_folder",
        "x_label": "log_2 Fold Change",
        "y_label": "-log_{10}(FDR)",
        "fc_cutoff": 1.0,
        "p_cutoff": 0.05,
        "top_n_labels": 6,
        "input_file": "differential_results.xlsx",
        "gene_col": "Gene",
        "fc_col": "log2FC",
        "p_col": "FDR",
    },
    "forest_ablation_plot": {
        "mode": "forest_ablation_plot",
        "style_preset": "style_arial_clean",
        "color_scheme": "tol_muted",
        "locale": "en",
        "title": "Model_Ablation_Forest_CI",
        "output_dir": "path/to/new_output_folder",
        "x_label": "\\Delta AUROC (95% CI)",
        "null_value": 0.0,
        "items": [
            {"name": "Full Model", "estimate": 0.082, "ci_low": 0.064, "ci_high": 0.100},
            {"name": "Ablation 1", "estimate": 0.041, "ci_low": 0.022, "ci_high": 0.060},
        ],
    },
    "dose_response_4pl": {
        "mode": "dose_response_4pl",
        "style_preset": "style_publication_minimal",
        "color_scheme": "okabe_ito",
        "locale": "en",
        "title": "Dose_Response_IC50_4PL",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Concentration (nM)",
        "y_label": "Cell Viability (%)",
        "series": [
            {
                "name": "Compound 1",
                "x": [0.1, 1.0, 10.0, 100.0, 1000.0, 10000.0],
                "y": [99.2, 95.4, 68.1, 22.5, 7.8, 5.1],
            }
        ],
    },
    "free_energy_diagram": {
        "mode": "free_energy_diagram",
        "style_preset": "style_publication_minimal",
        "color_scheme": "okabe_ito",
        "locale": "en",
        "title": "Reaction_Free_Energy_Diagram",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Reaction Coordinate",
        "y_label": "Free Energy \\g(D)\\i(G) (eV)",
        "step_labels": ["*", "*OH", "*O", "*OOH", "O_2"],
        "pathways": [
            {"name": "Catalyst 1", "steps": [0.0, 0.82, 2.14, 3.48, 4.92]},
            {"name": "Catalyst 2", "steps": [0.0, 1.08, 2.62, 3.85, 4.92]},
        ],
    },
    "kaplan_meier_plot": {
        "mode": "kaplan_meier_plot",
        "style_preset": "style_publication_minimal",
        "color_scheme": "okabe_ito",
        "locale": "en",
        "title": "Kaplan_Meier_Survival",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Time (months)",
        "y_label": "Survival Probability",
        "show_ci": True,
        "show_censor": True,
        "show_risk_table": True,
        "groups": [
            {"name": "Targeted Therapy", "time": [2, 5, 9, 14, 18, 24, 30, 36], "event": [0, 1, 0, 1, 0, 0, 1, 0]},
            {"name": "Standard Care", "time": [1, 3, 6, 8, 11, 15, 20, 24], "event": [1, 1, 1, 0, 1, 1, 0, 1]},
        ],
    },
    "roc_pr_curve": {
        "mode": "roc_pr_curve",
        "style_preset": "style_arial_clean",
        "color_scheme": "okabe_ito",
        "locale": "en",
        "title": "Classifier_ROC_Comparison",
        "output_dir": "path/to/new_output_folder",
        "curve_kind": "roc",
        "show_optimal_point": True,
        "models": [
            {"name": "Multimodal GNN", "y_true": [0, 0, 0, 1, 1, 1], "y_score": [0.12, 0.28, 0.35, 0.72, 0.88, 0.94]},
            {"name": "Baseline MLP", "y_true": [0, 0, 0, 1, 1, 1], "y_score": [0.22, 0.48, 0.55, 0.52, 0.76, 0.81]},
        ],
    },
    "nmr_spectrum": {
        "mode": "nmr_spectrum",
        "style_preset": "style_publication_minimal",
        "locale": "en",
        "title": "Proton_NMR_Spectrum",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Chemical Shift \\g(d) (ppm)",
        "y_label": "Intensity (a.u.)",
        "series": [{"name": "1H NMR (400 MHz)", "file": "spectrum.jdx"}],
        "peaks": [{"ppm": 7.26, "label": "Ar-H (m)"}],
    },
    "broken_axis_plot": {
        "mode": "broken_axis_plot",
        "style_preset": "style_publication_minimal",
        "locale": "en",
        "title": "Broken_Axis_Comparison",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Time (h)",
        "y_label": "Concentration (\\g(m)M)",
        "x_breaks": [{"from": 12.0, "to": 120.0, "position_pct": 48.0}],
        "series": [{"name": "Release Profile", "x": [0, 2, 6, 10, 130, 160, 200], "y": [0.0, 18.5, 42.0, 56.2, 84.1, 91.5, 96.0]}],
    },
    "dual_x_optical_spectrum": {
        "mode": "dual_x_optical_spectrum",
        "style_preset": "style_publication_minimal",
        "locale": "en",
        "title": "UV_Vis_PL_Dual_X_Spectrum",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Wavelength (nm)",
        "y_label": "Normalized Intensity (a.u.)",
        "linked_top_x": {"label": "Photon Energy (eV)", "formula": "1239.84193/x"},
        "series": [{"name": "Absorption", "x": [350, 400, 450, 500, 550, 600, 650], "y": [0.95, 0.88, 0.72, 0.45, 0.12, 0.03, 0.01]}],
    },
    "ternary_diagram": {
        "mode": "ternary_diagram",
        "style_preset": "style_publication_minimal",
        "color_scheme": "okabe_ito",
        "locale": "en",
        "title": "Ternary_Phase_Diagram",
        "output_dir": "path/to/new_output_folder",
        "component_labels": ["SiO_2 (wt%)", "Al_2O_3 (wt%)", "CaO (wt%)"],
        "series": [{"name": "Single Phase", "a": [20, 35, 50], "b": [50, 40, 25], "c": [30, 25, 25]}],
    },
    "polar_radar_plot": {
        "mode": "polar_radar_plot",
        "subtype": "polar",
        "style_preset": "style_arial_clean",
        "color_scheme": "okabe_ito",
        "locale": "en",
        "title": "Polar_Radiation_Pattern",
        "output_dir": "path/to/new_output_folder",
        "series": [{"name": "H-Plane", "theta": [0, 45, 90, 135, 180, 225, 270, 315, 360], "r": [1.0, 0.78, 0.32, 0.55, 0.92, 0.55, 0.32, 0.78, 1.0]}],
    },
    "multi_track_profile": {
        "mode": "multi_track_profile",
        "style_preset": "style_arial_clean",
        "locale": "en",
        "title": "Multi_Track_Depth_Profile",
        "output_dir": "path/to/new_output_folder",
        "depth_label": "Depth (m)",
        "depth_invert": True,
        "horizons": [{"depth_start": 25.0, "depth_end": 40.0, "label": "Thermocline"}],
        "tracks": [
            {"name": "Temperature", "x_label": "Temp. (°C)", "depth": [0, 20, 35, 60, 100], "x": [24.2, 23.5, 16.0, 11.4, 9.8]},
            {"name": "Salinity", "x_label": "Salinity (PSU)", "depth": [0, 20, 35, 60, 100], "x": [34.1, 34.3, 34.9, 35.2, 35.4]},
        ],
    },
    "vector_quiver_field": {
        "mode": "vector_quiver_field",
        "style_preset": "style_arial_clean",
        "locale": "en",
        "title": "Velocity_Quiver_Field",
        "output_dir": "path/to/new_output_folder",
        "x_label": "\\i(x) (mm)",
        "y_label": "\\i(y) (mm)",
        "compute_magnitude_bg": True,
        "x": [-1.0, 0.0, 1.0, -1.0, 0.0, 1.0],
        "y": [-1.0, -1.0, -1.0, 1.0, 1.0, 1.0],
        "u": [1.0, 1.0, 1.0, -1.0, -1.0, -1.0],
        "v": [-1.0, 0.0, 1.0, -1.0, 0.0, 1.0],
    },
    "render_template": {
        "mode": "render_template",
        "title": "Discharge_From_LabTemplate",
        "output_dir": "path/to/new_output_folder",
        "template": {"path": "path/to/LabTemplate.otpu", "kind": "standard", "legacy_path": None},
        "theme": None,
        "preserve_template_style": True,
        "rescale": "auto",
        "missing": "error",
        "data": {
            "sheets": [
                {
                    "id": "Cycle",
                    "table": {"source": "path/to/cycle.csv", "header_row": 0},
                    "columns": [
                        {"id": "A", "source": "capacity", "designation": "X", "long_name": "Capacity", "units": "mAh/g"},
                        {"id": "B", "source": "voltage", "designation": "Y", "long_name": "Voltage", "units": "V"},
                    ],
                }
            ]
        },
        "bindings": [
            {"layer": 1, "plot": 1, "sheet": "Cycle", "x": "A", "y": "B", "plot_type": "?"}
        ],
        "verify_reopen": True,
    },
    "update_existing": {
        "mode": "update_existing",
        "title": "Refresh_Existing_Project",
        "source_opju": "path/to/ExistingProject.opju",
        "output_dir": "path/to/new_output_folder",
        "output_opju_name": "ExistingProject_updated.opju",
        "formula_policy": "protect",
        "missing": "error",
        "recalc": {"policy": "auto_only"},
        "rescale": "preserve",
        "clipping": "warn",
        "data": {
            "run": {"source": "path/to/new_data.csv", "header_row": 0}
        },
        "bindings": [
            {
                "book": "Book1",
                "sheet": "Sheet1",
                "source": "run",
                "strategy": "replace_truncate",
                "preserve_metadata": True,
                "columns": [
                    {"target": "A", "from": "X"},
                    {"target": "B", "from": "Y"},
                ],
            }
        ],
        "graphs": "affected",
        "verify_reopen": True,
        "writeback": {"enabled": False, "expected_sha256": None, "allow_clipped_writeback": False},
    },
    "compose_figure": {
        "mode": "compose_figure",
        "title": "Figure1_Composite",
        "layout_name": "ComposeFig",
        "output_dir": "path/to/new_output_folder",
        "journal_spec": "nature_double_183mm",
        "canvas": {"width_mm": 183.0, "height_mm": 135.0, "margin_mm": 3.0, "gap_mm": 3.0},
        "layout": {
            "type": "rows",
            "rows": [
                {"cols": 2, "col_ratios": [1.0, 1.0]},
                {"cols": 2, "col_ratios": [1.2, 0.8]},
            ],
            "row_ratios": [1.0, 1.0],
        },
        "panel_tags": {
            "enabled": True,
            "auto": True,
            "style": "paren_lower",
            "font": "Times New Roman",
            "bold": True,
            "size_pt": 10.0,
            "color": "#000000",
            "anchor": "slot_top_left",
            "offset_mm": [0.8, 0.4],
        },
        "panels": [
            {
                "panel_id": "panel_a",
                "kind": "opju_graph",
                "source_opju": "path/to/SourceA.opju",
                "graph_name": "Graph1",
                "row": 0,
                "col": 0,
            },
            {
                "panel_id": "panel_b",
                "kind": "opju_graph",
                "source_opju": "path/to/SourceB.opju",
                "graph_index": 0,
                "row": 0,
                "col": 1,
            },
            {
                "panel_id": "panel_c",
                "kind": "inline_chart_grammar",
                "row": 1,
                "col": 0,
                "spec": {
                    "mode": "chart_grammar",
                    "title": "Inline_Panel_C",
                    "panels": [
                        {
                            "panel_id": "c_main",
                            "x_axis": {"label": "Time", "unit": "h"},
                            "y1_axis": {"label": "Yield", "unit": "%"},
                            "layers": [
                                {
                                    "mark": "line_scatter",
                                    "series": [
                                        {"name": "Catalyst A", "x": [0, 2, 4, 6], "y": [10, 48, 79, 92]}
                                    ],
                                }
                            ],
                        }
                    ],
                },
            },
            {
                "panel_id": "panel_d",
                "kind": "image",
                "source_image": "path/to/microscopy_or_schematic.png",
                "row": 1,
                "col": 1,
            },
        ],
        "export": {"formats": ["tif"], "dpi": 300, "compression": "lzw", "crop": "page", "build_opju": True, "make_qa_preview": True},
        "verify_reopen": True,
    },
}

_GRAMMAR_MODES = (
    "bar_grouped_gradient",
    "bar_stacked",
    "bar_stacked_100pct",
    "dual_y_combo",
    "curve_with_inset",
    "electrochem_kinetics",
    "contour_pseudocolor_2d",
    "chart_grammar",
    "xy_fit_and_band",
    "bode_dual_panel",
    "stat_distribution",
    "matrix_heatmap",
    "stat_bar_dot_sig",
    "stat_violin_raincloud",
    "volcano_plot",
    "forest_ablation_plot",
    "free_energy_diagram",
    "dose_response_4pl",
    "kaplan_meier_plot",
    "roc_pr_curve",
    "nmr_spectrum",
    "broken_axis_plot",
    "dual_x_optical_spectrum",
    "ternary_diagram",
    "polar_radar_plot",
    "multi_track_profile",
    "vector_quiver_field",
)

GRAMMAR_SUBTYPE_ALIASES = (
    "pulse_align",
    "galvanostatic_dqdv",
    "ragone",
    "electrochem_kinetics:pulse_align",
    "electrochem_kinetics:galvanostatic_dqdv",
    "electrochem_kinetics:ragone",
    "polar_plot",
    "radar_plot",
    "polar_radar_plot:polar",
    "polar_radar_plot:radar",
)

ALL_INIT_TEMPLATE_MODES = sorted(
    set(TEMPLATES.keys()) | set(_GRAMMAR_MODES) | set(chart_grammar.SUPPORTED_GRAMMAR_MODES) | set(GRAMMAR_SUBTYPE_ALIASES)
)


def cmd_scan(args: argparse.Namespace) -> Dict[str, Any]:
    return _get_parsers().scan_directory(args.target)


def _inspect_tabular_fallback(target_p: Path) -> Dict[str, Any]:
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
    if sheet_names is not None:
        out["sheets"] = sheet_names
    return out


def cmd_inspect(args: argparse.Namespace) -> Dict[str, Any]:
    target_p = Path(args.target)
    if target_p.suffix.lower() in (".opju", ".opj"):
        return origin_builder.inspect_opju_origin(target_p)
    try:
        return _get_parsers().inspect_data_file(args.target)
    except ValueError:
        if target_p.exists() and target_p.suffix.lower() in (".csv", ".tsv", ".txt", ".xlsx", ".xls", ".xlsm"):
            return _inspect_tabular_fallback(target_p)
        raise


def _normalize_with_exclusions(
    x: np.ndarray,
    y: np.ndarray,
    normalize_each: bool,
    norm_exclude_windows: Optional[List[List[float]]] = None,
    clip_top_factor: Optional[float] = None,
) -> np.ndarray:
    """Pure-NumPy waterfall curve normalization (zero matplotlib dependency)."""
    if not normalize_each:
        return y.copy()
    ref_mask = np.ones(len(x), dtype=bool)
    if norm_exclude_windows:
        for w in norm_exclude_windows:
            lo, hi = min(w[0], w[1]), max(w[0], w[1])
            ref_mask &= ~((x >= lo) & (x <= hi))
    y_ref = y[ref_mask] if np.sum(ref_mask) >= 5 else y
    ymin_i = float(np.percentile(y_ref, 2.0))
    ymax_i = float(np.max(y_ref))
    span_i = max(ymax_i - ymin_i, 1e-9)
    y_norm = (y - ymin_i) / span_i
    if clip_top_factor is not None and clip_top_factor > 0:
        y_norm = np.minimum(y_norm, float(clip_top_factor))
    return y_norm


def _prepare_waterfall_curves(
    series_list: List[Dict[str, Any]],
    style: Dict[str, Any],
    *,
    x_window: Optional[Tuple[float, float]] = None,
    normalize_each: bool = True,
    offset_step: float = 1.18,
    norm_exclude_windows: Optional[List[List[float]]] = None,
    clip_top_factor: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Compute normalized & vertically stacked waterfall curves without touching matplotlib."""
    processed: List[Dict[str, Any]] = []
    for idx, item in enumerate(series_list):
        x = np.asarray(item["x"], dtype=float)
        y = np.asarray(item["y"], dtype=float)
        if x_window is not None:
            lo, hi = min(x_window), max(x_window)
            mask = (x >= lo) & (x <= hi)
            x, y = x[mask], y[mask]
        span_raw = max(float(np.max(y) - np.min(y)), 1e-9)
        y_norm = _normalize_with_exclusions(x, y, normalize_each, norm_exclude_windows, clip_top_factor)
        step_val = offset_step if normalize_each else offset_step * span_raw
        y_off = y_norm + idx * step_val
        processed.append(
            {
                "name": item["name"],
                # Preserve user-explicit colors; None lets build_waterfall_opju assign from its palette
                "color": item.get("color") or None,
                "x": x,
                "y_raw": y,
                "y_offset": y_off,
            }
        )
    return processed


def _load_explicit_preset_and_regions(cfg: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Require an explicit preset_file or inline regions_config/region_config.
    Never falls back silently to material-specific presets when no method/scheme is selected.
    """
    preset_spec = cfg.get("preset_file")
    inline_regions = cfg.get("regions_config")
    if inline_regions is None and "region_config" in cfg and "region" in cfg:
        inline_regions = {cfg["region"]: cfg["region_config"]}

    preset_data: Dict[str, Any] = {}
    if preset_spec and not str(preset_spec).startswith("<REQUIRED"):
        pf = Path(preset_spec)
        if not pf.is_absolute():
            pf = PRESET_DIR / pf
        if not pf.exists():
            raise FileNotFoundError(f"Configured preset_file not found: {pf}")
        preset_data = json.loads(pf.read_text(encoding="utf-8"))

    merged_regions = dict(preset_data.get("regions", {}))
    if isinstance(inline_regions, dict):
        merged_regions.update(inline_regions)

    if not merged_regions:
        raise ValueError(
            "No deconvolution preset or inline region_config selected. "
            "Follow Work Card 1 & 2: inspect your file (`inspect`) or run `raw_preview` first, "
            "then explicitly specify a matching `preset_file` or custom `regions_config`."
        )
    return preset_data, merged_regions


def _resolve_xps_charge_referencing(
    input_path: Path,
    cfg: Dict[str, Any],
    preset_data: Dict[str, Any],
    findings: List[Dict[str, str]],
    finding_region: str = "C1s",
    override_manual_shift: Optional[float] = None,
    default_auto: bool = True,
) -> Tuple[float, str, Optional[Dict[str, Any]]]:
    anchor_cfg = cfg.get("charge_anchor") or preset_data.get("charge_referencing", {}).get("primary_anchor")
    manual_raw = override_manual_shift if override_manual_shift is not None else cfg.get("charge_shift_eV")
    has_manual = manual_raw is not None
    manual_val = float(manual_raw) if has_manual else 0.0

    auto_setting = cfg.get("auto_charge_ref")
    use_auto = default_auto if auto_setting is None else bool(auto_setting)
    if override_manual_shift is not None or (auto_setting is False) or (has_manual and auto_setting is None):
        note = f"ManualShift({manual_val:+.2f}eV)" if has_manual else "ManualShift(+0.00eV, zero)"
        return manual_val, note, anchor_cfg

    if not use_auto:
        return manual_val, (f"ManualShift({manual_val:+.2f}eV)" if has_manual else "manual_or_zero"), anchor_cfg

    if not anchor_cfg:
        note = f"校正未确认(无锚点配置; 保留手动校正 {manual_val:+.2f}eV)" if has_manual else "校正未确认(无锚点配置; 保持 0.00eV)"
        findings.append({"level": "WARN_CHARGE_REF_UNCONFIRMED", "region": finding_region, "detail": note})
        return manual_val, note, None

    anc_raw = _get_parsers().parse_xps_avantage(input_path, anchor_cfg["region"])
    fb_ev = anchor_cfg.get("fallback_target_eV")
    fb_win = tuple(anchor_cfg.get("fallback_window_eV", [286.8, 293.5]))
    shift, raw_note = _get_fitting().auto_estimate_xps_charge_shift(
        anc_raw["x"],
        anc_raw["y"],
        target_eV=float(anchor_cfg["target_eV"]),
        search_window=tuple(anchor_cfg["search_window_eV"]),
        fallback_target_eV=float(fb_ev) if fb_ev is not None else None,
        fallback_window=fb_win,
    )

    if raw_note.startswith("PrimaryAnchor("):
        return shift, raw_note, anchor_cfg
    if raw_note.startswith("FALLBACK_Anchor("):
        findings.append({"level": "INFO_CHARGE_ANCHOR_FALLBACK", "region": finding_region, "detail": raw_note})
        return shift, raw_note, anchor_cfg

    if has_manual:
        note = f"校正未确认({raw_note}; 保留手动校正 {manual_val:+.2f}eV)"
        shift_out = manual_val
    else:
        note = f"校正未确认({raw_note}; 保持 0.00eV)"
        shift_out = 0.0
    findings.append({"level": "WARN_CHARGE_REF_UNCONFIRMED", "region": finding_region, "detail": note})
    return shift_out, note, anchor_cfg


def _resolve_capacity_axis_label(
    requested_label: Optional[str],
    cap_basis: str,
    findings: List[Dict[str, str]],
    origin_plain: bool = False,
) -> str:
    if cap_basis == "specific_mAh_g":
        canonical = "Specific Capacity (mAh g^-1)" if origin_plain else "Specific Capacity ($\\mathrm{mAh\\ g^{-1}}$)"
    else:
        canonical = "Capacity (mAh)"

    if requested_label:
        req_norm = requested_label.strip().lower()
        per_gram_tokens = ("/g", "g^-1", "g^{-1}", "g⁻¹")
        has_mah = "mah" in req_norm
        has_per_gram = any(tok in req_norm for tok in per_gram_tokens)
        is_compatible = (has_mah and has_per_gram) if cap_basis == "specific_mAh_g" else (
            has_mah and not has_per_gram and "specific" not in req_norm and "比容量" not in req_norm
        )
        if not is_compatible:
            findings.append(
                {
                    "level": "WARN_UNIT_LABEL_OVERRIDDEN",
                    "region": "Neware_Axis",
                    "detail": f"Configured x_label '{requested_label}' does not match calculation basis '{cap_basis}'; enforced '{canonical}'.",
                }
            )
            return canonical
        return canonical if origin_plain else requested_label
    return canonical


def _skipped_rendered_audit(
    reason: Optional[str] = None,
    offline_preview: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "schema_version": 1,
        "status": "skipped",
        "passed": True,
        "passed_file_integrity": True,
        "blocking_errors": [],
        "warnings": [],
        "findings": [],
        "files": {},
        "graphs": {},
        "aesthetics_hints": [],
    }
    if reason:
        out["skip_reason"] = str(reason)
    if isinstance(offline_preview, dict):
        out["offline_preview"] = offline_preview
        if isinstance(offline_preview.get("aesthetics_hints"), list):
            out["aesthetics_hints"] = list(offline_preview["aesthetics_hints"])
    return out


def _finalize_audit(
    out_dir: Path,
    payload: Dict[str, Any],
    expected_files: List[str],
    extra_findings: List[Dict[str, str]],
    do_origin: Optional[bool] = None,
    *,
    fail_on_semantic_errors: bool = False,
    rendered_audit: Optional[Dict[str, Any]] = None,
    origin_extension_receipt: Optional[Dict[str, Any]] = None,
    native_origin_used: Optional[bool] = None,
) -> Dict[str, Any]:
    file_issues = validator.verify_deliverable_files(expected_files)
    all_findings = extra_findings + file_issues
    passed_integrity = not any(str(f.get("level", "")).startswith("ERROR_") for f in file_issues)
    first_semantic_code: Optional[str] = None
    for f in extra_findings:
        if not isinstance(f, dict):
            continue
        lvl_s = str(f.get("level", "")).strip()
        code_s = str(f.get("code", "")).strip()
        if code_s.startswith("ERR_") or code_s.startswith("ERROR_"):
            first_semantic_code = code_s
            break
        if lvl_s.startswith("ERROR_"):
            first_semantic_code = lvl_s
            break
    has_blocking_semantic = first_semantic_code is not None

    def _inspect_audit_dict(aud: Any) -> Tuple[bool, Optional[str], bool]:
        if not isinstance(aud, dict):
            return False, None, True
        st_v = str(aud.get("status") or "").strip().lower()
        blk = [f for f in (aud.get("blocking_errors") or []) if isinstance(f, dict)]
        if not blk:
            blk = [
                f
                for f in (aud.get("findings") or [])
                if isinstance(f, dict) and str(f.get("level") or "").strip().lower() == "error"
            ]
        fi_ok = aud.get("passed_file_integrity") is not False
        failed = (
            st_v == "error"
            or aud.get("passed") is False
            or (not fi_ok)
            or bool(blk)
        )
        first_c: Optional[str] = None
        if blk and blk[0].get("code"):
            first_c = str(blk[0]["code"])
        return failed, first_c, fi_ok

    ra_failed, ra_first_code, ra_fi_ok = _inspect_audit_dict(rendered_audit)
    if not ra_fi_ok:
        passed_integrity = False

    off_aud = payload.get("offline_preview_audit")
    off_failed, off_first_code, off_fi_ok = _inspect_audit_dict(off_aud)
    if not off_fi_ok:
        passed_integrity = False

    ext_failed = False
    ext_err_code: Optional[str] = None
    if isinstance(origin_extension_receipt, dict):
        ext_st = str(origin_extension_receipt.get("status") or "").strip().lower()
        if ext_st in ("rejected", "failed"):
            ext_failed = True
            if origin_extension_receipt.get("error_code"):
                ext_err_code = str(origin_extension_receipt["error_code"])

    if ra_failed or off_failed or ext_failed:
        payload["status"] = "error"
        if not payload.get("error_code"):
            payload["error_code"] = ext_err_code or ra_first_code or off_first_code
    elif fail_on_semantic_errors and (
        not passed_integrity or has_blocking_semantic or payload.get("status") == "error"
    ):
        payload["status"] = "error"
        if not payload.get("error_code"):
            if first_semantic_code:
                payload["error_code"] = first_semantic_code
            elif not passed_integrity:
                for fi in file_issues:
                    fl = str(fi.get("level", "")).strip()
                    if fl.startswith("ERROR_"):
                        payload["error_code"] = fl
                        break
    elif not passed_integrity:
        payload["status"] = "failed_integrity"

    if do_origin is False or ("opju" in payload and payload["opju"] is None):
        payload["opju"] = None
        payload.setdefault("skipped_formats", [])
        if "opju" not in payload["skipped_formats"]:
            payload["skipped_formats"].append("opju")

    final_st = str(payload.get("status") or "").strip().lower()
    if native_origin_used is not None:
        native_executed = bool(native_origin_used)
    elif final_st == "preflight_only":
        native_executed = False
    elif do_origin is not None:
        native_executed = bool(do_origin)
    else:
        native_executed = False

    if final_st == "preflight_only":
        exec_mode = "preflight_only"
    elif native_executed:
        exec_mode = "origin_native"
    elif payload.get("execution_mode") == "offline_preview":
        exec_mode = "offline_preview"
    elif final_st in ("error", "failed_integrity"):
        exec_mode = "error"
    elif payload.get("execution_mode"):
        exec_mode = str(payload["execution_mode"])
    elif do_origin is False:
        exec_mode = "offline_preview"
    else:
        exec_mode = "origin_native"
        native_executed = True

    payload["execution_mode"] = exec_mode
    payload["native_origin_executed"] = native_executed

    audit_obj: Dict[str, Any] = {
        "execution_mode": exec_mode,
        "native_origin_executed": native_executed,
        "passed_file_integrity": passed_integrity,
        "passed_semantic_audit": (not has_blocking_semantic) and (not ra_failed) and (not off_failed) and (not ext_failed),
        "finding_count": len(all_findings),
        "findings": all_findings,
    }
    if rendered_audit is not None:
        audit_obj["rendered_audit"] = rendered_audit
    if isinstance(off_aud, dict):
        audit_obj["offline_preview_audit"] = off_aud
    if origin_extension_receipt is not None:
        audit_obj["origin_extension"] = origin_extension_receipt

    audit_path = out_dir / "quality_audit.json"
    audit_path.write_text(json.dumps(audit_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    if rendered_audit is not None:
        payload["rendered_audit"] = rendered_audit
    if origin_extension_receipt is not None:
        payload["origin_extension"] = origin_extension_receipt
    payload["quality_audit"] = audit_obj
    payload["quality_audit_file"] = str(audit_path)
    return payload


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
    {"input_file", "matrix_file", "file_path", "file", "isotherm_file", "psd_file"}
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
        # Cross-drive path on Windows: fall back to POSIX-style absolute path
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
        sp_s = node["style_preset"].strip()
        sp_p = Path(sp_s)
        builtin_sp_aliases = {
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
        }
        is_builtin_sp = sp_s in builtin_sp_aliases or (
            not sp_p.is_absolute() and ((PRESET_DIR / sp_p).exists() or (PRESET_DIR / f"{sp_s}.json").exists())
        )
        if not is_builtin_sp:
            cand_sp = sp_p if sp_p.is_absolute() else ((orig_base_dir / sp_p) if orig_base_dir else sp_p)
            if cand_sp.exists() or (not sp_p.is_absolute() and sp_p.exists()):
                node["style_preset"] = _relativize_for_repro(sp_s, orig_base_dir, repro_dir)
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

    # `preset_file`: keep bare filenames that resolve directly inside PRESET_DIR intact
    pf_val = node.get("preset_file")
    if isinstance(pf_val, str) and pf_val.strip() and not _is_placeholder_path(pf_val):
        pf_p = Path(pf_val.strip())
        if not pf_p.is_absolute() and not (PRESET_DIR / pf_p).exists():
            fp = f"{prefix}.preset_file" if prefix else "preset_file"
            node["preset_file"] = str(_resolve_config_data_path(pf_val, base_dir, findings, field_name=fp))

    # `style_preset`: keep built-in aliases and PRESET_DIR files intact; resolve custom relative JSON paths
    if prefix == "" and isinstance(node.get("style_preset"), str) and node["style_preset"].strip():
        sp_s = node["style_preset"].strip()
        sp_p = Path(sp_s)
        builtin_sp_aliases = {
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
        }
        is_builtin_sp = sp_s in builtin_sp_aliases or (
            not sp_p.is_absolute() and ((PRESET_DIR / sp_p).exists() or (PRESET_DIR / f"{sp_s}.json").exists())
        )
        if not is_builtin_sp and not sp_p.is_absolute() and ((base_dir / sp_p).exists() or sp_p.exists()):
            node["style_preset"] = str(_resolve_config_data_path(sp_s, base_dir, findings, field_name="style_preset"))

    # Declarative `data.source`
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


def _collect_config_file_refs(node: Any, *, prefix: str = "") -> List[Tuple[str, str]]:
    """Collect `(field_path, raw_path_or_placeholder)` pairs for dry-run `validate` checks on domain modes."""
    refs: List[Tuple[str, str]] = []
    if not isinstance(node, dict):
        return refs

    for k in _CONFIG_SCALAR_PATH_KEYS:
        val = node.get(k)
        if isinstance(val, str) and val.strip():
            refs.append((f"{prefix}.{k}" if prefix else k, val.strip()))

    pf_val = node.get("preset_file")
    if isinstance(pf_val, str) and pf_val.strip():
        refs.append((f"{prefix}.preset_file" if prefix else "preset_file", pf_val.strip()))

    for lk in _CONFIG_LIST_PATH_KEYS:
        lv = node.get(lk)
        if isinstance(lv, list):
            for idx, it in enumerate(lv):
                if isinstance(it, str) and it.strip():
                    refs.append((f"{prefix}.{lk}[{idx}]" if prefix else f"{lk}[{idx}]", it.strip()))

    for dk in _CONFIG_NESTED_DICT_KEYS:
        sub = node.get(dk)
        if isinstance(sub, dict):
            refs.extend(_collect_config_file_refs(sub, prefix=(f"{prefix}.{dk}" if prefix else dk)))

    for lst_k in _CONFIG_NESTED_LIST_KEYS:
        sub_l = node.get(lst_k)
        if isinstance(sub_l, list):
            for idx, item in enumerate(sub_l):
                if isinstance(item, dict):
                    refs.extend(
                        _collect_config_file_refs(
                            item, prefix=(f"{prefix}.{lst_k}[{idx}]" if prefix else f"{lst_k}[{idx}]")
                        )
                    )
    return refs


def _extract_1d_xy_from_file_item(
    item: Dict[str, Any],
    parent_block: Dict[str, Any],
    *,
    base_dir: Optional[Path] = None,
    findings: Optional[List[Dict[str, str]]] = None,
) -> Tuple[List[float], List[float]]:
    """Load numeric `(x, y)` arrays from a tabular/EIS/Neware/XRD/FTIR/XY file referenced by a series spec."""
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
            yk = str(item.get("y_key") or ("s21_db" if dp.get("s21_db") else "s11_db"))
            f_scale = float(item.get("freq_scale", 1e-9))
            return [float(v) * f_scale for v in dp["freq_hz"]], [float(v) for v in dp[yk]]
        if "steps" in dp and dp.get("metrics"):
            mk = str(item.get("metric") or next(iter(dp["metrics"].keys())))
            m_entry = dp["metrics"][mk]
            yv_m = m_entry["mean"] if isinstance(m_entry, dict) and "mean" in m_entry else m_entry
            return [float(v) for v in dp["steps"]], [float(v) for v in yv_m]

    if ext in (".xlsx", ".xlsm", ".xls", ".csv", ".tsv"):
        df = _load_plain_tabular_sheet(
            fpath,
            sheet=item.get("sheet", parent_block.get("sheet", 0)),
            header_row=item.get("header_row", parent_block.get("header_row", 0)),
        )
        xc_ref = item.get("x_col", parent_block.get("x_col", 0))
        yc_ref = item.get("y_col", parent_block.get("y_col", 1))
        xc = _resolve_df_col_name(df, xc_ref)
        yc = _resolve_df_col_name(df, yc_ref)
        xv = pd.to_numeric(df[xc], errors="coerce").to_numpy(dtype=float)
        yv = pd.to_numeric(df[yc], errors="coerce").to_numpy(dtype=float)
        m = np.isfinite(xv) & np.isfinite(yv)
        return xv[m].tolist(), yv[m].tolist()

    pr_xy = _get_parsers().parse_xy_text(
        fpath,
        despike=bool(item.get("despike", False)),
        x_col=int(item.get("x_col", parent_block.get("x_col", 0))),
        y_col=int(item.get("y_col", parent_block.get("y_col", 1))),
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
    """Load tabular sheet and aggregate replicates / filter / normalize via `electrochem_transforms.extract_table_series`."""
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

        xc_name = _resolve_df_col_name(df, block["x_col"])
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
                yc_name = _resolve_df_col_name(df, yc_ref)
                yv = pd.to_numeric(df[yc_name], errors="coerce").to_numpy(dtype=float)
                if not bool(np.all(np.isfinite(yv))):
                    can_fast_path = False
                    break
                extracted_mat.append(yv.tolist())
                ye_ref = sp.get("y_err")
                if ye_ref is not None and isinstance(ye_ref, (str, int)):
                    ye_name = _resolve_df_col_name(df, ye_ref)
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
    and `loaded_tables` using `electrochem_transforms` before calling `chart_grammar.compile_config_to_figure_spec`.
    """
    import pandas as pd

    work_cfg = copy.deepcopy(cfg)
    if not work_cfg.get("mode") and (isinstance(work_cfg.get("data"), dict) or work_cfg.get("panels")):
        work_cfg["mode"] = "chart_grammar"
    mode = str(work_cfg["mode"]).strip()
    loaded_tables: Dict[str, Any] = {}
    summary_tables: Dict[str, Any] = {}
    audit_notes: List[str] = list(work_cfg.get("audit_notes", []))

    # 0. Lightweight declarative `data` contract loader (strict read-only; zero discipline imports)
    cfg_base_dir: Optional[Path] = Path(work_cfg["_config_dir"]) if work_cfg.get("_config_dir") else None
    if cfg_base_dir is not None:
        _resolve_config_relative_paths_in_place(work_cfg, cfg_base_dir, findings)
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
        xc = _resolve_df_col_name(df_d, data_blk["x"])
        yc = _resolve_df_col_name(df_d, data_blk["y"])
        err_c = _resolve_df_col_name(df_d, data_blk["y_error"]) if data_blk.get("y_error") is not None else None
        grp_c = _resolve_df_col_name(df_d, data_blk["group"]) if data_blk.get("group") is not None else None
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
                # For line_scatter with `values` populated by extract_table_series, alias `y`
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

        # subtype == "ragone"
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
                pre_sub, sub_lt, sub_st, sub_notes = _preload_grammar_config_data(sub_c, findings)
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

    # 7. xy_fit_and_band / dose_response_4pl: load external XY series if file-backed (curve_models fitting runs in chart_grammar)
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

    # 8. bode_dual_panel: parse EIS files and extract freq/|Z|/phase for Bode plot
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

    # 9. stat_distribution: load columns from summary Excel or long-table groupby
    if mode == "stat_distribution":
        import pandas as pd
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

    # 10. matrix_heatmap: load 2D matrix for contour/heatmap rendering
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
                    import pandas as pd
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

        # Populate file-backed 1D/ternary/polar/track series when inline arrays are omitted
        for s_it in work_cfg.get("series", work_cfg.get("curves", [])):
            if isinstance(s_it, dict) and s_it.get("file"):
                if mode == "ternary_diagram" and s_it.get("a") is None:
                    df_t = _load_plain_tabular_sheet(
                        s_it["file"],
                        sheet=s_it.get("sheet", work_cfg.get("sheet", 0)),
                        header_row=s_it.get("header_row", work_cfg.get("header_row", 0)),
                    )
                    ac = _resolve_df_col_name(df_t, s_it.get("a_col", work_cfg.get("a_col", 0)))
                    bc = _resolve_df_col_name(df_t, s_it.get("b_col", work_cfg.get("b_col", 1)))
                    cc = _resolve_df_col_name(df_t, s_it.get("c_col", work_cfg.get("c_col", 2)))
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

        # Auto-extract structured tables from `df_cs` for tabular CSV/Excel inputs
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
                ac = _resolve_df_col_name(df_cs, work_cfg.get("a_col", 0))
                bc = _resolve_df_col_name(df_cs, work_cfg.get("b_col", 1))
                cc = _resolve_df_col_name(df_cs, work_cfg.get("c_col", 2))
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
                xc = _resolve_df_col_name(df_cs, work_cfg.get("x_col", cols_lower.get("x", 0)))
                yc = _resolve_df_col_name(df_cs, work_cfg.get("y_col", cols_lower.get("y", 1)))
                uc = _resolve_df_col_name(df_cs, work_cfg.get("u_col", cols_lower.get("u", 2)))
                vc = _resolve_df_col_name(df_cs, work_cfg.get("v_col", cols_lower.get("v", 3)))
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


_EXT_ALLOWED_KEYS = frozenset({"schema_version", "kind", "path", "sha256", "stage", "graphs"})
_EXT_MAX_BYTES = 65536
_EXT_MAX_STATEMENTS = 128
_EXT_DEFAULT_TIMEOUT_SEC = 10.0
_EXT_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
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
    `python -I -S` child subprocess (empty temp cwd, minimal env, no COM/network, timeout, 64 KiB
    stdout cap) and validate every returned patch against the shared 17-property allowlist.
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
                [sys.executable, "-I", "-S", str(runner_py), str(hook_py)],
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
        or mode in _GRAMMAR_MODES
        or mode in chart_grammar.SUPPORTED_GRAMMAR_MODES
        or mode in GRAMMAR_SUBTYPE_ALIASES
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


def _resolve_theme_name_and_base_dir(
    cfg: Dict[str, Any],
    ps_norm: Optional[Dict[str, Any]],
) -> Tuple[Optional[str], Optional[str | Path]]:
    """Resolve effective theme token and its relative base_dir (paper_style.base_theme resolves relative to paper_style.json)."""
    if cfg.get("style_preset"):
        return str(cfg["style_preset"]), cfg.get("_config_dir")
    if ps_norm and ps_norm.get("base_theme"):
        ps_src = ps_norm.get("_source_path")
        return str(ps_norm["base_theme"]), (Path(ps_src).parent if ps_src else cfg.get("_config_dir"))
    return None, cfg.get("_config_dir")


def _run_grammar_mode(
    cfg: Dict[str, Any],
    out_dir: Path,
    raw_out_dir: Path,
    skip_origin: bool,
    findings: List[Dict[str, str]],
    *,
    origin_extension: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Execute declarative Chart Grammar modes end-to-end via OriginPro native rendering + Source Data export."""
    ps_raw = cfg.get("paper_style")
    ps_norm: Optional[Dict[str, Any]] = None
    if ps_raw is not None and not (isinstance(ps_raw, dict) and not ps_raw):
        ps_norm = origin_theme.load_paper_style(ps_raw, base_dir=cfg.get("_config_dir"))

    style_name, style_base_dir = _resolve_theme_name_and_base_dir(cfg, ps_norm)
    style_g = origin_theme.load_theme(style_name, base_dir=style_base_dir)
    if ps_norm is not None:
        style_g = origin_theme.apply_paper_style_to_theme(style_g, ps_norm)
    js_name = cfg.get("journal_spec") or (ps_norm.get("journal_spec") if ps_norm else None)
    apply_js_fn = getattr(origin_theme, "apply_journal_spec", None)
    if js_name and callable(apply_js_fn):
        style_g = apply_js_fn(style_g, js_name)
    if isinstance(cfg.get("style_overrides"), dict) and cfg["style_overrides"]:
        style_g = origin_theme.apply_style_overrides_to_theme(style_g, cfg["style_overrides"])
    origin_builder.set_active_style(style_g)
    work_cfg, loaded_tables, summary_tables, audit_notes = _preload_grammar_config_data(cfg, findings)
    if ps_norm is not None:
        work_cfg["paper_style"] = ps_norm
    if js_name and not work_cfg.get("journal_spec"):
        work_cfg["journal_spec"] = js_name
    fig_spec = chart_grammar.compile_config_to_figure_spec(work_cfg, loaded_tables=loaded_tables)

    exp_spec = origin_theme.resolve_export_spec(cfg, journal_spec=js_name)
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

    for audit_attr in (
        "validate_plot_data_contract",
        "audit_statistical_rigor",
        "audit_survival_and_roc",
        "audit_figure_axes",
        "audit_figure_layout",
    ):
        stat_audit_fn = getattr(validator, audit_attr, None)
        if callable(stat_audit_fn):
            try:
                if audit_attr == "validate_plot_data_contract":
                    stat_findings = stat_audit_fn(work_cfg, fig_spec)
                elif audit_attr == "audit_survival_and_roc":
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
                            if sf.get("message") or sf.get("detail"):
                                audit_notes.append(str(sf.get("message") or sf.get("detail")))
            except Exception:
                pass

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
            rendered_audit = audit_deliv_fn(
                deliv_files,
                fig_spec=fig_spec,
                export_spec=exp_spec,
                opju_snapshot=render_res.get("opju_snapshot"),
                layout_plan=layout_plan_obj,
            )
        do_origin_flag = bool(opju_path is not None)
        exec_mode_str = "origin_native"
    else:
        opju_path = None
        do_origin_flag = False
        exec_mode_str = "offline_preview"
        repro_cfg = _build_portable_repro_config(cfg, out_dir)
        repro_p = out_dir / f"{stem}_repro_config.json"
        repro_p.write_text(json.dumps(repro_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        repro_config_path = str(repro_p)
        expected_files.append(repro_config_path)

        try:
            pl_mod = _get_plotter()
            preview_figs = pl_mod.render_figure_spec_offline_preview(
                fig_spec,
                out_dir,
                stem=stem,
                export_spec=exp_spec,
                layout_plan=layout_plan_obj,
                style=style_g,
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


_RENDER_TEMPLATE_ALLOWED_KEYS = frozenset(
    {
        "mode",
        "render_path",
        "title",
        "output_dir",
        "template",
        "theme",
        "preserve_template_style",
        "rescale",
        "missing",
        "data",
        "plots_per_layer",
        "bindings",
        "verify_bindings",
        "axes",
        "style_preset",
        "paper_style",
        "apply_paper_style_colors",
        "journal_spec",
        "style_overrides",
        "export",
        "export_spec",
        "export_pdf",
        "export_png",
        "build_opju",
        "tif_dpi",
        "margin_mode",
        "verify_reopen",
        "origin_extension",
        "locale",
        "meta",
        "_config_dir",
    }
)

_UPDATE_EXISTING_ALLOWED_KEYS = frozenset(
    {
        "mode",
        "render_path",
        "title",
        "source_opju",
        "output_dir",
        "output_opju_name",
        "formula_policy",
        "missing",
        "recalc",
        "rescale",
        "clipping",
        "data",
        "bindings",
        "graphs",
        "verify_reopen",
        "writeback",
        "origin_extension",
        "export",
        "export_spec",
        "export_pdf",
        "export_png",
        "build_opju",
        "tif_dpi",
        "margin_mode",
        "style_preset",
        "paper_style",
        "journal_spec",
        "style_overrides",
        "locale",
        "meta",
        "_config_dir",
    }
)

_VALID_COL_DESIGNATIONS = frozenset({"X", "Y", "Z", "XErr", "YErr", "L", "None"})
_SHA256_LOWER_RE = re.compile(r"^[0-9a-f]{64}$")


def _resolve_asset_path(raw_path: str, base_dir: Path) -> Path:
    p = Path(str(raw_path).strip())
    return p.resolve() if p.is_absolute() else (Path(base_dir) / p).resolve()


def _normalize_finding_list(raw_items: Any, default_level: str = "INFO_NATIVE") -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if not isinstance(raw_items, (list, tuple)):
        return out
    for it in raw_items:
        if isinstance(it, dict):
            entry = {str(k): str(v) for k, v in it.items() if v is not None}
            if "level" not in entry:
                code_v = entry.get("code", "")
                if code_v.startswith("ERR_"):
                    entry["level"] = f"ERROR_{code_v[4:]}"
                elif code_v.startswith("WARN_"):
                    entry["level"] = code_v
                else:
                    entry["level"] = default_level
            out.append(entry)
        elif it is not None and str(it).strip():
            txt = str(it).strip()
            lvl = f"ERROR_{txt.split(':', 1)[0][4:]}" if txt.startswith("ERR_") else default_level
            out.append({"level": lvl, "detail": txt})
    return out


def _require_strict_bool(
    mapping: Dict[str, Any],
    key: str,
    *,
    default: bool,
    label: Optional[str] = None,
) -> bool:
    """Strictly require a real JSON boolean (rejecting truthy string coercions like 'false' -> True)."""
    if key not in mapping or mapping[key] is None:
        return default
    val = mapping[key]
    if not isinstance(val, bool):
        field_name = label or key
        raise TypeError(
            f"Boolean flag '{field_name}' must be true or false (bool), got {type(val).__name__}: {val!r}."
        )
    return val


def validate_render_template_config(
    cfg: Dict[str, Any],
    *,
    base_dir: Path,
    origin_version: Optional[float] = None,
) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """
    Validate and normalize a `mode == 'render_template'` task config, load all strict
    row-preserving tables (zero discipline-pack imports), and verify template/theme assets.
    """
    if not isinstance(cfg, dict):
        raise TypeError(f"render_template config must be a dict, got {type(cfg).__name__}.")
    unknown_keys = sorted(k for k in cfg.keys() if k not in _RENDER_TEMPLATE_ALLOWED_KEYS)
    if unknown_keys:
        raise ValueError(f"Unknown top-level key(s) in render_template config: {unknown_keys}")

    norm = copy.deepcopy(cfg)
    norm["mode"] = "render_template"
    norm["title"] = str(norm.get("title") or "SciOrigin_Template").strip() or "SciOrigin_Template"
    preserve_style = _require_strict_bool(norm, "preserve_template_style", default=True)
    norm["preserve_template_style"] = preserve_style
    verify_reopen = _require_strict_bool(norm, "verify_reopen", default=True)
    norm["verify_reopen"] = verify_reopen
    verify_bindings = _require_strict_bool(norm, "verify_bindings", default=True)
    norm["verify_bindings"] = verify_bindings

    rescale = str(norm.get("rescale", "auto")).strip().lower()
    if rescale not in ("auto", "x", "y", "none"):
        raise ValueError(f"Unsupported rescale mode {rescale!r}; expected 'auto', 'x', 'y', or 'none'.")
    norm["rescale"] = rescale

    missing = str(norm.get("missing", "error")).strip().lower()
    if missing not in ("error", "keep"):
        raise ValueError(f"Unsupported missing policy {missing!r}; expected 'error' or 'keep'.")
    norm["missing"] = missing

    # Template & Theme validation
    raw_tpl = norm.get("template")
    raw_thm = norm.get("theme")
    has_tpl = raw_tpl is not None and (not isinstance(raw_tpl, str) or raw_tpl.strip() != "")
    has_thm = raw_thm is not None and str(raw_thm).strip() != ""
    if not has_tpl and not has_thm:
        raise ValueError(
            "ERR_TEMPLATE_OR_THEME_REQUIRED: render_template requires at least one of 'template' (.otpu/.otp) or 'theme' (.oth)."
        )

    template_sha256: Optional[str] = None
    tpl_kind = "theme_only"
    if has_tpl:
        if isinstance(raw_tpl, str):
            tpl_obj: Dict[str, Any] = {"path": raw_tpl.strip(), "kind": "standard", "legacy_path": None}
        elif isinstance(raw_tpl, dict):
            bad_tk = sorted(k for k in raw_tpl.keys() if k not in ("path", "kind", "legacy_path"))
            if bad_tk:
                raise ValueError(f"Unknown key(s) in template object: {bad_tk}")
            tpl_obj = {
                "path": str(raw_tpl.get("path") or "").strip(),
                "kind": str(raw_tpl.get("kind") or "standard").strip().lower(),
                "legacy_path": str(raw_tpl["legacy_path"]).strip() if raw_tpl.get("legacy_path") else None,
            }
        else:
            raise TypeError(f"template must be a path string, object, or null; got {type(raw_tpl).__name__}.")
        if not tpl_obj["path"]:
            raise ValueError("ERR_ASSET_NOT_FOUND: template.path cannot be empty.")
        if tpl_obj["kind"] not in ("standard", "cloneable"):
            raise ValueError(f"Unsupported template.kind {tpl_obj['kind']!r}; expected 'standard' or 'cloneable'.")
        tpl_p = _resolve_asset_path(tpl_obj["path"], base_dir)
        if tpl_p.suffix.lower() not in (".otpu", ".otp"):
            raise ValueError(f"template.path must have .otpu or .otp suffix, got {tpl_p.name!r}.")
        if not tpl_p.exists():
            raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Template file not found: {tpl_p}")
        tpl_obj["path"] = str(tpl_p)
        template_sha256 = _sha256_file(tpl_p)

        if tpl_obj["legacy_path"]:
            leg_p = _resolve_asset_path(tpl_obj["legacy_path"], base_dir)
            if leg_p.suffix.lower() != ".otp":
                raise ValueError(f"template.legacy_path must have .otp suffix, got {leg_p.name!r}.")
            if not leg_p.exists():
                raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Legacy template file not found: {leg_p}")
            tpl_obj["legacy_path"] = str(leg_p)

        if origin_version is not None and float(origin_version) < 9.5:
            if tpl_p.suffix.lower() == ".otpu" and not tpl_obj["legacy_path"]:
                raise ValueError(
                    f"ERR_LEGACY_OTPU_UNSUPPORTED: Origin {origin_version} (<9.5) cannot load .otpu without a .otp legacy_path."
                )
        norm["template"] = tpl_obj
        tpl_kind = tpl_obj["kind"]
    else:
        norm["template"] = None

    theme_sha256: Optional[str] = None
    if has_thm:
        if not isinstance(raw_thm, str):
            raise TypeError(f"theme must be a .oth path string or null, got {type(raw_thm).__name__}.")
        thm_p = _resolve_asset_path(raw_thm, base_dir)
        if thm_p.suffix.lower() != ".oth":
            raise ValueError(f"theme path must have .oth suffix, got {thm_p.name!r}.")
        if not thm_p.exists():
            raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Theme file not found: {thm_p}")
        norm["theme"] = str(thm_p)
        theme_sha256 = _sha256_file(thm_p)
    else:
        norm["theme"] = None

    # Data sheets & strict row-preserving table loading
    data_blk = norm.get("data")
    if not isinstance(data_blk, dict) or not isinstance(data_blk.get("sheets"), list) or not data_blk["sheets"]:
        raise ValueError("render_template requires data.sheets as a non-empty list of SheetSpec objects.")

    loaded_tables: Dict[str, Dict[str, Any]] = {}
    sheet_col_ids: Dict[str, set[str]] = {}
    norm_sheets: List[Dict[str, Any]] = []
    for s_idx, sh in enumerate(data_blk["sheets"]):
        if not isinstance(sh, dict):
            raise TypeError(f"data.sheets[{s_idx}] must be a dict.")
        sh_id = str(sh.get("id") or "").strip()
        if not sh_id:
            raise ValueError(f"data.sheets[{s_idx}].id must be a non-empty string.")
        if sh_id in sheet_col_ids:
            raise ValueError(f"Duplicate sheet id {sh_id!r} in data.sheets.")
        cols_spec = sh.get("columns")
        if not isinstance(cols_spec, list) or not cols_spec:
            raise ValueError(f"data.sheets[{s_idx}] ({sh_id!r}) requires a non-empty 'columns' list.")
        seen_cids: set[str] = set()
        selected_refs: List[Any] = []
        norm_cols: List[Dict[str, Any]] = []
        for c_idx, c_spec in enumerate(cols_spec):
            if not isinstance(c_spec, dict):
                raise TypeError(f"data.sheets[{s_idx}].columns[{c_idx}] must be a dict.")
            cid = str(c_spec.get("id") or "").strip()
            if not cid:
                raise ValueError(f"data.sheets[{s_idx}].columns[{c_idx}].id must be a non-empty string.")
            if cid in seen_cids:
                raise ValueError(f"Duplicate column id {cid!r} in sheet {sh_id!r}.")
            if "source" not in c_spec or c_spec["source"] is None or isinstance(c_spec["source"], bool):
                raise ValueError(
                    f"data.sheets[{s_idx}].columns[{c_idx}].source must be a column name string or 0-based int."
                )
            desig = str(c_spec.get("designation") or "Y").strip()
            if desig not in _VALID_COL_DESIGNATIONS:
                raise ValueError(
                    f"Unsupported designation {desig!r} for {sh_id}.{cid}; expected one of {sorted(_VALID_COL_DESIGNATIONS)}."
                )
            seen_cids.add(cid)
            selected_refs.append(c_spec["source"])
            norm_cols.append(
                {
                    "id": cid,
                    "source": c_spec["source"],
                    "designation": desig,
                    "long_name": str(c_spec["long_name"]) if c_spec.get("long_name") is not None else None,
                    "units": str(c_spec["units"]) if c_spec.get("units") is not None else None,
                    "comments": str(c_spec["comments"]) if c_spec.get("comments") is not None else None,
                }
            )
        tbl_dict = _load_strict_tabular_table(
            sh.get("table"),
            base_dir=base_dir,
            missing=missing,
            selected_columns=selected_refs,
        )
        loaded_tables[sh_id] = tbl_dict
        sheet_col_ids[sh_id] = seen_cids
        norm_sheets.append({"id": sh_id, "table": sh.get("table"), "columns": norm_cols})
    norm["data"] = {"sheets": norm_sheets}

    # Optional plots_per_layer
    ppl = norm.get("plots_per_layer")
    if ppl is not None:
        if not isinstance(ppl, list) or not ppl:
            raise ValueError("plots_per_layer must be null or a non-empty list of non-negative ints.")
        for p_i, cnt in enumerate(ppl):
            if isinstance(cnt, bool) or not isinstance(cnt, int) or cnt < 0:
                raise ValueError(f"plots_per_layer[{p_i}] must be an int >= 0, got {cnt!r}.")

    # Paper style normalization (optional)
    ps_raw = norm.get("paper_style")
    ps_norm: Optional[Dict[str, Any]] = None
    if ps_raw is not None and not (isinstance(ps_raw, dict) and not ps_raw):
        ps_norm = origin_theme.load_paper_style(ps_raw, base_dir=base_dir)
        norm["paper_style"] = ps_norm

    # Bindings validation
    raw_bindings = norm.get("bindings")
    if raw_bindings is None:
        raw_bindings = []
    if not isinstance(raw_bindings, list):
        raise TypeError("bindings must be a list of PlotBinding dicts.")
    if tpl_kind in ("standard", "theme_only") and not raw_bindings:
        raise ValueError("render_template requires non-empty 'bindings' for standard templates or theme-only runs.")
    if tpl_kind == "cloneable" and verify_bindings and not raw_bindings:
        raise ValueError(
            "Cloneable template requires 'bindings' as post-clone verification contract (or explicitly set verify_bindings=false)."
        )

    apply_ps_colors = bool(norm.get("apply_paper_style_colors", not preserve_style))
    layer_binding_counts: Dict[int, int] = {}
    norm_bindings: List[Dict[str, Any]] = []
    for b_idx, b in enumerate(raw_bindings):
        if not isinstance(b, dict):
            raise TypeError(f"bindings[{b_idx}] must be a dict.")
        ly = b.get("layer")
        if isinstance(ly, bool) or not isinstance(ly, int) or ly < 1:
            raise ValueError(f"bindings[{b_idx}].layer must be an int >= 1, got {ly!r}.")
        plt_slot = b.get("plot")
        if plt_slot is not None and (isinstance(plt_slot, bool) or not isinstance(plt_slot, int) or plt_slot < 1):
            raise ValueError(f"bindings[{b_idx}].plot must be an int >= 1 or null, got {plt_slot!r}.")
        sh_ref = str(b.get("sheet") or "").strip()
        if sh_ref not in sheet_col_ids:
            raise ValueError(f"bindings[{b_idx}].sheet {sh_ref!r} not found in data.sheets {sorted(sheet_col_ids)}.")
        for req_ck in ("x", "y"):
            cref = str(b.get(req_ck) or "").strip()
            if cref not in sheet_col_ids[sh_ref]:
                raise ValueError(
                    f"bindings[{b_idx}].{req_ck} {cref!r} not found in sheet {sh_ref!r} columns {sorted(sheet_col_ids[sh_ref])}."
                )
        for opt_ck in ("x_error", "y_error"):
            if b.get(opt_ck) is not None and str(b[opt_ck]).strip() not in sheet_col_ids[sh_ref]:
                raise ValueError(
                    f"bindings[{b_idx}].{opt_ck} {b[opt_ck]!r} not found in sheet {sh_ref!r} columns."
                )
        pt = b.get("plot_type", "?")
        if isinstance(pt, bool) or not isinstance(pt, (int, str)):
            raise ValueError(f"bindings[{b_idx}].plot_type must be '?', int, or str; got {pt!r}.")
        b_name = str(b["name"]).strip() if b.get("name") is not None and str(b["name"]).strip() else None
        b_color = origin_theme.normalize_hex(str(b["color"])) if b.get("color") else None
        if ps_norm is not None and apply_ps_colors and b_name:
            sv = origin_theme.resolve_sample_visual_spec(b_name, ps_norm)
            if sv:
                b_name = sv["canonical_name"]
                if b_color is None and sv.get("color"):
                    b_color = sv["color"]
        layer_binding_counts[ly] = layer_binding_counts.get(ly, 0) + 1
        norm_bindings.append(
            {
                "layer": ly,
                "plot": plt_slot,
                "sheet": sh_ref,
                "x": str(b["x"]).strip(),
                "y": str(b["y"]).strip(),
                "x_error": str(b["x_error"]).strip() if b.get("x_error") is not None else None,
                "y_error": str(b["y_error"]).strip() if b.get("y_error") is not None else None,
                "plot_type": pt,
                "name": b_name,
                "color": b_color,
            }
        )

    if ppl is not None:
        max_ly = len(ppl)
        for ly_i in layer_binding_counts:
            if ly_i > max_ly:
                raise ValueError(
                    f"ERR_TEMPLATE_LAYER_MISMATCH: binding references layer {ly_i} > len(plots_per_layer)={max_ly}."
                )
        if norm_bindings:
            for idx_l, exp_cnt in enumerate(ppl, start=1):
                got_cnt = layer_binding_counts.get(idx_l, 0)
                if got_cnt != exp_cnt:
                    raise ValueError(
                        f"ERR_TEMPLATE_LAYER_MISMATCH: layer {idx_l} expects {exp_cnt} plot(s) per plots_per_layer, got {got_cnt} binding(s)."
                    )
    norm["bindings"] = norm_bindings

    # Axes overrides validation
    raw_axes = norm.get("axes") or []
    if not isinstance(raw_axes, list):
        raise TypeError("axes must be a list of AxisOverride dicts.")
    seen_ax_keys: set[Tuple[int, str]] = set()
    norm_axes: List[Dict[str, Any]] = []
    for a_idx, ax in enumerate(raw_axes):
        if not isinstance(ax, dict):
            raise TypeError(f"axes[{a_idx}] must be a dict.")
        ly = ax.get("layer")
        if isinstance(ly, bool) or not isinstance(ly, int) or ly < 1:
            raise ValueError(f"axes[{a_idx}].layer must be int >= 1, got {ly!r}.")
        ax_nm = str(ax.get("axis") or "").strip().lower()
        if ax_nm not in ("x", "x2", "y", "y2"):
            raise ValueError(f"axes[{a_idx}].axis must be one of ('x', 'x2', 'y', 'y2'), got {ax_nm!r}.")
        if (ly, ax_nm) in seen_ax_keys:
            raise ValueError(f"Duplicate axes override for (layer={ly}, axis={ax_nm!r}).")
        seen_ax_keys.add((ly, ax_nm))
        lims_out: Optional[List[float]] = None
        if ax.get("limits") is not None:
            raw_l = ax["limits"]
            if not isinstance(raw_l, (list, tuple)) or len(raw_l) != 2:
                raise ValueError(f"axes[{a_idx}].limits must be [lo, hi], got {raw_l!r}.")
            lo, hi = float(raw_l[0]), float(raw_l[1])
            if not (math.isfinite(lo) and math.isfinite(hi)) or lo >= hi:
                raise ValueError(f"axes[{a_idx}].limits must be finite ascending [lo, hi] with lo < hi, got [{lo}, {hi}].")
            lims_out = [lo, hi]
        norm_axes.append(
            {
                "layer": ly,
                "axis": ax_nm,
                "title": str(ax["title"]) if ax.get("title") is not None else None,
                "limits": lims_out,
            }
        )
    norm["axes"] = norm_axes

    js_name = norm.get("journal_spec") or (ps_norm.get("journal_spec") if ps_norm else None)
    exp_spec = origin_theme.resolve_export_spec(norm, journal_spec=js_name)
    preflight_meta = {
        "template_kind": tpl_kind,
        "template_sha256": template_sha256,
        "theme_sha256": theme_sha256,
        "sheets_loaded": {k: {"nrows": v["nrows"], "ncols": v["ncols"]} for k, v in loaded_tables.items()},
        "export_spec": exp_spec,
        "paper_id": ps_norm["paper_id"] if ps_norm else None,
    }
    return norm, loaded_tables, preflight_meta


def _run_render_template_mode(
    cfg: Dict[str, Any],
    out_dir: Path,
    skip_origin: bool,
    findings: List[Dict[str, str]],
    *,
    origin_extension: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Execute `mode == 'render_template'` end-to-end with zero discipline-pack imports."""
    base_dir = Path(cfg.get("_config_dir") or Path.cwd())
    norm_cfg, loaded_tables, pre_meta = validate_render_template_config(cfg, base_dir=base_dir)
    exp_spec = pre_meta["export_spec"]

    if skip_origin:
        payload: Dict[str, Any] = {
            "status": "preflight_only",
            "mode": "render_template",
            "native_verified": False,
            "title": norm_cfg["title"],
            "template_kind": pre_meta["template_kind"],
            "template_sha256": pre_meta["template_sha256"],
            "theme_sha256": pre_meta["theme_sha256"],
            "sheets_loaded": pre_meta["sheets_loaded"],
            "export_spec": exp_spec,
            "opju": None,
            "figures": {},
        }
        if pre_meta.get("paper_id"):
            payload["paper_id"] = pre_meta["paper_id"]
        return _finalize_audit(
            out_dir,
            payload,
            [],
            findings,
            do_origin=False,
            fail_on_semantic_errors=True,
            rendered_audit=_skipped_rendered_audit(),
        )

    stem = origin_renderer._sanitize_file_stem(norm_cfg["title"], default="SciOrigin_Template")
    opju_target = out_dir / f"{stem}.opju"
    tpl_kw: Dict[str, Any] = {
        "out_dir": out_dir,
        "out_opju": opju_target,
        "export_spec": exp_spec,
    }
    if origin_extension is not None:
        tpl_kw["origin_extension"] = origin_extension
    res = origin_renderer.render_template_origin(
        norm_cfg,
        loaded_tables,
        **tpl_kw,
    )

    findings.extend(_normalize_finding_list(res.get("findings"), "INFO_RENDER_TEMPLATE"))
    for be in _normalize_finding_list(res.get("blocking_errors"), "ERROR_RENDER_TEMPLATE"):
        if be not in findings:
            findings.append(be)
    for wr in _normalize_finding_list(res.get("warnings"), "WARN_RENDER_TEMPLATE"):
        if wr not in findings:
            findings.append(wr)

    res_status = str(res.get("status") or "error").strip().lower()
    mapped_status = "success" if res_status in ("ok", "success") else "error"
    opju_path = res.get("opju")
    expected_files: List[str] = []
    if mapped_status == "success":
        if opju_path:
            expected_files.append(str(opju_path))
        expected_files.extend(str(p) for p in (res.get("all_exported_files") or []) if p)

    ext_receipt = res.get("origin_extension")
    rendered_audit = res.get("rendered_audit")
    audit_deliv_fn = getattr(validator, "audit_rendered_deliverables", None)
    if rendered_audit is None and mapped_status == "success" and callable(audit_deliv_fn):
        rendered_audit = audit_deliv_fn(
            expected_files,
            export_spec=(res.get("export_spec") or exp_spec),
            opju_snapshot=res.get("opju_snapshot"),
        )

    payload = {
        "status": mapped_status,
        "execution_mode": "origin_native" if mapped_status == "success" else "error",
        "mode": "render_template",
        "native_verified": bool(mapped_status == "success" and res.get("reopen_verified", False)),
        "error_code": res.get("error_code"),
        "title": norm_cfg["title"],
        "template_kind": res.get("template_kind", pre_meta["template_kind"]),
        "template_sha256": res.get("template_sha256", pre_meta["template_sha256"]),
        "theme_receipt": res.get("theme_receipt"),
        "reopen_verified": bool(res.get("reopen_verified", False)),
        "graph_pages": res.get("graph_pages") or [],
        "opju": opju_path,
        "figures": res.get("figures") or res.get("primary_figures") or {},
        "primary_figures": res.get("primary_figures") or {},
        "export_spec": res.get("export_spec") or exp_spec,
    }
    if pre_meta.get("paper_id"):
        payload["paper_id"] = pre_meta["paper_id"]
    if res.get("origin_compat") is not None:
        payload["origin_compat"] = res["origin_compat"]
    return _finalize_audit(
        out_dir,
        payload,
        expected_files,
        findings,
        do_origin=bool(opju_path is not None),
        fail_on_semantic_errors=True,
        rendered_audit=rendered_audit,
        origin_extension_receipt=ext_receipt,
        native_origin_used=True,
    )


def validate_update_existing_config(
    cfg: Dict[str, Any],
    *,
    base_dir: Path,
    out_dir: Optional[str | Path] = None,
) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """
    Validate and normalize a `mode == 'update_existing'` task config, enforce copy-first
    source identity / alias / writeback hash guards, and strictly load all referenced tables
    with zero discipline-pack imports.
    """
    if not isinstance(cfg, dict):
        raise TypeError(f"update_existing config must be a dict, got {type(cfg).__name__}.")
    unknown_keys = sorted(k for k in cfg.keys() if k not in _UPDATE_EXISTING_ALLOWED_KEYS)
    if unknown_keys:
        raise ValueError(f"Unknown top-level key(s) in update_existing config: {unknown_keys}")

    norm = copy.deepcopy(cfg)
    norm["mode"] = "update_existing"
    norm["title"] = str(norm.get("title") or "SciOrigin_UpdateExisting").strip() or "SciOrigin_UpdateExisting"
    if out_dir is None:
        raw_od = norm.get("output_dir")
        eff_out_dir = _resolve_asset_path(str(raw_od), base_dir) if raw_od else Path(base_dir).resolve()
    else:
        eff_out_dir = Path(out_dir).resolve()

    raw_src = norm.get("source_opju")
    if not isinstance(raw_src, str) or not raw_src.strip():
        raise ValueError("ERR_SOURCE_NOT_FOUND: update_existing requires non-empty 'source_opju'.")
    src_p = _resolve_asset_path(raw_src, base_dir)
    if src_p.suffix.lower() not in (".opju", ".opj"):
        raise ValueError(f"source_opju must have .opju or .opj suffix, got {src_p.name!r}.")
    if not src_p.exists():
        raise FileNotFoundError(f"ERR_SOURCE_NOT_FOUND: Source Origin project not found: {src_p}")
    try:
        src_sha256 = _sha256_file(src_p)
    except (PermissionError, OSError) as exc:
        raise PermissionError(f"ERR_SOURCE_BUSY: Unable to read source_opju {src_p}: {exc}") from exc
    norm["source_opju"] = str(src_p)

    raw_out_name = norm.get("output_opju_name")
    if raw_out_name is not None and str(raw_out_name).strip():
        out_name = Path(str(raw_out_name).strip()).name
        if Path(out_name).suffix.lower() not in (".opju", ".opj"):
            out_name = f"{out_name}{src_p.suffix}"
    else:
        out_name = f"{src_p.stem}_updated{src_p.suffix}"
    src_resolved = src_p.resolve()
    working_p = (eff_out_dir / out_name).resolve()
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
    norm["output_opju_name"] = out_name

    formula_policy = str(norm.get("formula_policy", "protect")).strip().lower()
    if formula_policy not in ("protect", "skip", "overwrite"):
        raise ValueError(
            f"Unsupported formula_policy {formula_policy!r}; expected 'protect', 'skip', or 'overwrite'."
        )
    norm["formula_policy"] = formula_policy

    missing = str(norm.get("missing", "error")).strip().lower()
    if missing not in ("error", "keep"):
        raise ValueError(f"Unsupported missing policy {missing!r}; expected 'error' or 'keep'.")
    norm["missing"] = missing

    recalc_raw = norm.get("recalc")
    if recalc_raw is None:
        recalc_obj: Dict[str, Any] = {"policy": "auto_only"}
    elif isinstance(recalc_raw, dict):
        r_pol = str(recalc_raw.get("policy") or "auto_only").strip().lower()
        if r_pol not in ("auto_only", "listed", "none"):
            raise ValueError(f"Unsupported recalc.policy {r_pol!r}; expected 'auto_only', 'listed', or 'none'.")
        recalc_obj = {"policy": r_pol}
        if r_pol == "listed":
            uids = recalc_raw.get("operation_uids")
            if not isinstance(uids, list) or not uids or any(isinstance(u, bool) or not isinstance(u, int) for u in uids):
                raise ValueError("recalc.policy='listed' requires non-empty integer list 'operation_uids'.")
            recalc_obj["operation_uids"] = [int(u) for u in uids]
    else:
        raise TypeError(f"recalc must be a dict, got {type(recalc_raw).__name__}.")
    norm["recalc"] = recalc_obj

    rescale = str(norm.get("rescale", "preserve")).strip().lower()
    if rescale not in ("preserve", "fit_affected"):
        raise ValueError(f"Unsupported rescale mode {rescale!r}; expected 'preserve' or 'fit_affected'.")
    norm["rescale"] = rescale

    clipping = str(norm.get("clipping", "warn")).strip().lower()
    if clipping not in ("warn", "error"):
        raise ValueError(f"Unsupported clipping policy {clipping!r}; expected 'warn' or 'error'.")
    norm["clipping"] = clipping

    graphs = norm.get("graphs", "affected")
    if isinstance(graphs, str):
        g_tok = graphs.strip().lower()
        if g_tok not in ("affected", "all"):
            raise ValueError(f"Unsupported graphs selector {graphs!r}; expected 'affected', 'all', or list.")
        norm["graphs"] = g_tok
    elif isinstance(graphs, list) and graphs:
        for gi, g_item in enumerate(graphs):
            if not isinstance(g_item, (str, dict)):
                raise TypeError(f"graphs[{gi}] must be a graph name string or {{'folder', 'page'}} dict.")
    else:
        raise ValueError("graphs must be 'affected', 'all', or a non-empty list of graph selectors.")

    verify_reopen = _require_strict_bool(norm, "verify_reopen", default=True)
    norm["verify_reopen"] = verify_reopen

    wb_raw = norm.get("writeback")
    if wb_raw is None:
        wb_obj: Dict[str, Any] = {
            "enabled": False,
            "expected_sha256": None,
            "allow_clipped_writeback": False,
            "allow_fixed_row_window_writeback": False,
        }
    elif isinstance(wb_raw, dict):
        allowed_wb_keys = (
            "enabled",
            "expected_sha256",
            "allow_clipped_writeback",
            "allow_fixed_row_window_writeback",
            "allow_fixed_window_writeback",
        )
        bad_wk = sorted(k for k in wb_raw.keys() if k not in allowed_wb_keys)
        if bad_wk:
            raise ValueError(f"Unknown key(s) in writeback object: {bad_wk}")
        wb_enabled = _require_strict_bool(wb_raw, "enabled", default=False, label="writeback.enabled")
        allow_clipped_wb = _require_strict_bool(
            wb_raw,
            "allow_clipped_writeback",
            default=False,
            label="writeback.allow_clipped_writeback",
        )
        has_frw = "allow_fixed_row_window_writeback" in wb_raw and wb_raw["allow_fixed_row_window_writeback"] is not None
        has_fw = "allow_fixed_window_writeback" in wb_raw and wb_raw["allow_fixed_window_writeback"] is not None
        frw_val = (
            _require_strict_bool(
                wb_raw,
                "allow_fixed_row_window_writeback",
                default=False,
                label="writeback.allow_fixed_row_window_writeback",
            )
            if has_frw
            else None
        )
        fw_val = (
            _require_strict_bool(
                wb_raw,
                "allow_fixed_window_writeback",
                default=False,
                label="writeback.allow_fixed_window_writeback",
            )
            if has_fw
            else None
        )
        if frw_val is not None and fw_val is not None and frw_val != fw_val:
            raise ValueError(
                "Conflicting writeback.allow_fixed_row_window_writeback and writeback.allow_fixed_window_writeback values."
            )
        allow_fixed_rw = bool(frw_val if frw_val is not None else (fw_val if fw_val is not None else False))
        exp_sha = wb_raw.get("expected_sha256")
        if wb_enabled:
            if not verify_reopen:
                raise ValueError(
                    "ERR_WRITEBACK_AUDIT_FAILED: writeback.enabled=true requires verify_reopen=true."
                )
            if not isinstance(exp_sha, str) or not _SHA256_LOWER_RE.match(exp_sha):
                raise ValueError(
                    "ERR_WRITEBACK_HASH_REQUIRED: writeback.enabled=true requires a 64-char lowercase hex 'expected_sha256'."
                )
            if exp_sha != src_sha256:
                raise ValueError(
                    f"ERR_SOURCE_MODIFIED_CONCURRENTLY: writeback.expected_sha256 ({exp_sha}) does not match live source_opju SHA-256 ({src_sha256})."
                )
        wb_obj = {
            "enabled": wb_enabled,
            "expected_sha256": exp_sha,
            "allow_clipped_writeback": allow_clipped_wb,
            "allow_fixed_row_window_writeback": allow_fixed_rw,
        }
    else:
        raise TypeError(f"writeback must be a dict, got {type(wb_raw).__name__}.")
    norm["writeback"] = wb_obj

    data_map = norm.get("data")
    if not isinstance(data_map, dict) or not data_map:
        raise ValueError("update_existing requires 'data' as a non-empty dict of source_key -> TableSpec.")

    raw_bindings = norm.get("bindings")
    if not isinstance(raw_bindings, list) or not raw_bindings:
        raise ValueError("update_existing requires 'bindings' as a non-empty list of worksheet binding specs.")

    selected_by_source: Dict[str, List[Any]] = {}
    norm_bindings: List[Dict[str, Any]] = []
    for b_idx, b in enumerate(raw_bindings):
        if not isinstance(b, dict):
            raise TypeError(f"bindings[{b_idx}] must be a dict.")
        book = str(b.get("book") or "").strip()
        sheet = str(b.get("sheet") or "").strip()
        src_k = str(b.get("source") or "").strip()
        if not book or not sheet:
            raise ValueError(f"bindings[{b_idx}] requires non-empty 'book' and 'sheet'.")
        if src_k not in data_map:
            raise ValueError(f"bindings[{b_idx}].source {src_k!r} not found in data keys {sorted(data_map)}.")
        strat = str(b.get("strategy", "replace_truncate")).strip().lower()
        if strat == "replace":
            strat = "replace_exact"
        if strat not in ("replace_truncate", "replace_exact"):
            raise ValueError(
                f"Unsupported bindings[{b_idx}].strategy {strat!r}; expected 'replace_truncate' or 'replace_exact'."
            )
        preserve_meta = (
            not bool(b["update_metadata"])
            if "update_metadata" in b and "preserve_metadata" not in b
            else bool(b.get("preserve_metadata", True))
        )
        cols = b.get("columns")
        if not isinstance(cols, list) or not cols:
            raise ValueError(f"bindings[{b_idx}].columns must be a non-empty list of {{'target', 'from'}} mappings.")
        norm_cols: List[Dict[str, Any]] = []
        for ci, cmap in enumerate(cols):
            if not isinstance(cmap, dict):
                raise TypeError(f"bindings[{b_idx}].columns[{ci}] must be a dict.")
            tgt = cmap.get("target")
            frm = cmap.get("from")
            if not isinstance(tgt, str) or not tgt.strip():
                raise ValueError(
                    f"bindings[{b_idx}].columns[{ci}].target must be a non-empty Origin column short-name string (e.g. 'A', 'B'), got {tgt!r}."
                )
            if frm is None or isinstance(frm, bool) or (isinstance(frm, str) and not frm.strip()):
                raise ValueError(f"bindings[{b_idx}].columns[{ci}].from must be a column name or 0-based int.")
            selected_by_source.setdefault(src_k, []).append(frm)
            norm_cols.append({"target": tgt.strip(), "from": frm})
        norm_bindings.append(
            {
                "book": book,
                "sheet": sheet,
                "source": src_k,
                "strategy": strat,
                "preserve_metadata": preserve_meta,
                "columns": norm_cols,
            }
        )
    norm["bindings"] = norm_bindings

    loaded_tables: Dict[str, Dict[str, Any]] = {}
    for src_k, tbl_spec in data_map.items():
        loaded_tables[src_k] = _load_strict_tabular_table(
            tbl_spec,
            base_dir=base_dir,
            missing=missing,
            selected_columns=selected_by_source.get(src_k),
        )

    ps_raw = norm.get("paper_style")
    ps_norm: Optional[Dict[str, Any]] = None
    if ps_raw is not None and not (isinstance(ps_raw, dict) and not ps_raw):
        ps_norm = origin_theme.load_paper_style(ps_raw, base_dir=base_dir)
        norm["paper_style"] = ps_norm

    js_name = norm.get("journal_spec") or (ps_norm.get("journal_spec") if ps_norm else None)
    exp_spec = origin_theme.resolve_export_spec(norm, journal_spec=js_name)
    preflight_meta = {
        "source_opju": str(src_p),
        "source_sha256": src_sha256,
        "working_opju": str(working_p),
        "tables_loaded": {k: {"nrows": v["nrows"], "ncols": v["ncols"]} for k, v in loaded_tables.items()},
        "export_spec": exp_spec,
        "paper_id": ps_norm["paper_id"] if ps_norm else None,
    }
    return norm, loaded_tables, preflight_meta


def _run_update_existing_mode(
    cfg: Dict[str, Any],
    out_dir: Path,
    skip_origin: bool,
    findings: List[Dict[str, str]],
    *,
    origin_extension: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Execute copy-first safe `mode == 'update_existing'` end-to-end with zero discipline-pack imports."""
    base_dir = Path(cfg.get("_config_dir") or Path.cwd())
    norm_cfg, loaded_tables, pre_meta = validate_update_existing_config(
        cfg, base_dir=base_dir, out_dir=out_dir
    )
    exp_spec = pre_meta["export_spec"]

    if skip_origin:
        payload: Dict[str, Any] = {
            "status": "preflight_only",
            "mode": "update_existing",
            "native_verified": False,
            "title": norm_cfg["title"],
            "source_opju": pre_meta["source_opju"],
            "source_sha256": pre_meta["source_sha256"],
            "working_opju": pre_meta["working_opju"],
            "source_unchanged": True,
            "tables_loaded": pre_meta["tables_loaded"],
            "writeback": norm_cfg["writeback"],
            "export_spec": exp_spec,
            "opju": None,
            "figures": {},
        }
        return _finalize_audit(
            out_dir,
            payload,
            [],
            findings,
            do_origin=False,
            fail_on_semantic_errors=True,
            rendered_audit=_skipped_rendered_audit(),
        )

    upd_kw: Dict[str, Any] = {
        "out_dir": out_dir,
        "export_spec": exp_spec,
    }
    if origin_extension is not None:
        upd_kw["origin_extension"] = origin_extension
    res = origin_renderer.update_existing_origin(
        norm_cfg,
        loaded_tables,
        **upd_kw,
    )

    audit_res = res.get("audit")
    if (
        audit_res is None
        and res.get("before_state") is not None
        and res.get("after_state") is not None
        and res.get("update_report") is not None
        and callable(getattr(validator, "audit_project_update", None))
    ):
        audit_res = validator.audit_project_update(
            res["before_state"],
            res["after_state"],
            res["update_report"],
            rescale=norm_cfg["rescale"],
            clipping=norm_cfg["clipping"],
        )

    findings.extend(_normalize_finding_list(res.get("findings"), "INFO_UPDATE_EXISTING"))
    for be in _normalize_finding_list(res.get("blocking_errors"), "ERROR_UPDATE_EXISTING"):
        if be not in findings:
            findings.append(be)
    for wr in _normalize_finding_list(res.get("warnings"), "WARN_UPDATE_EXISTING"):
        if wr not in findings:
            findings.append(wr)
    if isinstance(audit_res, dict):
        for be in _normalize_finding_list(audit_res.get("blocking_errors"), "ERROR_AUDIT_PROJECT_UPDATE"):
            if be not in findings:
                findings.append(be)
        for wr in _normalize_finding_list(audit_res.get("warnings"), "WARN_AUDIT_PROJECT_UPDATE"):
            if wr not in findings:
                findings.append(wr)

    res_status = str(res.get("status") or "error").strip().lower()
    audit_passed = True if not isinstance(audit_res, dict) else bool(audit_res.get("passed", True))
    mapped_status = "success" if (res_status in ("ok", "success") and audit_passed) else "error"

    opju_path = (res.get("opju") or res.get("working_opju")) if mapped_status == "success" else None
    expected_files: List[str] = []
    if mapped_status == "success":
        if opju_path:
            expected_files.append(str(opju_path))
        expected_files.extend(str(p) for p in (res.get("all_exported_files") or []) if p)

    # Reuse pre-writeback `rendered_audit` returned by `update_existing_origin` (never run twice)
    rendered_audit = res.get("rendered_audit")
    audit_deliv_fn = getattr(validator, "audit_rendered_deliverables", None)
    if rendered_audit is None and mapped_status == "success" and callable(audit_deliv_fn):
        rendered_audit = audit_deliv_fn(
            expected_files,
            export_spec=(res.get("export_spec") or exp_spec),
            opju_snapshot=res.get("opju_snapshot"),
        )
    ext_receipt = res.get("origin_extension")

    payload = {
        "status": mapped_status,
        "execution_mode": "origin_native" if mapped_status == "success" else "error",
        "mode": "update_existing",
        "native_verified": bool(mapped_status == "success" and res.get("reopen_verified", False)),
        "error_code": res.get("error_code"),
        "title": norm_cfg["title"],
        "source_opju": res.get("source_opju", pre_meta["source_opju"]),
        "source_sha256": res.get("source_sha256", pre_meta["source_sha256"]),
        "source_unchanged": res.get("source_unchanged"),
        "working_opju": res.get("working_opju", pre_meta["working_opju"]),
        "opju": opju_path,
        "graph_pages": res.get("graph_pages") or [],
        "figures": res.get("figures") or res.get("primary_figures") or {},
        "primary_figures": res.get("primary_figures") or {},
        "update_report": res.get("update_report"),
        "audit": audit_res,
        "reopen_verified": bool(res.get("reopen_verified", False)),
        "writeback": res.get("writeback"),
        "export_spec": res.get("export_spec") or exp_spec,
    }
    if res.get("origin_compat") is not None:
        payload["origin_compat"] = res["origin_compat"]
    return _finalize_audit(
        out_dir,
        payload,
        expected_files,
        findings,
        do_origin=bool(opju_path is not None),
        fail_on_semantic_errors=True,
        rendered_audit=rendered_audit,
        origin_extension_receipt=ext_receipt,
        native_origin_used=True,
    )


_COMPOSE_FIGURE_ALLOWED_KEYS = frozenset(
    {
        "mode",
        "render_path",
        "title",
        "layout_name",
        "output_dir",
        "output_opju_name",
        "journal_spec",
        "canvas",
        "layout",
        "panels",
        "paper_style",
        "style_preset",
        "panel_tags",
        "export",
        "export_spec",
        "export_pdf",
        "export_png",
        "build_opju",
        "tif_dpi",
        "margin_mode",
        "verify_reopen",
        "locale",
        "meta",
        "_config_dir",
    }
)
_COMPOSE_PANEL_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,23}$")
_COMPOSE_LAYOUT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,12}$")
_COMPOSE_TAG_SAFE_RE = re.compile(r"^[A-Za-z0-9 ()_\-]{1,16}$")
_COMPOSE_IMAGE_SUFFIXES = frozenset({".png", ".tif", ".tiff", ".jpg", ".jpeg", ".bmp", ".svg"})
_COMPOSE_SVG_LEN_RE = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(px|pt|mm|cm|in)?\s*$", re.IGNORECASE)


def _sanitize_compose_layout_name(raw_name: Optional[str], fallback: str = "ComposeFig") -> str:
    txt = str(raw_name or "").strip()
    cleaned = re.sub(r"[^A-Za-z0-9_]", "", txt)
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"L_{cleaned}" if cleaned else fallback
    return cleaned[:13]


def _parse_svg_intrinsic_size(svg_path: Path) -> Optional[Tuple[float, float]]:
    """Validate UTF-8 SVG root element and extract positive `(width, height)` or `viewBox` aspect size."""
    import xml.etree.ElementTree as ET

    try:
        text = svg_path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as exc:
        raise ValueError(f"ERR_COMPOSE_IMAGE: SVG file is unreadable or invalid UTF-8 ({svg_path}): {exc}") from exc
    if "<svg" not in text.lower():
        raise ValueError(f"ERR_COMPOSE_IMAGE: File {svg_path} does not contain an <svg> root element.")
    try:
        root = ET.fromstring(text.lstrip("\ufeff"))
    except ET.ParseError as exc:
        raise ValueError(f"ERR_COMPOSE_IMAGE: Malformed SVG XML ({svg_path}): {exc}") from exc
    tag_local = root.tag.split("}", 1)[-1].lower() if isinstance(root.tag, str) else ""
    if tag_local != "svg":
        raise ValueError(f"ERR_COMPOSE_IMAGE: SVG root element must be <svg>, got <{tag_local}> ({svg_path}).")

    def _parse_len(attr: Optional[str]) -> Optional[float]:
        if not attr:
            return None
        m = _COMPOSE_SVG_LEN_RE.match(str(attr))
        if not m:
            return None
        val = float(m.group(1))
        unit = (m.group(2) or "px").lower()
        if not math.isfinite(val) or val <= 0.0:
            return None
        scale = {"px": 1.0, "pt": 96.0 / 72.0, "in": 96.0, "mm": 96.0 / 25.4, "cm": 96.0 / 2.54}.get(unit, 1.0)
        return val * scale

    w_attr = _parse_len(root.attrib.get("width"))
    h_attr = _parse_len(root.attrib.get("height"))
    if w_attr and h_attr:
        return (w_attr, h_attr)

    vb = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    if vb:
        parts = [tok for tok in re.split(r"[\s,]+", vb.strip()) if tok]
        if len(parts) == 4:
            try:
                vw, vh = float(parts[2]), float(parts[3])
                if math.isfinite(vw) and math.isfinite(vh) and vw > 0.0 and vh > 0.0:
                    return (vw, vh)
            except ValueError:
                pass
    return None


def _inspect_compose_image_asset(img_path: Path) -> Tuple[str, Optional[Tuple[float, float]]]:
    """Validate raster/SVG image asset and return `(sha256, intrinsic_wh_or_None)`."""
    if not img_path.exists() or not img_path.is_file():
        raise FileNotFoundError(f"ERR_COMPOSE_IMAGE: Source image not found: {img_path}")
    suf = img_path.suffix.lower()
    if suf not in _COMPOSE_IMAGE_SUFFIXES:
        raise ValueError(
            f"ERR_COMPOSE_IMAGE: Unsupported image suffix {suf!r} for {img_path.name}; "
            f"expected one of {sorted(_COMPOSE_IMAGE_SUFFIXES)}."
        )
    try:
        img_sha = _sha256_file(img_path)
    except OSError as exc:
        raise ValueError(f"ERR_COMPOSE_IMAGE: Unable to read image {img_path}: {exc}") from exc

    if suf == ".svg":
        return img_sha, _parse_svg_intrinsic_size(img_path)

    from PIL import Image

    try:
        with Image.open(img_path) as im_v:
            im_v.verify()
        with Image.open(img_path) as im_d:
            im_d.load()
            w, h = im_d.size
        if w <= 0 or h <= 0:
            raise ValueError(f"non-positive dimensions ({w}x{h})")
        return img_sha, (float(w), float(h))
    except Exception as exc:
        raise ValueError(f"ERR_COMPOSE_IMAGE: Corrupt or unreadable raster image {img_path}: {exc}") from exc


def validate_compose_figure_config(
    cfg: Dict[str, Any],
    *,
    base_dir: Path,
    out_dir: Optional[str | Path] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """
    Validate and normalize a `mode == 'compose_figure'` config (cross-OPJU Origin LayoutPage
    composition), check source `.opju`/image integrity & alias safety, compile any inline
    `chart_grammar` panels, and run Pass 1 pure-Python `solve_compose_layout_mm` with 0/6
    discipline-pack imports.

    Returns `(norm_cfg, preflight_plan, inline_fig_specs, preflight_meta)`.
    """
    if not isinstance(cfg, dict):
        raise TypeError(f"ERR_COMPOSE_CONFIG: compose_figure config must be a dict, got {type(cfg).__name__}.")
    unknown_keys = sorted(k for k in cfg.keys() if k not in _COMPOSE_FIGURE_ALLOWED_KEYS)
    if unknown_keys:
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unknown top-level key(s) in compose_figure config: {unknown_keys}.")

    norm = copy.deepcopy(cfg)
    norm["mode"] = "compose_figure"
    norm["title"] = str(norm.get("title") or "ComposeFig").strip() or "ComposeFig"

    raw_ln = norm.get("layout_name")
    if raw_ln is not None:
        if not isinstance(raw_ln, str) or not _COMPOSE_LAYOUT_NAME_RE.match(raw_ln.strip()):
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: layout_name must match ^[A-Za-z][A-Za-z0-9_]{{0,12}}$, got {raw_ln!r}."
            )
        norm["layout_name"] = raw_ln.strip()
    else:
        norm["layout_name"] = _sanitize_compose_layout_name(norm["title"], fallback="ComposeFig")

    if out_dir is None:
        raw_od = norm.get("output_dir")
        if not isinstance(raw_od, str) or not raw_od.strip():
            raise ValueError("ERR_COMPOSE_CONFIG: compose_figure requires non-empty 'output_dir'.")
        eff_out_dir = _resolve_asset_path(raw_od, base_dir)
    else:
        eff_out_dir = Path(out_dir).resolve()
    norm["output_dir"] = str(eff_out_dir)

    verify_reopen = _require_strict_bool(norm, "verify_reopen", default=True, label="ERR_COMPOSE_CONFIG: verify_reopen")
    norm["verify_reopen"] = verify_reopen

    # Optional paper_style & style_preset (inherited by inline_chart_grammar panels)
    ps_raw = norm.get("paper_style")
    ps_norm: Optional[Dict[str, Any]] = None
    if ps_raw is not None and not (isinstance(ps_raw, dict) and not ps_raw):
        ps_norm = origin_theme.load_paper_style(ps_raw, base_dir=base_dir)
        norm["paper_style"] = ps_norm

    raw_sp = norm.get("style_preset")
    if raw_sp is not None:
        if not isinstance(raw_sp, str) or not raw_sp.strip():
            raise ValueError(f"ERR_COMPOSE_CONFIG: style_preset must be a non-empty string, got {raw_sp!r}.")
        norm["style_preset"] = raw_sp.strip()

    # Journal spec lookup (optional; falls back to paper_style.journal_spec if provided)
    js_name: Optional[str] = None
    js_spec: Optional[Dict[str, Any]] = None
    raw_js = norm.get("journal_spec")
    if (raw_js is None or not str(raw_js).strip()) and ps_norm is not None and ps_norm.get("journal_spec"):
        raw_js = ps_norm["journal_spec"]
    if raw_js is not None and str(raw_js).strip():
        all_js = origin_theme.load_journal_specs()
        js_tok = str(raw_js).strip()
        js_aliases = getattr(origin_theme, "_JOURNAL_SPEC_ALIASES", {})
        js_key = js_aliases.get(js_tok.lower(), js_tok)
        if js_key not in all_js:
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: Unsupported journal_spec {raw_js!r}; expected one of {sorted(all_js.keys())}."
            )
        js_name = js_key
        js_spec = all_js[js_key]
        norm["journal_spec"] = js_key
    else:
        norm["journal_spec"] = None

    # Canvas normalization
    raw_canvas = norm.get("canvas")
    if raw_canvas is None:
        raw_canvas = {}
    if not isinstance(raw_canvas, dict):
        raise ValueError(f"ERR_COMPOSE_CONFIG: canvas must be a dict, got {type(raw_canvas).__name__}.")
    bad_ck = sorted(k for k in raw_canvas.keys() if k not in ("width_mm", "height_mm", "margin_mm", "gap_mm"))
    if bad_ck:
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unknown key(s) in canvas: {bad_ck}.")

    cw = raw_canvas.get("width_mm")
    ch = raw_canvas.get("height_mm")
    if cw is None:
        if js_spec is not None and js_spec.get("width_mm") is not None:
            cw = float(js_spec["width_mm"])
        else:
            raise ValueError("ERR_COMPOSE_CONFIG: Provide either canvas.width_mm or journal_spec.")
    if ch is None:
        if js_spec is not None and js_spec.get("height_mm") is not None:
            ch = float(js_spec["height_mm"])
        else:
            cw_f = chart_grammar._check_finite_number(cw, "canvas.width_mm", err_code="ERR_COMPOSE_CONFIG")
            ch = round(cw_f * 0.75, 2)
    canvas_norm: Dict[str, Any] = {"width_mm": cw, "height_mm": ch}
    if "margin_mm" in raw_canvas and raw_canvas["margin_mm"] is not None:
        canvas_norm["margin_mm"] = raw_canvas["margin_mm"]
    if "gap_mm" in raw_canvas and raw_canvas["gap_mm"] is not None:
        canvas_norm["gap_mm"] = raw_canvas["gap_mm"]
    norm["canvas"] = canvas_norm

    # Layout presence check (detailed geometry checked by solve_compose_layout_mm)
    raw_layout = norm.get("layout")
    if not isinstance(raw_layout, dict):
        raise ValueError("ERR_COMPOSE_CONFIG: compose_figure requires 'layout' dict ('grid'|'rows'|'freeform').")
    l_type = str(raw_layout.get("type", "grid")).strip().lower()
    if l_type not in ("grid", "rows", "freeform"):
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported layout.type {l_type!r}; expected 'grid'|'rows'|'freeform'.")

    # Panel tags normalization
    raw_pt = norm.get("panel_tags")
    if raw_pt is None:
        raw_pt = {}
    if not isinstance(raw_pt, dict):
        raise ValueError(f"ERR_COMPOSE_CONFIG: panel_tags must be a dict, got {type(raw_pt).__name__}.")
    allowed_pt_keys = frozenset({"enabled", "auto", "style", "font", "bold", "size_pt", "color", "anchor", "offset_mm"})
    bad_ptk = sorted(k for k in raw_pt.keys() if k not in allowed_pt_keys)
    if bad_ptk:
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unknown key(s) in panel_tags: {bad_ptk}.")

    eff_theme_tok = str(norm.get("style_preset") or (ps_norm.get("base_theme") if ps_norm else "") or "").strip().lower()
    ps_font_ov = str(
        ((ps_norm.get("style_overrides") or {}).get("font_family") if isinstance(ps_norm, dict) else "")
        or (((ps_norm.get("style_overrides") or {}).get("typography") or {}).get("font_family") if isinstance(ps_norm, dict) else "")
        or ""
    ).strip()
    raw_pt_font = str(raw_pt.get("font") or "").strip()

    # Resolve default tag font precedence: explicit panel_tags.font > explicit style_preset/paper_style > journal_spec > Times New Roman
    if raw_pt_font:
        def_font = raw_pt_font
    elif ps_font_ov:
        def_font = ps_font_ov
    elif eff_theme_tok:
        if any(tok in eff_theme_tok for tok in ("arial", "helvetica", "nature", "science", "cell")):
            def_font = "Arial"
        else:
            def_font = "Times New Roman"
    elif js_name is not None and any(js_name.startswith(p) for p in ("nature_", "science_", "cell_")):
        def_font = "Arial"
    else:
        def_font = "Times New Roman"

    # Paired typography defaults (explicit panel_tags.style / panel_tags.bold ALWAYS override):
    #   Arial / Helvetica -> uppercase regular ('A', 'B', 'C', bold=False)
    #   Times New Roman / serif -> parenthesized lowercase bold ('(a)', '(b)', '(c)', bold=True)
    is_arial_tag = ("arial" in def_font.lower()) or ("helvetica" in def_font.lower())
    def_style = "upper" if is_arial_tag else "paren_lower"
    def_bold = False if is_arial_tag else True
    def_size_pt = 10.0
    if js_spec is not None and js_name != "presentation_4_3" and js_spec.get("panel_tag_pt") is not None:
        def_size_pt = max(8.0, min(14.0, float(js_spec["panel_tag_pt"])))

    pt_enabled = _require_strict_bool(raw_pt, "enabled", default=True, label="ERR_COMPOSE_CONFIG: panel_tags.enabled")
    pt_auto = _require_strict_bool(raw_pt, "auto", default=True, label="ERR_COMPOSE_CONFIG: panel_tags.auto")
    pt_bold = _require_strict_bool(raw_pt, "bold", default=def_bold, label="ERR_COMPOSE_CONFIG: panel_tags.bold")
    pt_style = str(raw_pt.get("style", def_style) or def_style).strip().lower()
    if pt_style not in ("lower", "upper", "paren_lower", "paren_upper"):
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported panel_tags.style {pt_style!r}.")
    pt_font = str(raw_pt.get("font", def_font) or "").strip()
    if not pt_font:
        raise ValueError("ERR_COMPOSE_CONFIG: panel_tags.font must be non-empty string.")
    pt_size = chart_grammar._check_finite_number(
        raw_pt.get("size_pt", def_size_pt), "panel_tags.size_pt", err_code="ERR_COMPOSE_CONFIG"
    )
    if pt_size < 4.0 or pt_size > 48.0:
        raise ValueError(f"ERR_COMPOSE_CONFIG: panel_tags.size_pt must be in [4.0, 48.0], got {pt_size}.")
    pt_color = str(raw_pt.get("color", "#000000") or "").strip()
    if not _EXT_HEX_COLOR_RE.match(pt_color):
        raise ValueError(f"ERR_COMPOSE_CONFIG: panel_tags.color must be #RRGGBB hex, got {pt_color!r}.")
    pt_anchor = str(raw_pt.get("anchor", "slot_top_left") or "slot_top_left").strip().lower()
    if pt_anchor not in ("slot_top_left", "object_top_left"):
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported panel_tags.anchor {pt_anchor!r}.")
    pt_off = raw_pt.get("offset_mm", [0.8, 0.4])
    if not isinstance(pt_off, (list, tuple)) or len(pt_off) != 2:
        raise ValueError("ERR_COMPOSE_CONFIG: panel_tags.offset_mm must be [dx, dy].")
    dx_v = chart_grammar._check_finite_number(pt_off[0], "panel_tags.offset_mm[0]", err_code="ERR_COMPOSE_CONFIG")
    dy_v = chart_grammar._check_finite_number(pt_off[1], "panel_tags.offset_mm[1]", err_code="ERR_COMPOSE_CONFIG")
    if dx_v < 0.0 or dy_v < 0.0:
        raise ValueError("ERR_COMPOSE_CONFIG: panel_tags.offset_mm entries must be >= 0.")

    norm["panel_tags"] = {
        "enabled": pt_enabled,
        "auto": pt_auto,
        "style": pt_style,
        "font": pt_font,
        "bold": pt_bold,
        "size_pt": pt_size,
        "color": pt_color.upper(),
        "anchor": pt_anchor,
        "offset_mm": [dx_v, dy_v],
    }

    # Panels validation
    raw_panels = norm.get("panels")
    if not isinstance(raw_panels, list) or not raw_panels:
        raise ValueError("ERR_COMPOSE_CONFIG: compose_figure requires a non-empty 'panels' list.")

    placement_keys_by_layout = {
        "grid": {"row", "col", "row_span", "col_span"},
        "rows": {"row", "col", "row_span", "col_span"},
        "freeform": {"rect_mm"},
    }
    common_panel_keys = {"panel_id", "kind", "tag", "fit_mode", "align"} | placement_keys_by_layout[l_type]
    kind_extra_keys = {
        "opju_graph": {"source_opju", "graph_name", "graph_index", "prune_unselected_graphs"},
        "image": {"source_image"},
        "inline_chart_grammar": {"spec"},
    }

    seen_pids_ci: set[str] = set()
    seen_pids_norm: Dict[str, str] = {}
    seen_panel_objs_ci: Dict[str, str] = {}
    seen_tag_objs_ci: Dict[str, str] = {}
    source_opju_hashes: Dict[str, str] = {}
    source_opju_paths: List[Path] = []
    source_image_paths: List[Path] = []
    source_prune_by_phys: Dict[Any, Tuple[bool, str]] = {}
    image_hashes: Dict[str, str] = {}
    intrinsic_sizes: Dict[str, Tuple[float, float]] = {}
    inline_fig_specs: Dict[str, Any] = {}
    norm_panels: List[Dict[str, Any]] = []

    for p_idx, p_raw in enumerate(raw_panels):
        if not isinstance(p_raw, dict):
            raise ValueError(f"ERR_COMPOSE_CONFIG: panels[{p_idx}] must be a dict.")
        pid = p_raw.get("panel_id")
        if not isinstance(pid, str) or not _COMPOSE_PANEL_ID_RE.match(pid):
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: panels[{p_idx}].panel_id must match ^[A-Za-z][A-Za-z0-9_]{{0,23}}$, got {pid!r}."
            )
        pid_ci = pid.lower()
        if pid_ci in seen_pids_ci:
            raise ValueError(f"ERR_COMPOSE_CONFIG: Duplicate panel_id (case-insensitive): {pid!r}.")
        pid_norm = re.sub(r"[^A-Za-z0-9_]+", "_", pid.strip()).strip("_").lower()
        if not pid_norm:
            raise ValueError(f"ERR_COMPOSE_CONFIG: panels[{p_idx}].panel_id normalizes to empty identifier: {pid!r}.")
        if pid_norm in seen_pids_norm:
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: panel_id {pid!r} collides with {seen_pids_norm[pid_norm]!r} after Origin short-name normalization."
            )
        # Mirror origin_renderer 24-char Panel_/Tag_ short-name truncation upfront in preflight (C-R2-4)
        p_obj_norm = origin_renderer._sanitize_origin_short_name(f"Panel_{pid}", default="Panel", max_len=24).lower()
        t_obj_norm = origin_renderer._sanitize_origin_short_name(f"Tag_{pid}", default="Tag", max_len=24).lower()
        if p_obj_norm in seen_panel_objs_ci:
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: panel_id {pid!r} collides with {seen_panel_objs_ci[p_obj_norm]!r} on 24-char Origin object name '{p_obj_norm}'."
            )
        if t_obj_norm in seen_tag_objs_ci:
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: panel_id {pid!r} collides with {seen_tag_objs_ci[t_obj_norm]!r} on 24-char Origin tag name '{t_obj_norm}'."
            )
        seen_pids_ci.add(pid_ci)
        seen_pids_norm[pid_norm] = pid
        seen_panel_objs_ci[p_obj_norm] = pid
        seen_tag_objs_ci[t_obj_norm] = pid

        kind = str(p_raw.get("kind") or "").strip().lower()
        if kind not in kind_extra_keys:
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: panels[{p_idx}].kind must be 'opju_graph'|'image'|'inline_chart_grammar', got {p_raw.get('kind')!r}."
            )
        allowed_pk = common_panel_keys | kind_extra_keys[kind]
        bad_pk = sorted(k for k in p_raw.keys() if k not in allowed_pk)
        if bad_pk:
            raise ValueError(f"ERR_COMPOSE_CONFIG: Unknown or misplaced key(s) on panel '{pid}' ({kind}/{l_type}): {bad_pk}.")

        p_norm = copy.deepcopy(p_raw)
        p_norm["kind"] = kind

        if "tag" in p_norm and p_norm["tag"] is not None:
            if not isinstance(p_norm["tag"], str):
                raise ValueError(f"ERR_COMPOSE_CONFIG: panel '{pid}'.tag must be a string, got {type(p_norm['tag']).__name__}.")
            raw_tag = p_norm["tag"]
            stripped_tag = raw_tag.strip()
            if raw_tag != "" and stripped_tag == "":
                raise ValueError(f"ERR_COMPOSE_CONFIG: panel '{pid}'.tag cannot be whitespace-only; use '' to suppress tag.")
            p_norm["tag"] = stripped_tag
            if stripped_tag != "" and not _COMPOSE_TAG_SAFE_RE.match(stripped_tag):
                raise ValueError(f"ERR_COMPOSE_CONFIG: panel '{pid}'.tag contains unsafe characters or exceeds 16 chars: {raw_tag!r}.")

        fm = str(p_norm.get("fit_mode", "contain") or "contain").strip().lower()
        if fm not in ("contain", "fill"):
            raise ValueError(f"ERR_COMPOSE_CONFIG: panel '{pid}'.fit_mode must be 'contain' or 'fill', got {fm!r}.")
        p_norm["fit_mode"] = fm
        al = str(p_norm.get("align", "center") or "center").strip().lower()
        if al not in ("center", "top_left", "top", "left"):
            raise ValueError(f"ERR_COMPOSE_CONFIG: panel '{pid}'.align must be 'center'|'top_left'|'top'|'left', got {al!r}.")
        p_norm["align"] = al

        if kind == "opju_graph":
            raw_src = p_norm.get("source_opju")
            if not isinstance(raw_src, str) or not raw_src.strip():
                raise ValueError(f"ERR_COMPOSE_SOURCE: panel '{pid}' requires non-empty 'source_opju'.")
            src_p = _resolve_asset_path(raw_src, base_dir)
            if src_p.suffix.lower() not in (".opju", ".opj"):
                raise ValueError(f"ERR_COMPOSE_SOURCE: panel '{pid}' source_opju must end in .opju or .opj, got {src_p.name!r}.")
            if not src_p.exists() or not src_p.is_file():
                raise FileNotFoundError(f"ERR_COMPOSE_SOURCE: panel '{pid}' source_opju not found: {src_p}")
            try:
                st_src = os.stat(src_p)
                src_sha = _sha256_file(src_p)
            except OSError as exc:
                raise ValueError(f"ERR_COMPOSE_SOURCE: Unable to read source_opju {src_p}: {exc}") from exc

            p_norm["source_opju"] = str(src_p)
            src_key = os.path.normcase(str(src_p.resolve()))
            source_opju_hashes[str(src_p)] = src_sha
            source_opju_paths.append(src_p)

            has_gname = p_norm.get("graph_name") is not None
            has_gidx = p_norm.get("graph_index") is not None
            if has_gname and has_gidx:
                raise ValueError(f"ERR_COMPOSE_CONFIG: panel '{pid}' cannot specify both 'graph_name' and 'graph_index'.")
            if has_gname:
                if not isinstance(p_norm["graph_name"], str) or not p_norm["graph_name"].strip():
                    raise ValueError(f"ERR_COMPOSE_CONFIG: panel '{pid}'.graph_name must be a non-empty string.")
                p_norm["graph_name"] = p_norm["graph_name"].strip()
            if has_gidx:
                p_norm["graph_index"] = chart_grammar._check_strict_int(
                    p_norm["graph_index"], f"panel '{pid}'.graph_index", min_val=0, err_code="ERR_COMPOSE_CONFIG"
                )

            prune_flag = _require_strict_bool(
                p_norm, "prune_unselected_graphs", default=True, label=f"ERR_COMPOSE_CONFIG: panel '{pid}'.prune_unselected_graphs"
            )
            p_norm["prune_unselected_graphs"] = prune_flag
            phys_id = (st_src.st_dev, st_src.st_ino) if st_src.st_ino else src_key
            if phys_id in source_prune_by_phys:
                prev_prune, prev_pid = source_prune_by_phys[phys_id]
                if prev_prune != prune_flag:
                    raise ValueError(
                        f"ERR_COMPOSE_CONFIG: Panels '{prev_pid}' and '{pid}' reference the same source_opju "
                        f"with conflicting prune_unselected_graphs ({prev_prune} vs {prune_flag})."
                    )
            else:
                source_prune_by_phys[phys_id] = (prune_flag, pid)

        elif kind == "image":
            raw_img = p_norm.get("source_image")
            if not isinstance(raw_img, str) or not raw_img.strip():
                raise ValueError(f"ERR_COMPOSE_IMAGE: panel '{pid}' requires non-empty 'source_image'.")
            img_p = _resolve_asset_path(raw_img, base_dir)
            img_sha, img_wh = _inspect_compose_image_asset(img_p)
            p_norm["source_image"] = str(img_p)
            image_hashes[str(img_p)] = img_sha
            source_image_paths.append(img_p)
            if img_wh is not None:
                intrinsic_sizes[pid] = img_wh

        elif kind == "inline_chart_grammar":
            raw_spec = p_norm.get("spec")
            if not isinstance(raw_spec, dict):
                raise ValueError(f"ERR_COMPOSE_INLINE: panel '{pid}'.spec must be a chart_grammar config dict.")
            spec_cfg = copy.deepcopy(raw_spec)
            spec_mode = str(spec_cfg.get("mode") or spec_cfg.get("render_path") or "chart_grammar").strip().lower()
            if spec_mode == "compose_figure":
                raise ValueError(f"ERR_COMPOSE_INLINE: Nested compose_figure is forbidden in panel '{pid}'.spec.")
            if _require_strict_bool(
                spec_cfg, "save_standalone_opju", default=False, label=f"ERR_COMPOSE_CONFIG: panel '{pid}'.spec.save_standalone_opju"
            ):
                raise ValueError(f"ERR_COMPOSE_INLINE: panel '{pid}'.spec cannot set save_standalone_opju=true.")
            # Internal temp .opju is required as a transport artifact for doc -a (closing F6)
            spec_cfg["build_opju"] = True
            for _ek in ("export", "export_spec"):
                if isinstance(spec_cfg.get(_ek), dict):
                    spec_cfg[_ek]["build_opju"] = True
            spec_cfg.setdefault("mode", "chart_grammar")
            spec_cfg.setdefault("title", f"{norm['title']}_{pid}")
            spec_cfg["_config_dir"] = str(base_dir)
            if ps_norm is not None and spec_cfg.get("paper_style") is None:
                spec_cfg["paper_style"] = copy.deepcopy(ps_norm)
            if norm.get("style_preset") and not spec_cfg.get("style_preset"):
                spec_cfg["style_preset"] = norm["style_preset"]
            if norm.get("locale") and not spec_cfg.get("locale"):
                spec_cfg["locale"] = norm["locale"]
            try:
                inline_findings: List[Dict[str, str]] = []
                work_inline, loaded_tbls, _, _ = _preload_grammar_config_data(spec_cfg, inline_findings)
                fig_spec_in = chart_grammar.compile_config_to_figure_spec(work_inline, loaded_tables=loaded_tbls)
                fig_spec_in.build_opju = True
            except Exception as exc:
                raise ValueError(f"ERR_COMPOSE_INLINE: Failed to compile inline_chart_grammar panel '{pid}': {exc}") from exc
            p_norm["spec"] = spec_cfg
            inline_fig_specs[pid] = fig_spec_in
            intrinsic_sizes[pid] = (float(fig_spec_in.width_mm), float(fig_spec_in.height_mm))

        norm_panels.append(p_norm)

    norm["panels"] = norm_panels

    # Pass 1 pure-Python layout solve (also validates all grid/rows/freeform geometry & quantization)
    preflight_plan = chart_grammar.solve_compose_layout_mm(
        norm["canvas"],
        norm["layout"],
        norm["panels"],
        panel_tags=norm["panel_tags"],
        intrinsic_sizes=intrinsic_sizes,
    )
    # Sync normalized canvas back
    norm["canvas"] = dict(preflight_plan["canvas_mm"])

    # Export spec resolution with strict booleans & unconditional LZW enforcement (closing F7)
    exp_cfg = copy.deepcopy(norm)
    for top_bk in ("build_opju", "export_pdf", "export_png", "make_qa_preview", "preview_png"):
        if top_bk in exp_cfg and exp_cfg[top_bk] is not None:
            _require_strict_bool(exp_cfg, top_bk, default=False, label=f"ERR_COMPOSE_CONFIG: {top_bk}")
    raw_exp_export = exp_cfg.get("export")
    raw_exp_spec = exp_cfg.get("export_spec")
    if raw_exp_export is not None and not isinstance(raw_exp_export, dict):
        raise ValueError(f"ERR_COMPOSE_CONFIG: export must be a dict, got {type(raw_exp_export).__name__}.")
    if raw_exp_spec is not None and not isinstance(raw_exp_spec, dict):
        raise ValueError(f"ERR_COMPOSE_CONFIG: export_spec must be a dict, got {type(raw_exp_spec).__name__}.")
    exp_block = raw_exp_export if isinstance(raw_exp_export, dict) else raw_exp_spec
    if exp_block is None:
        exp_block = {}
        exp_cfg["export"] = exp_block
    for eb_bk in ("build_opju", "make_qa_preview", "preview_png", "export_pdf", "export_png"):
        if eb_bk in exp_block and exp_block[eb_bk] is not None:
            _require_strict_bool(exp_block, eb_bk, default=False, label=f"ERR_COMPOSE_CONFIG: export.{eb_bk}")
    if exp_block.get("crop") is None and exp_block.get("margin_mode") is None and exp_cfg.get("margin_mode") is None:
        exp_block["crop"] = "page"
    if (
        exp_block.get("target_width_mm") is None
        and exp_block.get("target_width_in") is None
        and exp_cfg.get("target_width_mm") is None
        and exp_cfg.get("target_width_in") is None
    ):
        exp_block["target_width_mm"] = float(norm["canvas"]["width_mm"])
    exp_spec = origin_theme.resolve_export_spec(exp_cfg, journal_spec=js_name)
    if not exp_spec.get("formats"):
        raise ValueError("ERR_COMPOSE_CONFIG: export.formats must include at least one of 'tif', 'png', or 'pdf'.")
    if "tif" in exp_spec.get("formats", []):
        comp_norm = str(exp_spec.get("compression") or "").strip().lower()
        if comp_norm != "lzw":
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: compose_figure TIFF export requires lossless 'lzw' compression, got {exp_spec.get('compression')!r}."
            )

    # Output .opju & exported figure paths alias guard against ALL source_opju AND source_image files (closing F1)
    file_stem = origin_renderer._sanitize_file_stem(norm["title"], default="ComposeFig")
    raw_out_name = norm.get("output_opju_name")
    if raw_out_name is not None and str(raw_out_name).strip():
        out_name = Path(str(raw_out_name).strip()).name
        if Path(out_name).suffix.lower() not in (".opju", ".opj"):
            out_name = f"{out_name}.opju"
    else:
        out_name = f"{file_stem}.opju"
    out_opju_p = (eff_out_dir / out_name).resolve()
    out_candidates: List[Path] = [
        out_opju_p,
        out_opju_p.with_suffix(".opju"),
        out_opju_p.with_suffix(".opj"),
        (eff_out_dir / f"{file_stem}.tif").resolve(),
        (eff_out_dir / f"{file_stem}.tiff").resolve(),
        (eff_out_dir / f"{file_stem}.png").resolve(),
        (eff_out_dir / f"{file_stem}.pdf").resolve(),
        (eff_out_dir / "_qa_previews" / f"{file_stem}_preview.jpg").resolve(),
    ]
    all_protected_sources: List[Tuple[str, Path]] = [
        *[("source_opju", p) for p in source_opju_paths],
        *[("source_image", p) for p in source_image_paths],
    ]
    for src_kind, src_p in all_protected_sources:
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
    norm["output_opju_name"] = out_name

    combined_source_hashes = dict(source_opju_hashes)
    combined_source_hashes.update(image_hashes)
    norm["_source_hashes"] = combined_source_hashes
    norm["_image_hashes"] = dict(image_hashes)
    preflight_meta = {
        "out_opju": str(out_opju_p),
        "layout_name": norm["layout_name"],
        "source_hashes": combined_source_hashes,
        "source_opju_hashes": source_opju_hashes,
        "image_hashes": image_hashes,
        "intrinsic_sizes": {k: [v[0], v[1]] for k, v in intrinsic_sizes.items()},
        "export_spec": exp_spec,
        "paper_id": ps_norm["paper_id"] if ps_norm else None,
    }
    return norm, preflight_plan, inline_fig_specs, preflight_meta


def _run_compose_figure_mode(
    cfg: Dict[str, Any],
    out_dir: Path,
    skip_origin: bool,
    findings: List[Dict[str, str]],
) -> Dict[str, Any]:
    """Execute `mode == 'compose_figure'` (cross-OPJU Origin LayoutPage composition) with 0/6 discipline packs."""
    base_dir = Path(cfg.get("_config_dir") or Path.cwd())
    norm_cfg, preflight_plan, inline_fig_specs, pre_meta = validate_compose_figure_config(
        cfg, base_dir=base_dir, out_dir=out_dir
    )
    exp_spec = pre_meta["export_spec"]
    for adv in preflight_plan.get("advisories") or []:
        findings.append({"level": "WARN_COMPOSE_LAYOUT", "region": "Compose_Layout", "detail": str(adv)})

    if skip_origin:
        findings.append(
            {
                "level": "ERROR_COMPOSE_ORIGIN_REQUIRED",
                "code": "ERR_COMPOSE_ORIGIN_REQUIRED",
                "region": "Compose_Figure",
                "detail": "compose_figure requires an active OriginPro session; cannot run with --skip-origin.",
            }
        )
        payload: Dict[str, Any] = {
            "status": "error",
            "mode": "compose_figure",
            "error_code": "ERR_COMPOSE_ORIGIN_REQUIRED",
            "title": norm_cfg["title"],
            "layout_name": norm_cfg["layout_name"],
            "layout_plan": preflight_plan,
            "export_spec": exp_spec,
            "opju": None,
            "figures": {},
        }
        return _finalize_audit(
            out_dir,
            payload,
            [],
            findings,
            do_origin=False,
            fail_on_semantic_errors=True,
            rendered_audit=_skipped_rendered_audit(),
        )

    out_opju_target = Path(pre_meta["out_opju"])
    res = origin_renderer.compose_figure_origin(
        norm_cfg,
        out_dir=out_dir,
        out_opju=out_opju_target,
        export_spec=exp_spec,
        layout_plan=preflight_plan,
        inline_specs=inline_fig_specs,
    )

    findings.extend(_normalize_finding_list(res.get("findings"), "INFO_COMPOSE_FIGURE"))
    for be in _normalize_finding_list(res.get("blocking_errors"), "ERROR_COMPOSE_FIGURE"):
        if be not in findings:
            findings.append(be)
    for wr in _normalize_finding_list(res.get("warnings"), "WARN_COMPOSE_FIGURE"):
        if wr not in findings:
            findings.append(wr)

    res_status = str(res.get("status") or "error").strip().lower()
    mapped_status = "success" if res_status in ("ok", "success") else "error"
    opju_path = res.get("opju") if mapped_status == "success" else None
    expected_files: List[str] = []
    if mapped_status == "success":
        if opju_path:
            expected_files.append(str(opju_path))
        expected_files.extend(str(p) for p in (res.get("all_exported_files") or []) if p)

    final_layout_plan = res.get("layout_plan") or preflight_plan
    rendered_audit = res.get("rendered_audit")
    audit_deliv_fn = getattr(validator, "audit_rendered_deliverables", None)
    if rendered_audit is None and mapped_status == "success" and callable(audit_deliv_fn):
        rendered_audit = audit_deliv_fn(
            expected_files,
            export_spec=(res.get("export_spec") or exp_spec),
            opju_snapshot=res.get("opju_snapshot"),
            layout_plan=final_layout_plan,
            compose_plan=final_layout_plan,
            compose_receipt=res.get("compose_receipt"),
        )

    payload = {
        "status": mapped_status,
        "execution_mode": "origin_native" if mapped_status == "success" else "error",
        "mode": "compose_figure",
        "native_verified": bool(mapped_status == "success" and res.get("reopen_verified", False)),
        "error_code": res.get("error_code"),
        "title": norm_cfg["title"],
        "layout_name": norm_cfg["layout_name"],
        "opju": opju_path,
        "figures": res.get("figures") or res.get("primary_figures") or {},
        "primary_figures": res.get("primary_figures") or {},
        "export_spec": res.get("export_spec") or exp_spec,
        "layout_plan": final_layout_plan,
        "compose_receipt": res.get("compose_receipt"),
        "opju_snapshot": res.get("opju_snapshot"),
        "reopen_verified": bool(res.get("reopen_verified", False)),
    }
    if pre_meta.get("paper_id"):
        payload["paper_id"] = pre_meta["paper_id"]
    if res.get("origin_compat") is not None:
        payload["origin_compat"] = res["origin_compat"]
    return _finalize_audit(
        out_dir,
        payload,
        expected_files,
        findings,
        do_origin=bool(opju_path is not None),
        fail_on_semantic_errors=True,
        rendered_audit=rendered_audit,
        native_origin_used=True,
    )


def cmd_run_config(
    config_path: str | Path,
    skip_origin: bool = False,
    journal_spec: Optional[str] = None,
    paper_style: Optional[str | Path | Dict[str, Any]] = None,
    *,
    allow_origin_extension: bool = False,
) -> Dict[str, Any]:
    cfg_p = Path(config_path).resolve()
    cfg = json.loads(cfg_p.read_text(encoding="utf-8-sig"))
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
        if rp_hint in ("render_template", "update_existing", "compose_figure"):
            cfg["mode"] = rp_hint
        elif isinstance(cfg.get("data"), dict) or cfg.get("panels"):
            cfg["mode"] = "chart_grammar"
    mode = str(cfg["mode"]).strip()

    raw_od = cfg.get("output_dir")
    if not isinstance(raw_od, str) or not raw_od.strip():
        if mode == "compose_figure":
            raise ValueError("ERR_COMPOSE_CONFIG: compose_figure requires non-empty 'output_dir'.")
        raise ValueError("ERR_CONFIG_OUTPUT_DIR: task_config.json requires a non-empty string 'output_dir'.")
    out_dir = _resolve_asset_path(raw_od, cfg_p.parent)
    out_dir.mkdir(parents=True, exist_ok=True)

    findings: List[Dict[str, str]] = []
    expected_files: List[str] = []

    ext_plan: Optional[Dict[str, Any]] = None
    if cfg.get("origin_extension") is not None:
        wb_raw = cfg.get("writeback")
        wb_enabled = (
            _require_strict_bool(wb_raw, "enabled", default=False, label="writeback.enabled")
            if isinstance(wb_raw, dict)
            else False
        )
        src_opju_hint: Optional[Path] = None
        if isinstance(cfg.get("source_opju"), str) and cfg["source_opju"].strip():
            src_opju_hint = _resolve_asset_path(cfg["source_opju"], cfg_p.parent)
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
            return _finalize_audit(
                out_dir,
                err_payload,
                [],
                findings,
                do_origin=False,
                fail_on_semantic_errors=True,
                rendered_audit=_skipped_rendered_audit(),
                origin_extension_receipt=exc.receipt,
            )

    # 0. Route native template-reuse, copy-first project-update & cross-OPJU compose modes directly (0 discipline imports)
    if mode == "render_template":
        return _run_render_template_mode(
            cfg, out_dir, skip_origin=skip_origin, findings=findings, origin_extension=ext_plan
        )
    if mode == "update_existing":
        return _run_update_existing_mode(
            cfg, out_dir, skip_origin=skip_origin, findings=findings, origin_extension=ext_plan
        )
    if mode == "compose_figure":
        return _run_compose_figure_mode(
            cfg, out_dir, skip_origin=skip_origin, findings=findings
        )

    raw_out_dir = out_dir / "原始数据"
    raw_out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Route all declarative Chart Grammar modes directly
    if mode in _GRAMMAR_MODES or mode in chart_grammar.SUPPORTED_GRAMMAR_MODES or mode in GRAMMAR_SUBTYPE_ALIASES:
        return _run_grammar_mode(
            cfg, out_dir, raw_out_dir, skip_origin=skip_origin, findings=findings, origin_extension=ext_plan
        )

    # 2. Load unified Origin theme (defaults to `style_publication_minimal.json`) and activate runtime spec
    _resolve_config_relative_paths_in_place(cfg, cfg_p.parent, findings)
    ps_raw = cfg.get("paper_style")
    ps_norm = (
        origin_theme.load_paper_style(ps_raw, base_dir=cfg.get("_config_dir"))
        if (ps_raw is not None and not (isinstance(ps_raw, dict) and not ps_raw))
        else None
    )
    style_name_dom, style_base_dom = _resolve_theme_name_and_base_dir(cfg, ps_norm)
    style = origin_theme.load_theme(style_name_dom, base_dir=style_base_dom)
    if ps_norm is not None:
        style = origin_theme.apply_paper_style_to_theme(style, ps_norm)
    apply_js_fn = getattr(origin_theme, "apply_journal_spec", None)
    eff_js = cfg.get("journal_spec") or (ps_norm.get("journal_spec") if ps_norm else None)
    if eff_js and callable(apply_js_fn):
        style = apply_js_fn(style, eff_js)
    if isinstance(cfg.get("style_overrides"), dict) and cfg["style_overrides"]:
        style = origin_theme.apply_style_overrides_to_theme(style, cfg["style_overrides"])
    origin_builder.set_active_style(style)
    minimal_ticks = bool(style.get("minimal_axes", True))
    box_thickness = float(style.get("figure_box_linewidth", 3.0))

    # Default (`skip_origin=False`): 100% OriginPro native rendering + `expGraph` direct export (zero matplotlib!)
    exp_spec_dom = origin_theme.resolve_export_spec(cfg, journal_spec=eff_js)
    origin_builder.set_active_export_spec(exp_spec_dom)
    raw_exp_dom = (
        cfg.get("export")
        if isinstance(cfg.get("export"), dict)
        else (cfg.get("export_spec") if isinstance(cfg.get("export_spec"), dict) else {})
    )
    has_explicit_fmt = any(
        k in raw_exp_dom for k in ("formats", "export_png", "export_pdf", "export_tif")
    ) or any(k in cfg for k in ("export_png", "export_pdf", "export_tif"))
    has_explicit_dpi = (
        any(k in raw_exp_dom for k in ("dpi", "tif_dpi", "png_dpi"))
        or ("tif_dpi" in cfg)
        or bool(eff_js)
    )
    offline_exp_spec_dom = dict(exp_spec_dom)
    if not has_explicit_fmt:
        offline_exp_spec_dom["formats"] = ["png", "tif"]
        offline_exp_spec_dom["export_png"] = True
        offline_exp_spec_dom["export_tif"] = True
        offline_exp_spec_dom["export_pdf"] = False
    if not has_explicit_dpi:
        offline_exp_spec_dom["dpi"] = None
    style["_offline_export_spec"] = offline_exp_spec_dom
    use_origin_native = not bool(skip_origin)
    want_opju_saved = use_origin_native and bool(exp_spec_dom["build_opju"])

    if mode == "deconvolve":
        preset_data, merged_regions = _load_explicit_preset_and_regions(cfg)
        sample_name = cfg.get("sample_name", "Sample")
        modality = cfg.get("modality", "XPS").upper()
        input_path = Path(cfg["input_file"])

        regions_to_run = cfg.get("regions", list(merged_regions.keys()))
        missing_regs = [r for r in regions_to_run if r not in merged_regions]
        if missing_regs:
            raise KeyError(
                f"Region(s) {missing_regs} have no model definition in chosen preset/regions_config. "
                "Do not force-fit unmodeled regions; use mode='raw_preview' first or provide explicit `regions_config`."
            )

        charge_shift, charge_anchor_note, anchor_cfg = (
            _resolve_xps_charge_referencing(input_path, cfg, preset_data, findings, finding_region="C1s")
            if modality == "XPS"
            else (0.0, "non_xps", None)
        )

        regions_results: Dict[str, Dict[str, Any]] = {}
        figure_outputs: Dict[str, Dict[str, str]] = {}
        metrics_digest: Dict[str, Any] = {}

        for reg in regions_to_run:
            reg_cfg = merged_regions[reg]
            parsed = _get_parsers().parse_xps_avantage(input_path, reg) if modality == "XPS" else _get_parsers().parse_xy_text(input_path, despike=True)
            shift_use = charge_shift if modality == "XPS" else 0.0
            fit_res = _get_fitting().deconvolve_spectrum(
                parsed["x"],
                parsed["y"],
                reg_cfg,
                charge_shift_eV=shift_use,
                laser_nm=float(preset_data.get("laser_wavelength_nm", 532.0)),
            )
            fit_res["charge_anchor_note"] = charge_anchor_note if modality == "XPS" else "non_xps"
            findings.extend(validator.audit_deconv_region(reg, fit_res, reg_cfg))
            regions_results[reg] = fit_res
            metrics_digest[reg] = {
                "nrmse_pct": round(fit_res["nrmse_pct"], 3),
                "r_squared": round(fit_res["r_squared"], 5),
                "snr": fit_res.get("snr"),
                "audit_summary": fit_res.get("audit_summary"),
                "charge_shift_eV": round(shift_use, 4),
                "charge_anchor": fit_res["charge_anchor_note"],
                "components": [
                    {
                        "name": m["name"],
                        "center": round(m["center"], 3),
                        "fwhm": round(m["fwhm"], 3),
                        "area_pct": round(m["area_pct"], 2),
                        "subgroup_pct": round(m["subgroup_pct"], 2) if m["subgroup_pct"] is not None else None,
                    }
                    for m in fit_res["components"]
                ],
                "extra_ratios": {k: round(v, 3) for k, v in fit_res["extra_ratios"].items()},
            }

        if modality == "XPS":
            cross_cfg = preset_data.get("charge_referencing", {}).get("cross_check_anchor")
            findings.extend(validator.audit_xps_inter_region_charging(regions_results, cross_check_cfg=cross_cfg, primary_anchor_cfg=anchor_cfg))

        xlsx_path = excel_exporter.export_deconv_workbook(
            regions_results, raw_out_dir / f"{sample_name}_{modality}拟合数据汇总.xlsx", sample_name=sample_name
        )
        expected_files.append(xlsx_path)

        if use_origin_native:
            opju_dest = (out_dir / f"{sample_name}_{modality}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{sample_name}_{modality}.opju")
            saved_opju = origin_builder.build_deconv_opju(
                regions_results,
                opju_dest,
                sample_name=sample_name,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                stem_template=f"{{sample}}_{{reg}}_{modality}",
                region_titles=cfg.get("region_titles"),
                exported_figures_out=figure_outputs,
            )
            opju_path = saved_opju if want_opju_saved else None
            for fg in figure_outputs.values():
                expected_files.extend(fg.values())
            if opju_path:
                expected_files.append(opju_path)
        else:
            plt_mod = _get_plotter()
            for reg, fit_res in regions_results.items():
                reg_title = cfg.get("region_titles", {}).get(reg, reg)
                figure_outputs[reg] = plt_mod.plot_deconvolution(
                    fit_res, out_dir / f"{sample_name}_{reg}_{modality}", region_title=reg_title, sample_title=sample_name, style=style
                )
                expected_files.extend(figure_outputs[reg].values())
            opju_path = None

        return _finalize_audit(
            out_dir,
            {"status": "success", "mode": mode, "sample": sample_name, "charge_anchor": charge_anchor_note, "xlsx": xlsx_path, "opju": opju_path, "figures": figure_outputs, "metrics": metrics_digest},
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "batch_deconvolve":
        preset_data, merged_regions = _load_explicit_preset_and_regions(cfg)
        modality = cfg.get("modality", "Raman").upper()
        title = cfg.get("title", f"Batch_{modality}")
        reg_name = cfg["region"]
        if reg_name not in merged_regions:
            raise KeyError(f"Region '{reg_name}' not found in chosen preset/regions_config.")
        reg_cfg = merged_regions[reg_name]
        laser_nm = float(preset_data.get("laser_wavelength_nm", 532.0))

        cohort_aggregates: List[Dict[str, Any]] = []
        all_individual_rows: List[Dict[str, Any]] = []
        panel_items: List[Dict[str, Any]] = []

        for s_spec in cfg["samples"]:
            sid = s_spec["id"]
            sname = s_spec.get("name", sid)
            rep_files = s_spec.get("replicates") or [s_spec["file"]]
            rep_fits: List[Tuple[str, Dict[str, Any]]] = []

            for rf in rep_files:
                rf_p = Path(rf)
                if modality == "XPS":
                    shift, anc_note, _ = _resolve_xps_charge_referencing(
                        rf_p, cfg, preset_data, findings, finding_region=f"{sid}:C1s", override_manual_shift=s_spec.get("charge_shift_eV")
                    )
                    parsed = _get_parsers().parse_xps_avantage(rf_p, reg_name)
                else:
                    shift, anc_note = 0.0, "non_xps"
                    parsed = _get_parsers().parse_xy_text(rf_p, despike=True)

                f_res = _get_fitting().deconvolve_spectrum(parsed["x"], parsed["y"], reg_cfg, charge_shift_eV=shift, laser_nm=laser_nm)
                f_res["charge_anchor_note"] = anc_note
                findings.extend(validator.audit_deconv_region(f"{sid}:{rf_p.name}", f_res, reg_cfg))
                rep_fits.append((str(rf_p), f_res))

                ind_row: Dict[str, Any] = {
                    "Sample_ID": sid,
                    "Sample_Name": sname,
                    "Spot_File": rf_p.name,
                    "NRMSE_pct": round(f_res["nrmse_pct"], 3),
                    "R_squared": round(f_res["r_squared"], 5),
                }
                for rk, rv in f_res["extra_ratios"].items():
                    ind_row[rk] = round(rv, 4)
                for m in f_res["components"]:
                    ind_row[f"{m['name']}_Center"] = round(m["center"], 3)
                    ind_row[f"{m['name']}_FWHM"] = round(m["fwhm"], 3)
                    ind_row[f"{m['name']}_AreaPct"] = round(m["area_pct"], 3)
                all_individual_rows.append(ind_row)

            agg = _get_fitting().aggregate_replicate_deconvolutions(rep_fits)
            cohort_aggregates.append({"id": sid, "name": sname, "agg": agg})
            panel_items.append({"name": sname, "fit": agg["representative_fit"]})

            sub_raw = raw_out_dir / "单样品代表谱"
            excel_exporter.export_deconv_workbook({reg_name: agg["representative_fit"]}, sub_raw / f"{sid}_{modality}_代表谱数据.xlsx", sample_name=sid)

        comp_defs = reg_cfg["components"]
        comp_labels = [c.get("label", c["name"]) for c in comp_defs]
        comp_names_plain = [c["name"] for c in comp_defs]
        comp_colors = [c.get("color", "#3E86DE") for c in comp_defs]
        sample_short_labels = [e["id"] for e in cohort_aggregates]
        pct_matrix = np.array(
            [[e["agg"]["component_stats"][cn]["area_pct_mean"] for cn in comp_names_plain] for e in cohort_aggregates],
            dtype=float,
        )

        master_xlsx = excel_exporter.export_batch_deconv_master_workbook(
            cohort_aggregates,
            all_individual_rows,
            raw_out_dir / f"全部样品_{title}_分峰统计总表.xlsx",
            comparisons=cfg.get("comparisons"),
        )
        expected_files.append(master_xlsx)

        if use_origin_native:
            batch_figs: Dict[str, Dict[str, str]] = {}
            opju_dest = (out_dir / f"{title}_Master.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}_Master.opju")
            saved_opju = origin_builder.build_batch_deconv_opju(
                cohort_aggregates,
                reg_name,
                comp_names_plain,
                comp_colors,
                pct_matrix,
                opju_dest,
                project_title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                grid_ncols=int(cfg.get("grid_ncols", 3)),
                export_dir=out_dir,
                exported_figures_out=batch_figs,
            )
            opju_path = saved_opju if want_opju_saved else None
            grid_figs = batch_figs["panel_grid"]
            bar_figs = batch_figs["stacked_bar"]
            expected_files.extend([*grid_figs.values(), *bar_figs.values()])
            if opju_path:
                expected_files.append(opju_path)
        else:
            plt_mod = _get_plotter()
            grid_figs = plt_mod.plot_deconv_grid(
                panel_items, out_dir / f"{title}_PanelGrid", ncols=int(cfg.get("grid_ncols", 3)), style=style
            )
            bar_figs = plt_mod.plot_stacked_bar(
                sample_short_labels, comp_labels, comp_colors, pct_matrix, out_dir / f"{title}_StackedBar", y_label=f"{reg_name} Area Fraction (%)", style=style
            )
            expected_files.extend([*grid_figs.values(), *bar_figs.values()])
            opju_path = None

        cohort_summary = [
            {
                "id": e["id"],
                "representative_spot": Path(e["agg"]["representative_source"]).name,
                "ratios_mean": {k: round(v["mean"], 3) for k, v in e["agg"]["ratio_stats"].items()},
                "area_pct_mean": {k: round(v["area_pct_mean"], 2) for k, v in e["agg"]["component_stats"].items()},
            }
            for e in cohort_aggregates
        ]
        return _finalize_audit(
            out_dir,
            {
                "status": "success",
                "mode": mode,
                "n_samples": len(cohort_aggregates),
                "total_spectra_fitted": len(all_individual_rows),
                "master_xlsx": master_xlsx,
                "opju": opju_path,
                "figures": {"panel_grid": grid_figs, "stacked_bar": bar_figs},
                "cohort_summary": cohort_summary,
            },
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "waterfall":
        modality = cfg.get("modality", "XRD").upper()
        title = cfg.get("title", f"{modality}_Waterfall")
        invert_x = bool(cfg.get("invert_x", modality in ("FTIR", "XPS")))
        x_label = cfg.get("x_label", "$2\\theta$ (deg.)" if modality == "XRD" else "Wavenumber (cm$^{-1}$)")
        y_label = cfg.get("y_label", "Intensity (a.u.)")
        x_win = tuple(cfg["x_window"]) if "x_window" in cfg else None
        markers = cfg.get("markers", [])
        reference_sticks = cfg.get("reference_sticks", [])
        exp_spec_wf = origin_theme.resolve_export_spec(cfg, journal_spec=cfg.get("journal_spec"))
        norm_each_wf = bool(cfg.get("normalize_each", True))

        raw_series = []
        feature_rows: List[Dict[str, Any]] = []
        for s_item in cfg["series"]:
            fp = Path(s_item["file"])
            if modality == "XRD":
                parsed = _get_parsers().parse_xrd(fp)
                if markers:
                    for ft in _get_fitting().analyze_xrd_features(parsed["x"], parsed["y"], markers):
                        feature_rows.append({"Sample": s_item["name"], **ft})
            elif modality == "FTIR":
                parsed = _get_parsers().parse_ftir(fp)
            else:
                parsed = _get_parsers().parse_xy_text(fp)
            raw_series.append({"name": s_item["name"], "x": parsed["x"], "y": parsed["y"], "color": s_item.get("color")})

        if use_origin_native:
            # Adaptive offset_step: normalized spectra need >=1.12 step so peaks never pierce upper baselines
            n_s = len(raw_series)
            if norm_each_wf:
                default_step = 1.24 if n_s <= 3 else (1.18 if n_s <= 5 else 1.12)
            else:
                default_step = 0.58 if n_s <= 2 else (0.52 if n_s <= 4 else 0.46)
            proc_curves = _prepare_waterfall_curves(
                raw_series,
                style,
                x_window=x_win,
                normalize_each=norm_each_wf,
                offset_step=float(cfg.get("offset_step", default_step)),
                norm_exclude_windows=cfg.get("norm_exclude_windows"),
                clip_top_factor=cfg.get("clip_top_factor"),
            )
            fig_paths: Dict[str, str] = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_waterfall_opju(
                proc_curves,
                opju_dest,
                x_label=x_label,
                y_label=y_label,
                invert_x=invert_x,
                project_title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                markers=markers,
                reference_sticks=reference_sticks,
                export_spec=exp_spec_wf,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            plt_mod = _get_plotter()
            fig_paths, proc_curves = plt_mod.plot_waterfall(
                raw_series,
                out_dir / title,
                x_label=x_label,
                y_label=y_label,
                invert_x=invert_x,
                x_window=x_win,
                markers=markers,
                reference_sticks=reference_sticks,
                normalize_each=norm_each_wf,
                offset_step=float(cfg.get("offset_step", 1.24 if len(raw_series) <= 3 else 1.18)),
                norm_exclude_windows=cfg.get("norm_exclude_windows"),
                clip_top_factor=cfg.get("clip_top_factor"),
                style=style,
                export_spec=offline_exp_spec_dom,
            )
            opju_path = None

        xlsx_path = excel_exporter.export_waterfall_workbook(
            proc_curves, raw_out_dir / f"{title}_原始与偏移汇总.xlsx", x_header=modality, feature_rows=feature_rows or None
        )
        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finalize_audit(
            out_dir,
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths, "feature_count": len(feature_rows)},
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "nyquist":
        title = cfg.get("title", "EIS_Nyquist")
        pal = style["series_palette"]
        add_inset = bool(cfg.get("add_hf_inset", True))
        eis_series = []
        for idx, s_item in enumerate(cfg["series"]):
            parsed = _get_parsers().parse_eis(s_item["file"])
            eis_series.append({"name": s_item["name"], "color": s_item.get("color") or pal[idx % len(pal)], **parsed})

        xlsx_path = excel_exporter.export_nyquist_workbook(eis_series, raw_out_dir / f"{title}_阻抗数据汇总.xlsx")
        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_nyquist_opju(
                eis_series,
                opju_dest,
                project_title=title,
                add_hf_inset=add_inset,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _get_plotter().plot_nyquist(eis_series, out_dir / title, add_hf_inset=add_inset, style=style)
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finalize_audit(
            out_dir,
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths},
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "bet_porosity":
        title = cfg.get("title", "BET_Porosity")
        iso = _get_parsers().parse_bet_isotherm(cfg["isotherm_file"])
        psd = _get_parsers().parse_bet_psd(cfg["psd_file"])
        bet_sa = cfg.get("bet_surface_area_m2_g")
        xlsx_path = excel_exporter.export_bet_workbook(iso, psd, raw_out_dir / f"{title}_吸脱附与孔径汇总.xlsx", bet_area=bet_sa)

        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_bet_opju(
                iso,
                psd,
                opju_dest,
                title=title,
                bet_surface_area_m2_g=bet_sa,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _get_plotter().plot_bet_dual(iso, psd, out_dir / title, bet_surface_area_m2_g=bet_sa, style=style)
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finalize_audit(
            out_dir,
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths, "max_adsorbed_cm3_g": round(iso["max_vol_cm3_g"], 2)},
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "particle_size":
        title = cfg.get("title", "Particle_Size_Distribution")
        sample_name = cfg.get("sample_name", "Sample")
        ps = _get_parsers().parse_mastersizer_xls(cfg["input_file"])
        xlims = tuple(cfg["x_limits"]) if "x_limits" in cfg else None
        xlsx_path = excel_exporter.export_particle_size_workbook(ps, raw_out_dir / f"{title}_粒度分布汇总.xlsx", sample_name=sample_name)

        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_particle_size_opju(
                ps,
                opju_dest,
                title=title,
                x_limits=xlims,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _get_plotter().plot_particle_size_log(
                ps, out_dir / title, sample_title=sample_name, x_limits=xlims or (0.5, 200.0), style=style
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finalize_audit(
            out_dir,
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths, "metrics": ps["metrics"]},
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "epr_spectrum":
        title = cfg.get("title", "EPR_Derivative")
        sample_name = cfg.get("sample_name", "Sample")
        parsed = _get_parsers().parse_epr(cfg["input_file"])
        epr_m = _get_fitting().analyze_epr_derivative(parsed["x"], parsed["y"])
        xlsx_path = excel_exporter.export_epr_workbook(
            parsed["x"], parsed["y"], epr_m, raw_out_dir / f"{title}_顺磁数据汇总.xlsx", x_label=parsed.get("x_label", "g-factor").replace("$", "")
        )

        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_epr_opju(
                parsed["x"],
                epr_m,
                opju_dest,
                x_label=parsed.get("x_label", "g-factor"),
                title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _get_plotter().plot_epr_derivative(
                parsed["x"], epr_m, out_dir / title, x_label=parsed.get("x_label", "$g$-factor"), sample_title=sample_name, style=style
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finalize_audit(
            out_dir,
            {
                "status": "success",
                "mode": mode,
                "xlsx": xlsx_path,
                "opju": opju_path,
                "figures": fig_paths,
                "zero_crossing_center": round(epr_m["center_zero_crossing"], 5),
                "peak_to_peak_width": round(epr_m["peak_to_peak_width"], 5),
            },
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "conductivity":
        title = cfg.get("title", "Powder_Conductivity")
        sample_name = cfg.get("sample_name", "Sample")
        log_cond = bool(cfg.get("log_conductivity", True))
        cond = _get_parsers().parse_conductivity_xlsx(cfg["input_file"])
        xlsx_path = excel_exporter.export_conductivity_workbook(cond, raw_out_dir / f"{title}_电导与压实汇总.xlsx")

        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_conductivity_opju(
                cond,
                opju_dest,
                title=title,
                log_conductivity=log_cond,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _get_plotter().plot_conductivity_pressure(
                cond, out_dir / title, sample_title=sample_name, log_conductivity=log_cond, style=style
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finalize_audit(
            out_dir,
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths},
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "xy_trend":
        import pandas as pd

        title = cfg.get("title", "XY_Trend")
        x_label = cfg.get("x_label", "X")
        y_label = cfg.get("y_label", "Y")
        log_x = bool(cfg.get("log_x", False))
        log_y = bool(cfg.get("log_y", False))
        invert_x = bool(cfg.get("invert_x", False))
        show_mk = bool(cfg.get("show_markers", True))
        pal = style["series_palette"]

        series_list: List[Dict[str, Any]] = []
        for idx, s_spec in enumerate(cfg["series"]):
            fp = Path(s_spec["file"])
            xc = s_spec.get("x_col", 0)
            yc = s_spec.get("y_col", 1)
            if fp.suffix.lower() in (".xlsx", ".xlsm", ".xls", ".csv", ".tsv"):
                df = _load_plain_tabular_sheet(
                    fp, sheet=s_spec.get("sheet", 0), header_row=s_spec.get("header", 0 if isinstance(xc, str) else None)
                )
                xc_n = _resolve_df_col_name(df, xc)
                yc_n = _resolve_df_col_name(df, yc)
                xv = pd.to_numeric(df[xc_n], errors="coerce").to_numpy(dtype=float)
                yv = pd.to_numeric(df[yc_n], errors="coerce").to_numpy(dtype=float)
                mask = np.isfinite(xv) & np.isfinite(yv)
                xv, yv = xv[mask], yv[mask]
            else:
                parsed = _get_parsers().parse_xy_text(fp, despike=False, x_col=int(xc), y_col=int(yc))
                xv, yv = parsed["x"], parsed["y"]
            series_list.append(
                {
                    "name": re.sub(r'\.(ndax|nda|bin|mpt|dta)$', '', s_spec["name"], flags=re.IGNORECASE),
                    "x": xv,
                    "y": yv,
                    "color": s_spec.get("color") or pal[idx % len(pal)],
                }
            )

        xlsx_path = excel_exporter.export_xy_series_workbook(series_list, raw_out_dir / f"{title}_曲线数据汇总.xlsx")
        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_xy_trend_opju(
                series_list,
                opju_dest,
                x_label=x_label,
                y_label=y_label,
                log_x=log_x,
                log_y=log_y,
                invert_x=invert_x,
                show_markers=show_mk,
                title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _get_plotter().plot_xy_multi_series(
                series_list,
                out_dir / title,
                x_label=x_label,
                y_label=y_label,
                log_x=log_x,
                log_y=log_y,
                invert_x=invert_x,
                show_markers=show_mk,
                style=style,
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finalize_audit(
            out_dir,
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths},
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "neware_galvanostatic":
        title = cfg.get("title", "Neware_Rate_Discharge")
        v_cut = cfg.get("voltage_cutoff")
        req_basis = cfg.get("capacity_basis", "auto")
        pal = style["series_palette"]

        rate_items: List[Dict[str, Any]] = []
        for idx, s_spec in enumerate(cfg["series"]):
            fp = Path(s_spec["file"])
            nd = _get_parsers().parse_neware_auto(fp, mass_mg_override=s_spec.get("mass_mg"))
            dc = _get_parsers().extract_primary_discharge_curve(nd, voltage_cutoff=v_cut)
            col = s_spec.get("color") or pal[idx % len(pal)]
            rate_items.append({"name": re.sub(r'\.(ndax|nda|bin|mpt|dta)$', '', s_spec["name"], flags=re.IGNORECASE), "color": col, "source_file": fp.name, **dc})

        all_have_mass = all(bool(it["has_active_mass"]) for it in rate_items)
        if req_basis == "specific_mAh_g" and not all_have_mass:
            missing_l = [it["source_file"] for it in rate_items if not it["has_active_mass"]]
            raise ValueError(f"capacity_basis='specific_mAh_g' requested, but active mass (mg) is missing for: {missing_l}")
        cap_basis = "raw_mAh" if (req_basis == "raw_mAh" or not all_have_mass) else "specific_mAh_g"
        findings.extend(validator.audit_neware_mass(rate_items, cap_basis))

        q_key = "specific_capacity_mAh_g" if cap_basis == "specific_mAh_g" else "capacity_mAh"
        plot_x_label = _resolve_capacity_axis_label(cfg.get("x_label"), cap_basis, findings, origin_plain=False)
        origin_xl = _resolve_capacity_axis_label(cfg.get("x_label"), cap_basis, [], origin_plain=True)

        plot_series = [
            {
                "name": it["name"],
                "x": it[q_key],
                "y": it["voltage_V"],
                "color": it["color"],
                "plot_type": "l",
            }
            for it in rate_items
        ]
        xlsx_path = excel_exporter.export_neware_rate_workbook(
            rate_items, raw_out_dir / f"{title}_倍率放电与能量汇总.xlsx", capacity_basis=cap_basis
        )

        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_xy_trend_opju(
                plot_series,
                opju_dest,
                x_label=origin_xl,
                y_label=cfg.get("y_label", "Voltage (V vs. Li/Li^+)").replace("$", ""),
                show_markers=False,
                title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _get_plotter().plot_xy_multi_series(
                plot_series,
                out_dir / title,
                x_label=plot_x_label,
                y_label=cfg.get("y_label", "Voltage (V vs. Li/Li$^+$)"),
                show_markers=False,
                style=style,
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        metrics_out = [
            {
                "name": it["name"],
                "has_active_mass": it["has_active_mass"],
                "mass_mg": it["mass_mg"],
                "capacity_mAh": round(it["max_capacity_mAh"], 4),
                "specific_capacity_mAh_g": round(it["max_capacity_mAh_g"], 2) if it.get("max_capacity_mAh_g") is not None else None,
                "median_voltage_V": round(it["median_voltage_V"], 4),
                "energy_mWh": round(it["max_energy_mWh"], 4),
                "specific_energy_Wh_kg": round(it["max_energy_Wh_kg"], 1) if it.get("max_energy_Wh_kg") is not None else None,
            }
            for it in rate_items
        ]
        return _finalize_audit(
            out_dir,
            {
                "status": "success",
                "mode": mode,
                "capacity_basis": cap_basis,
                "xlsx": xlsx_path,
                "opju": opju_path,
                "figures": fig_paths,
                "electrochem_metrics": metrics_out,
            },
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "raw_preview":
        sample_name = cfg.get("sample_name", "Sample")
        modality = cfg.get("modality", "XPS").upper()
        input_path = Path(cfg["input_file"])
        regions = cfg.get("regions", ["C1s"])
        shift_use, shift_note, _ = (
            _resolve_xps_charge_referencing(input_path, cfg, {}, findings, finding_region="C1s", default_auto=False)
            if modality == "XPS"
            else (0.0, "non_xps", None)
        )

        raw_regions: Dict[str, Dict[str, Any]] = {}
        fig_outputs: Dict[str, Dict[str, str]] = {}
        preview_metrics: Dict[str, Any] = {}
        for reg in regions:
            parsed = _get_parsers().parse_xps_avantage(input_path, reg) if modality == "XPS" else _get_parsers().parse_xy_text(input_path, despike=True)
            xv = parsed["x"] + (shift_use if modality == "XPS" else 0.0)
            yv = parsed["y"]
            if "x_window" in cfg:
                wlo, whi = min(cfg["x_window"]), max(cfg["x_window"])
                m = (xv >= wlo) & (xv <= whi)
                if np.sum(m) >= 5:
                    xv, yv = xv[m], yv[m]
            snr_val = _get_parsers()._estimate_snr_quick(yv)
            pk_x = float(xv[int(np.argmax(yv - _get_fitting().linear_baseline(xv, yv)))])
            inv_x = bool(cfg.get("invert_x", modality in ("XPS", "FTIR")))
            xl = cfg.get("x_label", "Binding Energy (eV)" if modality == "XPS" else "Wavenumber (cm$^{-1}$)")
            yl = cfg.get("y_label", "Intensity (Counts / s)" if modality == "XPS" else "Intensity (a.u.)")
            raw_regions[reg] = {
                "x": xv,
                "y": yv,
                "invert_x": inv_x,
                "x_label": xl,
                "y_label": yl,
                "snr": snr_val,
                "peak_x": pk_x,
            }
            preview_metrics[reg] = {
                "x_range": [round(float(xv.min()), 2), round(float(xv.max()), 2)],
                "max_peak_pos": round(pk_x, 2),
                "approx_snr": snr_val,
                "trace_signal_flag": snr_val < 3.5,
            }
            if snr_val < 3.5:
                findings.append({"level": "INFO_TRACE_SIGNAL", "region": reg, "detail": f"Raw spectrum SNR={snr_val:.1f} < 3.5 (near background/noise)."})

        xlsx_path = excel_exporter.export_raw_preview_workbook(raw_regions, raw_out_dir / f"{sample_name}_{modality}_RawPreview.xlsx", sample_name=sample_name)
        expected_files.append(xlsx_path)

        if use_origin_native:
            opju_dest = (out_dir / f"{sample_name}_{modality}_RawPreview.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{sample_name}_{modality}_RawPreview.opju")
            saved_opju = origin_builder.build_raw_preview_opju(
                raw_regions,
                opju_dest,
                sample_name=sample_name,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                exported_figures_out=fig_outputs,
            )
            opju_path = saved_opju if want_opju_saved else None
            for fg in fig_outputs.values():
                expected_files.extend(fg.values())
            if opju_path:
                expected_files.append(opju_path)
        else:
            plt_mod = _get_plotter()
            for reg, d in raw_regions.items():
                fig_outputs[reg] = plt_mod.plot_raw_spectrum(
                    d["x"],
                    d["y"],
                    out_dir / f"{sample_name}_{reg}_RawPreview",
                    region_title=cfg.get("region_titles", {}).get(reg, reg),
                    sample_title=sample_name,
                    x_label=d["x_label"],
                    y_label=d["y_label"],
                    invert_x=d["invert_x"],
                    snr=d["snr"],
                    peak_x=d["peak_x"],
                    style=style,
                )
                expected_files.extend(fig_outputs[reg].values())
            opju_path = None

        return _finalize_audit(
            out_dir,
            {"status": "success", "mode": mode, "sample": sample_name, "charge_anchor": shift_note, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_outputs, "preview_metrics": preview_metrics},
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "model_sensitivity":
        preset_data, _ = _load_explicit_preset_and_regions(cfg)
        sample_name = cfg.get("sample_name", "Sample")
        modality = cfg.get("modality", "XPS").upper()
        reg_name = cfg["region"]
        input_path = Path(cfg["input_file"])

        cand_models = cfg.get("models") or preset_data.get("candidate_models", {}).get(reg_name)
        if not cand_models or not isinstance(cand_models, dict):
            raise KeyError(f"No candidate_models defined for region '{reg_name}' in preset or config.")

        shift_use, shift_note, _ = (
            _resolve_xps_charge_referencing(input_path, cfg, preset_data, findings, finding_region="C1s")
            if modality == "XPS"
            else (0.0, "non_xps", None)
        )
        parsed = _get_parsers().parse_xps_avantage(input_path, reg_name) if modality == "XPS" else _get_parsers().parse_xy_text(input_path, despike=True)

        panel_items: List[Dict[str, Any]] = []
        model_rows: List[Dict[str, Any]] = []
        comp_pct_collector: Dict[str, Dict[str, Any]] = {}
        model_summaries: Dict[str, Any] = {}

        for mid, rcfg in cand_models.items():
            f_res = _get_fitting().deconvolve_spectrum(parsed["x"], parsed["y"], rcfg, charge_shift_eV=shift_use)
            f_res["charge_anchor_note"] = shift_note
            findings.extend(validator.audit_deconv_region(f"{reg_name}:{mid}", f_res, rcfg))
            panel_items.append({"name": mid, "fit": f_res})
            model_summaries[mid] = {
                "title": rcfg.get("title", mid),
                "rationale": rcfg.get("rationale", ""),
                "nrmse_pct": round(f_res["nrmse_pct"], 3),
                "r_squared": round(f_res["r_squared"], 5),
                "audit_summary": f_res.get("audit_summary"),
                "components": [
                    {
                        "name": m["name"],
                        "center": round(m["center"], 3),
                        "fwhm": round(m["fwhm"], 3),
                        "area_pct": round(m["area_pct"], 2),
                        "subgroup_pct": round(m["subgroup_pct"], 2) if m["subgroup_pct"] is not None else None,
                    }
                    for m in f_res["components"]
                ],
            }
            for m in f_res["components"]:
                model_rows.append(
                    {
                        "Model_ID": mid,
                        "NRMSE_pct": round(f_res["nrmse_pct"], 3),
                        "R_squared": round(f_res["r_squared"], 5),
                        "Component": m["name"],
                        "Center_eV": round(m["center"], 3),
                        "FWHM_eV": round(m["fwhm"], 3),
                        "Area_pct": round(m["area_pct"], 2),
                        "Subgroup_pct": round(m["subgroup_pct"], 2) if m["subgroup_pct"] is not None else None,
                        "Audit_Flags": f_res.get("audit_summary"),
                        "Rationale": rcfg.get("rationale", ""),
                    }
                )
                comp_pct_collector.setdefault(m["name"], {"total": [], "sub": []})
                comp_pct_collector[m["name"]]["total"].append((mid, round(m["area_pct"], 2)))
                if m["subgroup_pct"] is not None:
                    comp_pct_collector[m["name"]]["sub"].append((mid, round(m["subgroup_pct"], 2)))

        comp_ranges = []
        for cname, bucket in comp_pct_collector.items():
            tot_vals = [v for _, v in bucket["total"]]
            sub_vals = [v for _, v in bucket["sub"]]
            comp_ranges.append(
                {
                    "Component": cname,
                    "Models_Present": len(tot_vals),
                    "AreaPct_Min": min(tot_vals),
                    "AreaPct_Max": max(tot_vals),
                    "AreaPct_Swing": round(max(tot_vals) - min(tot_vals), 2),
                    "SubgroupPct_Min": min(sub_vals) if sub_vals else None,
                    "SubgroupPct_Max": max(sub_vals) if sub_vals else None,
                    "Sensitivity_Note": "MODEL_SENSITIVE (>10% swing)" if (max(tot_vals) - min(tot_vals) > 10.0) else "ROBUST (<=10% swing)",
                }
            )

        title = cfg.get("title", f"{sample_name}_{reg_name}_CandidateModels")
        xlsx_path = excel_exporter.export_model_sensitivity_workbook(
            model_rows, comp_ranges, raw_out_dir / f"{title}_模型敏感性与触界对比.xlsx"
        )
        expected_files.append(xlsx_path)

        if use_origin_native:
            grid_figs = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_deconv_grid_opju(
                panel_items,
                opju_dest,
                ncols=int(cfg.get("grid_ncols", 2)),
                project_title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=2.2,
                export_dir=out_dir,
                export_stem=f"{title}_Grid",
                exported_figures_out=grid_figs,
            )
            opju_path = saved_opju if want_opju_saved else None
            expected_files.extend(grid_figs.values())
            if opju_path:
                expected_files.append(opju_path)
        else:
            grid_figs = _get_plotter().plot_deconv_grid(
                panel_items, out_dir / f"{title}_Grid", ncols=int(cfg.get("grid_ncols", 2)), style=style
            )
            expected_files.extend(grid_figs.values())
            opju_path = None

        return _finalize_audit(
            out_dir,
            {
                "status": "success",
                "mode": mode,
                "sample": sample_name,
                "region": reg_name,
                "charge_anchor": shift_note,
                "xlsx": xlsx_path,
                "opju": opju_path,
                "figures": {"comparison_grid": grid_figs},
                "model_summaries": model_summaries,
                "component_sensitivity_ranges": comp_ranges,
            },
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "replot_deconv":
        sample_name = cfg.get("sample_name", "Sample")
        input_path = Path(cfg["input_file"])
        sheets = cfg["sheets"]
        pal = style["deconv_colors"]["components"]
        regions_results = {}
        fig_outputs = {}
        replot_digest: Dict[str, Any] = {}

        for sh_name in sheets:
            fit_res = _get_parsers().parse_fitted_deconv_excel(input_path, sh_name, palette=pal, invert_x=cfg.get("invert_x"))
            regions_results[sh_name] = fit_res
            replot_digest[sh_name] = {
                "nrmse_pct": round(fit_res["nrmse_pct"], 4),
                "r_squared": round(fit_res["r_squared"], 5),
                "components": [{"name": m["name"], "peak_at_x": round(m["center"], 3), "area_pct": round(m["area_pct"], 2)} for m in fit_res["components"]],
            }

        if use_origin_native:
            opju_dest = (out_dir / f"{sample_name}_Replotted.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{sample_name}_Replotted.opju")
            saved_opju = origin_builder.build_deconv_opju(
                regions_results,
                opju_dest,
                sample_name=sample_name,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                stem_template="{sample}_{reg}_Replot",
                region_titles=cfg.get("region_titles"),
                exported_figures_out=fig_outputs,
            )
            opju_path = saved_opju if want_opju_saved else None
            for fg in fig_outputs.values():
                expected_files.extend(fg.values())
            if opju_path:
                expected_files.append(opju_path)
        else:
            plt_mod = _get_plotter()
            for sh_name, fit_res in regions_results.items():
                reg_title = cfg.get("region_titles", {}).get(sh_name, sh_name)
                fig_outputs[sh_name] = plt_mod.plot_deconvolution(
                    fit_res, out_dir / f"{sample_name}_{sh_name}_Replot", region_title=reg_title, sample_title=sample_name, style=style
                )
                expected_files.extend(fig_outputs[sh_name].values())
            opju_path = None

        return _finalize_audit(
            out_dir,
            {"status": "success", "mode": mode, "sample": sample_name, "source_table": str(input_path), "opju": opju_path, "figures": fig_outputs, "replot_metrics": replot_digest},
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    if mode == "composite_figure":
        title = cfg.get("title", "Paper_Composite_Figure")
        pal = style["series_palette"]
        panels_rendered: List[Dict[str, Any]] = []
        panel_charge_refs: Dict[str, Dict[str, Any]] = {}

        for p_cfg in cfg["panels"]:
            ptype = p_cfg["type"]
            pid = p_cfg.get("panel_id", ptype)
            ptitle = p_cfg.get("panel_title", "")

            if ptype == "deconvolve":
                mod = p_cfg.get("modality", "XPS").upper()
                pdata, merged_regs = _load_explicit_preset_and_regions(p_cfg)
                reg = p_cfg["region"]
                if reg not in merged_regs:
                    raise KeyError(
                        f"Region '{reg}' in composite panel '{pid}' has no model definition in chosen preset/regions_config."
                    )
                rcfg = merged_regs[reg]
                inp = Path(p_cfg["input_file"])
                if mod == "XPS":
                    shift, shift_note, _ = _resolve_xps_charge_referencing(inp, p_cfg, pdata, findings, finding_region=f"{pid}:{reg}")
                else:
                    shift, shift_note = 0.0, "non_xps"
                parsed = _get_parsers().parse_xps_avantage(inp, reg) if mod == "XPS" else _get_parsers().parse_xy_text(inp, despike=True)
                f_res = _get_fitting().deconvolve_spectrum(
                    parsed["x"],
                    parsed["y"],
                    rcfg,
                    charge_shift_eV=shift,
                    laser_nm=float(pdata.get("laser_wavelength_nm", 532.0)),
                )
                f_res["charge_anchor_note"] = shift_note
                findings.extend(validator.audit_deconv_region(f"{pid}:{reg}", f_res, rcfg))
                if mod == "XPS":
                    panel_charge_refs[pid] = {
                        "region": reg,
                        "charge_shift_eV": round(shift, 4),
                        "charge_anchor": shift_note,
                    }
                panels_rendered.append({"panel_id": pid, "panel_title": ptitle, "panel_type": "deconvolve", "fit_result": f_res, "right_title": p_cfg.get("right_title", "")})

            elif ptype == "waterfall":
                mod = p_cfg.get("modality", "XRD").upper()
                inv_x = bool(p_cfg.get("invert_x", mod in ("FTIR", "XPS")))
                x_win = tuple(p_cfg["x_window"]) if "x_window" in p_cfg else None
                off_step = float(p_cfg.get("offset_step", 1.18))
                proc_c = []
                for s_i, s_it in enumerate(p_cfg["series"]):
                    fp = Path(s_it["file"])
                    pr = _get_parsers().parse_xrd(fp) if mod == "XRD" else (_get_parsers().parse_ftir(fp) if mod == "FTIR" else _get_parsers().parse_xy_text(fp))
                    xv, yv = pr["x"], pr["y"]
                    if x_win is not None:
                        m = (xv >= min(x_win)) & (xv <= max(x_win))
                        xv, yv = xv[m], yv[m]
                    yn = _normalize_with_exclusions(
                        xv,
                        yv,
                        bool(p_cfg.get("normalize_each", True)),
                        p_cfg.get("norm_exclude_windows"),
                        p_cfg.get("clip_top_factor"),
                    )
                    proc_c.append({"name": s_it["name"], "color": s_it.get("color") or pal[s_i % len(pal)], "x": xv, "y_raw": yv, "y_offset": yn + s_i * off_step})
                panels_rendered.append(
                    {
                        "panel_id": pid,
                        "panel_title": ptitle,
                        "panel_type": "waterfall",
                        "processed_curves": proc_c,
                        "invert_x": inv_x,
                        "offset_step": off_step,
                        "x_label": p_cfg.get("x_label", "$2\\theta$ (deg.)" if mod == "XRD" else "Wavenumber (cm$^{-1}$)"),
                        "y_label": p_cfg.get("y_label", "Intensity (a.u.)"),
                        "markers": p_cfg.get("markers", []),
                    }
                )

            elif ptype == "nyquist":
                eis_s = []
                for s_i, s_it in enumerate(p_cfg["series"]):
                    pr = _get_parsers().parse_eis(s_it["file"])
                    eis_s.append({"name": s_it["name"], "color": s_it.get("color") or pal[s_i % len(pal)], **pr})
                panels_rendered.append({"panel_id": pid, "panel_title": ptitle, "panel_type": "nyquist", "eis_series": eis_s, "add_hf_inset": bool(p_cfg.get("add_hf_inset", True))})

            elif ptype == "neware_galvanostatic":
                s_list = []
                dcs = []
                v_cut = p_cfg.get("voltage_cutoff")
                for s_i, s_it in enumerate(p_cfg["series"]):
                    nd = _get_parsers().parse_neware_auto(s_it["file"], mass_mg_override=s_it.get("mass_mg"))
                    dc = _get_parsers().extract_primary_discharge_curve(nd, voltage_cutoff=v_cut)
                    dcs.append((s_i, s_it, dc))
                all_m = all(dc["has_active_mass"] for _, _, dc in dcs)
                q_k = "specific_capacity_mAh_g" if all_m else "capacity_mAh"
                p_basis = "specific_mAh_g" if all_m else "raw_mAh"
                if not all_m:
                    findings.extend(validator.audit_neware_mass([{"source_file": Path(s_it["file"]).name, **dc} for _, s_it, dc in dcs], p_basis))
                for s_i, s_it, dc in dcs:
                    s_list.append({"name": s_it["name"], "x": dc[q_k], "y": dc["voltage_V"], "color": s_it.get("color") or pal[s_i % len(pal)]})
                p_xl = _resolve_capacity_axis_label(p_cfg.get("x_label"), p_basis, findings, origin_plain=False)
                panels_rendered.append(
                    {
                        "panel_id": pid,
                        "panel_title": ptitle,
                        "panel_type": "xy_series",
                        "series_list": s_list,
                        "x_label": p_xl,
                        "y_label": p_cfg.get("y_label", "Voltage (V vs. Li/Li$^+$)"),
                        "legend_loc": p_cfg.get("legend_loc", "upper right"),
                    }
                )

        xlsx_path = excel_exporter.export_composite_source_data_workbook(panels_rendered, raw_out_dir / f"Source_Data_{title}.xlsx")
        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}_Composite.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}_Composite.opju")
            saved_opju = origin_builder.build_composite_opju(
                panels_rendered,
                opju_dest,
                title=title,
                ncols=int(cfg.get("ncols", 2)),
                minimal_ticks=minimal_ticks,
                box_thickness=2.2,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _get_plotter().plot_composite_figure(
                panels_rendered, out_dir / title, ncols=int(cfg.get("ncols", 2)), style=style
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finalize_audit(
            out_dir,
            {
                "status": "success",
                "mode": mode,
                "n_panels": len(panels_rendered),
                "source_data_xlsx": xlsx_path,
                "opju": opju_path,
                "figures": fig_paths,
                "panel_charge_refs": panel_charge_refs,
            },
            expected_files,
            findings,
            do_origin=want_opju_saved,
            native_origin_used=use_origin_native,
        )

    supported_all = sorted(set(TEMPLATES.keys()) | set(_GRAMMAR_MODES) | set(chart_grammar.SUPPORTED_GRAMMAR_MODES))
    raise ValueError(f"Unsupported pipeline mode: {mode}. Supported: {supported_all}")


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
            valid_options = sorted(
                set(TEMPLATES.keys()) | set(_GRAMMAR_MODES) | set(chart_grammar.SUPPORTED_GRAMMAR_MODES)
            )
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

    out: Dict[str, Any] = {
        "status": "error",
        "execution_mode": execution_mode,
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


def cmd_validate_config(
    config_path: str | Path,
    *,
    journal_spec: Optional[str] = None,
    paper_style: Optional[str | Path | Dict[str, Any]] = None,
    allow_origin_extension: bool = False,
) -> Dict[str, Any]:
    """
    Zero-Origin dry-run validator for `task_config.json` across all 44 modes.
    Validates JSON encoding/syntax, mode, paths, data contract, layout, export_spec,
    `render_template`/`update_existing`/`compose_figure`, and `origin_extension` preflight
    without launching OriginPro or creating output directories.
    """
    cfg_p = Path(config_path).resolve()
    try:
        if not cfg_p.exists():
            raise FileNotFoundError(f"Config file not found: {cfg_p}")
        cfg = json.loads(cfg_p.read_text(encoding="utf-8-sig"))
        if not isinstance(cfg, dict):
            raise ValueError(f"ERR_CONFIG_VALIDATION: Root JSON value must be an object, got {type(cfg).__name__}.")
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
            if rp_hint in ("render_template", "update_existing", "compose_figure"):
                cfg["mode"] = rp_hint
            elif isinstance(cfg.get("data"), dict) or cfg.get("panels"):
                cfg["mode"] = "chart_grammar"
        if not cfg.get("mode"):
            raise ValueError("ERR_CONFIG_VALIDATION: Missing required 'mode' (or declarative 'data'/'panels').")
        mode = str(cfg["mode"]).strip()

        raw_od = cfg.get("output_dir")
        if not isinstance(raw_od, str) or not raw_od.strip():
            if mode == "compose_figure":
                raise ValueError("ERR_COMPOSE_CONFIG: compose_figure requires non-empty 'output_dir'.")
            raise ValueError("ERR_CONFIG_OUTPUT_DIR: task_config.json requires a non-empty string 'output_dir'.")
        out_dir = _resolve_asset_path(raw_od, cfg_p.parent)

        findings: List[Dict[str, str]] = []
        summary: Dict[str, Any] = {}

        if cfg.get("origin_extension") is not None:
            wb_raw = cfg.get("writeback")
            wb_enabled = (
                _require_strict_bool(wb_raw, "enabled", default=False, label="writeback.enabled")
                if isinstance(wb_raw, dict)
                else False
            )
            src_opju_hint: Optional[Path] = None
            if isinstance(cfg.get("source_opju"), str) and cfg["source_opju"].strip():
                src_opju_hint = _resolve_asset_path(cfg["source_opju"], cfg_p.parent)
            ext_plan = parse_and_prepare_origin_extension(
                cfg["origin_extension"],
                mode=mode,
                base_dir=cfg_p.parent,
                allow_origin_extension=allow_origin_extension,
                skip_origin=False,
                writeback_enabled=wb_enabled,
                source_opju=src_opju_hint,
            )
            summary["origin_extension"] = {
                "kind": ext_plan.get("kind"),
                "stage": ext_plan.get("stage"),
                "sha256": ext_plan.get("sha256"),
            }

        if mode == "render_template":
            norm_cfg, _, pre_meta = validate_render_template_config(cfg, base_dir=cfg_p.parent)
            summary = {
                **summary,
                "template_kind": pre_meta["template_kind"],
                "template_sha256": pre_meta["template_sha256"],
                "sheets_loaded": pre_meta["sheets_loaded"],
                "export_spec": pre_meta["export_spec"],
            }
        elif mode == "update_existing":
            norm_cfg, _, pre_meta = validate_update_existing_config(cfg, base_dir=cfg_p.parent, out_dir=out_dir)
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
                cfg, base_dir=cfg_p.parent, out_dir=out_dir
            )
            for adv in preflight_plan.get("advisories") or []:
                findings.append({"level": "WARN_COMPOSE_LAYOUT", "region": "Compose_Layout", "detail": str(adv)})
            summary = {
                **summary,
                "layout_name": norm_cfg["layout_name"],
                "panel_count": len(norm_cfg["panels"]),
                "panel_tags": norm_cfg["panel_tags"],
                "canvas_lu": preflight_plan.get("canvas_lu"),
                "export_spec": pre_meta["export_spec"],
            }
        elif mode in _GRAMMAR_MODES or mode in chart_grammar.SUPPORTED_GRAMMAR_MODES or mode in GRAMMAR_SUBTYPE_ALIASES:
            ps_raw = cfg.get("paper_style")
            ps_norm: Optional[Dict[str, Any]] = None
            if ps_raw is not None and not (isinstance(ps_raw, dict) and not ps_raw):
                ps_norm = origin_theme.load_paper_style(ps_raw, base_dir=cfg.get("_config_dir"))
            style_name, style_base_dir = _resolve_theme_name_and_base_dir(cfg, ps_norm)
            style_g = origin_theme.load_theme(style_name, base_dir=style_base_dir)
            if ps_norm is not None:
                style_g = origin_theme.apply_paper_style_to_theme(style_g, ps_norm)
            js_name = cfg.get("journal_spec") or (ps_norm.get("journal_spec") if ps_norm else None)
            apply_js_fn = getattr(origin_theme, "apply_journal_spec", None)
            if js_name and callable(apply_js_fn):
                style_g = apply_js_fn(style_g, js_name)
            if isinstance(cfg.get("style_overrides"), dict) and cfg["style_overrides"]:
                style_g = origin_theme.apply_style_overrides_to_theme(style_g, cfg["style_overrides"])
            origin_builder.set_active_style(style_g)

            work_cfg, loaded_tables, _, _ = _preload_grammar_config_data(cfg, findings)
            if ps_norm is not None:
                work_cfg["paper_style"] = ps_norm
            if js_name and not work_cfg.get("journal_spec"):
                work_cfg["journal_spec"] = js_name
            fig_spec = chart_grammar.compile_config_to_figure_spec(work_cfg, loaded_tables=loaded_tables)
            exp_spec = origin_theme.resolve_export_spec(cfg, journal_spec=js_name)
            layout_plan_obj = (
                chart_grammar.solve_figure_layout_inches(fig_spec, origin_builder.get_active_spec())
                if fig_spec.layout is not None
                else None
            )
            for audit_attr in (
                "validate_plot_data_contract",
                "audit_statistical_rigor",
                "audit_survival_and_roc",
                "audit_figure_axes",
                "audit_figure_layout",
            ):
                stat_audit_fn = getattr(validator, audit_attr, None)
                if callable(stat_audit_fn):
                    if audit_attr == "validate_plot_data_contract":
                        stat_findings = stat_audit_fn(work_cfg, fig_spec)
                    elif audit_attr == "audit_survival_and_roc":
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
            summary = {
                **summary,
                "title": fig_spec.title,
                "panel_count": len(fig_spec.panels),
                "series_count": sum(
                    len(ly.series) for p in fig_spec.panels for ly in p.layers
                ),
                "journal_spec": js_name,
                "paper_id": ps_norm["paper_id"] if ps_norm else None,
                "export_spec": exp_spec,
            }
        elif mode in TEMPLATES:
            _resolve_config_relative_paths_in_place(cfg, cfg_p.parent, findings)
            ps_raw = cfg.get("paper_style")
            ps_norm = (
                origin_theme.load_paper_style(ps_raw, base_dir=cfg.get("_config_dir"))
                if (ps_raw is not None and not (isinstance(ps_raw, dict) and not ps_raw))
                else None
            )
            eff_sp, eff_sp_base = _resolve_theme_name_and_base_dir(cfg, ps_norm)
            style_d = origin_theme.load_theme(eff_sp, base_dir=eff_sp_base)
            eff_js = cfg.get("journal_spec") or (ps_norm.get("journal_spec") if ps_norm else None)
            if eff_js and callable(getattr(origin_theme, "apply_journal_spec", None)):
                style_d = origin_theme.apply_journal_spec(style_d, eff_js)

            # Structural, item-level & file-existence validation for all 14 domain modes (matches runtime required keys)
            def _require_nonempty_str(d_obj: Any, k: str, label: str) -> str:
                if not isinstance(d_obj, dict) or not isinstance(d_obj.get(k), str) or not d_obj[k].strip():
                    raise ValueError(f"ERR_CONFIG_VALIDATION: '{label}' requires a non-empty string '{k}'.")
                return d_obj[k].strip()

            def _validate_series_list(s_list: Any, owner_lbl: str, *, allow_inline_xy: bool = False) -> None:
                if not isinstance(s_list, list) or not s_list:
                    raise ValueError(f"ERR_CONFIG_VALIDATION: '{owner_lbl}' requires a non-empty 'series' list.")
                for idx_s, s_it in enumerate(s_list):
                    if not isinstance(s_it, dict):
                        raise ValueError(f"ERR_CONFIG_VALIDATION: {owner_lbl}.series[{idx_s}] must be an object.")
                    _require_nonempty_str(s_it, "name", f"{owner_lbl}.series[{idx_s}]")
                    has_file = isinstance(s_it.get("file"), str) and bool(s_it["file"].strip())
                    has_xy = allow_inline_xy and (s_it.get("x") is not None and s_it.get("y") is not None)
                    if not has_file and not has_xy:
                        raise ValueError(
                            f"ERR_CONFIG_VALIDATION: {owner_lbl}.series[{idx_s}] requires non-empty 'file'"
                            + (" (or inline 'x' and 'y')." if allow_inline_xy else ".")
                        )

            if mode in ("waterfall", "nyquist", "xy_trend", "neware_galvanostatic"):
                _validate_series_list(cfg.get("series"), mode, allow_inline_xy=False)
            elif mode == "batch_deconvolve":
                s_samples = cfg.get("samples")
                if not isinstance(s_samples, list) or not s_samples:
                    raise ValueError("ERR_CONFIG_VALIDATION: Mode 'batch_deconvolve' requires a non-empty 'samples' list.")
                for idx_sm, sm in enumerate(s_samples):
                    if not isinstance(sm, dict):
                        raise ValueError(f"ERR_CONFIG_VALIDATION: batch_deconvolve.samples[{idx_sm}] must be an object.")
                    _require_nonempty_str(sm, "id", f"batch_deconvolve.samples[{idx_sm}]")
                    reps = sm.get("replicates")
                    has_file = isinstance(sm.get("file"), str) and bool(sm["file"].strip())
                    if reps is not None and reps != []:
                        if not (isinstance(reps, list) and all(isinstance(r, str) and r.strip() for r in reps)):
                            raise ValueError(
                                f"ERR_CONFIG_VALIDATION: batch_deconvolve.samples[{idx_sm}].replicates must be a list of non-empty file path strings."
                            )
                        has_reps = True
                    else:
                        has_reps = False
                    if not has_reps and not has_file:
                        raise ValueError(
                            f"ERR_CONFIG_VALIDATION: batch_deconvolve.samples[{idx_sm}] requires non-empty 'replicates' list or 'file'."
                        )
            elif mode == "bet_porosity":
                _require_nonempty_str(cfg, "isotherm_file", "bet_porosity")
            elif mode == "composite_figure":
                c_panels = cfg.get("panels")
                if not isinstance(c_panels, list) or not c_panels:
                    raise ValueError("ERR_CONFIG_VALIDATION: Mode 'composite_figure' requires a non-empty 'panels' list.")
                valid_comp_types = ("deconvolve", "waterfall", "nyquist", "neware_galvanostatic")
                for idx_p, p_it in enumerate(c_panels):
                    if not isinstance(p_it, dict):
                        raise ValueError(f"ERR_CONFIG_VALIDATION: composite_figure.panels[{idx_p}] must be an object.")
                    raw_pt = p_it.get("type")
                    if not isinstance(raw_pt, str) or raw_pt not in valid_comp_types:
                        raise ValueError(
                            f"ERR_CONFIG_VALIDATION: composite_figure.panels[{idx_p}].type={raw_pt!r} must be one of {list(valid_comp_types)}."
                        )
                    pt = raw_pt
                    if pt == "deconvolve":
                        _require_nonempty_str(p_it, "input_file", f"composite_figure.panels[{idx_p}]")
                        _require_nonempty_str(p_it, "region", f"composite_figure.panels[{idx_p}]")
                        if not (p_it.get("regions_config") or p_it.get("region_config")):
                            pf_p = str(p_it.get("preset_file") or "").strip()
                            if not pf_p or _is_placeholder_path(pf_p):
                                raise ValueError(
                                    f"ERR_CONFIG_PLACEHOLDER: composite_figure.panels[{idx_p}] ('deconvolve') requires 'preset_file' or inline 'regions_config'."
                                )
                    else:
                        _validate_series_list(p_it.get("series"), f"composite_figure.panels[{idx_p}]({pt})")
            elif mode in ("raw_preview", "deconvolve", "replot_deconv", "model_sensitivity", "particle_size", "epr_spectrum", "conductivity"):
                _require_nonempty_str(cfg, "input_file", mode)

            if mode in ("deconvolve", "batch_deconvolve", "model_sensitivity"):
                has_inline_reg = bool(cfg.get("regions_config") or cfg.get("region_config"))
                pf_raw = str(cfg.get("preset_file") or "").strip()
                if not has_inline_reg and (not pf_raw or _is_placeholder_path(pf_raw)):
                    raise ValueError(
                        f"ERR_CONFIG_PLACEHOLDER: Mode '{mode}' requires a valid 'preset_file' (or inline 'regions_config'/'region_config')."
                    )

            checked_refs = _collect_config_file_refs(cfg)
            for field_p, raw_ref in checked_refs:
                if _is_placeholder_path(raw_ref):
                    raise ValueError(
                        f"ERR_CONFIG_PLACEHOLDER: Field '{field_p}' still contains an unfilled template placeholder: {raw_ref!r}."
                    )
                if field_p.endswith("preset_file"):
                    if not (PRESET_DIR / raw_ref).exists() and not Path(raw_ref).exists():
                        raise FileNotFoundError(f"Configured {field_p} not found: {raw_ref}")
                else:
                    if not Path(raw_ref).exists():
                        raise FileNotFoundError(f"Configured {field_p} not found: {raw_ref}")

            summary = {
                **summary,
                "title": str(cfg.get("title") or cfg.get("sample_name") or f"SciOrigin_{mode}"),
                "journal_spec": eff_js,
                "style_preset": style_d.get("preset_id") or style_d.get("name") or eff_sp or origin_theme.DEFAULT_STYLE_PRESET,
                "checked_files": len(checked_refs),
            }
        else:
            supported_all = sorted(
                set(TEMPLATES.keys()) | set(_GRAMMAR_MODES) | set(chart_grammar.SUPPORTED_GRAMMAR_MODES)
            )
            raise ValueError(f"Unsupported pipeline mode: {mode}. Supported: {supported_all}")

        blocking: List[Dict[str, str]] = []
        warnings_list: List[Dict[str, str]] = []
        for f in findings:
            lvl = str(f.get("level", "")).strip()
            code_v = str(f.get("code", "")).strip()
            if lvl.startswith("ERROR_") or code_v.startswith("ERR_") or code_v.startswith("ERROR_"):
                blocking.append(f)
            elif lvl.startswith("WARN_") or code_v.startswith("WARN_"):
                warnings_list.append(f)

        if blocking:
            first_b = blocking[0]
            return {
                "status": "error",
                "execution_mode": "validate_only",
                "mode": mode,
                "config_file": str(cfg_p),
                "resolved_output_dir": str(out_dir),
                "error_code": str(first_b.get("code") or first_b.get("level") or "ERR_SEMANTIC_VALIDATION"),
                "message": str(first_b.get("detail") or first_b.get("message") or "Blocking validation error."),
                "hint": "Resolve the blocking finding(s) in task_config.json before calling 'run'.",
                "blocking_errors": blocking,
                "warnings": warnings_list,
                "findings": findings,
                "summary": summary,
            }

        return {
            "status": "valid",
            "execution_mode": "validate_only",
            "mode": mode,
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

    p_insp = sub.add_parser("inspect", help="Inspect file sheets/regions/units/SNR/domain-pack metadata (or read-only .opju/.opj structure)")
    p_insp.add_argument("target", help="File or directory path to inspect")

    p_insp_opju = sub.add_parser("inspect-opju", help="Read-only copy-first inspection of an existing Origin .opju/.opj project")
    p_insp_opju.add_argument("target", help="Path to .opju or .opj project file")

    sub.add_parser("list-modes", help="List all supported pipeline & declarative chart grammar modes")
    sub.add_parser("list-packs", help="List pluggable cross-science domain packs and supported extensions")
    sub.add_parser("doctor", help="Detect installed Origin versions, active COM server, Python runtime, and compatibility tier")
    sub.add_parser("check-origin", help="Alias for 'doctor': inspect Origin multi-version compatibility")

    p_tpl = sub.add_parser("init-template", help="Print or write a UTF-8 JSON task config template for a mode")
    p_tpl.add_argument("mode", choices=ALL_INIT_TEMPLATE_MODES, help="Pipeline mode name")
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

    args = parser.parse_args()
    try:
        if args.cmd == "scan":
            out: Any = cmd_scan(args)
        elif args.cmd == "inspect":
            out = cmd_inspect(args)
        elif args.cmd == "inspect-opju":
            out = origin_builder.inspect_opju_origin(Path(args.target))
        elif args.cmd in ("doctor", "check-origin"):
            out = origin_compat.detect_installed_origins()
        elif args.cmd == "list-modes":
            grammar_modes = sorted(set(_GRAMMAR_MODES) | set(chart_grammar.SUPPORTED_GRAMMAR_MODES))
            domain_modes = sorted(set(TEMPLATES.keys()) - set(grammar_modes))
            js_valid = list(getattr(origin_theme, "VALID_JOURNAL_SPECS", ("presentation_4_3",)))
            out = {
                "total_modes": len(set(grammar_modes) | set(domain_modes)),
                "grammar_modes": grammar_modes,
                "domain_pipeline_modes": domain_modes,
                "subtype_aliases": list(GRAMMAR_SUBTYPE_ALIASES),
                "journal_specs": js_valid,
            }
        elif args.cmd == "list-packs":
            out = {"domain_packs": _get_packs().list_domain_packs()}
        elif args.cmd == "init-template":
            alias_map = {
                "polar_plot": "polar_radar_plot",
                "polar_radar_plot:polar": "polar_radar_plot",
                "radar_plot": "polar_radar_plot:radar",
            }
            tpl_mode = alias_map.get(args.mode, args.mode)
            gen_fn = getattr(chart_grammar, "generate_mode_template", None)
            if callable(gen_fn) and (tpl_mode in chart_grammar.SUPPORTED_GRAMMAR_MODES or tpl_mode in GRAMMAR_SUBTYPE_ALIASES):
                try:
                    tpl_obj = gen_fn(tpl_mode)
                except ValueError:
                    tpl_obj = TEMPLATES[tpl_mode.split(":")[0]]
            else:
                tpl_obj = TEMPLATES[args.mode]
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
        else:
            out = cmd_run_config(
                args.config,
                skip_origin=args.skip_origin,
                journal_spec=args.journal_spec,
                paper_style=args.paper_style,
                allow_origin_extension=bool(args.allow_origin_extension),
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
    if args.cmd == "run" and isinstance(out, dict) and out.get("status") not in ("success", "preflight_only"):
        sys.exit(2)


if __name__ == "__main__":
    main()
