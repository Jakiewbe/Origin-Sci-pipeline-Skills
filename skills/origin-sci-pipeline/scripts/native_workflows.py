"""
Zero-discipline native OriginPro project & layout workflows:
  1. `render_template` — `.otpu`/`.otp`/`.oth` template reuse with strict row-preserving bindings
  2. `update_existing` — copy-first `.opju`/`.opj` worksheet refresh with formula/hash/writeback guards
  3. `compose_figure`  — cross-OPJU Origin LayoutPage composition (`opju_graph`, `image`, `inline_chart_grammar`)

Layering invariants:
- Zero imports from `packs`, `parsers`, `fitting`, `electrochem_transforms`, `stat_engine`, `curve_models`.
- Calls `validator.audit_rendered_deliverables` and `validator.audit_project_update` via `validator.`
  module attribute lookup so test spies/patches on `validator` intercept seamlessly.
"""

from __future__ import annotations

import copy
import inspect
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import chart_grammar
import origin_compat
import origin_renderer
import origin_theme
import tabular_core as tc
import validator


_DEFAULT_PRELOAD_GRAMMAR_FN: Optional[Callable[..., Any]] = None


def register_preload_grammar_fn(fn: Callable[..., Any]) -> None:
    """Register default `chart_grammar` data-preload callback without importing `run_pipeline`."""
    global _DEFAULT_PRELOAD_GRAMMAR_FN
    _DEFAULT_PRELOAD_GRAMMAR_FN = fn


NATIVE_TEMPLATES: Dict[str, Dict[str, Any]] = {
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
        "canvas": {"margin_mm": 3.0, "gap_mm": 3.0},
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
        "export": {
            "formats": ["tif"],
            "compression": "lzw",
            "crop": "page",
            "build_opju": True,
            "make_qa_preview": True,
        },
        "verify_reopen": True,
    },
}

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
        "trim_pad_px",
        "delivery",
        "reference_image",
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
        "trim_pad_px",
        "delivery",
        "reference_image",
        "style_preset",
        "paper_style",
        "journal_spec",
        "style_overrides",
        "locale",
        "meta",
        "_config_dir",
    }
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
        "trim_pad_px",
        "delivery",
        "reference_image",
        "verify_reopen",
        "locale",
        "meta",
        "_config_dir",
    }
)

_VALID_COL_DESIGNATIONS = frozenset({"X", "Y", "Z", "XErr", "YErr", "L", "None"})
_SHA256_LOWER_RE = re.compile(r"^[0-9a-f]{64}$")
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_COMPOSE_PANEL_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,23}$")
_COMPOSE_LAYOUT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,12}$")
_COMPOSE_TAG_SAFE_RE = re.compile(r"^[A-Za-z0-9 ()_\-]{1,16}$")
_COMPOSE_IMAGE_SUFFIXES = frozenset({".png", ".tif", ".tiff", ".jpg", ".jpeg", ".bmp", ".svg"})
_COMPOSE_SVG_LEN_RE = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(px|pt|mm|cm|in)?\s*$", re.IGNORECASE)


def _normalize_native_findings(raw_items: Any, default_level: str = "INFO_NATIVE") -> List[Dict[str, str]]:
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
        img_sha = tc.sha256_file(img_path)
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
    preserve_style = tc.require_strict_bool(norm, "preserve_template_style", default=True)
    norm["preserve_template_style"] = preserve_style
    verify_reopen = tc.require_strict_bool(norm, "verify_reopen", default=True)
    norm["verify_reopen"] = verify_reopen
    verify_bindings = tc.require_strict_bool(norm, "verify_bindings", default=True)
    norm["verify_bindings"] = verify_bindings

    rescale = str(norm.get("rescale", "auto")).strip().lower()
    if rescale not in ("auto", "x", "y", "none"):
        raise ValueError(f"Unsupported rescale mode {rescale!r}; expected 'auto', 'x', 'y', or 'none'.")
    norm["rescale"] = rescale

    missing = str(norm.get("missing", "error")).strip().lower()
    if missing not in ("error", "keep"):
        raise ValueError(f"Unsupported missing policy {missing!r}; expected 'error' or 'keep'.")
    norm["missing"] = missing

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
        tpl_p = tc.resolve_asset_path(tpl_obj["path"], base_dir)
        if tpl_p is not None and not tpl_p.exists():
            tpl_p = origin_compat.resolve_local_origin_asset(
                tpl_obj["path"], base_dir=base_dir, expected_exts=(".otpu", ".otp")
            ) or tpl_p
        assert tpl_p is not None
        if tpl_p.suffix.lower() not in (".otpu", ".otp"):
            raise ValueError(f"template.path must have .otpu or .otp suffix, got {tpl_p.name!r}.")
        if not tpl_p.exists():
            raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Template file not found: {tpl_p}")
        tpl_obj["path"] = str(tpl_p)
        template_sha256 = tc.sha256_file(tpl_p)

        if tpl_obj["legacy_path"]:
            leg_p = tc.resolve_asset_path(tpl_obj["legacy_path"], base_dir)
            if leg_p is not None and not leg_p.exists():
                leg_p = origin_compat.resolve_local_origin_asset(
                    tpl_obj["legacy_path"], base_dir=base_dir, expected_exts=(".otp",)
                ) or leg_p
            assert leg_p is not None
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
        thm_p = tc.resolve_asset_path(raw_thm, base_dir)
        if thm_p is not None and not thm_p.exists():
            thm_p = origin_compat.resolve_local_origin_asset(
                raw_thm, base_dir=base_dir, expected_exts=(".oth",)
            ) or thm_p
        assert thm_p is not None
        if thm_p.suffix.lower() != ".oth":
            raise ValueError(f"theme path must have .oth suffix, got {thm_p.name!r}.")
        if not thm_p.exists():
            raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Theme file not found: {thm_p}")
        norm["theme"] = str(thm_p)
        theme_sha256 = tc.sha256_file(thm_p)
    else:
        norm["theme"] = None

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
        tbl_dict = tc.load_strict_table(
            sh.get("table"),
            base_dir=base_dir,
            missing=missing,
            selected_columns=selected_refs,
        )
        loaded_tables[sh_id] = tbl_dict
        sheet_col_ids[sh_id] = seen_cids
        norm_sheets.append({"id": sh_id, "table": sh.get("table"), "columns": norm_cols})
    norm["data"] = {"sheets": norm_sheets}

    ppl = norm.get("plots_per_layer")
    if ppl is not None:
        if not isinstance(ppl, list) or not ppl:
            raise ValueError("plots_per_layer must be null or a non-empty list of non-negative ints.")
        for p_i, cnt in enumerate(ppl):
            if isinstance(cnt, bool) or not isinstance(cnt, int) or cnt < 0:
                raise ValueError(f"plots_per_layer[{p_i}] must be an int >= 0, got {cnt!r}.")

    ps_raw = norm.get("paper_style")
    ps_norm: Optional[Dict[str, Any]] = None
    if ps_raw is not None and not (isinstance(ps_raw, dict) and not ps_raw):
        ps_norm = origin_theme.load_paper_style(ps_raw, base_dir=base_dir)
        norm["paper_style"] = ps_norm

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


def run_render_template_mode(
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
        return validator.finalize_audit(
            out_dir,
            payload,
            [],
            findings,
            do_origin=False,
            fail_on_semantic_errors=True,
            rendered_audit=validator.skipped_rendered_audit(),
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
    res = origin_renderer.render_template_origin(norm_cfg, loaded_tables, **tpl_kw)

    findings.extend(_normalize_native_findings(res.get("findings"), "INFO_RENDER_TEMPLATE"))
    for be in _normalize_native_findings(res.get("blocking_errors"), "ERROR_RENDER_TEMPLATE"):
        if be not in findings:
            findings.append(be)
    for wr in _normalize_native_findings(res.get("warnings"), "WARN_RENDER_TEMPLATE"):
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
        try:
            rendered_audit = audit_deliv_fn(
                expected_files,
                export_spec=(res.get("export_spec") or exp_spec),
                opju_snapshot=res.get("opju_snapshot"),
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
    fin_pay = validator.finalize_audit(
        out_dir,
        payload,
        expected_files,
        findings,
        do_origin=bool(opju_path is not None),
        fail_on_semantic_errors=True,
        rendered_audit=rendered_audit,
        origin_extension_receipt=ext_receipt,
        native_origin_used=bool(res.get("session_entered", True)),
    )
    if str(fin_pay.get("status") or "").strip().lower() == "success" and isinstance(res.get("_pending_writeback"), dict):
        fin_pay["_pending_writeback"] = res["_pending_writeback"]
    return fin_pay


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
        eff_out_dir = (
            tc.resolve_asset_path(str(raw_od), base_dir)
            if (raw_od is not None and str(raw_od).strip())
            else Path(base_dir).resolve()
        )
        assert eff_out_dir is not None
    else:
        eff_out_dir = Path(out_dir).resolve()

    raw_src = norm.get("source_opju")
    if not isinstance(raw_src, str) or not raw_src.strip():
        raise ValueError("ERR_SOURCE_NOT_FOUND: update_existing requires non-empty 'source_opju'.")
    src_p = tc.resolve_asset_path(raw_src, base_dir)
    assert src_p is not None
    if not src_p.exists() and Path(str(raw_src).strip()).parent == Path("."):
        uf_proj = origin_compat.resolve_local_origin_asset(
            str(raw_src).strip(),
            base_dir=base_dir,
            expected_exts=(".opju", ".opj"),
        )
        if uf_proj is not None:
            src_p = uf_proj
    if src_p.suffix.lower() not in (".opju", ".opj"):
        raise ValueError(f"source_opju must have .opju or .opj suffix, got {src_p.name!r}.")
    if not src_p.exists():
        raise FileNotFoundError(f"ERR_SOURCE_NOT_FOUND: Source Origin project not found: {src_p}")
    try:
        src_sha256 = tc.sha256_file(src_p)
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

    verify_reopen = tc.require_strict_bool(norm, "verify_reopen", default=True)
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
        wb_enabled = tc.require_strict_bool(wb_raw, "enabled", default=False, label="writeback.enabled")
        allow_clipped_wb = tc.require_strict_bool(
            wb_raw,
            "allow_clipped_writeback",
            default=False,
            label="writeback.allow_clipped_writeback",
        )
        has_frw = "allow_fixed_row_window_writeback" in wb_raw and wb_raw["allow_fixed_row_window_writeback"] is not None
        has_fw = "allow_fixed_window_writeback" in wb_raw and wb_raw["allow_fixed_window_writeback"] is not None
        frw_val = (
            tc.require_strict_bool(
                wb_raw,
                "allow_fixed_row_window_writeback",
                default=False,
                label="writeback.allow_fixed_row_window_writeback",
            )
            if has_frw
            else None
        )
        fw_val = (
            tc.require_strict_bool(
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
        loaded_tables[src_k] = tc.load_strict_table(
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


def run_update_existing_mode(
    cfg: Dict[str, Any],
    out_dir: Path,
    skip_origin: bool,
    findings: List[Dict[str, str]],
    *,
    origin_extension: Optional[Dict[str, Any]] = None,
    defer_writeback_to_commit: bool = False,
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
        return validator.finalize_audit(
            out_dir,
            payload,
            [],
            findings,
            do_origin=False,
            fail_on_semantic_errors=True,
            rendered_audit=validator.skipped_rendered_audit(),
        )

    upd_kw: Dict[str, Any] = {
        "out_dir": out_dir,
        "export_spec": exp_spec,
    }
    if origin_extension is not None:
        upd_kw["origin_extension"] = origin_extension
    if defer_writeback_to_commit and bool((norm_cfg.get("writeback") or {}).get("enabled")):
        try:
            sig_ue = inspect.signature(origin_renderer.update_existing_origin)
            if "defer_writeback_to_commit" in sig_ue.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_ue.parameters.values()
            ):
                upd_kw["defer_writeback_to_commit"] = True
        except (TypeError, ValueError):
            pass
    res = origin_renderer.update_existing_origin(norm_cfg, loaded_tables, **upd_kw)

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

    findings.extend(_normalize_native_findings(res.get("findings"), "INFO_UPDATE_EXISTING"))
    for be in _normalize_native_findings(res.get("blocking_errors"), "ERROR_UPDATE_EXISTING"):
        if be not in findings:
            findings.append(be)
    for wr in _normalize_native_findings(res.get("warnings"), "WARN_UPDATE_EXISTING"):
        if wr not in findings:
            findings.append(wr)
    if isinstance(audit_res, dict):
        for be in _normalize_native_findings(audit_res.get("blocking_errors"), "ERROR_AUDIT_PROJECT_UPDATE"):
            if be not in findings:
                findings.append(be)
        for wr in _normalize_native_findings(audit_res.get("warnings"), "WARN_AUDIT_PROJECT_UPDATE"):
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
        try:
            rendered_audit = audit_deliv_fn(
                expected_files,
                export_spec=(res.get("export_spec") or exp_spec),
                opju_snapshot=res.get("opju_snapshot"),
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
    fin_pay = validator.finalize_audit(
        out_dir,
        payload,
        expected_files,
        findings,
        do_origin=bool(opju_path is not None),
        fail_on_semantic_errors=True,
        rendered_audit=rendered_audit,
        origin_extension_receipt=ext_receipt,
        native_origin_used=bool(res.get("session_entered", True)),
    )
    if str(fin_pay.get("status") or "").strip().lower() == "success" and isinstance(res.get("_pending_writeback"), dict):
        fin_pay["_pending_writeback"] = res["_pending_writeback"]
    return fin_pay


def validate_compose_figure_config(
    cfg: Dict[str, Any],
    *,
    base_dir: Path,
    out_dir: Optional[str | Path] = None,
    preload_grammar_fn: Optional[Callable[[Dict[str, Any], List[Dict[str, str]]], Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], List[str]]]] = None,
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
        eff_out_dir = tc.resolve_asset_path(raw_od, base_dir)
        assert eff_out_dir is not None
    else:
        eff_out_dir = Path(out_dir).resolve()
    norm["output_dir"] = str(eff_out_dir)

    verify_reopen = tc.require_strict_bool(norm, "verify_reopen", default=True, label="ERR_COMPOSE_CONFIG: verify_reopen")
    norm["verify_reopen"] = verify_reopen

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

    js_name: Optional[str] = None
    js_spec: Optional[Dict[str, Any]] = None
    raw_js = norm.get("journal_spec")
    if raw_js is not None and (not isinstance(raw_js, str) or re.search(r"[\x00-\x1f\x7f-\x9f]", raw_js)):
        raise ValueError(
            f"ERR_COMPOSE_CONFIG: Unsupported journal_spec {raw_js!r}: control characters are not allowed."
        )
    if (raw_js is None or not raw_js.strip()) and ps_norm is not None and ps_norm.get("journal_spec"):
        raw_js = ps_norm["journal_spec"]
    if raw_js is not None and raw_js.strip():
        js_key, resolved_js_spec = origin_theme.resolve_journal_spec_entry(raw_js)
        if js_key is None or resolved_js_spec is None:
            all_js = origin_theme.load_journal_specs()
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: Unsupported journal_spec {raw_js!r}; expected one of {sorted(all_js.keys())}, "
                "a SciFigureAtlas journal name/abbr (e.g. 'jacs_double', 'am_single', 'science_2col'), "
                "or a publisher family default (e.g. 'publisher:elsevier_double', 'publisher:wiley_double')."
            )
        js_name = js_key
        js_spec = resolved_js_spec
        norm["journal_spec"] = js_key
    else:
        norm["journal_spec"] = None

    raw_canvas = norm.get("canvas")
    if raw_canvas is None:
        raw_canvas = {}
    if not isinstance(raw_canvas, dict):
        raise ValueError(f"ERR_COMPOSE_CONFIG: canvas must be a dict, got {type(raw_canvas).__name__}.")
    bad_ck = sorted(k for k in raw_canvas.keys() if k not in ("width_mm", "height_mm", "margin_mm", "gap_mm", "gap_x_mm", "gap_y_mm"))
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
    if "gap_x_mm" in raw_canvas and raw_canvas["gap_x_mm"] is not None:
        canvas_norm["gap_x_mm"] = raw_canvas["gap_x_mm"]
    if "gap_y_mm" in raw_canvas and raw_canvas["gap_y_mm"] is not None:
        canvas_norm["gap_y_mm"] = raw_canvas["gap_y_mm"]
    norm["canvas"] = canvas_norm

    raw_layout = norm.get("layout")
    if not isinstance(raw_layout, dict):
        raise ValueError("ERR_COMPOSE_CONFIG: compose_figure requires 'layout' dict ('grid'|'rows'|'freeform').")
    l_type = str(raw_layout.get("type", "grid")).strip().lower()
    if l_type not in ("grid", "rows", "freeform"):
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported layout.type {l_type!r}; expected 'grid'|'rows'|'freeform'.")

    raw_pt = norm.get("panel_tags")
    if raw_pt is None:
        raw_pt = {}
    if not isinstance(raw_pt, dict):
        raise ValueError(f"ERR_COMPOSE_CONFIG: panel_tags must be a dict, got {type(raw_pt).__name__}.")
    allowed_pt_keys = frozenset({"enabled", "auto", "style", "font", "bold", "size_pt", "color", "anchor", "offset_mm", "backend"})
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
    elif isinstance(js_spec, dict) and js_spec.get("source_catalog") == "scifigure_catalog":
        # Honor exact primary (first-listed) font family from official catalog (e.g. Helvetica, Times New Roman, Arial)
        _sf_primary_ff = str(js_spec.get("font_family") or "").split("/")[0].strip()
        if _sf_primary_ff.lower() in ("times", "times new roman"):
            def_font = "Times New Roman"
        elif _sf_primary_ff:
            def_font = _sf_primary_ff
        else:
            def_font = "Arial"
    else:
        def_font = "Times New Roman"

    is_arial_tag = ("arial" in def_font.lower()) or ("helvetica" in def_font.lower())
    def_style = "upper" if is_arial_tag else "paren_lower"
    def_bold = False if is_arial_tag else True
    if (
        isinstance(js_spec, dict)
        and js_name != "presentation_4_3"
        and not bool(js_spec.get("preserve_theme_typography", False))
    ):
        _sf_case_map = {
            "upper_bold": ("upper", True),
            "lower_bold": ("lower", True),
            "paren_lower": ("paren_lower", True),
            "paren_upper": ("paren_upper", True),
        }
        _sf_case = str(js_spec.get("panel_tag_case") or "").strip().lower()
        if _sf_case in _sf_case_map:
            def_style, def_bold = _sf_case_map[_sf_case]
    def_size_pt = 10.0
    if js_spec is not None and js_name != "presentation_4_3" and js_spec.get("panel_tag_pt") is not None:
        def_size_pt = max(8.0, min(14.0, float(js_spec["panel_tag_pt"])))

    pt_enabled = tc.require_strict_bool(raw_pt, "enabled", default=True, label="ERR_COMPOSE_CONFIG: panel_tags.enabled")
    pt_auto = tc.require_strict_bool(raw_pt, "auto", default=True, label="ERR_COMPOSE_CONFIG: panel_tags.auto")
    pt_bold = tc.require_strict_bool(raw_pt, "bold", default=def_bold, label="ERR_COMPOSE_CONFIG: panel_tags.bold")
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
    if not _HEX_COLOR_RE.match(pt_color):
        raise ValueError(f"ERR_COMPOSE_CONFIG: panel_tags.color must be #RRGGBB hex, got {pt_color!r}.")
    pt_anchor = str(raw_pt.get("anchor", "slot_top_left") or "slot_top_left").strip().lower()
    if pt_anchor not in ("slot_top_left", "object_top_left", "frame_top_left", "column_left_above_frame"):
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported panel_tags.anchor {pt_anchor!r}.")
    pt_off = raw_pt.get("offset_mm", [0.8, 0.4])
    if not isinstance(pt_off, (list, tuple)) or len(pt_off) != 2:
        raise ValueError("ERR_COMPOSE_CONFIG: panel_tags.offset_mm must be [dx, dy].")
    dx_v = chart_grammar._check_finite_number(pt_off[0], "panel_tags.offset_mm[0]", err_code="ERR_COMPOSE_CONFIG")
    dy_v = chart_grammar._check_finite_number(pt_off[1], "panel_tags.offset_mm[1]", err_code="ERR_COMPOSE_CONFIG")
    if dx_v < -20.0 or dx_v > 20.0 or dy_v < -20.0 or dy_v > 20.0:
        raise ValueError("ERR_COMPOSE_CONFIG: panel_tags.offset_mm entries must be within [-20.0, 20.0] mm.")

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
            src_p = tc.resolve_asset_path(raw_src, base_dir)
            assert src_p is not None
            if src_p.suffix.lower() not in (".opju", ".opj"):
                raise ValueError(f"ERR_COMPOSE_SOURCE: panel '{pid}' source_opju must end in .opju or .opj, got {src_p.name!r}.")
            if not src_p.exists() or not src_p.is_file():
                raise FileNotFoundError(f"ERR_COMPOSE_SOURCE: panel '{pid}' source_opju not found: {src_p}")
            try:
                st_src = os.stat(src_p)
                src_sha = tc.sha256_file(src_p)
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

            prune_flag = tc.require_strict_bool(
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
            img_p = tc.resolve_asset_path(raw_img, base_dir)
            assert img_p is not None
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
            if tc.require_strict_bool(
                spec_cfg, "save_standalone_opju", default=False, label=f"ERR_COMPOSE_CONFIG: panel '{pid}'.spec.save_standalone_opju"
            ):
                raise ValueError(f"ERR_COMPOSE_INLINE: panel '{pid}'.spec cannot set save_standalone_opju=true.")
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
                preload_cb = preload_grammar_fn or _DEFAULT_PRELOAD_GRAMMAR_FN
                if preload_cb is None:
                    raise RuntimeError(
                        "preload_grammar_fn is not registered; import run_pipeline or pass preload_grammar_fn explicitly."
                    )
                inline_findings: List[Dict[str, str]] = []
                inl_theme, _, _, _ = origin_theme.resolve_style_bundle(spec_cfg, base_dir=base_dir, validate_overrides=True)
                work_inline, loaded_tbls, _, _ = preload_cb(spec_cfg, inline_findings)
                fig_spec_in = chart_grammar.compile_config_to_figure_spec(
                    work_inline, loaded_tables=loaded_tbls, resolved_theme=inl_theme
                )
                fig_spec_in.build_opju = True
            except Exception as exc:
                raise ValueError(f"ERR_COMPOSE_INLINE: Failed to compile inline_chart_grammar panel '{pid}': {exc}") from exc
            p_norm["spec"] = spec_cfg
            inline_fig_specs[pid] = fig_spec_in
            intrinsic_sizes[pid] = (float(fig_spec_in.width_mm), float(fig_spec_in.height_mm))

        norm_panels.append(p_norm)

    norm["panels"] = norm_panels

    preflight_plan = chart_grammar.solve_compose_layout_mm(
        norm["canvas"],
        norm["layout"],
        norm["panels"],
        panel_tags=norm["panel_tags"],
        intrinsic_sizes=intrinsic_sizes,
    )
    norm["canvas"] = dict(preflight_plan["canvas_mm"])

    exp_cfg = copy.deepcopy(norm)
    for top_bk in ("build_opju", "export_pdf", "export_png", "make_qa_preview", "preview_png"):
        if top_bk in exp_cfg and exp_cfg[top_bk] is not None:
            tc.require_strict_bool(exp_cfg, top_bk, default=False, label=f"ERR_COMPOSE_CONFIG: {top_bk}")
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
    for eb_bk in ("build_opju", "make_qa_preview", "preview_png", "export_pdf", "export_png", "clean_delivery"):
        if eb_bk in exp_block and exp_block[eb_bk] is not None:
            tc.require_strict_bool(exp_block, eb_bk, default=False, label=f"ERR_COMPOSE_CONFIG: export.{eb_bk}")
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
    js_report = origin_theme.build_journal_spec_report(
        cfg,
        resolved_journal_spec=js_name,
        effective_width_mm=float(norm["canvas"]["width_mm"]),
        effective_height_mm=float(norm["canvas"]["height_mm"]),
        effective_panel_tags=norm["panel_tags"],
        effective_export_spec=exp_spec,
        resolved_paper_style=ps_norm,
        mode="compose_figure",
        requested_journal_spec=raw_js if isinstance(raw_js, str) and raw_js.strip() else js_name,
    )
    preflight_meta = {
        "out_opju": str(out_opju_p),
        "layout_name": norm["layout_name"],
        "source_hashes": combined_source_hashes,
        "source_opju_hashes": source_opju_hashes,
        "image_hashes": image_hashes,
        "intrinsic_sizes": {k: [v[0], v[1]] for k, v in intrinsic_sizes.items()},
        "export_spec": exp_spec,
        "journal_spec_report": js_report,
        "paper_id": ps_norm["paper_id"] if ps_norm else None,
    }
    return norm, preflight_plan, inline_fig_specs, preflight_meta


def run_compose_figure_mode(
    cfg: Dict[str, Any],
    out_dir: Path,
    skip_origin: bool,
    findings: List[Dict[str, str]],
    *,
    preload_grammar_fn: Optional[Callable[[Dict[str, Any], List[Dict[str, str]]], Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], List[str]]]] = None,
) -> Dict[str, Any]:
    """Execute `mode == 'compose_figure'` (cross-OPJU Origin LayoutPage composition) with 0/6 discipline packs."""
    base_dir = Path(cfg.get("_config_dir") or Path.cwd())
    norm_cfg, preflight_plan, inline_fig_specs, pre_meta = validate_compose_figure_config(
        cfg, base_dir=base_dir, out_dir=out_dir, preload_grammar_fn=preload_grammar_fn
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
        return validator.finalize_audit(
            out_dir,
            payload,
            [],
            findings,
            do_origin=False,
            fail_on_semantic_errors=True,
            rendered_audit=validator.skipped_rendered_audit(),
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

    findings.extend(_normalize_native_findings(res.get("findings"), "INFO_COMPOSE_FIGURE"))
    for be in _normalize_native_findings(res.get("blocking_errors"), "ERROR_COMPOSE_FIGURE"):
        if be not in findings:
            findings.append(be)
    for wr in _normalize_native_findings(res.get("warnings"), "WARN_COMPOSE_FIGURE"):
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
        try:
            rendered_audit = audit_deliv_fn(
                expected_files,
                export_spec=(res.get("export_spec") or exp_spec),
                opju_snapshot=res.get("opju_snapshot"),
                layout_plan=final_layout_plan,
                compose_plan=final_layout_plan,
                compose_receipt=res.get("compose_receipt"),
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
    return validator.finalize_audit(
        out_dir,
        payload,
        expected_files,
        findings,
        do_origin=bool(opju_path is not None),
        fail_on_semantic_errors=True,
        rendered_audit=rendered_audit,
        native_origin_used=bool(res.get("session_entered", True)),
    )


__all__ = [
    "NATIVE_TEMPLATES",
    "validate_render_template_config",
    "run_render_template_mode",
    "validate_update_existing_config",
    "run_update_existing_mode",
    "validate_compose_figure_config",
    "run_compose_figure_mode",
]
