"""
Zero-discipline tabular I/O, column/sheet resolution, strict asset guards, and 1D numerical utilities.

Layer L0 foundation module:
- Zero imports from `packs`, `parsers`, `fitting`, `electrochem_transforms`, `stat_engine`,
  `curve_models`, `origin_*`, `chart_grammar`, `plotter`, `validator`, or `excel_exporter`.
- Third-party libraries (`numpy`, `pandas`, `openpyxl`, `xlrd`) are imported lazily inside functions
  so lightweight operations (`read_text_auto`, `resolve_asset_path`, `sha256_file`, `require_strict_bool`,
  CSV/inline `load_strict_table`, CSV `peek_table_columns`) execute with stdlib only.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import numbers
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple


FALLBACK_XLRD_CANDIDATES: List[str] = [
    r"C:\ProgramData\Miniconda3\python.exe",
    r"C:\ProgramData\Anaconda3\python.exe",
    os.path.expanduser(r"~\miniconda3\python.exe"),
    os.path.expanduser(r"~\anaconda3\python.exe"),
]

STRICT_MISSING_STR_TOKENS = frozenset({"", "nan", "na", "n/a", "null", "none", "--"})
STRICT_INF_STR_TOKENS = frozenset({"inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"})


def _find_xlrd_python() -> Optional[str]:
    for cand in FALLBACK_XLRD_CANDIDATES:
        if os.path.exists(cand):
            return cand
    return None


def is_missing_scalar(val: Any) -> bool:
    """Return True if `val` is None, float/numpy NaN, or pandas NA/NaT (without importing pandas)."""
    if val is None:
        return True
    if isinstance(val, bool):
        return False
    if isinstance(val, float) and math.isnan(val):
        return True
    if type(val).__name__ in ("NAType", "NaTType"):
        return True
    if isinstance(val, numbers.Real):
        try:
            return math.isnan(float(val))
        except (TypeError, ValueError, OverflowError):
            return False
    return False


def _decode_text_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin1", errors="ignore")


def read_text_auto(path: str | Path) -> str:
    """Decode text file across UTF-8 BOM, UTF-8, GB18030, and Latin-1 with zero third-party deps."""
    return _decode_text_bytes(Path(path).read_bytes())


def is_numeric_or_missing_token(tok: str) -> bool:
    """True for a CSV cell that parses as a float or is a conventional missing/inf marker."""
    tl = str(tok).strip().lower()
    if tl in STRICT_MISSING_STR_TOKENS or tl in STRICT_INF_STR_TOKENS:
        return True
    try:
        float(tl)
        return True
    except ValueError:
        return False


# Header columns that mark a domain export owning its own `inspect` parser (Neware BTS CSV).
DOMAIN_CSV_HEADER_MARKERS = frozenset({"电压(V)"})


def _is_missing_header_cell(tok: str) -> bool:
    return str(tok).strip().lower() in STRICT_MISSING_STR_TOKENS


def sniff_generic_header_table(file_path: str | Path, *, max_data_rows: int = 50) -> Optional[List[str]]:
    """
    Stdlib-only sniff for generic multi-column/categorical `.csv`/`.tsv` tables (zero discipline imports).

    Returns the header columns when the file contains no `#` comment lines, the first non-empty line is a
    confirmed header (>= 2 non-empty, non-missing cells with at least one non-numeric header label such as
    `'sample'` in `'sample,2024,2025'`, and rectangular rows whenever numeric header labels appear), the
    file is not a domain export (`DOMAIN_CSV_HEADER_MARKERS`), and it has >= 3 columns or a non-numeric
    data cell. Otherwise `None`, so `#`-commented spectra, headerless numeric files, and 2-column numeric
    XY files keep the spectrum inspection path.
    """
    p = Path(file_path)
    ext = p.suffix.lower()
    if ext not in (".csv", ".tsv") or not p.is_file():
        return None
    with p.open("rb") as fh:
        head = fh.read(65536)
        truncated = bool(fh.read(1))
    if truncated and b"\n" in head:
        head = head[: head.rindex(b"\n")]
    lines = [ln for ln in _decode_text_bytes(head).splitlines() if ln.strip()]
    if len(lines) < 2 or any(ln.lstrip().startswith("#") for ln in lines):
        return None
    rows = list(csv.reader(lines[: max_data_rows + 1], delimiter=("\t" if ext == ".tsv" else ",")))
    header = [c.strip() for c in rows[0]]
    if len(header) < 2 or any(_is_missing_header_cell(c) for c in header):
        return None
    non_num_hdr = [not is_numeric_or_missing_token(c) for c in header]
    if not any(non_num_hdr):
        return None
    data_rows = [r for r in rows[1:] if any(str(c).strip() for c in r)]
    if not data_rows:
        return None
    if not all(non_num_hdr):
        # Mixed string+numeric header (e.g. `sample,2024,2025`): require non-numeric first column label,
        # distinct column names, rectangular rows, and no non-numeric header token repeating in the same
        # column across data rows (so headerless `1,2,R1\n2,3,R1...` stays on the XY spectrum path).
        if not non_num_hdr[0] or len({c.casefold() for c in header}) != len(header):
            return None
        if any(len(r) != len(header) for r in data_rows):
            return None
        for col_i, (h_tok, is_txt_h) in enumerate(zip(header, non_num_hdr)):
            if is_txt_h and any(str(r[col_i]).strip().casefold() == h_tok.casefold() for r in data_rows):
                return None
    if DOMAIN_CSV_HEADER_MARKERS & set(header):
        return None
    if len(header) >= 3:
        return header
    has_categorical = any(not is_numeric_or_missing_token(c) for r in data_rows for c in r)
    return header if has_categorical else None


def dedup_stripped_columns(raw_cols: Sequence[Any]) -> List[str]:
    """Strip whitespace from column names while keeping blank (`Unnamed: i`) and duplicate names unique."""
    cleaned: List[str] = []
    seen: Dict[str, int] = {}
    for idx, c in enumerate(raw_cols):
        if is_missing_scalar(c):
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


def drop_empty_unnamed_columns(df: Any) -> Any:
    """Drop DataFrame columns that are both auto-named `Unnamed:*` and 100% NaN/empty."""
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


def match_sheet_name(
    sheets: Sequence[str],
    sheet: int | str = 0,
    *,
    allow_substring: bool = False,
    source_label: str = "workbook",
) -> str:
    """
    Resolve worksheet name by 0-based integer index, exact/trimmed/case-insensitive match,
    or normalized substring hint (when `allow_substring=True`, e.g. `'C1s'` -> `'C1s Scan'`).
    """
    if isinstance(sheet, bool):
        raise ValueError("sheet must be an int index or sheet name string, not bool.")
    sheet_list = list(sheets)
    if isinstance(sheet, numbers.Integral):
        idx = int(sheet)
        if idx < 0 or idx >= len(sheet_list):
            raise IndexError(f"Sheet index {idx} out of range for {source_label} (sheets: {sheet_list})")
        return sheet_list[idx]

    s_req = str(sheet).strip()
    if sheet in sheet_list:
        return str(sheet)
    if s_req in sheet_list:
        return s_req
    s_low = s_req.lower()
    for sn in sheet_list:
        if sn.strip().lower() == s_low:
            return sn
    if allow_substring:
        h_compact = s_low.replace(" ", "")
        for sn in sheet_list:
            if h_compact in sn.lower().replace(" ", ""):
                return sn
        raise KeyError(f"Region '{sheet}' not found among sheets: {sheet_list}")
    raise KeyError(f"Sheet '{sheet}' not found in {source_label}; available sheets: {sheet_list}")


def load_xls_sheets_via_xlrd_or_bridge(path: str | Path) -> Dict[str, List[List[Any]]]:
    """Read legacy `.xls` workbook sheets via local `xlrd` or `-B` fallback conda Python bridge."""
    p = Path(path)
    try:
        import xlrd  # type: ignore

        wb = xlrd.open_workbook(str(p))
        return {
            s: [wb.sheet_by_name(s).row_values(r) for r in range(wb.sheet_by_name(s).nrows)]
            for s in wb.sheet_names()
        }
    except ImportError:
        fb_py = _find_xlrd_python()
        if not fb_py:
            raise RuntimeError(
                "xlrd not installed in current env and no fallback Miniconda/Anaconda python.exe found."
            )
        helper_code = (
            "import sys, json, xlrd\n"
            "wb = xlrd.open_workbook(sys.argv[1])\n"
            "print(json.dumps({s: [wb.sheet_by_name(s).row_values(r) for r in range(wb.sheet_by_name(s).nrows)] "
            "for s in wb.sheet_names()}))\n"
        )
        child_env = dict(os.environ)
        child_env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [fb_py, "-B", "-c", helper_code, str(p)],
            capture_output=True,
            text=True,
            env=child_env,
            check=True,
        )
        return json.loads(proc.stdout)


def load_dataframe_sheet(
    file_path: str | Path,
    sheet: int | str = 0,
    header_row: Optional[int] = 0,
) -> Any:
    """
    Load `.csv` / `.tsv` / `.txt` / `.dat` / `.xlsx` / `.xlsm` / `.xls` into a clean DataFrame
    with full encoding fallback, case-insensitive Excel sheet matching, column dedup, and
    empty-`Unnamed:*` pruning (zero discipline-pack imports).
    """
    import pandas as pd

    p = Path(file_path)
    if not p.exists():
        raise FileNotFoundError(f"Tabular file not found: {p}")

    ext = p.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        try:
            sheet_names = list(wb.sheetnames)
        finally:
            wb.close()
        target_sheet = match_sheet_name(sheet_names, sheet, source_label=p.name)
        df = pd.read_excel(p, sheet_name=target_sheet, header=header_row, engine="openpyxl")

    elif ext == ".xls":
        try:
            df = pd.read_excel(p, sheet_name=sheet, header=header_row)
        except ImportError:
            import numpy as np

            sheets_map = load_xls_sheets_via_xlrd_or_bridge(p)
            target_sheet = match_sheet_name(list(sheets_map.keys()), sheet, source_label=p.name)
            rows = sheets_map[target_sheet]
            if not rows:
                return pd.DataFrame()
            if header_row is None:
                df = pd.DataFrame(rows)
            else:
                if header_row < 0 or header_row >= len(rows):
                    raise IndexError(f"header_row={header_row} out of range for {p.name} (nrows={len(rows)})")
                hdr = dedup_stripped_columns(rows[header_row])
                body = rows[header_row + 1 :]
                df = pd.DataFrame(body, columns=hdr)
                df.replace("", np.nan, inplace=True)

    elif ext == ".csv":
        txt = read_text_auto(p)
        df = pd.read_csv(io.StringIO(txt), header=header_row, low_memory=False)

    elif ext == ".tsv":
        txt = read_text_auto(p)
        df = pd.read_csv(io.StringIO(txt), sep="\t", header=header_row, low_memory=False)

    elif ext in (".txt", ".dat"):
        txt = read_text_auto(p)
        first_nonempty = next((ln for ln in txt.splitlines() if ln.strip()), "")
        sep = "\t" if "\t" in first_nonempty else r"\s+|,|;"
        eng = "c" if sep == "\t" else "python"
        df = pd.read_csv(io.StringIO(txt), sep=sep, header=header_row, engine=eng)

    else:
        raise ValueError(f"Unsupported tabular file extension '{ext}' for {p}")

    df = df.dropna(how="all").reset_index(drop=True)
    if header_row is not None and len(df.columns) > 0:
        df.columns = dedup_stripped_columns(list(df.columns))
        df = drop_empty_unnamed_columns(df)

    return df


def peek_table_columns(
    file_path: str | Path,
    *,
    sheet: int | str = 0,
    max_scan_rows: int = 8,
) -> Optional[List[str]]:
    """
    Fast, encoding-safe column header reader for `.csv`/`.tsv`/`.txt`/`.xlsx`/`.xlsm`/`.xls`
    sniffers without loading full workbooks or requiring `pandas` on CSV/XLSX paths.
    """
    p = Path(file_path)
    if not p.exists() or not p.is_file():
        return None
    ext = p.suffix.lower()
    try:
        if ext in (".csv", ".tsv", ".txt"):
            with p.open("rb") as fh:
                head_bytes = fh.read(16384)
            txt = _decode_text_bytes(head_bytes)
            for raw_ln in txt.splitlines():
                s = raw_ln.strip()
                if not s:
                    continue
                if ext == ".csv":
                    row = next(csv.reader([raw_ln], delimiter=","))
                elif ext == ".tsv":
                    row = next(csv.reader([raw_ln], delimiter="\t"))
                else:
                    delim = "\t" if "\t" in raw_ln else ("," if "," in raw_ln else None)
                    row = next(csv.reader([raw_ln], delimiter=delim)) if delim else s.split()
                return [str(c).strip() for c in row]
            return None

        if ext in (".xlsx", ".xlsm"):
            import openpyxl

            wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
            try:
                target = match_sheet_name(list(wb.sheetnames), sheet, source_label=p.name)
                ws = wb[target]
                for row in ws.iter_rows(max_row=max(1, max_scan_rows), values_only=True):
                    if row and any(v is not None and str(v).strip() != "" for v in row):
                        eff_len = len(row)
                        while eff_len > 0 and (row[eff_len - 1] is None or str(row[eff_len - 1]).strip() == ""):
                            eff_len -= 1
                        return [f"Unnamed: {i}" if v is None else str(v).strip() for i, v in enumerate(row[:eff_len])]
                return None
            finally:
                wb.close()

        if ext == ".xls":
            df0 = load_dataframe_sheet(p, sheet=sheet, header_row=0)
            return [str(c).strip() for c in df0.columns] if len(df0.columns) > 0 else None
    except Exception:
        return None
    return None


def resolve_column(df: Any, col_ref: int | str) -> Any:
    """Resolve DataFrame column by 0-based integer index or exact/trimmed/case-insensitive name."""
    if isinstance(col_ref, numbers.Integral) and not isinstance(col_ref, bool):
        idx = int(col_ref)
        if idx < 0 or idx >= len(df.columns):
            raise IndexError(f"Column index {idx} out of bounds for DataFrame with {len(df.columns)} columns.")
        return df.columns[idx]
    target = str(col_ref).strip()
    if col_ref in df.columns:
        return col_ref
    if target in df.columns:
        return target
    target_low = target.lower()
    for c in df.columns:
        if str(c).strip().lower() == target_low:
            return c
    raise KeyError(f"Column '{col_ref}' not found in DataFrame columns: {list(df.columns)}")


def resolve_strict_col_index(columns: Sequence[str], ref: Any) -> int:
    """Resolve column by exact header string (or unique trimmed string) or 0-based non-bool int index."""
    if isinstance(ref, bool):
        raise TypeError("ERR_COLUMN_NOT_FOUND: Column index must be an int or str, not bool.")
    if isinstance(ref, numbers.Integral):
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


def select_strict_column(table_dict: Mapping[str, Any], col_ref: Any) -> Tuple[str, List[Any]]:
    """Select `(column_name, values)` from a `load_strict_table` result."""
    cols = table_dict["columns"]
    idx = resolve_strict_col_index(cols, col_ref)
    return cols[idx], list(table_dict["by_index"][idx])


def _normalize_strict_cell(val: Any, col_name: str, row_idx: int) -> Tuple[Any, bool]:
    """Classify a single tabular cell into `(value, is_missing)` while rejecting +/-Inf."""
    if val is None:
        return None, True
    if isinstance(val, bool):
        return val, False
    if isinstance(val, numbers.Integral):
        return int(val), False
    if isinstance(val, numbers.Real):
        fv = float(val)
        if math.isinf(fv):
            raise ValueError(
                f"ERR_NON_FINITE_VALUE: Non-finite value {fv!r} in column {col_name!r} at row {row_idx}."
            )
        if math.isnan(fv):
            return None, True
        return fv, False
    if isinstance(val, str):
        s = val.strip()
        s_low = s.lower()
        if s_low in STRICT_INF_STR_TOKENS:
            raise ValueError(
                f"ERR_NON_FINITE_VALUE: Non-finite token {val!r} in column {col_name!r} at row {row_idx}."
            )
        if s_low in STRICT_MISSING_STR_TOKENS:
            return None, True
        return val, False
    if type(val).__name__ in ("NAType", "NaTType"):
        return None, True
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


def sha256_file(path: str | Path) -> str:
    """Compute lowercase 64-char SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_asset_path(
    raw_path: Optional[str | Path],
    base_dir: Optional[str | Path] = None,
) -> Optional[Path]:
    """Resolve relative or absolute asset path against `base_dir`; return None on None/blank input."""
    if raw_path is None:
        return None
    s = str(raw_path).strip()
    if not s:
        return None
    p = Path(s)
    if not p.is_absolute() and base_dir is not None:
        return (Path(base_dir) / p).resolve()
    return p.resolve()


def validate_strict_bool(
    raw: Any,
    field_name: str,
    default: bool = False,
    *,
    err_prefix: str = "",
) -> bool:
    """Strictly require a real JSON boolean (rejecting truthy string coercions like `'false'` or integers)."""
    if raw is None:
        return bool(default)
    if isinstance(raw, bool):
        return raw
    prefix = f"{err_prefix}: " if err_prefix else ""
    raise TypeError(
        f"{prefix}Boolean flag '{field_name}' must be true or false (bool), got {type(raw).__name__}: {raw!r}."
    )


def require_strict_bool(
    mapping: Mapping[str, Any],
    key: str,
    *,
    default: bool,
    label: Optional[str] = None,
) -> bool:
    """Strictly require a real JSON boolean on `mapping[key]`, returning `default` when absent or None."""
    if key not in mapping or mapping[key] is None:
        return bool(default)
    return validate_strict_bool(mapping[key], label or key, default=default)


def load_strict_table(
    table_spec: Dict[str, Any],
    *,
    base_dir: Path,
    missing: str = "error",
    selected_columns: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """
    Strict row-preserving zero-discipline tabular loader for `render_template` & `update_existing`.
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
        resolved = resolve_asset_path(raw_src, base_dir)
        if resolved is None or not resolved.exists():
            raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Tabular source file not found: {resolved}")
        source_str = str(resolved)
        source_sha = sha256_file(resolved)

        header_row = table_spec.get("header_row", 0)
        if header_row is not None:
            if isinstance(header_row, bool) or not isinstance(header_row, int) or header_row < 0:
                raise ValueError(f"header_row must be None or int >= 0, got {header_row!r}.")
        sheet = table_spec.get("sheet", 0)
        if isinstance(sheet, bool):
            raise ValueError("sheet must be an int index or sheet name string, not bool.")

        ext = resolved.suffix.lower()
        if ext in (".csv", ".tsv", ".txt"):
            txt = read_text_auto(resolved)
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
                col_names = dedup_stripped_columns(padded_hdr)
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
                target_sheet = match_sheet_name(list(wb.sheetnames), sheet, source_label=resolved.name)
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
                col_names = dedup_stripped_columns(padded_hdr)
            else:
                col_names = [f"Col_{i}" for i in range(eff_w)]
            raw_columns = [[] for _ in range(eff_w)]
            for r in data_rows:
                for c_i in range(eff_w):
                    raw_columns[c_i].append(r[c_i] if c_i < len(r) else None)

        elif ext == ".xls":
            try:
                import pandas as pd

                df_xls = pd.read_excel(resolved, sheet_name=sheet, header=header_row, keep_default_na=True)
                if len(df_xls) == 0 or len(df_xls.columns) == 0:
                    raise ValueError(f"Worksheet {sheet!r} in {resolved.name} contains no data rows.")
                col_names = (
                    dedup_stripped_columns(list(df_xls.columns))
                    if header_row is not None
                    else [f"Col_{i}" for i in range(len(df_xls.columns))]
                )
                raw_columns = [df_xls.iloc[:, i].tolist() for i in range(len(col_names))]
            except ImportError:
                sheets_map = load_xls_sheets_via_xlrd_or_bridge(resolved)
                target_sheet = match_sheet_name(list(sheets_map.keys()), sheet, source_label=resolved.name)
                all_rows = sheets_map[target_sheet]
                if not all_rows:
                    raise ValueError(f"Worksheet {sheet!r} in {resolved.name} contains no data rows.")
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
                width = max(len(hdr_raw), max((len(r) for r in data_rows), default=0))
                if width == 0 or not data_rows:
                    raise ValueError(f"Worksheet {sheet!r} in {resolved.name} contains no data rows.")
                col_names = (
                    dedup_stripped_columns(list(hdr_raw) + [None] * (width - len(hdr_raw)))
                    if header_row is not None
                    else [f"Col_{i}" for i in range(width)]
                )
                raw_columns = [[r[c_i] if c_i < len(r) else None for r in data_rows] for c_i in range(width)]
        else:
            raise ValueError(
                f"Unsupported strict tabular extension {ext!r} for {resolved.name}; "
                "supported: .csv, .tsv, .txt, .xlsx, .xlsm, .xls."
            )

    selected_idx_set: Optional[set[int]] = None
    if selected_columns is not None:
        selected_idx_set = {resolve_strict_col_index(col_names, ref) for ref in selected_columns}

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


def trapz_1d(y: Any, x: Optional[Any] = None) -> float:
    """NumPy 1.x / 2.x compatible 1D trapezoidal integral (`np.trapezoid` with `np.trapz` fallback)."""
    import numpy as np

    trapz_fn = getattr(np, "trapezoid", None) or getattr(np, "trapz")
    if x is None:
        return float(trapz_fn(y))
    return float(trapz_fn(y, x))


def normalize_with_exclusions(
    x: Any,
    y: Any,
    normalize_each: bool,
    norm_exclude_windows: Optional[List[List[float]]] = None,
    clip_top_factor: Optional[float] = None,
) -> Any:
    """Pure-NumPy waterfall curve normalization with optional substrate-peak window exclusions."""
    import numpy as np

    x_arr = np.asarray(x, dtype=float)
    y_arr = np.asarray(y, dtype=float)
    if not normalize_each:
        return y_arr.copy()
    ref_mask = np.ones(len(x_arr), dtype=bool)
    if norm_exclude_windows:
        for w in norm_exclude_windows:
            lo, hi = min(w[0], w[1]), max(w[0], w[1])
            ref_mask &= ~((x_arr >= lo) & (x_arr <= hi))
    y_ref = y_arr[ref_mask] if np.sum(ref_mask) >= 5 else y_arr
    ymin_i = float(np.percentile(y_ref, 2.0))
    ymax_i = float(np.max(y_ref))
    span_i = max(ymax_i - ymin_i, 1e-9)
    y_norm = (y_arr - ymin_i) / span_i
    if clip_top_factor is not None and clip_top_factor > 0:
        y_norm = np.minimum(y_norm, float(clip_top_factor))
    return y_norm


def prepare_waterfall_curves(
    series_list: List[Dict[str, Any]],
    style: Optional[Dict[str, Any]] = None,
    *,
    x_window: Optional[Tuple[float, float]] = None,
    normalize_each: bool = True,
    offset_step: float = 1.18,
    norm_exclude_windows: Optional[List[List[float]]] = None,
    clip_top_factor: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Compute normalized & vertically stacked waterfall curves with zero matplotlib dependency."""
    import numpy as np

    processed: List[Dict[str, Any]] = []
    for idx, item in enumerate(series_list):
        x = np.asarray(item["x"], dtype=float)
        y = np.asarray(item["y"], dtype=float)
        if x_window is not None:
            lo, hi = min(x_window), max(x_window)
            mask = (x >= lo) & (x <= hi)
            x, y = x[mask], y[mask]
        span_raw = max(float(np.max(y) - np.min(y)), 1e-9)
        y_norm = normalize_with_exclusions(x, y, normalize_each, norm_exclude_windows, clip_top_factor)
        step_val = offset_step if normalize_each else offset_step * span_raw
        y_off = y_norm + idx * step_val
        processed.append(
            {
                "name": item["name"],
                "color": item.get("color") or None,
                "x": x,
                "y_raw": y,
                "y_offset": y_off,
            }
        )
    return processed


__all__ = [
    "FALLBACK_XLRD_CANDIDATES",
    "STRICT_MISSING_STR_TOKENS",
    "STRICT_INF_STR_TOKENS",
    "is_missing_scalar",
    "read_text_auto",
    "dedup_stripped_columns",
    "drop_empty_unnamed_columns",
    "match_sheet_name",
    "load_xls_sheets_via_xlrd_or_bridge",
    "load_dataframe_sheet",
    "peek_table_columns",
    "resolve_column",
    "resolve_strict_col_index",
    "select_strict_column",
    "sha256_file",
    "resolve_asset_path",
    "validate_strict_bool",
    "require_strict_bool",
    "load_strict_table",
    "trapz_1d",
    "normalize_with_exclusions",
    "prepare_waterfall_curves",
]
