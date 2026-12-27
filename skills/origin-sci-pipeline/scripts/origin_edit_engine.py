"""
origin_edit_engine.py - Copy-First Edit Workspace Engine (Inspect, Preview, Plan, Apply, Undo).

Owns the deterministic revision-scoped object inventory, bound edit plans, native staged apply with
reopen verification / structural diff / pixel-region audit, and atomic crash-safe undo.

Layering invariants:
- Layer 2 core engine (0/6 optional discipline-pack imports; 0 matplotlib imports).
- Zero top-level `numpy`, `pandas`, `PIL`, `origin_builder`, `chart_grammar`, or `validator` imports so
  offline CLI subcommands (`preview-graph`, `plan-edit`, `undo-edit`) start without scientific stack overhead.
- Native COM functions import `origin_builder as ob` lazily and call `ob.<fn>` via module attribute lookup
  to preserve COM-09 `mock.patch.object` seams.
- Never imports `origin_native_ops` or `origin_renderer`.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import math
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import origin_compat as oc
import origin_project_io as pio
import origin_theme as ot
import tabular_core as tc

_sanitize_file_stem = pio.sanitize_file_stem
_extract_error_code = pio.extract_error_code
_build_axis_targets_from_graph_snap = pio.build_axis_targets_from_graph_snap
_build_opju_snapshot = pio.build_opju_snapshot


@contextlib.contextmanager
def _edit_tracked_origin_session(state: Dict[str, bool]):
    """Enter `ob.origin_session()` via lazy `origin_builder` import and tag exceptions with session entry state."""
    import origin_builder as ob

    try:
        with ob.origin_session() as op:
            state["entered"] = True
            yield op
    except BaseException as exc:
        setattr(exc, "_origin_session_entered", bool(state.get("entered")))
        raise


# ---------------------------------------------------------------------------
# v9.4 Edit Workspace Engine: object inventory, edit plans, native apply & undo
# ---------------------------------------------------------------------------
# Contract (single source shared by CLI and MCP adapter):
#   * Object refs are issued per revision: `<rev>-g<pageIndex>-l<layerNum>-p<plotNum>`
#     (all indices 1-based; page index follows the deterministic PE BFS order stored in the manifest).
#   * Supported D1+D2 property set:
#       - `line`: `line_color`, `line_width_pt`, `line_style`
#       - `scatter`: `symbol_color`, `symbol_size_pt`
#       - `line_symbol`: `line_color`, `line_width_pt`, `line_style`, `symbol_color`, `symbol_size_pt`
#       - `legend`: `position_preset` (`top_right|top_left|bottom_right|bottom_left`), `anchor_page_pct` (`[x, y]`), `font_size_pt`
#       - `axis` (`-axis-x` / `-axis-y`): `limits` (`[lo, hi]`), `title_text`, `title_font_size_pt`
#   * Only plain 2D, ungrouped, solid-color plots (unlocked worksheet columns), single live 2D layer legends
#     (non-rotated, left/top aligned, no inline font overrides), and unlinked 2D axes (linear/log10) /
#     axis titles (`XB` at 0 deg / `YL` at 90 deg, no inline font overrides) are editable.
#   * Every mutation runs on a staged copy, is saved, the project handle is released, the candidate is
#     reopened read-only from disk, re-inspected, structurally diffed against the base revision and audited.

EDIT_INVENTORY_SCHEMA = 1
EDIT_PLAN_SCHEMA = 1
EDIT_REQUEST_SCHEMA = 1
_EDIT_ALLOWED_PROPERTIES = (
    "line_color",
    "line_width_pt",
    "line_style",
    "symbol_color",
    "symbol_size_pt",
    "fill_color",
    "border_color",
    "border_width_pt",
)
_EDIT_LEGEND_PROPERTIES = (
    "position_preset",
    "anchor_page_pct",
    "font_size_pt",
)
_EDIT_AXIS_PROPERTIES = (
    "limits",
    "title_text",
    "title_font_size_pt",
)
_EDIT_AXIS_LIMIT_PROPERTIES = ("limits",)
_EDIT_AXIS_TITLE_PROPERTIES = ("title_text", "title_font_size_pt")
_EDIT_ALL_ALLOWED_PROPERTIES = _EDIT_ALLOWED_PROPERTIES + _EDIT_LEGEND_PROPERTIES + _EDIT_AXIS_PROPERTIES
_EDIT_AXIS_NAMES = ("x", "y")
_EDIT_AXIS_TITLE_OBJ: Dict[str, str] = {"x": "XB", "y": "YL"}
_EDIT_AXIS_TITLE_CANDIDATES: Dict[str, Tuple[str, ...]] = {"x": ("XB", "XT"), "y": ("YL", "YR")}
_EDIT_AXIS_SUPPORTED_SCALES = ("linear", "log10")
_EDIT_AXIS_FONT_MIN_PT = 4.0
_EDIT_AXIS_FONT_MAX_PT = 72.0
_EDIT_AXIS_FONT_TOL_PT = 0.02
_EDIT_AXIS_TITLE_MAX_LEN = 256
_EDIT_AXIS_LIMIT_REL_TOL = 1e-6
_EDIT_AXIS_LIMIT_ZERO_SPAN_TOL = 1e-9
_EDIT_AXIS_LIMIT_SPAN_CAP_TOL = 1e-5
_EDIT_AXIS_LIMIT_READBACK_REL_TOL = 1e-5
_EDIT_AXIS_LIMIT_READBACK_ZERO_SPAN_TOL = 1e-7
_EDIT_AXIS_LIMIT_READBACK_SPAN_CAP_TOL = 1e-4
_EDIT_COPY_ALLOWED_KEYS = frozenset({"source_ref", "source_workspace", "source_revision", "properties"})
_EDIT_COPY_FORBIDDEN_PROPERTIES = frozenset({"limits", "title_text"})
_EDIT_COPY_CURVE_PROPS = (
    "line_color",
    "line_width_pt",
    "line_style",
    "symbol_color",
    "symbol_size_pt",
    "fill_color",
    "border_color",
    "border_width_pt",
)
_EDIT_COPY_LEGEND_AUTO_PROPS = ("font_size_pt", "position_preset")
_EDIT_COPY_LEGEND_ALL_PROPS = ("font_size_pt", "position_preset", "anchor_page_pct")
_EDIT_COPY_AXIS_PROPS = ("title_font_size_pt",)
_EDIT_LEGEND_PRESETS = ("top_right", "top_left", "bottom_right", "bottom_left")
_EDIT_LEGEND_ALL_EXPECTED_PRESETS = _EDIT_LEGEND_PRESETS + ("custom",)
_EDIT_LEGEND_FONT_MIN_PT = 4.0
_EDIT_LEGEND_FONT_MAX_PT = 72.0
_EDIT_LEGEND_FONT_TOL_PT = 0.02
_EDIT_LEGEND_POS_TOL_PCT = 0.15
_EDIT_LEGEND_INLINE_FONT_RE = re.compile(r"\\(?:f:[^()]+|p\d+(?:\.\d+)?|z\d+(?:\.\d+)?)\(", re.IGNORECASE)
_EDIT_LEGACY_LEGEND_META_KEYS = frozenset(
    {
        "present",
        "legend_count",
        "legend_names",
        "extra_swatch_names",
        "font_size_pt",
        "effective_physical_pt",
        "layer_fixed",
        "layer_scale_k",
        "attach",
        "dim_units",
        "h_align",
        "v_align",
        "rotate_deg",
        "anchor_page_pct",
        "lt_bbox_pct",
        "size_page_pct",
        "position_preset",
        "binding_fingerprint",
        "editable",
        "editable_properties",
        "reject_reasons",
        "capture_error",
    }
)
_EDIT_EDITABLE_KINDS = ("line", "scatter", "line_symbol", "pattern")
_EDIT_KIND_PROPERTIES: Dict[str, Tuple[str, ...]] = {
    "line": ("line_color", "line_width_pt", "line_style"),
    "scatter": ("symbol_color", "symbol_size_pt"),
    "line_symbol": ("line_color", "line_width_pt", "line_style", "symbol_color", "symbol_size_pt"),
    "pattern": ("fill_color", "border_color", "border_width_pt"),
}
_EDIT_LINE_STYLE_TO_CODE: Dict[str, int] = {
    "solid": 0,
    "dash": 1,
    "dot": 2,
    "dash_dot": 3,
}
_EDIT_CODE_TO_LINE_STYLE: Dict[int, str] = {v: k for k, v in _EDIT_LINE_STYLE_TO_CODE.items()}
_EDIT_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_EDIT_LINE_WIDTH_MIN_PT = 0.25
_EDIT_LINE_WIDTH_MAX_PT = 20.0
_EDIT_SYMBOL_SIZE_MIN_PT = 1.0
_EDIT_SYMBOL_SIZE_MAX_PT = 48.0
_EDIT_SYMBOL_SIZE_TOL_PT = 0.005
_EDIT_PREVIEW_STEM_FALLBACK = "Graph"

_EDIT_DIFF_PAGE_KEYS = ("short_name", "long_name", "pe_folder", "width_in", "height_in", "layer_count")
_EDIT_DIFF_LAYER_KEYS = (
    "layer_num",
    "is_2d_cartesian",
    "is_typography_overlay",
    "plot_count",
    "axis_titles",
    "axis_objects",
    "legend",
    "visual_objects",
    "axes",
    "xlim",
    "ylim",
    "x_scale",
    "y_scale",
    "x_invert",
    "y_invert",
)
_EDIT_DIFF_PLOT_KEYS = (
    "plot_num",
    "name",
    "dataset_name",
    "kind",
    "range_string",
    "range_with_rows",
    "book",
    "sheet",
    "x_col",
    "y_col",
    "err_cols",
    "fixed_row_window",
    "data_kind",
    "binding_status",
    "broken",
    "is_error_bar",
    "valid_point_count",
    "x_data_bounds",
    "y_data_bounds",
    "line_color",
    "line_width_pt",
    "line_width_raw_units",
    "line_style",
    "primary_color",
    "fill_color",
    "border_color",
    "border_width_pt",
    "shading_mode",
    "line_style_code",
    "symbol_color",
    "symbol_code",
    "symbol_size_pt",
    "symbol_interior",
    "symbol_shape",
    "group_state",
    "colorinc",
    "colormap",
    "source_column",
)


def _edit_canon_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _edit_sha(obj: Any) -> str:
    return hashlib.sha256(_edit_canon_json(obj).encode("utf-8")).hexdigest()


def _edit_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _edit_workspace_scope_token(ws: Dict[str, Any], ws_root: Optional[str | Path] = None) -> str:
    """Short deterministic scope token binding object refs to one workspace instance + source project digest."""
    wid = str(ws.get("workspace_id") or "")
    ws_uid = str(ws.get("workspace_uuid") or "")
    if not ws_uid and ws_root is not None:
        ws_uid = os.path.normcase(str(Path(ws_root).resolve()))
    src_sha = str((ws.get("source") or {}).get("sha256") or "")
    return "w" + hashlib.sha256(f"{wid}|{ws_uid}|{src_sha}".encode("utf-8")).hexdigest()[:8]


def _edit_compute_binding_fingerprint(
    *,
    page_short: str,
    layer_num: int,
    plot_num: int,
    range_string: str,
    book: str,
    sheet: str,
    x_col: str,
    y_col: str,
    dataset_name: str,
) -> str:
    return _edit_sha(
        {
            "page": page_short,
            "layer_num": int(layer_num),
            "plot_num": int(plot_num),
            "range_string": str(range_string or ""),
            "book": str(book or ""),
            "sheet": str(sheet or ""),
            "x_col": str(x_col or ""),
            "y_col": str(y_col or ""),
            "dataset_name": str(dataset_name or ""),
        }
    )[:16]


def _edit_compute_legend_fingerprint(
    *,
    page_short: str,
    layer_num: int,
    raw_text: str,
) -> str:
    return _edit_sha(
        {
            "page": page_short,
            "layer_num": int(layer_num),
            "object_name": "Legend",
            "raw_text": str(raw_text or ""),
        }
    )[:16]


def _edit_compute_axis_fingerprint(
    *,
    page_short: str,
    layer_num: int,
    axis_name: str,
    scale: str,
    title_name: str,
) -> str:
    return _edit_sha(
        {
            "page": page_short,
            "layer_num": int(layer_num),
            "axis": str(axis_name or ""),
            "scale": str(scale or ""),
            "title_name": str(title_name or ""),
        }
    )[:16]


def _edit_infer_legend_position_preset(
    rect_page_pct: Any,
    lt_bbox_pct: Any,
) -> str:
    if (
        not isinstance(rect_page_pct, (list, tuple))
        or len(rect_page_pct) != 4
        or not isinstance(lt_bbox_pct, (list, tuple))
        or len(lt_bbox_pct) != 4
    ):
        return "custom"
    try:
        fl, ft, fw, fh = [float(v) for v in rect_page_pct]
        lx0, ly0, lx1, ly1 = [float(v) for v in lt_bbox_pct]
    except (TypeError, ValueError):
        return "custom"
    if not all(math.isfinite(v) for v in (fl, ft, fw, fh, lx0, ly0, lx1, ly1)) or fw <= 0.0 or fh <= 0.0:
        return "custom"
    tol = 1.5
    if not (lx0 >= fl - tol and lx1 <= fl + fw + tol and ly0 >= ft - tol and ly1 <= ft + fh + tol):
        return "custom"
    # Require actual corner proximity (not just quadrant membership) so an interior
    # legend sitting near the middle of a quadrant infers "custom" instead of false ERR_NO_OP.
    near_x = max(6.5, 0.14 * fw)
    near_y = max(6.5, 0.14 * fh)
    at_left = (lx0 - fl) <= near_x
    at_right = (fl + fw - lx1) <= near_x
    at_top = (ly0 - ft) <= near_y
    at_bottom = (ft + fh - ly1) <= near_y
    if not ((at_left or at_right) and (at_top or at_bottom)):
        return "custom"
    cx = 0.5 * (lx0 + lx1)
    cy = 0.5 * (ly0 + ly1)
    mx = fl + 0.5 * fw
    my = ft + 0.5 * fh
    horiz = "right" if (at_right and not at_left) or (at_left and at_right and cx >= mx) else "left"
    vert = "bottom" if (at_bottom and not at_top) or (at_top and at_bottom and cy >= my) else "top"
    if (vert == "top" and not at_top) or (vert == "bottom" and not at_bottom):
        return "custom"
    if (horiz == "left" and not at_left) or (horiz == "right" and not at_right):
        return "custom"
    return f"{vert}_{horiz}"


def _edit_compute_legend_corner_anchor(
    rect_page_pct: Any,
    size_page_pct: Any,
    preset: str,
) -> Tuple[Optional[Tuple[float, float]], Optional[str]]:
    if not isinstance(rect_page_pct, (list, tuple)) or len(rect_page_pct) != 4:
        return None, "ERR_LEGEND_READBACK_UNKNOWN: Layer rect_page_pct is unavailable for corner placement."
    if not isinstance(size_page_pct, (list, tuple)) or len(size_page_pct) != 2:
        return None, "ERR_LEGEND_READBACK_UNKNOWN: Legend size_page_pct is unavailable for corner placement."
    try:
        fl, ft, fw, fh = [float(v) for v in rect_page_pct]
        lw, lh = [float(v) for v in size_page_pct]
    except (TypeError, ValueError):
        return None, "ERR_LEGEND_READBACK_UNKNOWN: Layer rect or legend size is not numeric."
    if not all(math.isfinite(v) for v in (fl, ft, fw, fh, lw, lh)) or fw <= 0.0 or fh <= 0.0 or lw <= 0.0 or lh <= 0.0:
        return None, "ERR_LEGEND_READBACK_UNKNOWN: Layer rect or legend size is non-positive."
    if lw > fw - 1.6 or lh > fh - 1.6:
        return None, (
            f"ERR_LEGEND_TOO_LARGE_FOR_FRAME: Legend size ({lw:.2f}% x {lh:.2f}%) exceeds usable interior of "
            f"layer frame ({fw:.2f}% x {fh:.2f}%)."
        )
    eff_pl = min(2.5, max(0.8, (fw - lw) * 0.25))
    eff_pr = min(2.5, max(0.8, (fw - lw) * 0.25))
    eff_pt = min(2.5, max(0.8, (fh - lh) * 0.25))
    eff_pb = min(3.5, max(1.0, (fh - lh) * 0.30))
    if preset == "top_left":
        x_pct = fl + eff_pl
        y_pct = ft + eff_pt
    elif preset == "top_right":
        x_pct = fl + fw - lw - eff_pr
        y_pct = ft + eff_pt
    elif preset == "bottom_left":
        x_pct = fl + eff_pl
        y_pct = ft + fh - lh - eff_pb
    elif preset == "bottom_right":
        x_pct = fl + fw - lw - eff_pr
        y_pct = ft + fh - lh - eff_pb
    else:
        return None, f"ERR_INVALID_POSITION_PRESET: Unsupported legend position_preset {preset!r}."
    x_pct = max(fl + 0.8, min(fl + fw - lw - 0.8, x_pct))
    y_pct = max(ft + 0.8, min(ft + fh - lh - 0.8, y_pct))
    return (round(x_pct, 2), round(y_pct, 2)), None


def _edit_value_token(v: Any) -> Any:
    """Stable exact token for raw worksheet cells (float hex avoids rounding collisions)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        if math.isfinite(v):
            return float(v).hex()
        return "nan" if v != v else ("inf" if v > 0 else "-inf")
    if isinstance(v, int):
        return int(v)
    s = str(v)
    return s if s != "" else None


def _edit_plot_theme_nodes(dp: Any) -> List[str]:
    nodes: List[str] = []
    try:
        th = dp.obj.Theme
        kids = th.GetChildren()
        if kids:
            for k in kids:
                try:
                    nm = str(k.GetName() or "")
                except Exception:
                    nm = ""
                if nm:
                    nodes.append(nm)
    except Exception:
        pass
    return nodes


def _edit_theme_child(node: Any, name: str) -> Any:
    try:
        kids = node.GetChildren()
    except Exception:
        return None
    if not kids:
        return None
    for k in kids:
        try:
            if str(k.GetName() or "") == name:
                return k
        except Exception:
            continue
    return None


def _edit_theme_node_int(parent: Any, key: str) -> Optional[int]:
    """Read a known integer child value from a Theme node without probing mismatched getter types."""
    if parent is None or _edit_theme_child(parent, key) is None:
        return None
    try:
        val = parent.GetIntValue(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return None
        fv = float(val)
        if not math.isfinite(fv):
            return None
        return int(round(fv))
    except Exception:
        return None


def _edit_theme_node_double(parent: Any, key: str) -> Optional[float]:
    """Read a known floating-point child value from a Theme node."""
    if parent is None or _edit_theme_child(parent, key) is None:
        return None
    try:
        val = parent.GetDoubleValue(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return None
        fv = float(val)
        if not math.isfinite(fv):
            return None
        return fv
    except Exception:
        return None


def _edit_theme_line_color_int(dp: Any) -> Optional[int]:
    """Direct solid RGB/indexed color carried by `Line.Color` theme node (None when color-list driven)."""
    try:
        line_node = _edit_theme_child(dp.obj.Theme, "Line")
        iv = _edit_theme_node_int(line_node, "Color")
        if iv is None or iv < 0:
            return None
        return iv
    except Exception:
        return None


def _edit_hex_to_lt_color(hex_color: str) -> int:
    """Encode `#RRGGBB` for LabTalk `set -c` / `set -cl`, preserving Origin black index `1` for `#000000`."""
    norm = ot.normalize_hex(hex_color)
    if norm == "#000000":
        return 1
    return int(ot.hex_to_origin_rgb_int(norm))


def _edit_plot_kind_from_nodes(nodes: Sequence[str]) -> str:
    ns = {str(n).lower() for n in nodes}
    if not ns:
        return "unknown"
    if "pattern" in ns and ("spacing" in ns or ("line" not in ns and "symbol" not in ns)):
        return "pattern"
    if "line" in ns and "symbol" in ns:
        return "line_symbol"
    if "line" in ns:
        return "line"
    if "symbol" in ns:
        return "scatter"
    if "pattern" in ns:
        return "pattern"
    if ns & {"contour", "contourlines", "colormap"}:
        return "contour"
    if ns & {"surface", "mesh", "3d"}:
        return "surface"
    if "vector" in ns:
        return "vector"
    return "other"


def _edit_plot_live_state(dp: Any) -> Dict[str, Any]:
    st: Dict[str, Any] = {
        "kind": "unknown",
        "theme_nodes": [],
        "group_state": None,
        "colorinc": None,
        "colormap": None,
        "color_rgb": None,
        "theme_line_color_int": None,
        "theme_line_style_code": None,
        "theme_line_connect": None,
        "solid_color_hex": None,
        "theme_symbol_edge_color_int": None,
        "theme_symbol_fill_color_int": None,
        "theme_symbol_type": None,
        "theme_symbol_size_unit": None,
        "theme_symbol_size_pt": None,
        "theme_symbol_interior": None,
        "theme_symbol_shape": None,
        "solid_symbol_color_hex": None,
        "theme_pattern_fill_color_int": None,
        "theme_pattern_shading_mode": None,
        "theme_pattern_border_color_int": None,
        "theme_pattern_border_width_pt": None,
        "solid_fill_color_hex": None,
        "solid_border_color_hex": None,
    }
    nodes = _edit_plot_theme_nodes(dp)
    st["theme_nodes"] = nodes
    st["kind"] = _edit_plot_kind_from_nodes(nodes)
    try:
        st["group_state"] = int(dp.group)
    except Exception:
        st["group_state"] = None
    try:
        st["colorinc"] = int(dp.colorinc)
    except Exception:
        st["colorinc"] = None
    try:
        cm = dp.colormap
        st["colormap"] = str(cm or "")
    except Exception:
        st["colormap"] = None
    try:
        c = dp.color
        if isinstance(c, (tuple, list)) and len(c) >= 3:
            st["color_rgb"] = ot.rgb_to_hex(int(c[0]), int(c[1]), int(c[2]))
    except Exception:
        st["color_rgb"] = None
    try:
        th = dp.obj.Theme
    except Exception:
        th = None
    line_node = _edit_theme_child(th, "Line") if th is not None else None
    if line_node is not None:
        l_col = _edit_theme_node_int(line_node, "Color")
        if l_col is not None and l_col >= 0:
            st["theme_line_color_int"] = l_col
            try:
                st["solid_color_hex"] = oc.decode_origin_color_hex(l_col)
            except Exception:
                st["solid_color_hex"] = None
        st["theme_line_style_code"] = _edit_theme_node_int(line_node, "Style")
        st["theme_line_connect"] = _edit_theme_node_int(line_node, "Connect")
    sym_node = _edit_theme_child(th, "Symbol") if th is not None else None
    if sym_node is not None:
        edge_int = _edit_theme_node_int(sym_node, "EdgeColor")
        st["theme_symbol_edge_color_int"] = edge_int
        st["theme_symbol_fill_color_int"] = _edit_theme_node_int(sym_node, "FillColor")
        st["theme_symbol_type"] = _edit_theme_node_int(sym_node, "Type")
        st["theme_symbol_size_unit"] = _edit_theme_node_int(sym_node, "SizeUnit")
        sz_d = _edit_theme_node_double(sym_node, "Size")
        if sz_d is not None and sz_d > 0.0:
            st["theme_symbol_size_pt"] = round(sz_d, 2)
        st["theme_symbol_interior"] = _edit_theme_node_int(sym_node, "Interior")
        st["theme_symbol_shape"] = _edit_theme_node_int(sym_node, "Shape")
        if edge_int is not None and edge_int >= 0:
            try:
                st["solid_symbol_color_hex"] = oc.decode_origin_color_hex(edge_int)
            except Exception:
                st["solid_symbol_color_hex"] = None
        elif edge_int == -9:
            # Origin uses -9 (Auto) for symbol EdgeColor:
            # - On line_symbol plots, Auto follows Line.Color (solid_color_hex).
            # - On ungrouped Classic scatter plots with default black, Auto renders #000000.
            if st["kind"] == "line_symbol" and st["solid_color_hex"] is not None:
                st["solid_symbol_color_hex"] = st["solid_color_hex"]
            elif (
                st["kind"] == "scatter"
                and st["group_state"] == 0
                and st["colorinc"] == 0
                and str(st["colormap"] or "").strip().lower() in ("", "classic")
                and isinstance(st["color_rgb"], str)
                and ot.normalize_hex(st["color_rgb"]) == "#000000"
            ):
                st["solid_symbol_color_hex"] = "#000000"
    pat_node = _edit_theme_child(th, "Pattern") if th is not None else None
    if pat_node is not None:
        fill_node = _edit_theme_child(pat_node, "Fill")
        if fill_node is not None:
            f_col = _edit_theme_node_int(fill_node, "FillColor")
            st["theme_pattern_fill_color_int"] = f_col
            st["theme_pattern_shading_mode"] = _edit_theme_node_int(fill_node, "ShadingMode")
            if f_col is not None and f_col >= 0:
                try:
                    st["solid_fill_color_hex"] = oc.decode_origin_color_hex(f_col)
                except Exception:
                    st["solid_fill_color_hex"] = None
        bdr_node = _edit_theme_child(pat_node, "Border")
        if bdr_node is not None:
            b_col = _edit_theme_node_int(bdr_node, "Color")
            st["theme_pattern_border_color_int"] = b_col
            if b_col is not None and b_col >= 0:
                try:
                    st["solid_border_color_hex"] = oc.decode_origin_color_hex(b_col)
                except Exception:
                    st["solid_border_color_hex"] = None
            bw_d = _edit_theme_node_double(bdr_node, "Width")
            if bw_d is not None and math.isfinite(bw_d) and bw_d > 0.0:
                st["theme_pattern_border_width_pt"] = round(float(bw_d), 2)
    return st


def _edit_resolve_plot_props(kind: str, style_rec: Dict[str, Any], live: Dict[str, Any]) -> Dict[str, Any]:
    """Single source of truth resolving editable line/symbol properties from style snapshot + live Theme state."""
    has_line = kind in ("line", "line_symbol")
    has_symbol = kind in ("scatter", "line_symbol")
    live_color = live.get("color_rgb") if isinstance(live.get("color_rgb"), str) else None

    line_color: Optional[str] = None
    line_w: Optional[float] = None
    line_style_code: Optional[int] = None
    line_style: Optional[str] = None
    if has_line:
        line_color = style_rec.get("line_color") if isinstance(style_rec.get("line_color"), str) else None
        if line_color is None and live_color is not None:
            line_color = live_color
        raw_w = style_rec.get("line_width_pt")
        if isinstance(raw_w, (int, float)) and not isinstance(raw_w, bool) and math.isfinite(float(raw_w)):
            line_w = float(raw_w)
        lt_ls = style_rec.get("line_style_code")
        lt_ls_i = int(lt_ls) if isinstance(lt_ls, int) and not isinstance(lt_ls, bool) else None
        th_ls_i = live.get("theme_line_style_code")
        th_ls_i = int(th_ls_i) if isinstance(th_ls_i, int) and not isinstance(th_ls_i, bool) else None
        if lt_ls_i is not None and th_ls_i is not None:
            line_style_code = th_ls_i if lt_ls_i == th_ls_i else None
        else:
            line_style_code = th_ls_i if th_ls_i is not None else lt_ls_i
        if line_style_code is not None:
            line_style = _EDIT_CODE_TO_LINE_STYLE.get(line_style_code)
    elif not has_symbol:
        line_color = style_rec.get("line_color") if isinstance(style_rec.get("line_color"), str) else live_color
        raw_w = style_rec.get("line_width_pt")
        if isinstance(raw_w, (int, float)) and not isinstance(raw_w, bool) and math.isfinite(float(raw_w)):
            line_w = float(raw_w)
        lt_ls = style_rec.get("line_style_code")
        if isinstance(lt_ls, int) and not isinstance(lt_ls, bool):
            line_style_code = int(lt_ls)
            line_style = _EDIT_CODE_TO_LINE_STYLE.get(line_style_code)

    symbol_color: Optional[str] = None
    symbol_size_pt: Optional[float] = None
    symbol_interior: Optional[int] = None
    symbol_shape: Optional[int] = None
    if has_symbol:
        edge_int = live.get("theme_symbol_edge_color_int")
        if isinstance(edge_int, int) and not isinstance(edge_int, bool) and edge_int >= 0:
            try:
                symbol_color = oc.decode_origin_color_hex(edge_int)
            except Exception:
                symbol_color = None
        elif edge_int == -9:
            symbol_color = line_color if kind == "line_symbol" else live_color
        th_sz = live.get("theme_symbol_size_pt")
        st_sz = style_rec.get("symbol_size_pt")
        th_sz_f = float(th_sz) if isinstance(th_sz, (int, float)) and not isinstance(th_sz, bool) and float(th_sz) > 0 else None
        st_sz_f = float(st_sz) if isinstance(st_sz, (int, float)) and not isinstance(st_sz, bool) and float(st_sz) > 0 else None
        if th_sz_f is not None and st_sz_f is not None:
            symbol_size_pt = round(th_sz_f, 2) if abs(th_sz_f - st_sz_f) <= _EDIT_SYMBOL_SIZE_TOL_PT else None
        elif th_sz_f is not None or st_sz_f is not None:
            symbol_size_pt = round(th_sz_f if th_sz_f is not None else float(st_sz_f), 2)
        si = live.get("theme_symbol_interior")
        symbol_interior = int(si) if isinstance(si, int) and not isinstance(si, bool) else None
        sh = live.get("theme_symbol_shape")
        symbol_shape = int(sh) if isinstance(sh, int) and not isinstance(sh, bool) else None
    elif not has_line:
        st_sz = style_rec.get("symbol_size_pt")
        if isinstance(st_sz, (int, float)) and not isinstance(st_sz, bool) and float(st_sz) > 0:
            symbol_size_pt = round(float(st_sz), 2)

    fill_color: Optional[str] = None
    border_color: Optional[str] = None
    border_width_pt: Optional[float] = None
    if kind == "pattern":
        fill_color = (
            live.get("solid_fill_color_hex")
            if isinstance(live.get("solid_fill_color_hex"), str)
            else (style_rec.get("fill_color") if isinstance(style_rec.get("fill_color"), str) else live_color)
        )
        border_color = (
            live.get("solid_border_color_hex")
            if isinstance(live.get("solid_border_color_hex"), str)
            else (style_rec.get("border_color") if isinstance(style_rec.get("border_color"), str) else None)
        )
        raw_bw = live.get("theme_pattern_border_width_pt")
        if raw_bw is None:
            raw_bw = style_rec.get("border_width_pt")
        if isinstance(raw_bw, (int, float)) and not isinstance(raw_bw, bool) and math.isfinite(float(raw_bw)) and float(raw_bw) > 0.0:
            border_width_pt = round(float(raw_bw), 2)
    else:
        fill_color = style_rec.get("fill_color") if isinstance(style_rec.get("fill_color"), str) else None
        border_color = style_rec.get("border_color") if isinstance(style_rec.get("border_color"), str) else None
        raw_bw = style_rec.get("border_width_pt")
        if isinstance(raw_bw, (int, float)) and not isinstance(raw_bw, bool) and math.isfinite(float(raw_bw)) and float(raw_bw) > 0.0:
            border_width_pt = round(float(raw_bw), 2)

    if kind == "scatter":
        primary_color = symbol_color
    elif kind == "pattern":
        primary_color = fill_color
    elif has_line:
        primary_color = line_color
    else:
        primary_color = style_rec.get("primary_color")

    return {
        "line_color": line_color,
        "line_width_pt": line_w,
        "line_width_raw_units": (round(float(line_w) * 500.0, 3) if line_w is not None else None),
        "line_style_code": line_style_code,
        "line_style": line_style,
        "symbol_color": symbol_color,
        "symbol_size_pt": symbol_size_pt,
        "symbol_interior": symbol_interior,
        "symbol_shape": symbol_shape,
        "fill_color": fill_color,
        "border_color": border_color,
        "border_width_pt": border_width_pt,
        "primary_color": primary_color,
    }


def _edit_layer_scale_k(op: Any, lay_snap: Dict[str, Any], pw_in: float, ph_in: float) -> Tuple[Optional[int], Optional[float]]:
    lf_fixed = oc.lt_float_safe(op, "layer.fixed")
    layer_fixed = int(round(lf_fixed)) if (lf_fixed is not None and math.isfinite(lf_fixed)) else None
    lf_fac = oc.lt_float_safe(op, "layer.factor")
    factor_f = float(lf_fac) if (lf_fac is not None and math.isfinite(lf_fac) and lf_fac > 0.0) else 1.0
    rect_in = lay_snap.get("rect_in")
    scale_k: Optional[float] = None
    if layer_fixed == 1:
        scale_k = round(factor_f, 4)
    elif (
        layer_fixed == 0
        and isinstance(rect_in, (list, tuple))
        and len(rect_in) == 4
        and pw_in > 0.0
        and ph_in > 0.0
    ):
        scale_k = round(
            ot.compute_origin_layer_scale(float(rect_in[2]), float(rect_in[3]), float(pw_in), float(ph_in)) * factor_f,
            4,
        )
    return layer_fixed, scale_k


def _edit_grobj_fsize_pt(op: Any, go: Any, obj_name: str) -> Optional[float]:
    try:
        th = go.Theme
    except Exception:
        th = None
    fnt_node = _edit_theme_child(th, "Font") if th is not None else None
    th_fsize = _edit_theme_node_double(fnt_node, "Size")
    lt_fsize = oc.lt_float_safe(op, f"{obj_name}.fsize")
    lt_ok = lt_fsize is not None and math.isfinite(lt_fsize) and lt_fsize > 0.0
    th_ok = th_fsize is not None and math.isfinite(th_fsize) and th_fsize > 0.0
    if lt_ok and th_ok:
        return round(float(lt_fsize), 2) if abs(float(lt_fsize) - float(th_fsize)) <= 0.05 else None
    if lt_ok:
        return round(float(lt_fsize), 2)
    if th_ok:
        return round(float(th_fsize), 2)
    return None


def _edit_grobj_rotate_deg(op: Any, go: Any, obj_name: str) -> Optional[int]:
    try:
        th = go.Theme
    except Exception:
        th = None
    th_angle = _edit_theme_node_int(th, "Angle") if th is not None else None
    lt_rot = oc.lt_float_safe(op, f"{obj_name}.rotate")
    if lt_rot is not None and math.isfinite(lt_rot):
        return int(round(lt_rot))
    return th_angle


def _edit_grobj_show_flag(op: Any, go: Any, obj_name: str) -> bool:
    sh_lt = oc.lt_float_safe(op, f"{obj_name}.show")
    if sh_lt is not None and math.isfinite(sh_lt):
        return bool(int(round(sh_lt)) != 0)
    try:
        return bool(int(getattr(go, "Show", 0)) != 0)
    except Exception:
        return False


def _edit_legend_live_state(
    op: Any,
    gp: Any,
    gl: Any,
    l_idx: int,
    lay_num: int,
    lay_snap: Dict[str, Any],
    *,
    pw_in: float,
    ph_in: float,
) -> Dict[str, Any]:
    """Capture live Legend state inside an open Origin session using only safe known Theme keys + LabTalk reads."""
    import origin_builder as ob

    ob.activate_layer(op, gp, lay_num)
    st: Dict[str, Any] = {
        "present": False,
        "legend_count": 0,
        "legend_names": [],
        "extra_swatch_names": [],
        "show": False,
        "raw_text": "",
        "plain_text": "",
        "has_live_swatch": False,
        "box_frame": False,
        "font_size_pt": None,
        "effective_physical_pt": None,
        "layer_fixed": None,
        "layer_scale_k": None,
        "attach": None,
        "dim_units": None,
        "h_align": None,
        "v_align": None,
        "rotate_deg": None,
        "anchor_page_pct": None,
        "lt_bbox_pct": None,
        "size_page_pct": None,
    }
    legend_objs: List[Tuple[str, Any]] = []
    extra_swatch_names: List[str] = []
    primary_go: Any = None
    try:
        g_objs = list(gl.obj.GraphObjects)
    except Exception:
        g_objs = []
    for go in g_objs:
        nm = str(getattr(go, "Name", "") or "").strip()
        if not nm or nm.startswith("_"):
            continue
        nm_low = nm.lower()
        if nm_low == "legend" or re.fullmatch(r"legend\d+", nm_low):
            legend_objs.append((nm, go))
            if nm_low == "legend" and primary_go is None:
                primary_go = go
            continue
        if nm.upper() in ("XB", "YL", "YR", "XT", "ZF", "ZB", "SPECTRUM1", "COLORSCALE"):
            continue
        try:
            txt_g = str(getattr(go, "Text", "") or "")
        except Exception:
            txt_g = ""
        if "\\l(" in txt_g:
            sh_g = oc.lt_float_safe(op, f"{nm}.show")
            is_vis = bool(int(round(sh_g)) != 0) if (sh_g is not None and math.isfinite(sh_g)) else bool(getattr(go, "Show", 1))
            if is_vis:
                extra_swatch_names.append(nm)

    st["legend_names"] = [nm for nm, _ in legend_objs]
    st["extra_swatch_names"] = extra_swatch_names
    st["legend_count"] = len(legend_objs) + len(extra_swatch_names)
    if primary_go is None:
        return st

    st["present"] = True
    try:
        raw_text = str(getattr(primary_go, "Text", "") or "")
    except Exception:
        raw_text = ""
    st["raw_text"] = raw_text
    st["plain_text"] = ot.strip_origin_rich_text(raw_text).strip()
    st["has_live_swatch"] = bool("\\l(" in raw_text)
    st["show"] = _edit_grobj_show_flag(op, primary_go, "Legend")

    bg_v = oc.lt_float_safe(op, "Legend.background")
    bx_v = oc.lt_float_safe(op, "Legend.box")
    bg_i = int(round(bg_v)) if (bg_v is not None and math.isfinite(bg_v)) else 0
    bx_i = int(round(bx_v)) if (bx_v is not None and math.isfinite(bx_v)) else 0
    st["box_frame"] = bool(bg_i in (1, 2, 3, 4) or bx_i != 0)

    try:
        th = primary_go.Theme
    except Exception:
        th = None
    aln_node = _edit_theme_child(th, "Alignment") if th is not None else None
    dim_node = _edit_theme_child(th, "Dimension") if th is not None else None

    st["font_size_pt"] = _edit_grobj_fsize_pt(op, primary_go, "Legend")
    st["h_align"] = _edit_theme_node_int(aln_node, "Horizontal")
    st["v_align"] = _edit_theme_node_int(aln_node, "Vertical")
    st["dim_units"] = _edit_theme_node_int(dim_node, "Units")
    st["rotate_deg"] = _edit_grobj_rotate_deg(op, primary_go, "Legend")

    att_lt = oc.lt_float_safe(op, "Legend.attach")
    if att_lt is not None and math.isfinite(att_lt):
        st["attach"] = int(round(att_lt))

    layer_fixed, layer_scale_k = _edit_layer_scale_k(op, lay_snap, pw_in, ph_in)
    st["layer_fixed"] = layer_fixed
    st["layer_scale_k"] = layer_scale_k
    if st["font_size_pt"] is not None and st["layer_scale_k"] is not None:
        st["effective_physical_pt"] = round(float(st["font_size_pt"]) * float(st["layer_scale_k"]), 2)

    pw_lt = oc.lt_float_safe(op, "page.width")
    ph_lt = oc.lt_float_safe(op, "page.height")
    lf = oc.lt_float_safe(op, "Legend.left")
    tp = oc.lt_float_safe(op, "Legend.top")
    wd = oc.lt_float_safe(op, "Legend.width")
    ht = oc.lt_float_safe(op, "Legend.height")
    if (
        all(v is not None and math.isfinite(v) for v in (pw_lt, ph_lt, lf, tp, wd, ht))
        and float(pw_lt) > 0.0
        and float(ph_lt) > 0.0
        and float(wd) > 0.0
        and float(ht) > 0.0
    ):
        lx0 = round(float(lf) / float(pw_lt) * 100.0, 3)
        ly0 = round(float(tp) / float(ph_lt) * 100.0, 3)
        lw_pct = round(float(wd) / float(pw_lt) * 100.0, 3)
        lh_pct = round(float(ht) / float(ph_lt) * 100.0, 3)
        st["lt_bbox_pct"] = [lx0, ly0, round(lx0 + lw_pct, 3), round(ly0 + lh_pct, 3)]
        st["size_page_pct"] = [lw_pct, lh_pct]

    anch = oc.query_grobj_page_pct(op, gp.name, l_idx, "Legend")
    if anch is not None and all(math.isfinite(v) for v in anch):
        st["anchor_page_pct"] = [round(float(anch[0]), 2), round(float(anch[1]), 2)]
    elif st["lt_bbox_pct"] is not None:
        st["anchor_page_pct"] = [round(float(st["lt_bbox_pct"][0]), 2), round(float(st["lt_bbox_pct"][1]), 2)]
    return st


def _edit_axis_live_state(
    op: Any,
    gp: Any,
    gl: Any,
    lay_num: int,
    lay_snap: Dict[str, Any],
    *,
    pw_in: float,
    ph_in: float,
) -> Dict[str, Any]:
    """Capture live axis link status and XB/YL title state using safe Theme keys + LabTalk reads."""
    import origin_builder as ob

    ob.activate_layer(op, gp, lay_num)
    ll_lt = oc.lt_float_safe(op, "layer.link")
    xl_lt = oc.lt_float_safe(op, "layer.x.link")
    yl_lt = oc.lt_float_safe(op, "layer.y.link")
    layer_fixed, layer_scale_k = _edit_layer_scale_k(op, lay_snap, pw_in, ph_in)
    by_name: Dict[str, Any] = {}
    try:
        g_objs = list(gl.obj.GraphObjects)
    except Exception:
        g_objs = []
    for go in g_objs:
        nm = str(getattr(go, "Name", "") or "").strip()
        if nm in ("XB", "YL", "XT", "YR") and nm not in by_name:
            by_name[nm] = go
    titles: Dict[str, Dict[str, Any]] = {}
    for axis_name, cand_names in _EDIT_AXIS_TITLE_CANDIDATES.items():
        gnm = cand_names[0]
        go = None
        for cname in cand_names:
            cobj = by_name.get(cname)
            if cobj is not None:
                if go is None:
                    go = cobj
                    gnm = cname
                if _edit_grobj_show_flag(op, cobj, cname):
                    go = cobj
                    gnm = cname
                    break
        if go is None:
            titles[axis_name] = {
                "name": gnm,
                "present": False,
                "show": False,
                "raw_text": "",
                "plain_text": "",
                "font_size_pt": None,
                "effective_physical_pt": None,
                "rotate_deg": None,
                "attach": None,
                "lt_bbox_pct": None,
            }
            continue
        try:
            raw_text = str(getattr(go, "Text", "") or "")
        except Exception:
            raw_text = ""
        plain_text = ot.strip_origin_rich_text(raw_text).strip()
        fsize = _edit_grobj_fsize_pt(op, go, gnm)
        rot = _edit_grobj_rotate_deg(op, go, gnm)
        att_lt = oc.lt_float_safe(op, f"{gnm}.attach")
        attach = int(round(att_lt)) if (att_lt is not None and math.isfinite(att_lt)) else None
        lt_bb: Optional[List[float]] = None
        if attach == 1:
            pw_lt = oc.lt_float_safe(op, "page.width")
            ph_lt = oc.lt_float_safe(op, "page.height")
            lf = oc.lt_float_safe(op, f"{gnm}.left")
            tp = oc.lt_float_safe(op, f"{gnm}.top")
            wd = oc.lt_float_safe(op, f"{gnm}.width")
            ht = oc.lt_float_safe(op, f"{gnm}.height")
            if (
                all(v is not None and math.isfinite(v) for v in (pw_lt, ph_lt, lf, tp, wd, ht))
                and float(pw_lt) > 0.0
                and float(ph_lt) > 0.0
                and float(wd) > 0.0
                and float(ht) > 0.0
            ):
                bb = [
                    round(float(lf) / float(pw_lt) * 100.0, 3),
                    round(float(tp) / float(ph_lt) * 100.0, 3),
                    round((float(lf) + float(wd)) / float(pw_lt) * 100.0, 3),
                    round((float(tp) + float(ht)) / float(ph_lt) * 100.0, 3),
                ]
                if all(-5.0 <= v <= 105.0 for v in bb):
                    lt_bb = bb
        eff_pt = (
            round(float(fsize) * float(layer_scale_k), 2)
            if (fsize is not None and layer_scale_k is not None)
            else None
        )
        titles[axis_name] = {
            "name": gnm,
            "present": True,
            "show": _edit_grobj_show_flag(op, go, gnm),
            "raw_text": raw_text,
            "plain_text": plain_text,
            "font_size_pt": fsize,
            "effective_physical_pt": eff_pt,
            "rotate_deg": rot,
            "attach": attach,
            "lt_bbox_pct": lt_bb,
        }
    return {
        "layer_link": (int(round(ll_lt)) if (ll_lt is not None and math.isfinite(ll_lt)) else None),
        "x_link": (int(round(xl_lt)) if (xl_lt is not None and math.isfinite(xl_lt)) else None),
        "y_link": (int(round(yl_lt)) if (yl_lt is not None and math.isfinite(yl_lt)) else None),
        "layer_fixed": layer_fixed,
        "layer_scale_k": layer_scale_k,
        "titles": titles,
    }


def _edit_layer_has_zero_data_plots(ly: Dict[str, Any]) -> bool:
    """Return True only when a layer explicitly reports 0 data plots (e.g. a decorative top/right frame border layer)."""
    pc = ly.get("plot_count")
    if isinstance(pc, bool) or not isinstance(pc, int) or pc != 0:
        return False
    if ly.get("plots_binding") or ly.get("plots"):
        return False
    return True


def _edit_annotate_page_axis_links(layers_out: List[Dict[str, Any]]) -> None:
    """
    Compute bidirectional axis-link membership across all layers of one graph page.
    True multi-data linked axes remain bidirectionally blocked (`ERR_AXIS_LINKED`).
    When a data layer's ONLY linked sibling on an axis is a 0-plot decorative frame border
    layer straight-linked 1:1 (`x_link == 1` / `y_link == 1`), keep the decorative layer
    marked linked while allowing the owning single data layer to edit its limits cleanly.
    """
    linked_x: set[int] = set()
    linked_y: set[int] = set()
    unknown_x: set[int] = set()
    unknown_y: set[int] = set()
    dec_x_by_src: Dict[int, List[int]] = {}
    dec_y_by_src: Dict[int, List[int]] = {}
    any_err = False
    multi = len(layers_out) > 1
    by_lnum: Dict[int, Dict[str, Any]] = {int(ly.get("layer_num") or 0): ly for ly in layers_out}

    for ly in layers_out:
        lnum = int(ly.get("layer_num") or 0)
        al = ly.get("axis_live") if isinstance(ly.get("axis_live"), dict) else {}
        if al.get("capture_error"):
            any_err = True
            continue
        src_l = al.get("layer_link")
        if multi and src_l is None:
            any_err = True
        if isinstance(src_l, int) and src_l >= 1:
            x_lk = al.get("x_link")
            y_lk = al.get("y_link")
            src_ly = by_lnum.get(src_l)
            src_has_plots = bool(
                isinstance(src_ly, dict)
                and isinstance(src_ly.get("plot_count"), int)
                and not isinstance(src_ly.get("plot_count"), bool)
                and int(src_ly["plot_count"]) > 0
            )
            is_dec_border = (
                lnum != src_l
                and _edit_layer_has_zero_data_plots(ly)
                and src_has_plots
                and not bool(ly.get("is_typography_overlay"))
            )
            if x_lk is None:
                unknown_x.add(lnum)
                unknown_x.add(src_l)
            elif x_lk != 0:
                linked_x.add(lnum)
                if is_dec_border and x_lk == 1:
                    dec_x_by_src.setdefault(src_l, []).append(lnum)
                else:
                    linked_x.add(src_l)
            if y_lk is None:
                unknown_y.add(lnum)
                unknown_y.add(src_l)
            elif y_lk != 0:
                linked_y.add(lnum)
                if is_dec_border and y_lk == 1:
                    dec_y_by_src.setdefault(src_l, []).append(lnum)
                else:
                    linked_y.add(src_l)
    for ly in layers_out:
        lnum = int(ly.get("layer_num") or 0)
        al = ly.get("axis_live")
        if isinstance(al, dict):
            al["x_linked"] = lnum in linked_x
            al["y_linked"] = lnum in linked_y
            al["x_linked_unknown"] = bool((any_err and multi) or lnum in unknown_x)
            al["y_linked_unknown"] = bool((any_err and multi) or lnum in unknown_y)
            al["x_decorative_linked_layers"] = sorted(set(dec_x_by_src.get(lnum) or ()))
            al["y_decorative_linked_layers"] = sorted(set(dec_y_by_src.get(lnum) or ()))


def _edit_find_graph(op: Any, short_name: str, pe_folder: str = "") -> Any:
    gp = None
    try:
        gp = op.find_graph(short_name)
    except Exception:
        gp = None
    if gp is not None:
        return gp
    if pe_folder:
        try:
            oc.set_lt_str_safe(op, "__so_edg$", pe_folder)
            op.lt_exec('pe_cd "%(__so_edg$)";')
            gp = op.find_graph(short_name)
        except Exception:
            gp = None
        finally:
            try:
                op.lt_exec("pe_cd /; del -vs __so_edg$;")
            except Exception:
                pass
    return gp


def _edit_capture_project_state(op: Any, work_dir: str | Path, revision: str) -> Dict[str, Any]:
    """Capture raw project inventory inside an open Origin session (read-only: snapshots + style reads only)."""
    import origin_builder as ob

    snap = ob.snapshot_origin_project(op)
    graphs_snap = snap.get("graphs") or {}
    workbooks_snap = snap.get("workbooks") or {}
    data_digests: Dict[str, Dict[str, Any]] = {}
    for wb in op.pages("w"):
        bname = str(getattr(wb, "name", "") or "")
        for wks in wb:
            sname = str(getattr(wks, "name", "") or "")
            sh_rec = ((workbooks_snap.get(bname) or {}).get("sheets") or {}).get(sname) or {}
            col_digests: Dict[str, Any] = {}
            for ci, col in enumerate(sh_rec.get("columns") or []):
                sn = str(col.get("short_name") or f"C{ci + 1}")
                if bool(col.get("bounds_error")):
                    raise RuntimeError(
                        f"ERR_CAPTURE_INCOMPLETE: Failed to read row bounds for worksheet column '{bname}!{sname}!{sn}'."
                    )
                try:
                    raw_vals = list(wks.to_list(ci))
                except Exception as exc:
                    raise RuntimeError(
                        f"ERR_CAPTURE_INCOMPLETE: Failed to read worksheet column '{bname}!{sname}!{sn}': {exc}"
                    ) from exc
                row_n = int(col.get("row_count") or 0)
                tokens_all = [_edit_value_token(v) for v in raw_vals]
                while tokens_all and tokens_all[-1] is None:
                    tokens_all.pop()
                if row_n > 0:
                    vals_tok = tokens_all if len(tokens_all) > row_n else [_edit_value_token(v) for v in raw_vals[:row_n]]
                else:
                    vals_tok = tokens_all
                col_digests[sn] = {
                    "short_name": sn,
                    "long_name": str(col.get("long_name") or ""),
                    "units": str(col.get("units") or ""),
                    "designation": str(col.get("designation") or ""),
                    "formula": str(col.get("formula") or ""),
                    "has_cell_formula": bool(col.get("has_cell_formula")),
                    "locked_by_op": bool(col.get("locked_by_op")),
                    "connector_locked": bool(col.get("connector_locked")),
                    "row_count": max(row_n, len(vals_tok)),
                    "data_sha256": _edit_sha(vals_tok),
                }
            data_digests[f"{bname}::{sname}"] = col_digests

    bfs_pages: List[Dict[str, Any]] = []
    try:
        bfs_pages = ob.list_project_pages_bfs(op, work_dir)
    except Exception:
        bfs_pages = []
    bfs_graphs = [p for p in bfs_pages if int(p.get("oc_type") or 0) == 3]
    names: List[Tuple[str, str]] = []
    if bfs_graphs:
        for bp in bfs_graphs:
            names.append((str(bp.get("name") or ""), str(bp.get("pe_folder") or "/")))
    else:
        for n in sorted(graphs_snap):
            names.append((str(n), str((graphs_snap.get(n) or {}).get("folder") or "/")))

    graphs_out: List[Dict[str, Any]] = []
    for gi, (gn, g_fld) in enumerate(names):
        gp = _edit_find_graph(op, gn, g_fld if bfs_graphs else "")
        if gp is None:
            raise RuntimeError(
                f"ERR_CAPTURE_INCOMPLETE: Graph page '{gn}' (folder '{g_fld}') could not be located during capture."
            )
        g_snap = graphs_snap.get(gn)
        if not isinstance(g_snap, dict):
            g_snap = pio.snapshot_graph_bindings(op, gp)
        lname_val = str(g_snap.get("long_name") or "")
        if not lname_val:
            try:
                lname_val = str(getattr(gp, "lname", "") or "")
            except Exception:
                lname_val = ""
        pw_in = float(g_snap.get("page_width_in") or 8.0)
        ph_in = float(g_snap.get("page_height_in") or 6.0)
        layers_out: List[Dict[str, Any]] = []
        for l_idx, lay_snap in enumerate(g_snap.get("layers") or []):
            lay_num = int(lay_snap.get("layer_num", l_idx + 1))
            try:
                plots_style = pio._read_layer_plots_style(op, gp, gp[l_idx], lay_num)
            except Exception as exc:
                raise RuntimeError(
                    f"ERR_CAPTURE_INCOMPLETE: Failed to read plot styles on '{gn}' layer {lay_num}: {exc}"
                ) from exc
            try:
                dp_list = gp[l_idx].plot_list()
            except Exception as exc:
                raise RuntimeError(
                    f"ERR_CAPTURE_INCOMPLETE: Failed to enumerate plots on '{gn}' layer {lay_num}: {exc}"
                ) from exc
            plots_live: List[Dict[str, Any]] = []
            for p_i, dp in enumerate(dp_list):
                st = _edit_plot_live_state(dp)
                st["plot_num"] = p_i + 1
                plots_live.append(st)
            try:
                legend_live = _edit_legend_live_state(
                    op, gp, gp[l_idx], l_idx, lay_num, lay_snap, pw_in=pw_in, ph_in=ph_in
                )
            except Exception as exc:
                legend_live = {
                    "present": False,
                    "legend_count": 0,
                    "legend_names": [],
                    "extra_swatch_names": [],
                    "capture_error": str(exc),
                }
            try:
                axis_live = _edit_axis_live_state(
                    op, gp, gp[l_idx], lay_num, lay_snap, pw_in=pw_in, ph_in=ph_in
                )
            except Exception as exc:
                axis_live = {"capture_error": str(exc), "titles": {}}
            layers_out.append(
                {
                    "layer_num": lay_num,
                    "is_2d_cartesian": bool(lay_snap.get("is_2d_cartesian")),
                    "is_typography_overlay": bool(lay_snap.get("is_typography_overlay")),
                    "plot_count": int(lay_snap.get("plot_count") or len(lay_snap.get("plots") or [])),
                    "rect_page_pct": lay_snap.get("rect_page_pct"),
                    "rect_in": lay_snap.get("rect_in"),
                    "axis_titles": lay_snap.get("axis_titles") or {},
                    "legend": lay_snap.get("legend"),
                    "legend_live": legend_live,
                    "axis_live": axis_live,
                    "visual_objects": lay_snap.get("visual_objects") or [],
                    "axes": lay_snap.get("axes") or {},
                    "xlim": lay_snap.get("xlim") or [],
                    "ylim": lay_snap.get("ylim") or [],
                    "x_scale": lay_snap.get("x_scale") or "linear",
                    "y_scale": lay_snap.get("y_scale") or "linear",
                    "x_invert": bool(lay_snap.get("x_invert")),
                    "y_invert": bool(lay_snap.get("y_invert")),
                    "plots_binding": lay_snap.get("plots") or [],
                    "plots_style": plots_style,
                    "plots_live": plots_live,
                }
            )
        _edit_annotate_page_axis_links(layers_out)
        graphs_out.append(
            {
                "page_index": gi + 1,
                "short_name": gn,
                "long_name": lname_val,
                "pe_folder": str(g_snap.get("folder") or g_fld or "/"),
                "width_in": g_snap.get("page_width_in"),
                "height_in": g_snap.get("page_height_in"),
                "layers": layers_out,
            }
        )
    return {
        "revision": revision,
        "workbooks": workbooks_snap,
        "operations": snap.get("operations") or [],
        "graph_snaps": graphs_snap,
        "data_digests": data_digests,
        "graphs": graphs_out,
    }


def _edit_plot_gates(
    plot_out: Dict[str, Any],
    *,
    layer_is_2d: bool,
    layer_is_overlay: bool,
) -> List[Dict[str, str]]:
    reasons: List[Dict[str, str]] = []
    if not layer_is_2d or layer_is_overlay:
        reasons.append(
            {
                "code": "ERR_LAYER_NOT_2D_CARTESIAN",
                "detail": "Layer is not a 2D Cartesian data layer (3D/ternary/polar/overlay layers are not editable).",
            }
        )
    kind = str(plot_out.get("kind") or "unknown")
    has_line = kind in ("line", "line_symbol")
    has_symbol = kind in ("scatter", "line_symbol")
    has_pattern = kind == "pattern"
    if kind == "unknown":
        reasons.append({"code": "ERR_PLOT_KIND_UNKNOWN", "detail": "Curve type could not be read from the plot theme."})
    elif kind not in _EDIT_EDITABLE_KINDS:
        reasons.append(
            {
                "code": "ERR_PLOT_KIND_UNSUPPORTED",
                "detail": f"Only plain 2D line, scatter, line_symbol, or solid-fill pattern (bar) plots are editable; this plot is '{kind}'.",
            }
        )
    if bool(plot_out.get("is_error_bar")):
        reasons.append({"code": "ERR_PLOT_ERROR_BAR", "detail": "Error-bar plot objects are not editable."})
    req_keys: List[str] = ["group_state", "colorinc", "colormap"]
    if has_line:
        req_keys.extend(["line_color", "line_width_pt", "line_style_code"])
    if has_symbol:
        req_keys.extend(
            [
                "symbol_color",
                "symbol_size_pt",
                "theme_symbol_fill_color_int",
                "theme_symbol_type",
                "theme_symbol_size_unit",
            ]
        )
    if has_pattern:
        req_keys.extend(["fill_color", "border_color", "border_width_pt"])
    unknown = [k for k in req_keys if plot_out.get(k) is None]
    if unknown:
        reasons.append(
            {
                "code": "ERR_PLOT_READBACK_UNKNOWN",
                "detail": f"Unreadable style/state properties: {', '.join(unknown)}; modification disabled for safety.",
            }
        )
    group_state = plot_out.get("group_state")
    if isinstance(group_state, int) and group_state != 0:
        reasons.append(
            {
                "code": "ERR_PLOT_GROUPED",
                "detail": f"Plot is part of a plot group (group_state={group_state}); grouped properties are linked.",
            }
        )
    colorinc = plot_out.get("colorinc")
    if isinstance(colorinc, int) and colorinc != 0:
        reasons.append(
            {
                "code": "ERR_PLOT_COLOR_INCREMENT",
                "detail": f"Plot uses color increment/point-wise coloring (colorinc={colorinc}).",
            }
        )
    cmap = plot_out.get("colormap")
    if isinstance(cmap, str) and cmap.strip() and cmap.strip().lower() != "classic":
        reasons.append(
            {
                "code": "ERR_PLOT_COLOR_MAPPED",
                "detail": f"Plot carries a non-default color list/map ('{cmap}').",
            }
        )
    if has_line:
        if plot_out.get("theme_line_connect") == 0:
            reasons.append(
                {
                    "code": "ERR_PLOT_LINE_DISABLED",
                    "detail": "Plot line connection is disabled (Line.Connect=0).",
                }
            )
        if plot_out.get("theme_line_color_int") is None:
            reasons.append(
                {
                    "code": "ERR_PLOT_COLOR_NOT_SOLID",
                    "detail": "Line color is not a direct solid RGB value (color-list or group driven).",
                }
            )
        elif isinstance(plot_out.get("line_color"), str) and plot_out.get("solid_color_hex"):
            try:
                if ot.normalize_hex(plot_out["line_color"]) != plot_out["solid_color_hex"]:
                    reasons.append(
                        {
                            "code": "ERR_PLOT_COLOR_MISMATCH",
                            "detail": (
                                f"Solid line color {plot_out['line_color']} disagrees with theme Line.Color "
                                f"{plot_out['solid_color_hex']}."
                            ),
                        }
                    )
            except Exception:
                reasons.append(
                    {
                        "code": "ERR_PLOT_COLOR_UNREADABLE",
                        "detail": "Line color could not be normalized for verification.",
                    }
                )
    if has_pattern:
        sh_mode = plot_out.get("theme_pattern_shading_mode")
        if sh_mode is None:
            sh_mode = plot_out.get("shading_mode")
        if isinstance(sh_mode, int) and sh_mode != 0:
            reasons.append(
                {
                    "code": "ERR_PLOT_GRADIENT_FILL",
                    "detail": f"Bar/pattern plot uses gradient fill (ShadingMode={sh_mode}); only solid-fill bars are editable.",
                }
            )
        if plot_out.get("theme_pattern_fill_color_int") is None and plot_out.get("solid_fill_color_hex") is None:
            reasons.append(
                {
                    "code": "ERR_PLOT_COLOR_NOT_SOLID",
                    "detail": "Bar fill color is not a direct solid RGB value.",
                }
            )
        if plot_out.get("theme_pattern_border_color_int") is None and plot_out.get("solid_border_color_hex") is None:
            reasons.append(
                {
                    "code": "ERR_PLOT_COLOR_NOT_SOLID",
                    "detail": "Bar border color is not a direct solid RGB value.",
                }
            )
    if has_symbol:
        if plot_out.get("solid_symbol_color_hex") is None:
            reasons.append(
                {
                    "code": "ERR_PLOT_COLOR_NOT_SOLID",
                    "detail": "Symbol color is not a direct solid RGB value (color-list, column-mapped, or group driven).",
                }
            )
        elif isinstance(plot_out.get("symbol_color"), str):
            try:
                if ot.normalize_hex(plot_out["symbol_color"]) != plot_out["solid_symbol_color_hex"]:
                    reasons.append(
                        {
                            "code": "ERR_PLOT_COLOR_MISMATCH",
                            "detail": (
                                f"Solid symbol color {plot_out['symbol_color']} disagrees with theme Symbol.EdgeColor "
                                f"{plot_out['solid_symbol_color_hex']}."
                            ),
                        }
                    )
            except Exception:
                reasons.append(
                    {
                        "code": "ERR_PLOT_COLOR_UNREADABLE",
                        "detail": "Symbol color could not be normalized for verification.",
                    }
                )
        sym_fill = plot_out.get("theme_symbol_fill_color_int")
        if sym_fill is not None and sym_fill != -9:
            reasons.append(
                {
                    "code": "ERR_PLOT_SYMBOL_CUSTOM_FILL",
                    "detail": (
                        f"Symbol uses an independent fill color (Symbol.FillColor={sym_fill}); "
                        "only single-color solid or open symbols (FillColor=Auto/-9) are editable."
                    ),
                }
            )
        sym_type = plot_out.get("theme_symbol_type")
        if sym_type is not None and sym_type != 0:
            reasons.append(
                {
                    "code": "ERR_PLOT_SYMBOL_UNSUPPORTED",
                    "detail": f"Symbol uses a non-standard/custom symbol type (Symbol.Type={sym_type}).",
                }
            )
        sym_unit = plot_out.get("theme_symbol_size_unit")
        if sym_unit is not None and sym_unit != 0:
            reasons.append(
                {
                    "code": "ERR_PLOT_SYMBOL_SIZE_DYNAMIC",
                    "detail": f"Symbol size is not in fixed pt units (Symbol.SizeUnit={sym_unit}).",
                }
            )
    if (
        not has_line
        and not has_symbol
        and not has_pattern
        and plot_out.get("theme_line_color_int") is None
        and plot_out.get("solid_symbol_color_hex") is None
    ):
        reasons.append(
            {
                "code": "ERR_PLOT_COLOR_NOT_SOLID",
                "detail": "Plot color is not a direct solid RGB value (color-list, group, or unknown theme driven).",
            }
        )
    if (
        str(plot_out.get("binding_status") or "") != "ok"
        or str(plot_out.get("data_kind") or "") != "worksheet"
        or bool(plot_out.get("broken"))
        or not plot_out.get("book")
        or not plot_out.get("y_col")
        or plot_out.get("fixed_row_window") is not None
    ):
        reasons.append(
            {
                "code": "ERR_PLOT_BINDING_UNKNOWN",
                "detail": "Curve binding is not a simple full-column worksheet binding to one Y column.",
            }
        )
    src = plot_out.get("source_column") or {}
    if (
        str(src.get("formula") or "").strip()
        or bool(src.get("has_cell_formula"))
        or bool(src.get("locked_by_op"))
        or bool(src.get("connector_locked"))
    ):
        reasons.append(
            {
                "code": "ERR_PLOT_SOURCE_FORMULA_OR_LOCKED",
                "detail": "Source Y column has a formula, cell formula, operation lock, or Data Connector lock.",
            }
        )
    return reasons


def _edit_legend_gates(
    leg_out: Dict[str, Any],
    *,
    layer_is_2d: bool,
    layer_is_overlay: bool,
    rect_page_pct: Any,
) -> List[Dict[str, str]]:
    reasons: List[Dict[str, str]] = []
    if leg_out.get("capture_error"):
        reasons.append(
            {
                "code": "ERR_LEGEND_READBACK_UNKNOWN",
                "detail": f"Failed to read live legend state: {leg_out['capture_error']}; modification disabled for safety.",
            }
        )
        return reasons
    if not layer_is_2d or layer_is_overlay:
        reasons.append(
            {
                "code": "ERR_LAYER_NOT_2D_CARTESIAN",
                "detail": "Layer is not a 2D Cartesian data layer (3D/ternary/polar/overlay legends are not editable).",
            }
        )
    leg_cnt = int(leg_out.get("legend_count") or 0)
    present = bool(leg_out.get("present"))
    if leg_cnt == 0 or not present:
        reasons.append(
            {
                "code": "ERR_LEGEND_NOT_FOUND",
                "detail": "Layer has no native Legend object to refine.",
            }
        )
        return reasons
    if leg_cnt > 1:
        extra = leg_out.get("extra_swatch_names") or []
        names = leg_out.get("legend_names") or []
        reasons.append(
            {
                "code": "ERR_LEGEND_MULTIPLE",
                "detail": f"Layer has multiple legend/swatch objects ({names + extra}); only single-legend layers are editable.",
            }
        )
    if not bool(leg_out.get("show")):
        reasons.append(
            {
                "code": "ERR_LEGEND_HIDDEN",
                "detail": "Legend is hidden (show=0); hidden legends cannot be edited.",
            }
        )
    raw_text = str(leg_out.get("raw_text") or "")
    plain_text = str(leg_out.get("plain_text") or "")
    if not raw_text.strip() or not plain_text.strip():
        reasons.append(
            {
                "code": "ERR_LEGEND_EMPTY",
                "detail": "Legend text is empty.",
            }
        )
    elif not bool(leg_out.get("has_live_swatch")):
        reasons.append(
            {
                "code": "ERR_LEGEND_NO_LIVE_SWATCH",
                "detail": "Legend has no live \\l(i) swatch binding; plain text boxes are not edited as legends.",
            }
        )
    if raw_text and _EDIT_LEGEND_INLINE_FONT_RE.search(raw_text):
        reasons.append(
            {
                "code": "ERR_LEGEND_INLINE_FONT_OVERRIDE",
                "detail": "Legend contains inline rich-text font/size escape (\\f:, \\p, or \\z); refusing to overwrite per-run sizing.",
            }
        )
    rot = leg_out.get("rotate_deg")
    if rot is not None and rot != 0:
        reasons.append(
            {
                "code": "ERR_LEGEND_ROTATED",
                "detail": f"Rotated legends (rotate_deg={rot}) are not editable.",
            }
        )
    h_al = leg_out.get("h_align")
    v_al = leg_out.get("v_align")
    if (h_al is not None and h_al != 0) or (v_al is not None and v_al != 0):
        reasons.append(
            {
                "code": "ERR_LEGEND_UNSUPPORTED_ALIGNMENT",
                "detail": f"Only left/top aligned legends (Horizontal=0, Vertical=0) are editable; got ({h_al}, {v_al}).",
            }
        )
    req_fields = (
        "font_size_pt",
        "anchor_page_pct",
        "lt_bbox_pct",
        "size_page_pct",
        "attach",
        "layer_fixed",
        "layer_scale_k",
        "rotate_deg",
        "h_align",
        "v_align",
    )
    missing = [k for k in req_fields if leg_out.get(k) is None]
    if not isinstance(rect_page_pct, (list, tuple)) or len(rect_page_pct) != 4:
        missing.append("rect_page_pct")
    if missing:
        reasons.append(
            {
                "code": "ERR_LEGEND_READBACK_UNKNOWN",
                "detail": f"Unreadable legend state/geometry fields: {', '.join(missing)}; modification disabled for safety.",
            }
        )
    return reasons


def _edit_legend_editable_properties(leg_out: Dict[str, Any], reasons: Sequence[Dict[str, str]]) -> List[str]:
    """
    Resolve editable legend properties from `_edit_legend_gates` reasons.
    - Standard left/top aligned legends (`h_align=0, v_align=0`, 0 reasons): all 3 properties.
    - Center-aligned top-anchored single-layer legends (`h_align=1, v_align=0`, only alignment gate):
      safely enable `position_preset` and `font_size_pt` while keeping `anchor_page_pct` rejected.
    """
    if not reasons:
        return list(_EDIT_LEGEND_PROPERTIES)
    codes = {str(r.get("code") or "") for r in reasons if isinstance(r, dict)}
    if (
        codes == {"ERR_LEGEND_UNSUPPORTED_ALIGNMENT"}
        and leg_out.get("h_align") == 1
        and leg_out.get("v_align") == 0
    ):
        return ["position_preset", "font_size_pt"]
    return []


def _edit_legend_disallowed_reason(target_ref: Dict[str, Any], prop: str) -> Tuple[str, str]:
    by_code = {
        str(r.get("code") or ""): str(r.get("detail") or "")
        for r in (target_ref.get("reject_reasons") or [])
        if isinstance(r, dict)
    }
    if prop == "anchor_page_pct" and "ERR_LEGEND_UNSUPPORTED_ALIGNMENT" in by_code:
        return "ERR_LEGEND_UNSUPPORTED_ALIGNMENT", by_code["ERR_LEGEND_UNSUPPORTED_ALIGNMENT"]
    for code, detail in by_code.items():
        if code:
            return code, detail
    return "ERR_PROPERTY_NOT_APPLICABLE", f"Property {prop!r} is not editable on {target_ref.get('ref')}."


def _edit_limit_val_close(
    v1: Any,
    v2: Any,
    *,
    span: float,
    rel_tol: float = _EDIT_AXIS_LIMIT_REL_TOL,
    zero_span_tol: float = _EDIT_AXIS_LIMIT_ZERO_SPAN_TOL,
    span_cap_tol: float = _EDIT_AXIS_LIMIT_SPAN_CAP_TOL,
) -> bool:
    if isinstance(v1, bool) or isinstance(v2, bool) or not isinstance(v1, (int, float)) or not isinstance(v2, (int, float)):
        return False
    f1, f2 = float(v1), float(v2)
    if not (math.isfinite(f1) and math.isfinite(f2)):
        return False
    if f1 == f2:
        return True
    rel_bound = rel_tol * max(abs(f1), abs(f2))
    has_span = math.isfinite(span) and span > 0.0
    eff_bound = min(rel_bound, span_cap_tol * span) if has_span else rel_bound
    if abs(f1 - f2) <= eff_bound:
        return True
    if has_span:
        if f1 == 0.0 or f2 == 0.0:
            return abs(f1 - f2) <= zero_span_tol * span
        if f1 * f2 < 0.0:
            return abs(f1 - f2) <= 1e-12 * span
    return False


def _edit_limits_close(
    a: Any,
    b: Any,
    *,
    rel_tol: float = _EDIT_AXIS_LIMIT_REL_TOL,
    zero_span_tol: float = _EDIT_AXIS_LIMIT_ZERO_SPAN_TOL,
    span_cap_tol: float = _EDIT_AXIS_LIMIT_SPAN_CAP_TOL,
) -> bool:
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)) or len(a) != 2 or len(b) != 2:
        return False
    for v in (*a, *b):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
            return False
    a0, a1 = float(a[0]), float(a[1])
    b0, b1 = float(b[0]), float(b[1])
    span = max(abs(a1 - a0), abs(b1 - b0))
    return (
        _edit_limit_val_close(
            a0,
            b0,
            span=span,
            rel_tol=rel_tol,
            zero_span_tol=zero_span_tol,
            span_cap_tol=span_cap_tol,
        )
        and _edit_limit_val_close(
            a1,
            b1,
            span=span,
            rel_tol=rel_tol,
            zero_span_tol=zero_span_tol,
            span_cap_tol=span_cap_tol,
        )
    )


def _edit_axis_opposite_synced(axes_map: Any, axis_name: str, primary_limits: Any) -> Optional[bool]:
    if not isinstance(axes_map, dict):
        return None
    opp = axes_map.get(f"{axis_name}2")
    if not isinstance(opp, dict) or opp.get("from") is None or opp.get("to") is None:
        return None
    if not isinstance(primary_limits, (list, tuple)) or len(primary_limits) != 2:
        return None
    return _edit_limits_close(primary_limits, [opp.get("from"), opp.get("to")])


def _edit_axis_gates(
    axis_obj: Dict[str, Any],
    *,
    layer_is_2d: bool,
    layer_is_overlay: bool,
    rect_page_pct: Any,
) -> Tuple[List[str], List[Dict[str, str]]]:
    reasons: List[Dict[str, str]] = []
    if not layer_is_2d or layer_is_overlay:
        reasons.append(
            {
                "code": "ERR_LAYER_NOT_2D_CARTESIAN",
                "detail": "Layer is not a 2D Cartesian data layer (3D/ternary/polar/overlay axes are not editable).",
            }
        )
        return [], reasons
    if axis_obj.get("capture_error"):
        reasons.append(
            {
                "code": "ERR_AXIS_READBACK_UNKNOWN",
                "detail": f"Failed to read live axis state: {axis_obj['capture_error']}; modification disabled for safety.",
            }
        )
        return [], reasons
    if not isinstance(rect_page_pct, (list, tuple)) or len(rect_page_pct) != 4:
        reasons.append(
            {
                "code": "ERR_AXIS_READBACK_UNKNOWN",
                "detail": "Unreadable layer rect_page_pct geometry; axis modification disabled for safety.",
            }
        )
        return [], reasons
    try:
        fl, ft, fw, fh = [float(v) for v in rect_page_pct]
        rect_ok = all(math.isfinite(v) for v in (fl, ft, fw, fh)) and fw > 0.0 and fh > 0.0
    except (TypeError, ValueError):
        rect_ok = False
    if not rect_ok:
        reasons.append(
            {
                "code": "ERR_AXIS_READBACK_UNKNOWN",
                "detail": f"Invalid layer rect_page_pct {rect_page_pct!r}; axis modification disabled for safety.",
            }
        )
        return [], reasons

    editable_props: List[str] = []
    axis_name = str(axis_obj.get("axis") or "")

    # 1. Limits gates
    lim_ok = True
    if bool(axis_obj.get("linked")) or bool(axis_obj.get("linked_unknown")):
        lim_ok = False
        reasons.append(
            {
                "code": "ERR_AXIS_LINKED",
                "detail": f"{axis_name.upper()} axis is linked across layers on this graph page; editing limits would silently desync or cascade.",
            }
        )
    scale = str(axis_obj.get("scale") or "").strip().lower()
    if scale not in _EDIT_AXIS_SUPPORTED_SCALES:
        lim_ok = False
        reasons.append(
            {
                "code": "ERR_AXIS_SCALE_UNSUPPORTED",
                "detail": f"Axis scale {axis_obj.get('scale')!r} is not supported (supported: {', '.join(_EDIT_AXIS_SUPPORTED_SCALES)}).",
            }
        )
    limits = axis_obj.get("limits")
    limits_valid = False
    if isinstance(limits, (list, tuple)) and len(limits) == 2:
        try:
            lo, hi = float(limits[0]), float(limits[1])
            limits_valid = (
                not isinstance(limits[0], bool)
                and not isinstance(limits[1], bool)
                and math.isfinite(lo)
                and math.isfinite(hi)
                and abs(hi - lo) > max(1e-300, 1e-12 * max(abs(lo), abs(hi)))
                and (scale != "log10" or (lo > 0.0 and hi > 0.0))
            )
        except (TypeError, ValueError):
            limits_valid = False
    if not limits_valid:
        lim_ok = False
        reasons.append(
            {
                "code": "ERR_AXIS_READBACK_UNKNOWN",
                "detail": f"Unreadable or degenerate {axis_name} axis limits {limits!r}.",
            }
        )
    if axis_obj.get("opposite_synced") is False:
        lim_ok = False
        reasons.append(
            {
                "code": "ERR_AXIS_OPPOSITE_INDEPENDENT",
                "detail": f"Opposite axis {axis_name}2 has an independent scale/range differing from {axis_name}; refusing partial axis limit edit.",
            }
        )
    if lim_ok:
        editable_props.append("limits")

    # 2. Axis title (XB / YL) gates
    title_ok = True
    if not bool(axis_obj.get("title_present")):
        title_ok = False
        reasons.append(
            {
                "code": "ERR_AXIS_TITLE_NOT_FOUND",
                "detail": f"Native axis title object '{axis_obj.get('title_name')}' was not found on this layer.",
            }
        )
    else:
        if not bool(axis_obj.get("title_show")):
            title_ok = False
            reasons.append(
                {
                    "code": "ERR_AXIS_TITLE_HIDDEN",
                    "detail": f"Axis title '{axis_obj.get('title_name')}' is hidden (show=0); hidden titles are not editable.",
                }
            )
        rot = axis_obj.get("title_rotate_deg")
        allowed_angles = (0,) if axis_name == "x" else (90, -90, 270)
        if rot is None or axis_obj.get("title_font_size_pt") is None or axis_obj.get("layer_scale_k") is None:
            title_ok = False
            reasons.append(
                {
                    "code": "ERR_AXIS_TITLE_READBACK_UNKNOWN",
                    "detail": f"Unreadable font size, rotation, or layer scale for axis title '{axis_obj.get('title_name')}'.",
                }
            )
        elif rot not in allowed_angles:
            title_ok = False
            reasons.append(
                {
                    "code": "ERR_AXIS_TITLE_UNSUPPORTED_ANGLE",
                    "detail": f"Axis title '{axis_obj.get('title_name')}' has unsupported rotation angle {rot} deg.",
                }
            )
        t_raw = str(axis_obj.get("title_raw_text") or "")
        if t_raw and _EDIT_LEGEND_INLINE_FONT_RE.search(t_raw):
            title_ok = False
            reasons.append(
                {
                    "code": "ERR_AXIS_TITLE_INLINE_FONT_OVERRIDE",
                    "detail": f"Axis title '{axis_obj.get('title_name')}' contains inline rich-text font/size escape (\\f:, \\p, or \\z).",
                }
            )
    if title_ok:
        editable_props.extend(_EDIT_AXIS_TITLE_PROPERTIES)
    return editable_props, reasons


def _edit_plot_editable_properties(kind: str, editable: bool, line_style: Optional[str]) -> List[str]:
    if not editable:
        return []
    return [p for p in _EDIT_KIND_PROPERTIES.get(kind, ()) if not (p == "line_style" and line_style is None)]


def _edit_legend_match_plot_swatch(
    legend_raw: str,
    layer_num: int,
    plot_num: int,
    *,
    require_layer_prefix: bool = False,
) -> Optional[str]:
    """Return the matched Origin legend swatch token (\\l(p) or \\l(L.p)) for a layer plot, if present."""
    if not legend_raw or int(plot_num) <= 0:
        return None
    p = int(plot_num)
    lnum = int(layer_num)
    if require_layer_prefix:
        if lnum <= 0:
            return None
        pat = rf"\\l\(\s*{lnum}\.{p}\s*(?:,[^)]*)?\)"
    else:
        layer_alt = f"|{lnum}\\.{p}" if lnum > 0 else ""
        pat = rf"\\l\(\s*(?:{p}{layer_alt})\s*(?:,[^)]*)?\)"
    m = re.search(pat, str(legend_raw))
    return m.group(0) if m else None


def _edit_legend_has_plot_swatch(
    legend_raw: str,
    layer_num: int,
    plot_num: int,
    *,
    require_layer_prefix: bool = False,
) -> bool:
    """Return True when legend_raw contains a live swatch token for the given layer/plot index."""
    return _edit_legend_match_plot_swatch(
        legend_raw,
        layer_num,
        plot_num,
        require_layer_prefix=require_layer_prefix,
    ) is not None


def _edit_build_inventory(revision: str, capture: Dict[str, Any], *, scope_token: str = "") -> Dict[str, Any]:
    """Normalize a raw capture into the revision inventory (pages/layers/plots + scoped refs + digests)."""
    wbs = capture.get("workbooks") or {}
    col_index: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for bname, wb_rec in wbs.items():
        for sname, sh_rec in ((wb_rec or {}).get("sheets") or {}).items():
            for col in (sh_rec or {}).get("columns") or []:
                col_index[(str(bname), str(sname), str(col.get("short_name") or ""))] = col
    ref_prefix = f"{scope_token}-{revision}" if scope_token else revision
    refs: Dict[str, Dict[str, Any]] = {}
    pages_out: List[Dict[str, Any]] = []
    for page in capture.get("graphs") or []:
        pidx = int(page.get("page_index") or 0)
        p_ref = f"{ref_prefix}-g{pidx}"
        page_short = str(page.get("short_name") or "")
        page_long = str(page.get("long_name") or "")
        layers_out: List[Dict[str, Any]] = []
        refs[p_ref] = {
            "kind": "page",
            "scope_token": scope_token,
            "revision": revision,
            "page_index": pidx,
            "short_name": page_short,
            "long_name": page_long,
        }
        for layer in page.get("layers") or []:
            lnum = int(layer.get("layer_num") or 0)
            bindings = layer.get("plots_binding") or []
            styles = layer.get("plots_style") or []
            lives = layer.get("plots_live") or []
            legend_raw_snap = layer.get("legend") if isinstance(layer.get("legend"), dict) else {}
            legend_live = layer.get("legend_live") if isinstance(layer.get("legend_live"), dict) else {}
            legend_raw = str(
                legend_live.get("raw_text")
                if legend_live.get("present")
                else (legend_raw_snap.get("raw_text") or "")
            )
            legend_plain = str(
                legend_live.get("plain_text")
                if legend_live.get("present")
                else (legend_raw_snap.get("plain_text") or "")
            )
            plots_out: List[Dict[str, Any]] = []
            n_plots = max(len(bindings), len(styles), len(lives))
            for i in range(n_plots):
                b = bindings[i] if i < len(bindings) and isinstance(bindings[i], dict) else {}
                s = styles[i] if i < len(styles) and isinstance(styles[i], dict) else {}
                lv = lives[i] if i < len(lives) and isinstance(lives[i], dict) else {}
                pnum = i + 1
                pref = f"{p_ref}-l{lnum}-p{pnum}"
                book = str(b.get("book") or "")
                sheet = str(b.get("sheet") or "")
                y_col = str(b.get("y_col") or "")
                x_col = str(b.get("x_col") or "")
                col_rec = col_index.get((book, sheet, y_col)) or {}
                src_prot = {
                    "book": book,
                    "sheet": sheet,
                    "y_col": y_col,
                    "formula": str(col_rec.get("formula") or ""),
                    "has_cell_formula": bool(col_rec.get("has_cell_formula")),
                    "locked_by_op": bool(col_rec.get("locked_by_op")),
                    "connector_locked": bool(col_rec.get("connector_locked")),
                }
                plot_kind = str(lv.get("kind") or "unknown")
                resolved = _edit_resolve_plot_props(plot_kind, s, lv)
                dataset_name = str(b.get("dataset_name") or b.get("name") or "")
                range_string = str(b.get("range_string") or "")
                binding_fp = _edit_compute_binding_fingerprint(
                    page_short=page_short,
                    layer_num=lnum,
                    plot_num=pnum,
                    range_string=range_string,
                    book=book,
                    sheet=sheet,
                    x_col=x_col,
                    y_col=y_col,
                    dataset_name=dataset_name,
                )
                plot_out: Dict[str, Any] = {
                    "plot_num": pnum,
                    "ref": pref,
                    "name": b.get("name"),
                    "dataset_name": dataset_name,
                    "kind": plot_kind,
                    "theme_nodes": lv.get("theme_nodes") or [],
                    "plot_type_code": b.get("plot_type_code"),
                    "plot_type_known": bool(b.get("plot_type_code")),
                    "range_string": range_string,
                    "range_with_rows": str(b.get("range_with_rows") or ""),
                    "binding_fingerprint": binding_fp,
                    "book": book,
                    "sheet": sheet,
                    "x_col": x_col,
                    "y_col": y_col,
                    "err_cols": b.get("err_cols") or [],
                    "fixed_row_window": b.get("fixed_row_window"),
                    "data_kind": b.get("data_kind"),
                    "binding_status": b.get("binding_status"),
                    "broken": bool(b.get("broken")),
                    "is_error_bar": bool(b.get("is_error_bar")),
                    "valid_point_count": b.get("valid_point_count"),
                    "x_data_bounds": b.get("x_data_bounds"),
                    "y_data_bounds": b.get("y_data_bounds"),
                    "line_color": resolved["line_color"],
                    "line_width_pt": resolved["line_width_pt"],
                    "line_width_raw_units": resolved["line_width_raw_units"],
                    "line_style": resolved["line_style"],
                    "x_long_name": str(col_index.get((book, sheet, x_col), {}).get("long_name") or ""),
                    "y_long_name": str(col_rec.get("long_name") or ""),
                    "primary_color": resolved["primary_color"],
                    "fill_color": resolved["fill_color"],
                    "border_color": resolved["border_color"],
                    "border_width_pt": resolved["border_width_pt"],
                    "shading_mode": lv.get("theme_pattern_shading_mode") if lv.get("theme_pattern_shading_mode") is not None else s.get("shading_mode"),
                    "line_style_code": resolved["line_style_code"],
                    "symbol_color": resolved["symbol_color"],
                    "symbol_code": s.get("symbol_code"),
                    "symbol_size_pt": resolved["symbol_size_pt"],
                    "symbol_interior": resolved["symbol_interior"],
                    "symbol_shape": resolved["symbol_shape"],
                    "group_state": lv.get("group_state"),
                    "colorinc": lv.get("colorinc"),
                    "colormap": lv.get("colormap"),
                    "theme_line_color_int": lv.get("theme_line_color_int"),
                    "theme_line_connect": lv.get("theme_line_connect"),
                    "solid_color_hex": lv.get("solid_color_hex"),
                    "theme_symbol_edge_color_int": lv.get("theme_symbol_edge_color_int"),
                    "theme_symbol_fill_color_int": lv.get("theme_symbol_fill_color_int"),
                    "theme_symbol_type": lv.get("theme_symbol_type"),
                    "theme_symbol_size_unit": lv.get("theme_symbol_size_unit"),
                    "solid_symbol_color_hex": lv.get("solid_symbol_color_hex"),
                    "theme_pattern_fill_color_int": lv.get("theme_pattern_fill_color_int"),
                    "theme_pattern_shading_mode": lv.get("theme_pattern_shading_mode"),
                    "theme_pattern_border_color_int": lv.get("theme_pattern_border_color_int"),
                    "theme_pattern_border_width_pt": lv.get("theme_pattern_border_width_pt"),
                    "solid_fill_color_hex": lv.get("solid_fill_color_hex"),
                    "solid_border_color_hex": lv.get("solid_border_color_hex"),
                    "legend_swatch": _edit_legend_has_plot_swatch(legend_raw, lnum, pnum),
                    "source_column": src_prot,
                }
                reasons = _edit_plot_gates(
                    plot_out,
                    layer_is_2d=bool(layer.get("is_2d_cartesian")),
                    layer_is_overlay=bool(layer.get("is_typography_overlay")),
                )
                if (
                    str(layer.get("x_scale") or "linear").strip().lower() != "linear"
                    or str(layer.get("y_scale") or "linear").strip().lower() != "linear"
                ):
                    reasons.append(
                        {
                            "code": "ERR_LAYER_AXIS_NONLINEAR",
                            "detail": "Logarithmic or custom axis scales are not editable in v1 (pixel localization assumes linear axes).",
                        }
                    )
                plot_out["editable"] = len(reasons) == 0
                plot_out["editable_properties"] = _edit_plot_editable_properties(
                    plot_kind, plot_out["editable"], plot_out["line_style"]
                )
                plot_out["reject_reasons"] = reasons
                plots_out.append(plot_out)
                refs[pref] = {
                    "kind": "plot",
                    "scope_token": scope_token,
                    "revision": revision,
                    "page_index": pidx,
                    "page_short_name": page_short,
                    "page_long_name": page_long,
                    "layer_num": lnum,
                    "plot_num": pnum,
                    "dataset_name": dataset_name,
                    "binding_fingerprint": binding_fp,
                    "range_string": range_string,
                    "curve_kind": plot_kind,
                    "line_color": resolved["line_color"],
                    "line_width_pt": resolved["line_width_pt"],
                    "line_style": resolved["line_style"],
                    "symbol_color": resolved["symbol_color"],
                    "symbol_size_pt": resolved["symbol_size_pt"],
                    "fill_color": resolved["fill_color"],
                    "border_color": resolved["border_color"],
                    "border_width_pt": resolved["border_width_pt"],
                    "editable": bool(plot_out["editable"]),
                    "editable_properties": plot_out["editable_properties"],
                    "reject_reasons": [r["code"] for r in reasons],
                }
            leg_ref = f"{p_ref}-l{lnum}-legend"
            lt_bbox_pct = legend_live.get("lt_bbox_pct") if legend_live else legend_raw_snap.get("lt_bbox_pct")
            rect_pct = layer.get("rect_page_pct")
            pos_preset = _edit_infer_legend_position_preset(rect_pct, lt_bbox_pct)
            leg_fp = _edit_compute_legend_fingerprint(
                page_short=page_short,
                layer_num=lnum,
                raw_text=legend_raw,
            )
            leg_merged: Dict[str, Any] = dict(legend_raw_snap)
            if legend_live:
                leg_merged.update(legend_live)
            else:
                leg_merged.setdefault("present", bool(legend_raw_snap.get("show")))
                leg_merged.setdefault("legend_count", 1 if leg_merged["present"] else 0)
                leg_merged.setdefault("legend_names", ["Legend"] if leg_merged["present"] else [])
                leg_merged.setdefault("extra_swatch_names", [])
            leg_merged["raw_text"] = legend_raw
            leg_merged["plain_text"] = legend_plain
            leg_merged["position_preset"] = pos_preset
            leg_merged["binding_fingerprint"] = leg_fp
            leg_reasons = _edit_legend_gates(
                leg_merged,
                layer_is_2d=bool(layer.get("is_2d_cartesian")),
                layer_is_overlay=bool(layer.get("is_typography_overlay")),
                rect_page_pct=rect_pct,
            )
            leg_props = _edit_legend_editable_properties(leg_merged, leg_reasons)
            leg_editable = len(leg_props) > 0
            leg_merged["ref"] = leg_ref
            leg_merged["editable"] = leg_editable
            leg_merged["editable_properties"] = leg_props
            leg_merged["reject_reasons"] = leg_reasons
            refs[leg_ref] = {
                "kind": "legend",
                "scope_token": scope_token,
                "revision": revision,
                "page_index": pidx,
                "page_short_name": page_short,
                "page_long_name": page_long,
                "layer_num": lnum,
                "binding_fingerprint": leg_fp,
                "raw_text": legend_raw,
                "plain_text": legend_plain,
                "show": bool(leg_merged.get("show")),
                "font_size_pt": leg_merged.get("font_size_pt"),
                "effective_physical_pt": leg_merged.get("effective_physical_pt"),
                "anchor_page_pct": leg_merged.get("anchor_page_pct"),
                "lt_bbox_pct": lt_bbox_pct,
                "size_page_pct": leg_merged.get("size_page_pct"),
                "position_preset": pos_preset,
                "editable": leg_editable,
                "editable_properties": leg_props,
                "reject_reasons": [r["code"] for r in leg_reasons],
            }
            axis_live = layer.get("axis_live") if isinstance(layer.get("axis_live"), dict) else {}
            axis_titles_snap = layer.get("axis_titles") if isinstance(layer.get("axis_titles"), dict) else {}
            axes_map = layer.get("axes") if isinstance(layer.get("axes"), dict) else {}
            axis_objects_out: Dict[str, Dict[str, Any]] = {}
            layer_is_2d = bool(layer.get("is_2d_cartesian"))
            layer_is_overlay = bool(layer.get("is_typography_overlay"))
            for ax_name in _EDIT_AXIS_NAMES:
                t_live = ((axis_live.get("titles") or {}).get(ax_name)) if isinstance(axis_live.get("titles"), dict) else {}
                if not isinstance(t_live, dict):
                    t_live = {}
                gnm = str(t_live.get("name") or "").strip()
                if not gnm:
                    for cname in _EDIT_AXIS_TITLE_CANDIDATES[ax_name]:
                        if isinstance(axis_titles_snap.get(cname), dict) and axis_titles_snap.get(cname):
                            gnm = cname
                            break
                if not gnm:
                    gnm = _EDIT_AXIS_TITLE_OBJ[ax_name]
                ax_ref = f"{p_ref}-l{lnum}-axis-{ax_name}"
                ax_scale = str(layer.get(f"{ax_name}_scale") or "linear").strip().lower()
                raw_lims = layer.get(f"{ax_name}lim") or []
                if (
                    isinstance(raw_lims, (list, tuple))
                    and len(raw_lims) == 2
                    and isinstance(raw_lims[0], (int, float))
                    and isinstance(raw_lims[1], (int, float))
                    and not isinstance(raw_lims[0], bool)
                    and not isinstance(raw_lims[1], bool)
                ):
                    ax_limits: Optional[List[float]] = [float(raw_lims[0]), float(raw_lims[1])]
                else:
                    ax_entry = axes_map.get(ax_name) if isinstance(axes_map.get(ax_name), dict) else {}
                    if ax_entry.get("from") is not None and ax_entry.get("to") is not None:
                        ax_limits = [float(ax_entry["from"]), float(ax_entry["to"])]
                    else:
                        ax_limits = None
                ax_invert = bool(layer.get(f"{ax_name}_invert"))
                if ax_limits is not None and ax_limits[0] > ax_limits[1]:
                    ax_invert = True
                opp_synced = _edit_axis_opposite_synced(axes_map, ax_name, ax_limits)
                t_snap = axis_titles_snap.get(gnm) if isinstance(axis_titles_snap.get(gnm), dict) else {}
                t_present = bool(t_live.get("present")) if "present" in t_live else bool(t_snap)
                t_show = bool(t_live.get("show")) if "show" in t_live else bool(t_snap.get("show"))
                t_raw = str(t_live.get("raw_text") if "raw_text" in t_live else (t_snap.get("raw_text") or ""))
                t_plain = str(t_live.get("plain_text") if "plain_text" in t_live else (t_snap.get("plain_text") or ""))
                t_fsize = t_live.get("font_size_pt") if "font_size_pt" in t_live else t_snap.get("fsize")
                scale_k_val = axis_live.get("layer_scale_k")
                t_eff_pt = t_live.get("effective_physical_pt")
                if t_eff_pt is None and t_fsize is not None and scale_k_val is not None:
                    t_eff_pt = round(float(t_fsize) * float(scale_k_val), 2)
                t_rot = t_live.get("rotate_deg") if "rotate_deg" in t_live else t_snap.get("angle")
                ax_linked = bool(axis_live.get(f"{ax_name}_linked"))
                ax_linked_unk = bool(axis_live.get(f"{ax_name}_linked_unknown"))
                ax_dec_links = list(axis_live.get(f"{ax_name}_decorative_linked_layers") or ())
                ax_fp = _edit_compute_axis_fingerprint(
                    page_short=page_short,
                    layer_num=lnum,
                    axis_name=ax_name,
                    scale=ax_scale,
                    title_name=gnm,
                )
                ax_obj: Dict[str, Any] = {
                    "ref": ax_ref,
                    "axis": ax_name,
                    "title_name": gnm,
                    "limits": ax_limits,
                    "scale": ax_scale,
                    "invert": ax_invert,
                    "opposite_synced": opp_synced,
                    "linked": ax_linked,
                    "linked_unknown": ax_linked_unk,
                    "decorative_linked_layers": ax_dec_links,
                    "layer_fixed": axis_live.get("layer_fixed"),
                    "layer_scale_k": scale_k_val,
                    "title_present": t_present,
                    "title_show": t_show,
                    "title_raw_text": t_raw,
                    "title_plain_text": t_plain,
                    "title_font_size_pt": t_fsize,
                    "title_effective_physical_pt": t_eff_pt,
                    "title_rotate_deg": t_rot,
                    "binding_fingerprint": ax_fp,
                }
                if axis_live.get("capture_error"):
                    ax_obj["capture_error"] = str(axis_live["capture_error"])
                ax_props, ax_reasons = _edit_axis_gates(
                    ax_obj,
                    layer_is_2d=layer_is_2d,
                    layer_is_overlay=layer_is_overlay,
                    rect_page_pct=rect_pct,
                )
                ax_editable = len(ax_props) > 0
                ax_obj["editable"] = ax_editable
                ax_obj["editable_properties"] = ax_props
                ax_obj["reject_reasons"] = ax_reasons
                axis_objects_out[ax_name] = ax_obj
                refs[ax_ref] = {
                    "kind": "axis",
                    "scope_token": scope_token,
                    "revision": revision,
                    "page_index": pidx,
                    "page_short_name": page_short,
                    "page_long_name": page_long,
                    "layer_num": lnum,
                    "axis": ax_name,
                    "title_name": gnm,
                    "binding_fingerprint": ax_fp,
                    "limits": ax_limits,
                    "scale": ax_scale,
                    "invert": ax_invert,
                    "opposite_synced": opp_synced,
                    "linked": ax_linked,
                    "layer_scale_k": scale_k_val,
                    "title_show": t_show,
                    "title_raw_text": t_raw,
                    "title_plain_text": t_plain,
                    "title_font_size_pt": t_fsize,
                    "title_effective_physical_pt": t_eff_pt,
                    "editable": ax_editable,
                    "editable_properties": ax_props,
                    "reject_reasons": [r["code"] for r in ax_reasons],
                }
            layers_out.append(
                {
                    "layer_num": lnum,
                    "is_2d_cartesian": bool(layer.get("is_2d_cartesian")),
                    "is_typography_overlay": bool(layer.get("is_typography_overlay")),
                    "plot_count": int(layer.get("plot_count") or n_plots),
                    "rect_page_pct": rect_pct,
                    "rect_in": layer.get("rect_in"),
                    "axis_titles": layer.get("axis_titles") or {},
                    "axis_objects": axis_objects_out,
                    "legend": leg_merged,
                    "visual_objects": layer.get("visual_objects") or [],
                    "axes": layer.get("axes") or {},
                    "xlim": layer.get("xlim") or [],
                    "ylim": layer.get("ylim") or [],
                    "x_scale": layer.get("x_scale") or "linear",
                    "y_scale": layer.get("y_scale") or "linear",
                    "x_invert": bool(layer.get("x_invert")),
                    "y_invert": bool(layer.get("y_invert")),
                    "plots": plots_out,
                }
            )
        pages_out.append(
            {
                "page_index": pidx,
                "ref": p_ref,
                "short_name": page_short,
                "long_name": page_long,
                "pe_folder": str(page.get("pe_folder") or "/"),
                "width_in": page.get("width_in"),
                "height_in": page.get("height_in"),
                "layer_count": len(layers_out),
                "layers": layers_out,
            }
        )
    inv: Dict[str, Any] = {
        "schema_version": EDIT_INVENTORY_SCHEMA,
        "scope_token": scope_token,
        "revision": revision,
        "index_bases": {
            "page_index": 1,
            "layer_num": 1,
            "plot_num": 1,
            "note": "page_index follows PE BFS order; layer_num and plot_num are 1-based LabTalk indices.",
        },
        "pages": pages_out,
        "refs": refs,
        "data_digests": capture.get("data_digests") or {},
        "workbooks": wbs,
        "operations": capture.get("operations") or [],
    }
    inv["content_sha256"] = _edit_sha(_edit_comparable(inv))
    return inv


def _edit_comparable(inv: Dict[str, Any]) -> Dict[str, Any]:
    pages: Dict[str, Any] = {}
    for p in inv.get("pages") or []:
        layers: Dict[str, Any] = {}
        for ly in p.get("layers") or []:
            plots: Dict[str, Any] = {}
            for pl in ly.get("plots") or []:
                plots[str(pl.get("plot_num"))] = {k: pl.get(k) for k in _EDIT_DIFF_PLOT_KEYS}
            lay_cmp = {k: ly.get(k) for k in _EDIT_DIFF_LAYER_KEYS}
            if isinstance(lay_cmp.get("legend"), dict) and "ref" in lay_cmp["legend"]:
                leg_cmp = dict(lay_cmp["legend"])
                leg_cmp.pop("ref", None)
                lay_cmp["legend"] = leg_cmp
            if isinstance(lay_cmp.get("axis_objects"), dict):
                ao_cmp: Dict[str, Any] = {}
                for ax_k, ax_v in lay_cmp["axis_objects"].items():
                    if isinstance(ax_v, dict) and "ref" in ax_v:
                        copy_v = dict(ax_v)
                        copy_v.pop("ref", None)
                        ao_cmp[ax_k] = copy_v
                    else:
                        ao_cmp[ax_k] = ax_v
                lay_cmp["axis_objects"] = ao_cmp
            lay_cmp["plots"] = plots
            layers[str(ly.get("layer_num"))] = lay_cmp
        page_cmp = {k: p.get(k) for k in _EDIT_DIFF_PAGE_KEYS}
        page_cmp["layers"] = layers
        pages[str(p.get("page_index"))] = page_cmp
    return {
        "pages": pages,
        "data": inv.get("data_digests") or {},
        "operations": inv.get("operations") or [],
    }


def _edit_align_legacy_schema_fields(base_cmp: Dict[str, Any], cand_cmp: Dict[str, Any]) -> None:
    """Align ONLY missing pre-D2/pre-D3 schema-upgrade diagnostic keys in cand_cmp so legacy r0 diffs stay clean."""
    b_pages = base_cmp.get("pages") or {}
    c_pages = cand_cmp.get("pages") or {}
    for p_k, b_page in b_pages.items():
        c_page = c_pages.get(p_k)
        if not isinstance(b_page, dict) or not isinstance(c_page, dict):
            continue
        b_layers = b_page.get("layers") or {}
        c_layers = c_page.get("layers") or {}
        for l_k, b_lay in b_layers.items():
            c_lay = c_layers.get(l_k)
            if not isinstance(b_lay, dict) or not isinstance(c_lay, dict):
                continue
            if b_lay.get("axis_objects") is None and isinstance(c_lay.get("axis_objects"), dict):
                c_lay["axis_objects"] = None
            b_leg = b_lay.get("legend")
            c_leg = c_lay.get("legend")
            if b_leg is None and isinstance(c_leg, dict) and not c_leg.get("present") and not c_leg.get("show"):
                c_lay["legend"] = None
            elif (
                isinstance(b_leg, dict)
                and isinstance(c_leg, dict)
                and "binding_fingerprint" not in b_leg
                and "binding_fingerprint" in c_leg
            ):
                missing_meta = _EDIT_LEGACY_LEGEND_META_KEYS - set(b_leg.keys())
                for mk in missing_meta:
                    c_leg.pop(mk, None)


def _edit_deep_diff(a: Any, b: Any, path: str, out: List[Dict[str, Any]], float_tol: float = 1e-9) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a.keys()) | set(b.keys())):
            sub = f"{path}.{k}" if path else str(k)
            if k not in a:
                out.append({"path": sub, "base": None, "candidate": b[k]})
            elif k not in b:
                out.append({"path": sub, "base": a[k], "candidate": None})
            else:
                _edit_deep_diff(a[k], b[k], sub, out, float_tol=float_tol)
        return
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append({"path": path, "base": f"<len {len(a)}>", "candidate": f"<len {len(b)}>"})
        for i in range(min(len(a), len(b))):
            _edit_deep_diff(a[i], b[i], f"{path}[{i}]", out, float_tol=float_tol)
        return
    if isinstance(a, bool) != isinstance(b, bool):
        out.append({"path": path, "base": a, "candidate": b})
        return
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        if math.isfinite(float(a)) and math.isfinite(float(b)):
            try:
                if math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=float_tol):
                    return
            except Exception:
                pass
    if a != b:
        out.append({"path": path, "base": a, "candidate": b})


def _edit_diff_inventories(base_inv: Dict[str, Any], cand_inv: Dict[str, Any]) -> List[Dict[str, Any]]:
    diffs: List[Dict[str, Any]] = []
    base_cmp = _edit_comparable(base_inv)
    cand_cmp = _edit_comparable(cand_inv)
    _edit_align_legacy_schema_fields(base_cmp, cand_cmp)
    _edit_deep_diff(base_cmp, cand_cmp, "", diffs)
    return diffs


def _edit_parse_plot_diff_path(path: str) -> Optional[Tuple[int, int, int, str]]:
    m = re.fullmatch(r"pages\.(\d+)\.layers\.(\d+)\.plots\.(\d+)\.([A-Za-z0-9_]+)", str(path))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)


def _edit_parse_legend_diff_path(path: str) -> Optional[Tuple[int, int, str]]:
    m = re.fullmatch(r"pages\.(\d+)\.layers\.(\d+)\.legend\.(.+)", str(path))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), m.group(3)


def _edit_parse_visual_obj_diff_path(path: str) -> Optional[Tuple[int, int, int, str]]:
    m = re.fullmatch(r"pages\.(\d+)\.layers\.(\d+)\.visual_objects\[(\d+)\]\.(.+)", str(path))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)


def _edit_expected_target_diff_values(plan: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    target_kind = str((plan.get("target") or {}).get("kind") or "line")
    for ch in plan.get("changes") or []:
        prop = str(ch.get("property") or "")
        val = ch.get("value")
        if prop == "line_color":
            out["line_color"] = val
            out["primary_color"] = val
        elif prop == "line_width_pt":
            out["line_width_pt"] = val
            out["line_width_raw_units"] = round(float(val) * 500.0, 3)
        elif prop == "line_style":
            out["line_style"] = val
            out["line_style_code"] = _EDIT_LINE_STYLE_TO_CODE[str(val)]
        elif prop == "symbol_color":
            out["symbol_color"] = val
            if target_kind == "scatter":
                out["primary_color"] = val
        elif prop == "symbol_size_pt":
            out["symbol_size_pt"] = val
        elif prop == "fill_color":
            out["fill_color"] = val
            out["primary_color"] = val
            out["line_color"] = val
        elif prop == "border_color":
            out["border_color"] = val
        elif prop == "border_width_pt":
            out["border_width_pt"] = val
            out["line_width_pt"] = val
            out["line_width_raw_units"] = round(float(val) * 500.0, 3)
    return out


def _edit_legend_diff_allowed(
    path: str,
    cand: Any,
    plan: Dict[str, Any],
    target_meta: Dict[str, Any],
    *,
    base_inv: Optional[Dict[str, Any]] = None,
    cand_inv: Optional[Dict[str, Any]] = None,
) -> bool:
    t_pidx = int(target_meta.get("page_index") or 0)
    t_lnum = int(target_meta.get("layer_num") or 0)
    ch_map = {str(ch.get("property") or ""): ch.get("value") for ch in (plan.get("changes") or [])}
    has_font = "font_size_pt" in ch_map
    has_pos = ("position_preset" in ch_map) or ("anchor_page_pct" in ch_map)
    scale_k = target_meta.get("layer_scale_k")

    parsed_leg = _edit_parse_legend_diff_path(path)
    if parsed_leg is not None:
        p_idx, l_num, sub = parsed_leg
        if (p_idx, l_num) != (t_pidx, t_lnum):
            return False
        if sub in ("fsize", "font_size_pt"):
            if not has_font or isinstance(cand, bool) or not isinstance(cand, (int, float)):
                return False
            return math.isclose(float(cand), float(ch_map["font_size_pt"]), rel_tol=0.0, abs_tol=_EDIT_LEGEND_FONT_TOL_PT)
        if sub == "effective_physical_pt":
            if not has_font or isinstance(cand, bool) or not isinstance(cand, (int, float)):
                return False
            if isinstance(scale_k, (int, float)) and not isinstance(scale_k, bool):
                want_phys = float(ch_map["font_size_pt"]) * float(scale_k)
                return math.isclose(float(cand), want_phys, rel_tol=0.0, abs_tol=0.15)
            return True
        if sub in ("size_page_pct[0]", "size_page_pct[1]", "lt_bbox_pct[2]", "lt_bbox_pct[3]"):
            if sub in ("size_page_pct[0]", "size_page_pct[1]"):
                return has_font and isinstance(cand, (int, float)) and not isinstance(cand, bool) and float(cand) > 0.0
            return (has_font or has_pos) and isinstance(cand, (int, float)) and not isinstance(cand, bool)
        if sub in ("lt_bbox_pct[0]", "lt_bbox_pct[1]", "anchor_page_pct[0]", "anchor_page_pct[1]"):
            is_centered_x_resize = bool(
                has_font
                and target_meta.get("h_align") == 1
                and sub in ("lt_bbox_pct[0]", "anchor_page_pct[0]")
            )
            if (not has_pos and not is_centered_x_resize) or isinstance(cand, bool) or not isinstance(cand, (int, float)):
                return False
            if sub.startswith("anchor_page_pct[") and "anchor_page_pct" in ch_map:
                idx = 0 if sub.endswith("[0]") else 1
                want_anch = ch_map["anchor_page_pct"][idx]
                return math.isclose(float(cand), float(want_anch), rel_tol=0.0, abs_tol=_EDIT_LEGEND_POS_TOL_PCT)
            return True
        if sub in ("bbox_page_pct[0]", "bbox_page_pct[1]", "bbox_page_pct[2]", "bbox_page_pct[3]"):
            return (has_font or has_pos) and isinstance(cand, (int, float)) and not isinstance(cand, bool)
        if sub == "is_interior":
            return (has_font or has_pos) and isinstance(cand, bool)
        if sub == "attach":
            return has_pos and cand == 1
        if sub == "dim_units":
            return has_pos and cand in (1, 7)
        if sub == "position_preset":
            if "position_preset" in ch_map:
                return cand == ch_map["position_preset"]
            if "anchor_page_pct" in ch_map:
                return cand in _EDIT_LEGEND_ALL_EXPECTED_PRESETS
            return has_font and cand in _EDIT_LEGEND_ALL_EXPECTED_PRESETS
        return False

    parsed_vo = _edit_parse_visual_obj_diff_path(path)
    if parsed_vo is not None:
        p_idx, l_num, vo_idx, sub = parsed_vo
        if (p_idx, l_num) != (t_pidx, t_lnum):
            return False
        if base_inv is None or cand_inv is None:
            return False
        b_lay = _edit_find_layer_entry(base_inv, p_idx, l_num) or {}
        c_lay = _edit_find_layer_entry(cand_inv, p_idx, l_num) or {}
        b_vos = b_lay.get("visual_objects") or []
        c_vos = c_lay.get("visual_objects") or []
        if vo_idx >= len(b_vos) or vo_idx >= len(c_vos):
            return False
        b_vo = b_vos[vo_idx] if isinstance(b_vos[vo_idx], dict) else {}
        c_vo = c_vos[vo_idx] if isinstance(c_vos[vo_idx], dict) else {}
        if (
            str(b_vo.get("kind") or "").lower() != "legend"
            or str(c_vo.get("kind") or "").lower() != "legend"
            or str(b_vo.get("name") or "").lower() != "legend"
            or str(c_vo.get("name") or "").lower() != "legend"
        ):
            return False
        if sub == "fsize_pt":
            if not has_font or isinstance(cand, bool) or not isinstance(cand, (int, float)):
                return False
            if isinstance(scale_k, (int, float)) and not isinstance(scale_k, bool):
                want_phys = max(5.0, float(ch_map["font_size_pt"]) * float(scale_k))
                return math.isclose(float(cand), want_phys, rel_tol=0.0, abs_tol=0.15)
            return True
        if sub in ("anchor_page_pct[0]", "anchor_page_pct[1]"):
            is_centered_x_vo = bool(has_font and target_meta.get("h_align") == 1 and sub == "anchor_page_pct[0]")
            if (not has_pos and not is_centered_x_vo) or isinstance(cand, bool) or not isinstance(cand, (int, float)):
                return False
            if "anchor_page_pct" in ch_map:
                idx = 0 if sub.endswith("[0]") else 1
                return math.isclose(float(cand), float(ch_map["anchor_page_pct"][idx]), rel_tol=0.0, abs_tol=_EDIT_LEGEND_POS_TOL_PCT)
            return True
        if sub in ("bbox_page_pct[0]", "bbox_page_pct[1]", "bbox_page_pct[2]", "bbox_page_pct[3]"):
            return (has_font or has_pos) and isinstance(cand, (int, float)) and not isinstance(cand, bool)
        if sub == "is_interior":
            return (has_font or has_pos) and isinstance(cand, bool)
        return False

    return False


def _edit_parse_layer_subpath(path: str) -> Optional[Tuple[int, int, str]]:
    m = re.fullmatch(r"pages\.(\d+)\.layers\.(\d+)\.(.+)", str(path))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), m.group(3)


def _edit_axis_visual_objects_change_allowed(
    base_lay: Dict[str, Any],
    cand_lay: Dict[str, Any],
    gnm: str,
    ch_map: Dict[str, Any],
    target_meta: Dict[str, Any],
) -> bool:
    has_limits = "limits" in ch_map
    has_text = "title_text" in ch_map
    has_font = "title_font_size_pt" in ch_map
    if not (has_limits or has_text or has_font):
        return False
    ax = str(target_meta.get("axis") or "")
    b_vos = base_lay.get("visual_objects") or []
    c_vos = cand_lay.get("visual_objects") or []

    def _is_target_vo(item: Any) -> bool:
        return (
            isinstance(item, dict)
            and str(item.get("kind") or "").lower() == "axis_title"
            and str(item.get("name") or "") == gnm
        )

    def _axis_title_limits_shift_ok(bv: Any, cv: Any) -> bool:
        if (
            not has_limits
            or not isinstance(bv, dict)
            or not isinstance(cv, dict)
            or str(bv.get("kind") or "").lower() != "axis_title"
            or str(cv.get("kind") or "").lower() != "axis_title"
            or bv.get("name") not in ("XB", "YL", "XT", "YR")
            or bv.get("name") != cv.get("name")
        ):
            return False
        strip_keys = {"anchor_page_pct", "bbox_page_pct", "is_interior"}
        if {k: v for k, v in bv.items() if k not in strip_keys} != {k: v for k, v in cv.items() if k not in strip_keys}:
            return False
        # Verify unedited orthogonal axis coordinates in Origin UNITS_SCALE readback did not drift.
        orth_anch_idx = 1 if ax == "x" else 0
        orth_bb_indices = (1, 3) if ax == "x" else (0, 2)
        ba, ca = bv.get("anchor_page_pct"), cv.get("anchor_page_pct")
        if isinstance(ba, (list, tuple)) and isinstance(ca, (list, tuple)) and len(ba) == 2 and len(ca) == 2:
            if not math.isclose(float(ba[orth_anch_idx]), float(ca[orth_anch_idx]), rel_tol=0.0, abs_tol=1e-6):
                return False
        elif ba != ca:
            return False
        bb, cb = bv.get("bbox_page_pct"), cv.get("bbox_page_pct")
        if isinstance(bb, (list, tuple)) and isinstance(cb, (list, tuple)) and len(bb) == 4 and len(cb) == 4:
            for bi in orth_bb_indices:
                if not math.isclose(float(bb[bi]), float(cb[bi]), rel_tol=0.0, abs_tol=1e-6):
                    return False
        elif bb != cb:
            return False
        return True

    b_rest = [v for v in b_vos if not _is_target_vo(v)]
    c_rest = [v for v in c_vos if not _is_target_vo(v)]
    if b_rest != c_rest:
        if not has_limits or len(b_rest) != len(c_rest):
            return False
        for bv, cv in zip(b_rest, c_rest):
            if bv != cv and not _axis_title_limits_shift_ok(bv, cv):
                return False

    b_matches = [v for v in b_vos if _is_target_vo(v)]
    c_matches = [v for v in c_vos if _is_target_vo(v)]
    if not c_matches:
        return len(b_matches) == 0
    if len(c_matches) != 1:
        return False
    c_vo = c_matches[0]
    b_vo = b_matches[0] if len(b_matches) == 1 else None
    if has_limits and not (has_text or has_font):
        if b_vo is None:
            return False
        return b_vo == c_vo or _axis_title_limits_shift_ok(b_vo, c_vo)
    if has_text:
        want_plain = ot.strip_origin_rich_text(str(ch_map["title_text"])).strip()
        if str(c_vo.get("plain_text") or "") != want_plain:
            return False
    elif b_vo is not None and str(c_vo.get("plain_text") or "") != str(b_vo.get("plain_text") or ""):
        return False
    if has_font:
        fs = c_vo.get("fsize_pt")
        if isinstance(fs, bool) or not isinstance(fs, (int, float)):
            return False
        scale_k = target_meta.get("layer_scale_k")
        if isinstance(scale_k, (int, float)) and not isinstance(scale_k, bool):
            want_phys = max(5.0, float(ch_map["title_font_size_pt"]) * float(scale_k))
            if not math.isclose(float(fs), want_phys, rel_tol=0.0, abs_tol=0.15):
                return False
    elif b_vo is not None:
        bfs = b_vo.get("fsize_pt")
        cfs = c_vo.get("fsize_pt")
        if isinstance(bfs, (int, float)) and isinstance(cfs, (int, float)):
            if not math.isclose(float(bfs), float(cfs), rel_tol=0.0, abs_tol=0.05):
                return False
    else:
        orig_fs = target_meta.get("title_font_size_pt")
        scale_k = target_meta.get("layer_scale_k")
        cfs = c_vo.get("fsize_pt")
        if (
            isinstance(orig_fs, (int, float))
            and not isinstance(orig_fs, bool)
            and isinstance(scale_k, (int, float))
            and not isinstance(scale_k, bool)
            and isinstance(cfs, (int, float))
            and not isinstance(cfs, bool)
        ):
            want_phys = max(5.0, float(orig_fs) * float(scale_k))
            if not math.isclose(float(cfs), want_phys, rel_tol=0.0, abs_tol=0.15):
                return False
    return True


def _edit_axis_diff_allowed(
    path: str,
    cand: Any,
    plan: Dict[str, Any],
    target_meta: Dict[str, Any],
    *,
    base_inv: Optional[Dict[str, Any]] = None,
    cand_inv: Optional[Dict[str, Any]] = None,
) -> bool:
    parsed = _edit_parse_layer_subpath(path)
    if parsed is None:
        return False
    p_idx, l_num, sub = parsed
    t_pidx = int(target_meta.get("page_index") or 0)
    t_lnum = int(target_meta.get("layer_num") or 0)
    ax = str(target_meta.get("axis") or "")
    gnm = str(target_meta.get("title_name") or _EDIT_AXIS_TITLE_OBJ.get(ax, ""))
    if ax not in _EDIT_AXIS_NAMES or not gnm:
        return False
    ch_map = {str(ch.get("property") or ""): ch.get("value") for ch in (plan.get("changes") or [])}
    has_limits = "limits" in ch_map
    has_text = "title_text" in ch_map
    has_font = "title_font_size_pt" in ch_map
    scale_k = target_meta.get("layer_scale_k")
    dec_sibs = {int(x) for x in (target_meta.get("decorative_linked_layers") or ()) if isinstance(x, int)}
    is_dec_sibling = bool(has_limits and p_idx == t_pidx and l_num != t_lnum and l_num in dec_sibs)
    if (p_idx, l_num) != (t_pidx, t_lnum) and not is_dec_sibling:
        return False

    if has_limits:
        want_lim = ch_map["limits"]
        want_span = abs(float(want_lim[1]) - float(want_lim[0]))
        want_inv = float(want_lim[0]) > float(want_lim[1])
        opp_synced = target_meta.get("opposite_synced") is True
        if sub in (f"{ax}lim[0]", f"{ax}lim[1]", f"axis_objects.{ax}.limits[0]", f"axis_objects.{ax}.limits[1]"):
            idx = 0 if sub.endswith("[0]") else 1
            return _edit_limit_val_close(
                cand,
                want_lim[idx],
                span=want_span,
                rel_tol=_EDIT_AXIS_LIMIT_READBACK_REL_TOL,
                zero_span_tol=_EDIT_AXIS_LIMIT_READBACK_ZERO_SPAN_TOL,
                span_cap_tol=_EDIT_AXIS_LIMIT_READBACK_SPAN_CAP_TOL,
            )
        if sub in (f"{ax}_invert", f"axis_objects.{ax}.invert", f"axes.{ax}.invert"):
            return cand is want_inv
        if sub in (f"axes.{ax}.from", f"axes.{ax}.to"):
            idx = 0 if sub.endswith(".from") else 1
            return _edit_limit_val_close(
                cand,
                want_lim[idx],
                span=want_span,
                rel_tol=_EDIT_AXIS_LIMIT_READBACK_REL_TOL,
                zero_span_tol=_EDIT_AXIS_LIMIT_READBACK_ZERO_SPAN_TOL,
                span_cap_tol=_EDIT_AXIS_LIMIT_READBACK_SPAN_CAP_TOL,
            )
        if (opp_synced or is_dec_sibling) and sub == f"axes.{ax}2.invert":
            return cand is want_inv
        if (opp_synced or is_dec_sibling) and sub in (f"axes.{ax}2.from", f"axes.{ax}2.to"):
            idx = 0 if sub.endswith(".from") else 1
            return _edit_limit_val_close(
                cand,
                want_lim[idx],
                span=want_span,
                rel_tol=_EDIT_AXIS_LIMIT_READBACK_REL_TOL,
                zero_span_tol=_EDIT_AXIS_LIMIT_READBACK_ZERO_SPAN_TOL,
                span_cap_tol=_EDIT_AXIS_LIMIT_READBACK_SPAN_CAP_TOL,
            )
    if is_dec_sibling:
        return False

    if has_text:
        want_raw = str(ch_map["title_text"])
        want_plain = ot.strip_origin_rich_text(want_raw).strip()
        if sub in (f"axis_titles.{gnm}.raw_text", f"axis_objects.{ax}.title_raw_text"):
            return cand == want_raw
        if sub in (f"axis_titles.{gnm}.plain_text", f"axis_objects.{ax}.title_plain_text"):
            return cand == want_plain

    if has_font:
        want_fs = float(ch_map["title_font_size_pt"])
        if sub in (f"axis_titles.{gnm}.fsize", f"axis_objects.{ax}.title_font_size_pt"):
            if isinstance(cand, bool) or not isinstance(cand, (int, float)):
                return False
            return math.isclose(float(cand), want_fs, rel_tol=0.0, abs_tol=_EDIT_AXIS_FONT_TOL_PT)
        if sub == f"axis_objects.{ax}.title_effective_physical_pt":
            if isinstance(cand, bool) or not isinstance(cand, (int, float)):
                return False
            if isinstance(scale_k, (int, float)) and not isinstance(scale_k, bool):
                return math.isclose(float(cand), want_fs * float(scale_k), rel_tol=0.0, abs_tol=0.15)
            return True

    if (has_limits or has_text or has_font) and (sub == "visual_objects" or sub.startswith("visual_objects[")):
        if base_inv is None or cand_inv is None:
            return False
        b_lay = _edit_find_layer_entry(base_inv, p_idx, l_num) or {}
        c_lay = _edit_find_layer_entry(cand_inv, p_idx, l_num) or {}
        return _edit_axis_visual_objects_change_allowed(b_lay, c_lay, gnm, ch_map, target_meta)

    return False


def _edit_diff_allowed(
    diff_item: Dict[str, Any],
    plan: Dict[str, Any],
    target_meta: Dict[str, Any],
    *,
    base_inv: Optional[Dict[str, Any]] = None,
    cand_inv: Optional[Dict[str, Any]] = None,
) -> bool:
    path = str(diff_item.get("path") or "")
    t_kind = str(target_meta.get("kind") or "")
    if t_kind == "legend":
        return _edit_legend_diff_allowed(
            path,
            diff_item.get("candidate"),
            plan,
            target_meta,
            base_inv=base_inv,
            cand_inv=cand_inv,
        )
    if t_kind == "axis":
        return _edit_axis_diff_allowed(
            path,
            diff_item.get("candidate"),
            plan,
            target_meta,
            base_inv=base_inv,
            cand_inv=cand_inv,
        )
    parsed = _edit_parse_plot_diff_path(path)
    if parsed is None:
        return False
    p_idx, l_num, p_num, field = parsed
    if (p_idx, l_num, p_num) != (
        int(target_meta.get("page_index") or 0),
        int(target_meta.get("layer_num") or 0),
        int(target_meta.get("plot_num") or 0),
    ):
        return False
    exp = _edit_expected_target_diff_values(plan)
    if field not in exp:
        return False
    cand = diff_item.get("candidate")
    want = exp[field]
    if isinstance(want, (int, float)) and isinstance(cand, (int, float)) and not isinstance(cand, bool):
        tol = _EDIT_SYMBOL_SIZE_TOL_PT if field == "symbol_size_pt" else 0.02
        return math.isclose(float(cand), float(want), rel_tol=0.0, abs_tol=tol)
    return cand == want


def _edit_normalize_hex(raw: Any, field: str, *, allow_pure_black: bool = False) -> Tuple[Optional[str], Optional[str]]:
    if not isinstance(raw, str) or not _EDIT_HEX_RE.fullmatch(raw.strip()):
        return None, f"ERR_INVALID_COLOR: '{field}' must be a '#RRGGBB' hex string, got {raw!r}."
    norm = ot.normalize_hex(raw.strip())
    if norm == "#000000" and not allow_pure_black:
        return None, (
            "ERR_UNSUPPORTED_COLOR: Target pure black (#000000) is remapped to #010101 by hex_to_origin_rgb_int, "
            "so it cannot round-trip; pick #000001..#FFFFFF."
        )
    return norm, None


def _edit_number_pt(raw: Any, field: str) -> Tuple[Optional[float], Optional[str]]:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, f"ERR_INVALID_NUMBER: '{field}' must be a number (pt), got {raw!r}."
    fv = float(raw)
    if not math.isfinite(fv):
        return None, f"ERR_INVALID_NUMBER: '{field}' must be finite, got {raw!r}."
    if fv < _EDIT_LINE_WIDTH_MIN_PT or fv > _EDIT_LINE_WIDTH_MAX_PT:
        return None, (
            f"ERR_OUT_OF_RANGE: '{field}'={fv} pt is outside the supported range "
            f"[{_EDIT_LINE_WIDTH_MIN_PT}, {_EDIT_LINE_WIDTH_MAX_PT}] pt."
        )
    if abs(fv * 500.0 - round(fv * 500.0)) > 1e-6:
        return None, (
            f"ERR_OUT_OF_RANGE: '{field}'={fv} pt is not representable in Origin's 1/500 pt line-width steps."
        )
    return round(fv, 4), None


def _edit_normalize_line_style(raw: Any, field: str) -> Tuple[Optional[str], Optional[str]]:
    if not isinstance(raw, str):
        return None, (
            f"ERR_INVALID_LINE_STYLE: '{field}' must be one of "
            f"{', '.join(_EDIT_LINE_STYLE_TO_CODE.keys())}, got {raw!r}."
        )
    norm = raw.strip().lower()
    if norm not in _EDIT_LINE_STYLE_TO_CODE:
        return None, (
            f"ERR_INVALID_LINE_STYLE: '{field}'={raw!r} is not supported; "
            f"allowed: {', '.join(_EDIT_LINE_STYLE_TO_CODE.keys())}."
        )
    return norm, None


def _edit_symbol_size_pt(raw: Any, field: str) -> Tuple[Optional[float], Optional[str]]:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, f"ERR_INVALID_NUMBER: '{field}' must be a number (pt), got {raw!r}."
    fv = float(raw)
    if not math.isfinite(fv):
        return None, f"ERR_INVALID_NUMBER: '{field}' must be finite, got {raw!r}."
    if fv < _EDIT_SYMBOL_SIZE_MIN_PT or fv > _EDIT_SYMBOL_SIZE_MAX_PT:
        return None, (
            f"ERR_OUT_OF_RANGE: '{field}'={fv} pt is outside the supported range "
            f"[{_EDIT_SYMBOL_SIZE_MIN_PT}, {_EDIT_SYMBOL_SIZE_MAX_PT}] pt."
        )
    if abs(fv * 100.0 - round(fv * 100.0)) > 1e-6:
        return None, (
            f"ERR_OUT_OF_RANGE: '{field}'={fv} pt must have at most 2 decimal places (0.01 pt precision)."
        )
    return round(fv, 2), None


def _edit_legend_font_size_pt(raw: Any, field: str) -> Tuple[Optional[float], Optional[str]]:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, f"ERR_INVALID_NUMBER: '{field}' must be a number (pt), got {raw!r}."
    fv = float(raw)
    if not math.isfinite(fv):
        return None, f"ERR_INVALID_NUMBER: '{field}' must be finite, got {raw!r}."
    if fv < _EDIT_LEGEND_FONT_MIN_PT or fv > _EDIT_LEGEND_FONT_MAX_PT:
        return None, (
            f"ERR_OUT_OF_RANGE: '{field}'={fv} pt is outside the supported range "
            f"[{_EDIT_LEGEND_FONT_MIN_PT}, {_EDIT_LEGEND_FONT_MAX_PT}] pt."
        )
    if abs(fv * 10.0 - round(fv * 10.0)) > 1e-6:
        return None, f"ERR_OUT_OF_RANGE: '{field}'={fv} pt must have at most 1 decimal place (0.1 pt step)."
    return round(fv, 1), None


def _edit_legend_anchor_pct(raw: Any, field: str) -> Tuple[Optional[List[float]], Optional[str]]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None, f"ERR_INVALID_ANCHOR: '{field}' must be a 2-element [x_pct, y_pct] array, got {raw!r}."
    out: List[float] = []
    for axis_i, v in enumerate(raw):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None, f"ERR_INVALID_ANCHOR: '{field}[{axis_i}]' must be numeric, got {v!r}."
        fv = float(v)
        if not math.isfinite(fv):
            return None, f"ERR_INVALID_ANCHOR: '{field}[{axis_i}]' must be finite, got {v!r}."
        if fv < 0.0 or fv > 100.0:
            return None, f"ERR_OUT_OF_RANGE: '{field}[{axis_i}]'={fv} is outside [0, 100] page %."
        out.append(round(fv, 2))
    return out, None


def _edit_normalize_position_preset(raw: Any, field: str, *, allow_custom: bool = False) -> Tuple[Optional[str], Optional[str]]:
    if not isinstance(raw, str):
        allowed = _EDIT_LEGEND_ALL_EXPECTED_PRESETS if allow_custom else _EDIT_LEGEND_PRESETS
        return None, f"ERR_INVALID_POSITION_PRESET: '{field}' must be one of {', '.join(allowed)}, got {raw!r}."
    norm = raw.strip().lower()
    allowed = _EDIT_LEGEND_ALL_EXPECTED_PRESETS if allow_custom else _EDIT_LEGEND_PRESETS
    if norm not in allowed:
        return None, f"ERR_INVALID_POSITION_PRESET: '{field}'={raw!r} is not supported; allowed: {', '.join(allowed)}."
    return norm, None


def _edit_axis_limits(raw: Any, field: str, *, scale: str) -> Tuple[Optional[List[float]], Optional[str]]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None, f"ERR_INVALID_LIMITS: '{field}' must be a 2-element [lo, hi] array, got {raw!r}."
    vals: List[float] = []
    for i, v in enumerate(raw):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None, f"ERR_INVALID_LIMITS: '{field}[{i}]' must be numeric, got {v!r}."
        fv = float(v)
        if not math.isfinite(fv) or abs(fv) > 1e100:
            return None, f"ERR_OUT_OF_RANGE: '{field}[{i}]'={fv} must be finite within [-1e100, 1e100]."
        vals.append(fv)
    lo, hi = vals
    if abs(hi - lo) <= max(1e-300, 1e-12 * max(abs(lo), abs(hi))):
        return None, f"ERR_OUT_OF_RANGE: '{field}'=[{lo}, {hi}] is degenerate (lo == hi)."
    if str(scale or "").strip().lower() == "log10" and (lo <= 0.0 or hi <= 0.0):
        return None, f"ERR_OUT_OF_RANGE: '{field}'=[{lo}, {hi}] must be strictly positive (> 0) for log10 axes."
    return [lo, hi], None


def _edit_axis_title_text(raw: Any, field: str, *, allow_dynamic_placeholder: bool) -> Tuple[Optional[str], Optional[str]]:
    if not isinstance(raw, str):
        return None, f"ERR_INVALID_TITLE_TEXT: '{field}' must be a string, got {raw!r}."
    if "\x00" in raw:
        return None, f"ERR_INVALID_TITLE_TEXT: '{field}' contains a NUL byte."
    if allow_dynamic_placeholder:
        if not raw.strip():
            return None, f"ERR_INVALID_TITLE_TEXT: '{field}' cannot be empty."
        return raw, None
    s = raw.strip()
    if not s:
        return None, f"ERR_INVALID_TITLE_TEXT: '{field}' cannot be empty."
    if len(raw) > _EDIT_AXIS_TITLE_MAX_LEN:
        return None, f"ERR_OUT_OF_RANGE: '{field}' length ({len(raw)}) exceeds {_EDIT_AXIS_TITLE_MAX_LEN} chars."
    if any(ord(c) < 32 or ord(c) == 127 for c in raw):
        return None, f"ERR_INVALID_TITLE_TEXT: '{field}' contains unsupported control characters or newlines."
    if s.startswith("%("):
        return None, f"ERR_INVALID_TITLE_TEXT: '{field}' cannot start with a LabTalk placeholder '%('."
    if _EDIT_LEGEND_INLINE_FONT_RE.search(raw):
        return None, (
            f"ERR_INVALID_TITLE_TEXT: '{field}' cannot contain inline rich-text font/size escapes (\\f:, \\p, or \\z); "
            "use title_font_size_pt instead."
        )
    return raw, None


def _edit_axis_disallowed_reason(target_ref: Dict[str, Any], prop: str) -> Tuple[str, str]:
    by_code = {str(r.get("code") or ""): str(r.get("detail") or "") for r in (target_ref.get("reject_reasons") or []) if isinstance(r, dict)}
    if prop == "limits":
        for code in ("ERR_AXIS_LINKED", "ERR_AXIS_SCALE_UNSUPPORTED", "ERR_AXIS_OPPOSITE_INDEPENDENT", "ERR_AXIS_READBACK_UNKNOWN"):
            if code in by_code:
                return code, by_code[code]
    elif prop in _EDIT_AXIS_TITLE_PROPERTIES:
        for code in (
            "ERR_AXIS_TITLE_NOT_FOUND",
            "ERR_AXIS_TITLE_HIDDEN",
            "ERR_AXIS_TITLE_UNSUPPORTED_ANGLE",
            "ERR_AXIS_TITLE_INLINE_FONT_OVERRIDE",
            "ERR_AXIS_TITLE_READBACK_UNKNOWN",
        ):
            if code in by_code:
                return code, by_code[code]
    return "ERR_PROPERTY_NOT_APPLICABLE", f"Property {prop!r} is not editable on {target_ref.get('ref')}."


def _edit_validate_changes(
    raw_changes: Any,
    target_ref: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Validate & normalize a change list against a revision-scoped target ref. Returns (changes, error)."""
    if not isinstance(raw_changes, list) or not raw_changes:
        return [], {
            "code": "ERR_INVALID_CHANGES",
            "detail": "'changes' must be a non-empty array of change objects.",
        }
    target_kind = str(target_ref.get("kind") or "line")
    if target_kind == "legend":
        applicable_props: Tuple[str, ...] = _EDIT_LEGEND_PROPERTIES
    elif target_kind == "axis":
        applicable_props = _EDIT_AXIS_PROPERTIES
    else:
        applicable_props = _EDIT_KIND_PROPERTIES.get(target_kind, ())
    allowed_keys = {"property", "expected", "value"}
    norm: List[Dict[str, Any]] = []
    seen_props: set[str] = set()
    for idx, ch in enumerate(raw_changes):
        if not isinstance(ch, dict):
            return [], {"code": "ERR_INVALID_CHANGES", "detail": f"changes[{idx}] must be an object."}
        unknown = sorted(set(ch.keys()) - allowed_keys)
        if unknown:
            return [], {
                "code": "ERR_UNKNOWN_FIELD",
                "detail": f"changes[{idx}] has unknown field(s): {', '.join(unknown)}.",
            }
        missing = sorted(allowed_keys - set(ch.keys()))
        if missing:
            return [], {
                "code": "ERR_MISSING_FIELD",
                "detail": f"changes[{idx}] is missing required field(s): {', '.join(missing)}.",
            }
        prop = ch.get("property")
        if prop not in _EDIT_ALL_ALLOWED_PROPERTIES:
            return [], {
                "code": "ERR_UNSUPPORTED_PROPERTY",
                "detail": f"Unsupported property {prop!r}; allowed: {', '.join(_EDIT_ALL_ALLOWED_PROPERTIES)}.",
            }
        if prop not in applicable_props:
            return [], {
                "code": "ERR_PROPERTY_NOT_APPLICABLE",
                "detail": (
                    f"Property {prop!r} does not apply to target kind '{target_kind}'; "
                    f"applicable properties: {', '.join(applicable_props)}."
                ),
            }
        if target_kind == "axis" and prop not in (target_ref.get("editable_properties") or ()):
            rcode, rdetail = _edit_axis_disallowed_reason(target_ref, str(prop))
            return [], {"code": rcode, "detail": rdetail}
        if target_kind == "legend" and prop not in (target_ref.get("editable_properties") or ()):
            rcode, rdetail = _edit_legend_disallowed_reason(target_ref, str(prop))
            return [], {"code": rcode, "detail": rdetail}
        if prop in seen_props:
            return [], {"code": "ERR_DUPLICATE_CHANGE", "detail": f"Property {prop!r} appears more than once."}
        seen_props.add(str(prop))
        if prop in ("line_color", "symbol_color", "fill_color", "border_color"):
            exp_n, err_e = _edit_normalize_hex(ch.get("expected"), "expected", allow_pure_black=True)
            if err_e:
                return [], {"code": err_e.split(":", 1)[0], "detail": err_e}
            val_n, err_v = _edit_normalize_hex(ch.get("value"), "value", allow_pure_black=False)
            if err_v:
                return [], {"code": err_v.split(":", 1)[0], "detail": err_v}
            assert exp_n is not None and val_n is not None
            if exp_n == val_n:
                return [], {"code": "ERR_NO_OP", "detail": f"{prop} expected value equals requested value (no-op)."}
            observed = target_ref.get(prop)
            if not isinstance(observed, str) or ot.normalize_hex(observed) != exp_n:
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"{prop} expected={exp_n} does not match the inspected value "
                        f"{observed if observed is not None else 'unknown'} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": str(prop), "expected": exp_n, "value": val_n})
        elif prop in ("line_width_pt", "border_width_pt"):
            exp_w, err_we = _edit_number_pt(ch.get("expected"), "expected")
            if err_we:
                return [], {"code": err_we.split(":", 1)[0], "detail": err_we}
            val_w, err_wv = _edit_number_pt(ch.get("value"), "value")
            if err_wv:
                return [], {"code": err_wv.split(":", 1)[0], "detail": err_wv}
            assert exp_w is not None and val_w is not None
            if math.isclose(exp_w, val_w, rel_tol=0.0, abs_tol=1e-9):
                return [], {"code": "ERR_NO_OP", "detail": f"{prop} expected value equals requested value (no-op)."}
            observed_w = target_ref.get(prop)
            if not isinstance(observed_w, (int, float)) or isinstance(observed_w, bool) or abs(float(observed_w) - exp_w) > 0.005:
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"{prop} expected={exp_w} does not match the inspected value "
                        f"{observed_w if observed_w is not None else 'unknown'} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": str(prop), "expected": exp_w, "value": val_w})
        elif prop == "line_style":
            if target_ref.get("line_style") is None:
                return [], {
                    "code": "ERR_PROPERTY_NOT_APPLICABLE",
                    "detail": (
                        f"Property 'line_style' is not editable on {target_ref.get('ref')}: "
                        f"current line_style_code={target_ref.get('line_style_code')!r} is outside supported styles "
                        f"({', '.join(_EDIT_LINE_STYLE_TO_CODE.keys())})."
                    ),
                }
            exp_ls, err_le = _edit_normalize_line_style(ch.get("expected"), "expected")
            if err_le:
                return [], {"code": err_le.split(":", 1)[0], "detail": err_le}
            val_ls, err_lv = _edit_normalize_line_style(ch.get("value"), "value")
            if err_lv:
                return [], {"code": err_lv.split(":", 1)[0], "detail": err_lv}
            assert exp_ls is not None and val_ls is not None
            if exp_ls == val_ls:
                return [], {"code": "ERR_NO_OP", "detail": "line_style expected value equals requested value (no-op)."}
            observed_ls = target_ref.get("line_style")
            if observed_ls is None and isinstance(target_ref.get("line_style_code"), int):
                observed_ls = _EDIT_CODE_TO_LINE_STYLE.get(int(target_ref["line_style_code"]))
            if observed_ls != exp_ls:
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"line_style expected={exp_ls!r} does not match the inspected value "
                        f"{observed_ls!r} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": "line_style", "expected": exp_ls, "value": val_ls})
        elif prop == "symbol_size_pt":
            exp_sz, err_se = _edit_symbol_size_pt(ch.get("expected"), "expected")
            if err_se:
                return [], {"code": err_se.split(":", 1)[0], "detail": err_se}
            val_sz, err_sv = _edit_symbol_size_pt(ch.get("value"), "value")
            if err_sv:
                return [], {"code": err_sv.split(":", 1)[0], "detail": err_sv}
            assert exp_sz is not None and val_sz is not None
            if math.isclose(exp_sz, val_sz, rel_tol=0.0, abs_tol=1e-9):
                return [], {"code": "ERR_NO_OP", "detail": "symbol_size_pt expected value equals requested value (no-op)."}
            observed_sz = target_ref.get("symbol_size_pt")
            if (
                not isinstance(observed_sz, (int, float))
                or isinstance(observed_sz, bool)
                or abs(float(observed_sz) - exp_sz) > _EDIT_SYMBOL_SIZE_TOL_PT
            ):
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"symbol_size_pt expected={exp_sz} does not match the inspected value "
                        f"{observed_sz if observed_sz is not None else 'unknown'} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": "symbol_size_pt", "expected": exp_sz, "value": val_sz})
        elif prop == "font_size_pt":
            exp_fs, err_fe = _edit_legend_font_size_pt(ch.get("expected"), "expected")
            if err_fe:
                return [], {"code": err_fe.split(":", 1)[0], "detail": err_fe}
            val_fs, err_fv = _edit_legend_font_size_pt(ch.get("value"), "value")
            if err_fv:
                return [], {"code": err_fv.split(":", 1)[0], "detail": err_fv}
            assert exp_fs is not None and val_fs is not None
            if math.isclose(exp_fs, val_fs, rel_tol=0.0, abs_tol=1e-9):
                return [], {"code": "ERR_NO_OP", "detail": "font_size_pt expected value equals requested value (no-op)."}
            observed_fs = target_ref.get("font_size_pt")
            if (
                not isinstance(observed_fs, (int, float))
                or isinstance(observed_fs, bool)
                or abs(float(observed_fs) - exp_fs) > _EDIT_LEGEND_FONT_TOL_PT
            ):
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"font_size_pt expected={exp_fs} does not match the inspected value "
                        f"{observed_fs if observed_fs is not None else 'unknown'} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": "font_size_pt", "expected": exp_fs, "value": val_fs})
        elif prop == "position_preset":
            exp_pp, err_pe = _edit_normalize_position_preset(ch.get("expected"), "expected", allow_custom=True)
            if err_pe:
                return [], {"code": err_pe.split(":", 1)[0], "detail": err_pe}
            val_pp, err_pv = _edit_normalize_position_preset(ch.get("value"), "value", allow_custom=False)
            if err_pv:
                return [], {"code": err_pv.split(":", 1)[0], "detail": err_pv}
            assert exp_pp is not None and val_pp is not None
            if exp_pp == val_pp:
                return [], {"code": "ERR_NO_OP", "detail": "position_preset expected value equals requested value (no-op)."}
            observed_pp = str(target_ref.get("position_preset") or "")
            if observed_pp != exp_pp:
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"position_preset expected={exp_pp!r} does not match the inspected value "
                        f"{observed_pp!r} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": "position_preset", "expected": exp_pp, "value": val_pp})
        elif prop == "anchor_page_pct":
            exp_an, err_ae = _edit_legend_anchor_pct(ch.get("expected"), "expected")
            if err_ae:
                return [], {"code": err_ae.split(":", 1)[0], "detail": err_ae}
            val_an, err_av = _edit_legend_anchor_pct(ch.get("value"), "value")
            if err_av:
                return [], {"code": err_av.split(":", 1)[0], "detail": err_av}
            assert exp_an is not None and val_an is not None
            if abs(val_an[0] - exp_an[0]) <= 0.05 and abs(val_an[1] - exp_an[1]) <= 0.05:
                return [], {"code": "ERR_NO_OP", "detail": "anchor_page_pct expected value equals requested value (no-op)."}
            observed_an = target_ref.get("anchor_page_pct")
            if (
                not isinstance(observed_an, (list, tuple))
                or len(observed_an) != 2
                or abs(float(observed_an[0]) - exp_an[0]) > _EDIT_LEGEND_POS_TOL_PCT
                or abs(float(observed_an[1]) - exp_an[1]) > _EDIT_LEGEND_POS_TOL_PCT
            ):
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"anchor_page_pct expected={exp_an} does not match the inspected value "
                        f"{observed_an if observed_an is not None else 'unknown'} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": "anchor_page_pct", "expected": exp_an, "value": val_an})
        elif prop == "limits":
            scale_s = str(target_ref.get("scale") or "linear")
            exp_lm, err_le = _edit_axis_limits(ch.get("expected"), "expected", scale=scale_s)
            if err_le:
                return [], {"code": err_le.split(":", 1)[0], "detail": err_le}
            val_lm, err_lv = _edit_axis_limits(ch.get("value"), "value", scale=scale_s)
            if err_lv:
                return [], {"code": err_lv.split(":", 1)[0], "detail": err_lv}
            assert exp_lm is not None and val_lm is not None
            if _edit_limits_close(exp_lm, val_lm):
                return [], {"code": "ERR_NO_OP", "detail": "limits expected value equals requested value (no-op)."}
            obs_lm = target_ref.get("limits")
            if not _edit_limits_close(obs_lm, exp_lm):
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"limits expected={exp_lm} does not match the inspected value "
                        f"{obs_lm if obs_lm is not None else 'unknown'} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": "limits", "expected": exp_lm, "value": val_lm})
        elif prop == "title_text":
            exp_tt, err_te = _edit_axis_title_text(ch.get("expected"), "expected", allow_dynamic_placeholder=True)
            if err_te:
                return [], {"code": err_te.split(":", 1)[0], "detail": err_te}
            val_tt, err_tv = _edit_axis_title_text(ch.get("value"), "value", allow_dynamic_placeholder=False)
            if err_tv:
                return [], {"code": err_tv.split(":", 1)[0], "detail": err_tv}
            assert exp_tt is not None and val_tt is not None
            if exp_tt == val_tt:
                return [], {"code": "ERR_NO_OP", "detail": "title_text expected value equals requested value (no-op)."}
            obs_tt = str(target_ref.get("title_raw_text") or "")
            if obs_tt != exp_tt:
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"title_text expected={exp_tt!r} does not match the inspected value "
                        f"{obs_tt!r} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": "title_text", "expected": exp_tt, "value": val_tt})
        elif prop == "title_font_size_pt":
            exp_tf, err_fe = _edit_legend_font_size_pt(ch.get("expected"), "expected")
            if err_fe:
                return [], {"code": err_fe.split(":", 1)[0], "detail": err_fe}
            val_tf, err_fv = _edit_legend_font_size_pt(ch.get("value"), "value")
            if err_fv:
                return [], {"code": err_fv.split(":", 1)[0], "detail": err_fv}
            assert exp_tf is not None and val_tf is not None
            if math.isclose(exp_tf, val_tf, rel_tol=0.0, abs_tol=1e-9):
                return [], {"code": "ERR_NO_OP", "detail": "title_font_size_pt expected value equals requested value (no-op)."}
            obs_tf = target_ref.get("title_font_size_pt")
            if (
                not isinstance(obs_tf, (int, float))
                or isinstance(obs_tf, bool)
                or abs(float(obs_tf) - exp_tf) > _EDIT_AXIS_FONT_TOL_PT
            ):
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"title_font_size_pt expected={exp_tf} does not match the inspected value "
                        f"{obs_tf if obs_tf is not None else 'unknown'} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": "title_font_size_pt", "expected": exp_tf, "value": val_tf})

    if target_kind == "legend":
        if "position_preset" in seen_props and "anchor_page_pct" in seen_props:
            return [], {
                "code": "ERR_CONFLICTING_CHANGES",
                "detail": "Cannot specify both 'position_preset' and 'anchor_page_pct' in the same edit plan.",
            }
        norm_map = {c["property"]: c["value"] for c in norm}
        est_size = target_ref.get("size_page_pct")
        if (
            "font_size_pt" in norm_map
            and isinstance(est_size, (list, tuple))
            and len(est_size) == 2
            and isinstance(target_ref.get("font_size_pt"), (int, float))
            and float(target_ref["font_size_pt"]) > 0.0
        ):
            ratio = float(norm_map["font_size_pt"]) / float(target_ref["font_size_pt"])
            est_size = [round(float(est_size[0]) * ratio, 3), round(float(est_size[1]) * ratio, 3)]
        if "position_preset" in norm_map:
            _anch, err_pos = _edit_compute_legend_corner_anchor(
                target_ref.get("rect_page_pct"), est_size, str(norm_map["position_preset"])
            )
            if err_pos:
                return [], {"code": err_pos.split(":", 1)[0], "detail": err_pos}
        if "anchor_page_pct" in norm_map:
            ax, ay = norm_map["anchor_page_pct"]
            if isinstance(est_size, (list, tuple)) and len(est_size) == 2:
                ew, eh = float(est_size[0]), float(est_size[1])
                if ax < 0.5 or ay < 0.5 or ax + ew > 99.5 or ay + eh > 99.5:
                    return [], {
                        "code": "ERR_OUT_OF_RANGE",
                        "detail": (
                            f"anchor_page_pct={norm_map['anchor_page_pct']} with legend size "
                            f"({ew:.2f}% x {eh:.2f}%) overflows safe page bounds [0.5%, 99.5%]."
                        ),
                    }
        elif "font_size_pt" in norm_map and "position_preset" not in norm_map:
            cur_fs = target_ref.get("font_size_pt")
            enlarging = (
                isinstance(cur_fs, (int, float))
                and not isinstance(cur_fs, bool)
                and float(norm_map["font_size_pt"]) > float(cur_fs)
            )
            if enlarging and isinstance(est_size, (list, tuple)) and len(est_size) == 2:
                ew, eh = float(est_size[0]), float(est_size[1])
                cur_lt = target_ref.get("lt_bbox_pct")
                cur_anch = (
                    cur_lt[:2]
                    if isinstance(cur_lt, (list, tuple)) and len(cur_lt) >= 2
                    else target_ref.get("anchor_page_pct")
                )
                if isinstance(cur_anch, (list, tuple)) and len(cur_anch) == 2:
                    ax_c, ay_c = float(cur_anch[0]), float(cur_anch[1])
                    if ax_c + ew > 99.5 or ay_c + eh > 99.5:
                        return [], {
                            "code": "ERR_OUT_OF_RANGE",
                            "detail": (
                                f"Enlarging legend font_size_pt to {norm_map['font_size_pt']} pt gives estimated size "
                                f"({ew:.2f}% x {eh:.2f}%) at anchor {[ax_c, ay_c]}, overflowing safe page bounds [0.5%, 99.5%]."
                            ),
                        }
    return norm, None


def _edit_find_plot_entry(inventory: Dict[str, Any], ref_rec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for p in inventory.get("pages") or []:
        if int(p.get("page_index") or 0) != int(ref_rec.get("page_index") or 0):
            continue
        for ly in p.get("layers") or []:
            if int(ly.get("layer_num") or 0) != int(ref_rec.get("layer_num") or 0):
                continue
            for pl in ly.get("plots") or []:
                if int(pl.get("plot_num") or 0) == int(ref_rec.get("plot_num") or 0):
                    return pl
    return None


def _edit_find_layer_entry(inventory: Dict[str, Any], page_index: int, layer_num: int) -> Optional[Dict[str, Any]]:
    for p in inventory.get("pages") or []:
        if int(p.get("page_index") or 0) != int(page_index):
            continue
        for ly in p.get("layers") or []:
            if int(ly.get("layer_num") or 0) == int(layer_num):
                return ly
    return None


def _edit_plan_target_from_ref(inventory: Dict[str, Any], target_ref: str) -> Optional[Dict[str, Any]]:
    rec = (inventory.get("refs") or {}).get(target_ref)
    if not isinstance(rec, dict):
        return None
    rkind = str(rec.get("kind") or "")
    if rkind == "legend":
        ly = _edit_find_layer_entry(inventory, int(rec.get("page_index") or 0), int(rec.get("layer_num") or 0))
        if ly is None:
            return None
        leg = ly.get("legend") if isinstance(ly.get("legend"), dict) else {}
        editable = bool(leg.get("editable"))
        return {
            "ref": target_ref,
            "revision": rec.get("revision"),
            "page_index": rec.get("page_index"),
            "page_short_name": rec.get("page_short_name"),
            "page_long_name": rec.get("page_long_name"),
            "layer_num": rec.get("layer_num"),
            "kind": "legend",
            "binding_fingerprint": rec.get("binding_fingerprint"),
            "raw_text": leg.get("raw_text"),
            "plain_text": leg.get("plain_text"),
            "show": bool(leg.get("show")),
            "font_size_pt": leg.get("font_size_pt"),
            "effective_physical_pt": leg.get("effective_physical_pt"),
            "layer_fixed": leg.get("layer_fixed"),
            "layer_scale_k": leg.get("layer_scale_k"),
            "attach": leg.get("attach"),
            "dim_units": leg.get("dim_units"),
            "h_align": leg.get("h_align"),
            "v_align": leg.get("v_align"),
            "anchor_page_pct": leg.get("anchor_page_pct"),
            "lt_bbox_pct": leg.get("lt_bbox_pct"),
            "size_page_pct": leg.get("size_page_pct"),
            "position_preset": leg.get("position_preset"),
            "rect_page_pct": ly.get("rect_page_pct"),
            "editable": editable,
            "editable_properties": list(leg.get("editable_properties") or (_EDIT_LEGEND_PROPERTIES if editable else ())),
            "reject_reasons": leg.get("reject_reasons") or [],
        }
    if rkind == "axis":
        ly = _edit_find_layer_entry(inventory, int(rec.get("page_index") or 0), int(rec.get("layer_num") or 0))
        if ly is None:
            return None
        ax_name = str(rec.get("axis") or "")
        ax_obj = ((ly.get("axis_objects") or {}).get(ax_name)) if isinstance(ly.get("axis_objects"), dict) else None
        if not isinstance(ax_obj, dict):
            return None
        editable = bool(ax_obj.get("editable"))
        return {
            "ref": target_ref,
            "revision": rec.get("revision"),
            "page_index": rec.get("page_index"),
            "page_short_name": rec.get("page_short_name"),
            "page_long_name": rec.get("page_long_name"),
            "layer_num": rec.get("layer_num"),
            "kind": "axis",
            "axis": ax_name,
            "title_name": ax_obj.get("title_name"),
            "binding_fingerprint": rec.get("binding_fingerprint"),
            "limits": ax_obj.get("limits"),
            "scale": ax_obj.get("scale"),
            "invert": bool(ax_obj.get("invert")),
            "opposite_synced": ax_obj.get("opposite_synced"),
            "linked": bool(ax_obj.get("linked")),
            "decorative_linked_layers": list(ax_obj.get("decorative_linked_layers") or ()),
            "layer_fixed": ax_obj.get("layer_fixed"),
            "layer_scale_k": ax_obj.get("layer_scale_k"),
            "title_present": bool(ax_obj.get("title_present")),
            "title_show": bool(ax_obj.get("title_show")),
            "title_raw_text": ax_obj.get("title_raw_text"),
            "title_plain_text": ax_obj.get("title_plain_text"),
            "title_font_size_pt": ax_obj.get("title_font_size_pt"),
            "title_effective_physical_pt": ax_obj.get("title_effective_physical_pt"),
            "title_rotate_deg": ax_obj.get("title_rotate_deg"),
            "rect_page_pct": ly.get("rect_page_pct"),
            "editable": editable,
            "editable_properties": list(ax_obj.get("editable_properties") or []),
            "reject_reasons": ax_obj.get("reject_reasons") or [],
        }
    if rkind != "plot":
        return None
    plot = _edit_find_plot_entry(inventory, rec)
    if plot is None:
        return None
    pkind = str(plot.get("kind") or "unknown")
    ls = plot.get("line_style")
    if ls is None and pkind in ("line", "line_symbol") and isinstance(plot.get("line_style_code"), int):
        ls = _EDIT_CODE_TO_LINE_STYLE.get(int(plot["line_style_code"]))
    editable = bool(plot.get("editable"))
    return {
        "ref": target_ref,
        "revision": rec.get("revision"),
        "page_index": rec.get("page_index"),
        "page_short_name": rec.get("page_short_name"),
        "page_long_name": rec.get("page_long_name"),
        "layer_num": rec.get("layer_num"),
        "plot_num": rec.get("plot_num"),
        "dataset_name": rec.get("dataset_name"),
        "kind": pkind,
        "binding_fingerprint": rec.get("binding_fingerprint"),
        "range_string": rec.get("range_string"),
        "book": plot.get("book"),
        "sheet": plot.get("sheet"),
        "x_col": plot.get("x_col"),
        "y_col": plot.get("y_col"),
        "line_color": plot.get("line_color"),
        "line_width_pt": plot.get("line_width_pt"),
        "line_style": ls,
        "line_style_code": plot.get("line_style_code"),
        "symbol_color": plot.get("symbol_color"),
        "symbol_size_pt": plot.get("symbol_size_pt"),
        "fill_color": plot.get("fill_color"),
        "border_color": plot.get("border_color"),
        "border_width_pt": plot.get("border_width_pt"),
        "shading_mode": plot.get("shading_mode"),
        "group_state": plot.get("group_state"),
        "colorinc": plot.get("colorinc"),
        "colormap": plot.get("colormap"),
        "editable": editable,
        "editable_properties": _edit_plot_editable_properties(pkind, editable, ls),
        "reject_reasons": plot.get("reject_reasons") or [],
    }


def _edit_export_previews(op: Any, graphs: Sequence[Dict[str, Any]], out_dir: Path) -> Dict[str, Dict[str, Any]]:
    """Export fixed-parameter before/after thumbnails (`<=960 px` QA JPEG + full page PNG) for each graph page."""
    import origin_builder as ob

    prev_dir = Path(out_dir) / "previews"
    prev_dir.mkdir(parents=True, exist_ok=True)
    previews: Dict[str, Dict[str, Any]] = {}
    for pg in graphs:
        gname = str(pg.get("short_name") or "")
        if not gname:
            continue
        pidx = int(pg.get("page_index") or 0)
        gp = _edit_find_graph(op, gname, str(pg.get("pe_folder") or ""))
        if gp is None:
            previews[gname] = {"error": "graph page not found in live session", "page_index": pidx}
            continue
        stem = f"{pidx:02d}_{_sanitize_file_stem(gname, default=_EDIT_PREVIEW_STEM_FALLBACK)}"
        try:
            figs = ob.export_origin_publication_figures(
                op,
                gp,
                prev_dir,
                stem,
                width_in=0.0,
                make_qa_preview=True,
                export_pdf=False,
                tif_dpi=300,
                margin_mode=2,
                export_tif=False,
                export_png=True,
                prepare_page="preserve",
                qa_jpeg_quality=80,
            )
        except Exception as exc:
            previews[gname] = {"error": f"preview export failed: {exc}", "page_index": pidx}
            continue
        rec: Dict[str, Any] = {"page_index": pidx}
        pv_jpg = figs.get("qa_preview_jpg")
        if pv_jpg and Path(pv_jpg).is_file():
            p_jpg = Path(pv_jpg)
            rec["preview_rel"] = p_jpg.relative_to(out_dir).as_posix()
            rec["preview_sha256"] = tc.sha256_file(p_jpg)
        else:
            rec["error"] = "QA preview JPEG was not produced"
        png_p = figs.get("png")
        if png_p and Path(png_p).is_file():
            p_png = Path(png_p)
            rec["png_rel"] = p_png.relative_to(out_dir).as_posix()
            rec["png_sha256"] = tc.sha256_file(p_png)
        previews[gname] = rec
    return previews


def _edit_normalize_reconciled_axis_titles(
    raw: Any,
) -> Dict[str, Dict[str, Dict[str, Dict[str, float]]]]:
    """Validate and deep-copy `{page_short_name: {layer_num_str: {vo_name: {'x'|'y': float}}}}`."""
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Dict[str, Dict[str, Dict[str, float]]]] = {}
    for page_name, layers_raw in raw.items():
        pname = str(page_name or "").strip()
        if not pname or not isinstance(layers_raw, dict):
            continue
        layers_clean: Dict[str, Dict[str, Dict[str, float]]] = {}
        for lkey, vos_raw in layers_raw.items():
            try:
                lnum = int(str(lkey).strip())
            except (TypeError, ValueError):
                continue
            if lnum <= 0 or not isinstance(vos_raw, dict):
                continue
            vos_clean: Dict[str, Dict[str, float]] = {}
            for vo_name, axes_raw in vos_raw.items():
                vname = str(vo_name or "").strip()
                if vname not in ("XB", "YL", "XT", "YR") or not isinstance(axes_raw, dict):
                    continue
                axes_clean: Dict[str, float] = {}
                for ax_k, val in axes_raw.items():
                    if ax_k not in ("x", "y"):
                        continue
                    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
                        axes_clean[ax_k] = round(float(val), 4)
                if axes_clean:
                    vos_clean[vname] = axes_clean
            if vos_clean:
                layers_clean[str(lnum)] = vos_clean
        if layers_clean:
            out[pname] = layers_clean
    return out


def _edit_build_manifest(
    revision: str,
    *,
    kind: str,
    parent: Optional[str],
    ws: Dict[str, Any],
    inventory: Dict[str, Any],
    previews: Dict[str, Any],
    edit_info: Optional[Dict[str, Any]] = None,
    audit_reconciled_axis_titles: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    src = ws.get("source") or {}
    manifest: Dict[str, Any] = {
        "schema_version": 1,
        "revision": revision,
        "kind": kind,
        "parent": parent,
        "created_at": _edit_now_iso(),
        "source": {"path": src.get("path"), "sha256": src.get("sha256")},
        "inventory": inventory,
        "previews": previews,
        "binding_digest": _edit_sha(
            {r: e.get("binding_fingerprint") for r, e in (inventory.get("refs") or {}).items() if e.get("kind") == "plot"}
        ),
    }
    if edit_info:
        manifest["edit"] = edit_info
    norm_rec = _edit_normalize_reconciled_axis_titles(audit_reconciled_axis_titles)
    if norm_rec:
        manifest["audit_reconciled_axis_titles"] = norm_rec
    return manifest


def _edit_compact_plot(pl: Dict[str, Any]) -> Dict[str, Any]:
    pkind = str(pl.get("kind") or "unknown")
    ls = pl.get("line_style")
    if ls is None and pkind in ("line", "line_symbol") and isinstance(pl.get("line_style_code"), int):
        ls = _EDIT_CODE_TO_LINE_STYLE.get(int(pl["line_style_code"]))
    editable = bool(pl.get("editable"))
    return {
        "ref": pl.get("ref"),
        "plot_num": pl.get("plot_num"),
        "kind": pkind,
        "dataset_name": pl.get("dataset_name"),
        "y_long_name": pl.get("y_long_name"),
        "x_long_name": pl.get("x_long_name"),
        "source": {
            "book": pl.get("book"),
            "sheet": pl.get("sheet"),
            "x_col": pl.get("x_col"),
            "y_col": pl.get("y_col"),
            "range_string": pl.get("range_string"),
            "binding_status": pl.get("binding_status"),
            "binding_fingerprint": pl.get("binding_fingerprint"),
        },
        "line_color": pl.get("line_color"),
        "line_width_pt": pl.get("line_width_pt"),
        "line_width_unit": "pt (Origin LabTalk set -w uses 1/500 pt steps)",
        "line_style": ls,
        "symbol_color": pl.get("symbol_color"),
        "symbol_size_pt": pl.get("symbol_size_pt"),
        "fill_color": pl.get("fill_color"),
        "border_color": pl.get("border_color"),
        "border_width_pt": pl.get("border_width_pt"),
        "group_state": pl.get("group_state"),
        "colorinc": pl.get("colorinc"),
        "colormap": pl.get("colormap"),
        "editable": editable,
        "editable_properties": _edit_plot_editable_properties(pkind, editable, ls),
        "reject_reasons": pl.get("reject_reasons") or [],
    }


def _edit_preview_payload(ws_root: Path, revision: str, page: Dict[str, Any], pv: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "page_index": page.get("page_index"),
        "page_short_name": page.get("short_name"),
        "page_long_name": page.get("long_name"),
        "available": False,
    }
    rel = pv.get("preview_rel") if isinstance(pv, dict) else None
    if rel:
        ws_rel = f"revisions/{revision}/{rel}"
        try:
            p_abs = pio.edit_ws_member_path(ws_root, ws_rel)
        except Exception:
            p_abs = None
        if p_abs is not None and p_abs.is_file():
            out.update(
                {
                    "available": True,
                    "preview_rel": ws_rel,
                    "preview_path": str(p_abs),
                    "preview_sha256": pv.get("preview_sha256"),
                }
            )
    return out


def _edit_build_inspect_payload(
    ws_root: Path,
    ws: Dict[str, Any],
    manifest: Dict[str, Any],
    *,
    inspected_fresh: bool,
    source_unchanged: bool,
) -> Dict[str, Any]:
    rev = str(manifest.get("revision") or ws.get("current_revision") or "")
    inv = manifest.get("inventory") or {}
    previews = manifest.get("previews") or {}
    pages_view: List[Dict[str, Any]] = []
    objects: List[Dict[str, Any]] = []
    legends_view: List[Dict[str, Any]] = []
    axes_view: List[Dict[str, Any]] = []
    for p in inv.get("pages") or []:
        pv = _edit_preview_payload(ws_root, rev, p, previews.get(p.get("short_name")) or {})
        layers_view: List[Dict[str, Any]] = []
        for ly in p.get("layers") or []:
            legend = ly.get("legend") if isinstance(ly.get("legend"), dict) else {}
            leg_ref = legend.get("ref")
            if not leg_ref:
                scope_tok = str(inv.get("scope_token") or "")
                prefix = f"{scope_tok}-{rev}" if scope_tok else rev
                leg_ref = f"{prefix}-g{p.get('page_index')}-l{ly.get('layer_num')}-legend"
            leg_entry = {
                "ref": leg_ref,
                "kind": "legend",
                "page_short_name": p.get("short_name"),
                "page_long_name": p.get("long_name"),
                "layer_num": ly.get("layer_num"),
                "show": legend.get("show"),
                "plain_text": legend.get("plain_text"),
                "raw_text": legend.get("raw_text"),
                "font_size_pt": legend.get("font_size_pt"),
                "effective_physical_pt": legend.get("effective_physical_pt"),
                "anchor_page_pct": legend.get("anchor_page_pct"),
                "lt_bbox_pct": legend.get("lt_bbox_pct"),
                "bbox_page_pct": legend.get("bbox_page_pct"),
                "size_page_pct": legend.get("size_page_pct"),
                "position_preset": legend.get("position_preset"),
                "editable": bool(legend.get("editable")),
                "editable_properties": list(legend.get("editable_properties") or []),
                "reject_reasons": list(legend.get("reject_reasons") or []),
            }
            legends_view.append(leg_entry)
            axis_objs = ly.get("axis_objects") if isinstance(ly.get("axis_objects"), dict) else {}
            layer_axis_view: Dict[str, Dict[str, Any]] = {}
            for ax_name in _EDIT_AXIS_NAMES:
                ax_src = axis_objs.get(ax_name) if isinstance(axis_objs.get(ax_name), dict) else None
                if ax_src is None:
                    continue
                ax_ref = ax_src.get("ref")
                if not ax_ref:
                    scope_tok = str(inv.get("scope_token") or "")
                    prefix = f"{scope_tok}-{rev}" if scope_tok else rev
                    ax_ref = f"{prefix}-g{p.get('page_index')}-l{ly.get('layer_num')}-axis-{ax_name}"
                ax_summary = {
                    "ref": ax_ref,
                    "axis": ax_name,
                    "title_name": ax_src.get("title_name"),
                    "limits": ax_src.get("limits"),
                    "scale": ax_src.get("scale"),
                    "invert": bool(ax_src.get("invert")),
                    "opposite_synced": ax_src.get("opposite_synced"),
                    "linked": bool(ax_src.get("linked")),
                    "title_show": bool(ax_src.get("title_show")),
                    "title_plain_text": ax_src.get("title_plain_text"),
                    "title_raw_text": ax_src.get("title_raw_text"),
                    "title_font_size_pt": ax_src.get("title_font_size_pt"),
                    "title_effective_physical_pt": ax_src.get("title_effective_physical_pt"),
                    "editable": bool(ax_src.get("editable")),
                    "editable_properties": list(ax_src.get("editable_properties") or []),
                    "reject_reasons": list(ax_src.get("reject_reasons") or []),
                }
                layer_axis_view[ax_name] = ax_summary
                axes_view.append(
                    {
                        **ax_summary,
                        "kind": "axis",
                        "page_short_name": p.get("short_name"),
                        "page_long_name": p.get("long_name"),
                        "layer_num": ly.get("layer_num"),
                    }
                )
            plots_view: List[Dict[str, Any]] = []
            for pl in ly.get("plots") or []:
                cp = _edit_compact_plot(pl)
                plots_view.append(cp)
                objects.append(
                    {
                        "ref": cp["ref"],
                        "kind": "plot",
                        "page_short_name": p.get("short_name"),
                        "page_long_name": p.get("long_name"),
                        "layer_num": ly.get("layer_num"),
                        "plot_num": pl.get("plot_num"),
                        "display_name": pl.get("y_long_name") or pl.get("dataset_name"),
                        "curve_kind": pl.get("kind"),
                        "line_color": pl.get("line_color"),
                        "line_width_pt": cp.get("line_width_pt"),
                        "line_style": cp.get("line_style"),
                        "symbol_color": pl.get("symbol_color"),
                        "symbol_size_pt": pl.get("symbol_size_pt"),
                        "fill_color": pl.get("fill_color"),
                        "border_color": pl.get("border_color"),
                        "border_width_pt": pl.get("border_width_pt"),
                        "editable": cp["editable"],
                        "editable_properties": cp["editable_properties"],
                        "reject_reasons": cp["reject_reasons"],
                    }
                )
            layers_view.append(
                {
                    "layer_num": ly.get("layer_num"),
                    "is_2d_cartesian": ly.get("is_2d_cartesian"),
                    "is_typography_overlay": ly.get("is_typography_overlay"),
                    "plot_count": ly.get("plot_count"),
                    "xlim": ly.get("xlim"),
                    "ylim": ly.get("ylim"),
                    "axis_objects": layer_axis_view,
                    "legend": {
                        "ref": leg_ref,
                        "show": legend.get("show"),
                        "plain_text": legend.get("plain_text"),
                        "raw_text": legend.get("raw_text"),
                        "font_size_pt": legend.get("font_size_pt"),
                        "effective_physical_pt": legend.get("effective_physical_pt"),
                        "anchor_page_pct": legend.get("anchor_page_pct"),
                        "lt_bbox_pct": legend.get("lt_bbox_pct"),
                        "bbox_page_pct": legend.get("bbox_page_pct"),
                        "position_preset": legend.get("position_preset"),
                        "editable": bool(legend.get("editable")),
                        "editable_properties": list(legend.get("editable_properties") or []),
                        "reject_reasons": list(legend.get("reject_reasons") or []),
                    },
                    "plots": plots_view,
                }
            )
        pages_view.append(
            {
                "ref": p.get("ref"),
                "page_index": p.get("page_index"),
                "short_name": p.get("short_name"),
                "long_name": p.get("long_name"),
                "pe_folder": p.get("pe_folder"),
                "width_in": p.get("width_in"),
                "height_in": p.get("height_in"),
                "layer_count": p.get("layer_count"),
                "preview": pv,
                "layers": layers_view,
            }
        )
    workbooks_view: List[Dict[str, Any]] = []
    for bname, wb_rec in (inv.get("workbooks") or {}).items():
        for sname, sh_rec in ((wb_rec or {}).get("sheets") or {}).items():
            cols = []
            for col in (sh_rec or {}).get("columns") or []:
                cols.append(
                    {
                        "short_name": col.get("short_name"),
                        "long_name": col.get("long_name"),
                        "units": col.get("units"),
                        "designation": col.get("designation"),
                        "formula": col.get("formula"),
                        "has_cell_formula": col.get("has_cell_formula"),
                        "locked_by_op": col.get("locked_by_op"),
                        "connector_locked": col.get("connector_locked"),
                        "row_count": col.get("row_count"),
                    }
                )
            workbooks_view.append({"book": bname, "sheet": sname, "columns": cols})
    revisions_view = {
        rid: {
            "parent": rec.get("parent"),
            "kind": rec.get("kind"),
            "created_at": rec.get("created_at"),
            "project_rel": rec.get("project_rel"),
            "project_sha256": rec.get("project_sha256"),
        }
        for rid, rec in (ws.get("revisions") or {}).items()
    }
    editable_targets: List[Dict[str, Any]] = []
    for obj in objects:
        if not obj.get("editable"):
            continue
        props = list(obj.get("editable_properties") or [])
        cur_map = {k: obj.get(k) for k in props if k in obj}
        editable_targets.append(
            {
                "ref": obj.get("ref"),
                "kind": "plot",
                "curve_kind": obj.get("curve_kind"),
                "display_name": obj.get("display_name"),
                "page_short_name": obj.get("page_short_name"),
                "layer_num": obj.get("layer_num"),
                "editable_properties": props,
                "current": cur_map,
            }
        )
    for leg in legends_view:
        if not leg.get("editable"):
            continue
        props = list(leg.get("editable_properties") or [])
        cur_map = {k: leg.get(k) for k in props if k in leg}
        editable_targets.append(
            {
                "ref": leg.get("ref"),
                "kind": "legend",
                "page_short_name": leg.get("page_short_name"),
                "layer_num": leg.get("layer_num"),
                "editable_properties": props,
                "current": cur_map,
            }
        )
    for ax in axes_view:
        if not ax.get("editable"):
            continue
        props = list(ax.get("editable_properties") or [])
        cur_map: Dict[str, Any] = {}
        for k in props:
            if k == "title_text":
                cur_map[k] = ax.get("title_raw_text") if ax.get("title_raw_text") is not None else ax.get("title_plain_text")
            elif k in ax:
                cur_map[k] = ax.get(k)
        editable_targets.append(
            {
                "ref": ax.get("ref"),
                "kind": "axis",
                "axis": ax.get("axis"),
                "title_name": ax.get("title_name"),
                "page_short_name": ax.get("page_short_name"),
                "layer_num": ax.get("layer_num"),
                "editable_properties": props,
                "current": cur_map,
            }
        )

    return {
        "status": "success",
        "execution_mode": "origin_native",
        "workspace_id": ws.get("workspace_id"),
        "workspace_path": str(ws_root),
        "source": {
            "path": (ws.get("source") or {}).get("path"),
            "sha256": (ws.get("source") or {}).get("sha256"),
            "unchanged_since_inspection": bool(source_unchanged),
        },
        "revision": rev,
        "current_revision": ws.get("current_revision"),
        "revisions": revisions_view,
        "inspected_fresh": bool(inspected_fresh),
        "index_bases": inv.get("index_bases"),
        "pages": pages_view,
        "objects": objects,
        "legends": legends_view,
        "axes": axes_view,
        "editable_targets": editable_targets,
        "workbooks": workbooks_view,
        "selection_policy": (
            "Display names and colors only help filtering. Object refs are revision-scoped; multiple objects may match "
            "a name/color description, in which case list the candidates for the user instead of choosing one."
        ),
    }


def inspect_edit_project(
    project_path: str | Path,
    workspace_dir: str | Path,
    *,
    workspace_id: Optional[str] = None,
    timeout_sec: float = 5.0,
) -> Dict[str, Any]:
    """Copy-first inspection of a user Origin project into a workspace revision `r0` (read-only on the source)."""
    src = pio.assert_no_symlink_lineage(project_path, label="source_project")
    ws_root = pio.assert_no_symlink_lineage(workspace_dir, label="edit_workspace")
    if not src.is_file():
        raise FileNotFoundError(f"ERR_SOURCE_NOT_FOUND: Origin project not found: {src}")
    if src.suffix.lower() not in (".opju", ".opj"):
        raise ValueError(f"ERR_SOURCE_NOT_FOUND: Expected .opju or .opj project, got '{src.suffix}' for '{src}'.")
    if not (ws_root / "workspace.json").is_file():
        pio.edit_ws_create(ws_root, src, workspace_id=workspace_id)
    with pio.edit_ws_lock(ws_root, timeout_sec=timeout_sec):
        ws = pio.edit_ws_load(ws_root, verify_files=False)
        ws, _recovered_r0 = pio.edit_ws_recover_pending_r0(ws_root, ws)
        cur_pre = ws.get("current_revision")
        if cur_pre:
            ws = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[cur_pre])
        src_rec = ws.get("source") or {}
        recorded_path = str(src_rec.get("path") or "")
        if recorded_path and os.path.normcase(str(Path(recorded_path).resolve())) != os.path.normcase(str(src)):
            raise ValueError(
                f"ERR_WORKSPACE_SOURCE_MISMATCH: Workspace '{ws.get('workspace_id')}' is bound to source "
                f"'{recorded_path}', not '{src}'. Use a new workspace directory for a different project."
            )
        recorded_sha = str(src_rec.get("sha256") or "")
        live_sha = tc.sha256_file(src)
        cur = ws.get("current_revision")
        if cur and cur in (ws.get("revisions") or {}):
            if recorded_sha and live_sha != recorded_sha:
                raise ValueError(
                    f"ERR_SOURCE_CHANGED: Source project changed since it was inspected "
                    f"(recorded {recorded_sha[:12]}..., live {live_sha[:12]}...). "
                    "Use a new workspace to inspect the updated file."
                )
            manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, cur)
            expected_scope = _edit_workspace_scope_token(ws, ws_root)
            inv_scope = str((manifest.get("inventory") or {}).get("scope_token") or "")
            if inv_scope != expected_scope:
                raise ValueError(
                    f"ERR_TARGET_SCOPE_MISMATCH: Existing workspace '{ws.get('workspace_id')}' has a legacy or "
                    f"incompatible scope ({inv_scope!r} != {expected_scope!r}); inspect the project into a fresh workspace."
                )
            return _edit_build_inspect_payload(ws_root, ws, manifest, inspected_fresh=False, source_unchanged=True)
        if ws.get("revisions"):
            raise ValueError("ERR_WORKSPACE_CORRUPT: workspace.json has revisions but no valid current_revision pointer.")

        pio.edit_ws_purge_staging(ws_root, "r0")
        staged_dir = pio.edit_ws_paths(ws_root)["staging"] / "r0"
        staged_dir.mkdir(parents=True, exist_ok=False)
        staged_proj = staged_dir / "project.opju"
        shutil.copy2(src, staged_proj)
        copied_sha = tc.sha256_file(staged_proj)
        if copied_sha != live_sha:
            pio.edit_ws_purge_staging(ws_root, "r0")
            raise RuntimeError("ERR_SOURCE_BUSY: Copy hash mismatch while staging the source project.")
        try:
            import origin_builder as ob
            with _edit_tracked_origin_session({"entered": False}) as op:
                ob.open_working_project(op, staged_proj, readonly=True)
                capture = _edit_capture_project_state(op, staged_dir, "r0")
                if not (capture.get("graphs") or []):
                    raise RuntimeError(
                        "ERR_NO_GRAPH_PAGES: The project contains no graph pages to inspect or edit."
                    )
                previews = _edit_export_previews(op, capture.get("graphs") or [], staged_dir)
        except Exception:
            pio.edit_ws_purge_staging(ws_root, "r0")
            raise
        inventory = _edit_build_inventory("r0", capture, scope_token=_edit_workspace_scope_token(ws, ws_root))
        manifest = _edit_build_manifest(
            "r0", kind="source_snapshot", parent=None, ws=ws, inventory=inventory, previews=previews
        )
        ws = pio.edit_ws_commit_revision(
            ws_root,
            ws,
            rev_id="r0",
            staged_project=staged_proj,
            manifest=manifest,
            kind="source_snapshot",
            parent=None,
            set_current=True,
        )
        return _edit_build_inspect_payload(ws_root, ws, manifest, inspected_fresh=True, source_unchanged=(tc.sha256_file(src) == live_sha))


def edit_preview_graph(workspace_dir: str | Path, revision: str, page_ref: str) -> Dict[str, Any]:
    """Return the stored thumbnail for one graph page of an existing revision (no COM, no mutation)."""
    ws_root = pio.assert_no_symlink_lineage(workspace_dir, label="edit_workspace")
    rev = pio.edit_ws_validate_revision_id(revision)
    ws = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[rev])
    manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, rev)
    inv = manifest.get("inventory") or {}
    refs = inv.get("refs") or {}
    ref = str(page_ref or "").strip()
    expected_scope = _edit_workspace_scope_token(ws, ws_root)
    inv_scope = str(inv.get("scope_token") or "")
    m_scope = re.match(r"^(w[0-9a-f]{8})-", ref)
    if m_scope and m_scope.group(1) != expected_scope:
        raise ValueError(
            f"ERR_TARGET_SCOPE_MISMATCH: Page ref '{ref}' belongs to a different workspace/source scope "
            f"(expected prefix '{expected_scope}-')."
        )
    if (not m_scope) and re.fullmatch(r"r\d+-g\d+(-l\d+-(?:p\d+|legend|axis-[xy]))?", ref):
        raise ValueError(
            f"ERR_TARGET_SCOPE_MISMATCH: Page ref '{ref}' lacks a workspace scope prefix "
            f"(expected '{expected_scope}-...')."
        )
    if inv_scope != expected_scope:
        raise ValueError(
            f"ERR_TARGET_SCOPE_MISMATCH: Revision {rev} inventory scope {inv_scope!r} is missing or does not match "
            f"workspace scope {expected_scope!r}; inspect the project into a fresh workspace."
        )
    page_idx: Optional[int] = None
    if ref in refs and isinstance(refs[ref], dict):
        page_idx = int(refs[ref].get("page_index") or 0) or None
    if page_idx is None:
        for p in inv.get("pages") or []:
            if str(p.get("short_name") or "").lower() == ref.lower():
                page_idx = int(p.get("page_index") or 0)
                break
    if page_idx is None:
        raise ValueError(
            f"ERR_PAGE_NOT_FOUND: '{page_ref}' is not a page/plot ref of revision {rev} or a page short name."
        )
    page = next((p for p in inv.get("pages") or [] if int(p.get("page_index") or 0) == page_idx), None)
    if page is None:
        raise ValueError(f"ERR_PAGE_NOT_FOUND: Page index {page_idx} is missing from revision {rev}.")
    pv = _edit_preview_payload(ws_root, rev, page, (manifest.get("previews") or {}).get(page.get("short_name")) or {})
    if not pv.get("available"):
        raise FileNotFoundError(
            f"ERR_PREVIEW_MISSING: No preview image recorded for page '{page.get('short_name')}' in revision {rev}."
        )
    return {
        "status": "success",
        "execution_mode": "offline_preview",
        "workspace_id": ws.get("workspace_id"),
        "revision": rev,
        "page_ref": page.get("ref"),
        "page_index": page.get("page_index"),
        "page_short_name": page.get("short_name"),
        "page_long_name": page.get("long_name"),
        "preview_rel": pv.get("preview_rel"),
        "preview_path": pv.get("preview_path"),
        "preview_sha256": pv.get("preview_sha256"),
        "image_included": False,
    }


def _edit_object_family(kind: Any) -> str:
    k = str(kind or "").strip().lower()
    if k in ("line", "scatter", "line_symbol", "pattern"):
        return "curve"
    if k == "legend":
        return "legend"
    if k == "axis":
        return "axis"
    return ""


def _edit_copy_source_style_values(
    src_target: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Extract verified, unambiguous style values from an inspected source target."""
    values: Dict[str, Any] = {}
    unavailable: Dict[str, str] = {}
    kind = str(src_target.get("kind") or "unknown")
    family = _edit_object_family(kind)
    if family == "curve":
        cmap_low = str(src_target.get("colormap") or "").strip().lower()
        cinc = src_target.get("colorinc")
        color_solid_ok = cmap_low in ("", "classic") and cinc in (None, 0)
        if kind in ("line", "line_symbol"):
            if not color_solid_ok:
                unavailable["line_color"] = (
                    f"source line_color uses colormap={src_target.get('colormap')!r}/colorinc={cinc!r}, "
                    "not a single solid color"
                )
            else:
                lc = src_target.get("line_color")
                try:
                    values["line_color"] = ot.normalize_hex(str(lc)) if lc else None
                except Exception:
                    values["line_color"] = None
                if values.get("line_color") is None:
                    values.pop("line_color", None)
                    unavailable["line_color"] = "source curve has no readable solid line_color"
            lw = src_target.get("line_width_pt")
            if isinstance(lw, (int, float)) and not isinstance(lw, bool) and math.isfinite(float(lw)) and float(lw) > 0.0:
                values["line_width_pt"] = round(float(lw), 4)
            else:
                unavailable["line_width_pt"] = "source curve line_width_pt is unavailable"
            ls = src_target.get("line_style")
            if isinstance(ls, str) and ls in _EDIT_LINE_STYLE_TO_CODE:
                values["line_style"] = ls
            else:
                unavailable["line_style"] = f"source curve line_style {ls!r} is unmapped or unavailable"
        if kind in ("scatter", "line_symbol"):
            if not color_solid_ok:
                unavailable["symbol_color"] = (
                    f"source symbol_color uses colormap={src_target.get('colormap')!r}/colorinc={cinc!r}, "
                    "not a single solid color"
                )
            else:
                sc = src_target.get("symbol_color")
                try:
                    values["symbol_color"] = ot.normalize_hex(str(sc)) if sc else None
                except Exception:
                    values["symbol_color"] = None
                if values.get("symbol_color") is None:
                    values.pop("symbol_color", None)
                    unavailable["symbol_color"] = "source curve has no readable solid symbol_color"
            ss = src_target.get("symbol_size_pt")
            if isinstance(ss, (int, float)) and not isinstance(ss, bool) and math.isfinite(float(ss)) and float(ss) > 0.0:
                values["symbol_size_pt"] = round(float(ss), 4)
            else:
                unavailable["symbol_size_pt"] = "source curve symbol_size_pt is unavailable"
        if kind == "pattern":
            sh_mode = src_target.get("shading_mode")
            if not color_solid_ok or (isinstance(sh_mode, int) and sh_mode != 0):
                unavailable["fill_color"] = "source bar fill_color is gradient or color-mapped, not a single solid color"
            else:
                fc = src_target.get("fill_color")
                try:
                    values["fill_color"] = ot.normalize_hex(str(fc)) if fc else None
                except Exception:
                    values["fill_color"] = None
                if values.get("fill_color") is None:
                    values.pop("fill_color", None)
                    unavailable["fill_color"] = "source bar fill_color is unavailable"
            bc = src_target.get("border_color")
            try:
                values["border_color"] = ot.normalize_hex(str(bc)) if bc else None
            except Exception:
                values["border_color"] = None
            if values.get("border_color") is None:
                values.pop("border_color", None)
                unavailable["border_color"] = "source bar border_color is unavailable"
            bw = src_target.get("border_width_pt")
            if isinstance(bw, (int, float)) and not isinstance(bw, bool) and math.isfinite(float(bw)) and float(bw) > 0.0:
                values["border_width_pt"] = round(float(bw), 4)
            else:
                unavailable["border_width_pt"] = "source bar border_width_pt is unavailable"
        return values, unavailable

    if family == "legend":
        if not bool(src_target.get("show")):
            for p in _EDIT_COPY_LEGEND_ALL_PROPS:
                unavailable[p] = "source legend is hidden"
            return values, unavailable
        raw_txt = str(src_target.get("raw_text") or "")
        if _EDIT_LEGEND_INLINE_FONT_RE.search(raw_txt):
            unavailable["font_size_pt"] = "source legend contains inline font overrides"
        else:
            fs = src_target.get("font_size_pt")
            if isinstance(fs, (int, float)) and not isinstance(fs, bool) and math.isfinite(float(fs)) and _EDIT_LEGEND_FONT_MIN_PT <= float(fs) <= _EDIT_LEGEND_FONT_MAX_PT:
                values["font_size_pt"] = round(float(fs), 4)
            else:
                unavailable["font_size_pt"] = "source legend font_size_pt is unavailable or out of range"
        pos_p = str(src_target.get("position_preset") or "")
        if pos_p in _EDIT_LEGEND_PRESETS:
            values["position_preset"] = pos_p
        elif pos_p == "custom":
            unavailable["position_preset"] = (
                "source legend position_preset is 'custom'; specify anchor_page_pct explicitly to copy coordinates"
            )
        else:
            unavailable["position_preset"] = f"source legend position_preset {pos_p!r} is unavailable"
        anch = src_target.get("anchor_page_pct")
        if (
            isinstance(anch, (list, tuple))
            and len(anch) == 2
            and not isinstance(anch[0], bool)
            and not isinstance(anch[1], bool)
            and isinstance(anch[0], (int, float))
            and isinstance(anch[1], (int, float))
            and math.isfinite(float(anch[0]))
            and math.isfinite(float(anch[1]))
        ):
            values["anchor_page_pct"] = [round(float(anch[0]), 4), round(float(anch[1]), 4)]
        else:
            unavailable["anchor_page_pct"] = "source legend anchor_page_pct is unavailable"
        return values, unavailable

    if family == "axis":
        if not bool(src_target.get("title_show")):
            unavailable["title_font_size_pt"] = "source axis title is hidden"
            return values, unavailable
        if _EDIT_LEGEND_INLINE_FONT_RE.search(str(src_target.get("title_raw_text") or "")):
            unavailable["title_font_size_pt"] = "source axis title contains inline font overrides"
            return values, unavailable
        tfs = src_target.get("title_font_size_pt")
        if isinstance(tfs, (int, float)) and not isinstance(tfs, bool) and math.isfinite(float(tfs)) and _EDIT_AXIS_FONT_MIN_PT <= float(tfs) <= _EDIT_AXIS_FONT_MAX_PT:
            values["title_font_size_pt"] = round(float(tfs), 4)
        else:
            unavailable["title_font_size_pt"] = "source axis title_font_size_pt is unavailable or out of range"
        return values, unavailable

    return values, unavailable


def _edit_target_observed_value(target: Dict[str, Any], prop: str) -> Any:
    if prop in (
        "line_color",
        "line_width_pt",
        "line_style",
        "symbol_color",
        "symbol_size_pt",
        "font_size_pt",
        "position_preset",
        "anchor_page_pct",
        "title_font_size_pt",
    ):
        return target.get(prop)
    return None


def _edit_prop_already_matches(prop: str, tgt_val: Any, src_val: Any) -> bool:
    if prop in ("line_color", "symbol_color"):
        return isinstance(tgt_val, str) and isinstance(src_val, str) and tgt_val.upper() == src_val.upper()
    if prop in ("line_width_pt", "symbol_size_pt", "font_size_pt", "title_font_size_pt"):
        return (
            isinstance(tgt_val, (int, float))
            and not isinstance(tgt_val, bool)
            and isinstance(src_val, (int, float))
            and not isinstance(src_val, bool)
            and math.isclose(float(tgt_val), float(src_val), rel_tol=0.0, abs_tol=1e-9)
        )
    if prop in ("line_style", "position_preset"):
        return str(tgt_val or "") == str(src_val or "")
    if prop == "anchor_page_pct":
        return (
            isinstance(tgt_val, (list, tuple))
            and len(tgt_val) == 2
            and isinstance(src_val, (list, tuple))
            and len(src_val) == 2
            and abs(float(tgt_val[0]) - float(src_val[0])) <= 0.05
            and abs(float(tgt_val[1]) - float(src_val[1])) <= 0.05
        )
    return False


def _edit_synthesize_copy_changes(
    target: Dict[str, Any],
    src_target: Dict[str, Any],
    src_values: Dict[str, Any],
    src_unavailable: Dict[str, str],
    req_props: Any,
) -> Tuple[List[Dict[str, Any]], List[str], List[Dict[str, Any]], Optional[Dict[str, str]]]:
    """Build validated change items for selective copy_from without copying data, limits, or titles."""
    src_family = _edit_object_family(src_target.get("kind"))
    tgt_family = _edit_object_family(target.get("kind"))
    if not src_family or src_family != tgt_family:
        return [], [], [], {
            "code": "ERR_COPY_INCOMPATIBLE_TARGET",
            "detail": (
                f"Cannot copy style from source kind {src_target.get('kind')!r} "
                f"to target kind {target.get('kind')!r}."
            ),
        }
    tgt_editable = list(target.get("editable_properties") or [])
    skipped: List[Dict[str, Any]] = []
    synthesized: List[Dict[str, Any]] = []

    if req_props is not None:
        if not isinstance(req_props, (list, tuple)) or not req_props:
            return [], [], [], {
                "code": "ERR_INVALID_CHANGES",
                "detail": "copy_from.properties must be a non-empty list of property names when provided.",
            }
        props_list: List[str] = []
        seen_p: set[str] = set()
        for raw_p in req_props:
            if not isinstance(raw_p, str) or not raw_p.strip():
                return [], [], [], {
                    "code": "ERR_INVALID_CHANGES",
                    "detail": f"copy_from.properties entries must be non-empty strings, got {raw_p!r}.",
                }
            pname = raw_p.strip()
            if pname in _EDIT_COPY_FORBIDDEN_PROPERTIES:
                return [], [], [], {
                    "code": "ERR_COPY_PROPERTY_FORBIDDEN",
                    "detail": (
                        f"Property '{pname}' cannot be copied with copy_from; only visual style properties are "
                        "copied so source data, axis limits, and title text stay independent."
                    ),
                }
            if pname not in _EDIT_ALL_ALLOWED_PROPERTIES:
                return [], [], [], {
                    "code": "ERR_UNSUPPORTED_PROPERTY",
                    "detail": f"Unsupported copy property {pname!r}.",
                }
            if pname in seen_p:
                return [], [], [], {
                    "code": "ERR_INVALID_CHANGES",
                    "detail": f"Duplicate property {pname!r} in copy_from.properties.",
                }
            seen_p.add(pname)
            props_list.append(pname)
        if "position_preset" in seen_p and "anchor_page_pct" in seen_p:
            return [], [], [], {
                "code": "ERR_CONFLICTING_CHANGES",
                "detail": "copy_from.properties cannot combine 'position_preset' and 'anchor_page_pct'.",
            }
        for pname in props_list:
            if pname not in tgt_editable:
                return [], [], [], {
                    "code": "ERR_PROPERTY_NOT_APPLICABLE",
                    "detail": f"Property '{pname}' is not editable on target '{target.get('ref')}' (kind={target.get('kind')}).",
                }
            if pname not in src_values:
                reason = src_unavailable.get(pname) or f"property '{pname}' is not available on source '{src_target.get('ref')}'"
                return [], [], [], {
                    "code": "ERR_COPY_SOURCE_UNSUPPORTED",
                    "detail": reason + ".",
                }
            src_val = src_values[pname]
            tgt_val = _edit_target_observed_value(target, pname)
            if _edit_prop_already_matches(pname, tgt_val, src_val):
                skipped.append({"property": pname, "reason": "already_matches_target", "value": src_val})
                continue
            synthesized.append({"property": pname, "expected": tgt_val, "value": src_val})
        if not synthesized:
            return [], [], skipped, {
                "code": "ERR_NO_OP",
                "detail": "All requested style properties already match the target object.",
            }
        return synthesized, [c["property"] for c in synthesized], skipped, None

    # Omitted properties: auto-select verified intersection of source & target editable styles.
    canonical = (
        _EDIT_COPY_CURVE_PROPS
        if tgt_family == "curve"
        else (_EDIT_COPY_LEGEND_AUTO_PROPS if tgt_family == "legend" else _EDIT_COPY_AXIS_PROPS)
    )
    matched_any = False
    for pname in canonical:
        if pname not in tgt_editable:
            skipped.append({"property": pname, "reason": "not_applicable_to_target"})
            continue
        if pname not in src_values:
            if tgt_family == "legend" and pname == "position_preset" and str(src_target.get("position_preset") or "") == "custom":
                skipped.append(
                    {
                        "property": pname,
                        "reason": "source_custom_position_requires_explicit_anchor_page_pct",
                    }
                )
            else:
                skipped.append(
                    {
                        "property": pname,
                        "reason": src_unavailable.get(pname) or "not_available_on_source",
                    }
                )
            continue
        src_val = src_values[pname]
        tgt_val = _edit_target_observed_value(target, pname)
        if _edit_prop_already_matches(pname, tgt_val, src_val):
            matched_any = True
            skipped.append({"property": pname, "reason": "already_matches_target", "value": src_val})
            continue
        synthesized.append({"property": pname, "expected": tgt_val, "value": src_val})
    if not synthesized:
        if matched_any:
            return [], [], skipped, {
                "code": "ERR_NO_OP",
                "detail": "All compatible style properties already match the target object.",
            }
        return [], [], skipped, {
            "code": "ERR_COPY_NO_COMPATIBLE_PROPERTIES",
            "detail": (
                f"No compatible editable style properties found between source '{src_target.get('ref')}' "
                f"(kind={src_target.get('kind')}) and target '{target.get('ref')}' (kind={target.get('kind')})."
            ),
        }
    return synthesized, [c["property"] for c in synthesized], skipped, None


def _edit_compute_plan_digest(
    *,
    workspace_id: Any,
    base_revision: Any,
    target_ref: Any,
    binding_fingerprint: Any,
    changes: Any,
    source_provenance: Any = None,
) -> str:
    digest_src: Dict[str, Any] = {
        "workspace_id": workspace_id,
        "base_revision": base_revision,
        "target_ref": target_ref,
        "binding_fingerprint": binding_fingerprint,
        "changes": changes,
    }
    if source_provenance is not None:
        digest_src["source_provenance"] = source_provenance
    return _edit_sha(digest_src)


def edit_plan_change(
    workspace_dir: str | Path,
    base_revision: str,
    target_ref: str,
    changes: Any = None,
    *,
    copy_from: Optional[Dict[str, Any]] = None,
    timeout_sec: float = 5.0,
) -> Dict[str, Any]:
    """Validate a direct edit or selective `copy_from` request and persist a bound edit plan (no COM, no writes)."""
    ws_root = pio.assert_no_symlink_lineage(workspace_dir, label="edit_workspace")
    base_rev = pio.edit_ws_validate_revision_id(base_revision)
    base_out: Dict[str, Any] = {
        "execution_mode": "offline_plan",
        "workspace_id": None,
        "base_revision": base_rev,
        "target_ref": target_ref,
        "current_revision": None,
    }
    if changes is not None and copy_from is not None:
        return {
            **base_out,
            "status": "rejected",
            "error_code": "ERR_CONFLICTING_CHANGES",
            "detail": "Provide either 'changes' or 'copy_from', not both.",
        }
    if changes is None and copy_from is None:
        return {
            **base_out,
            "status": "rejected",
            "error_code": "ERR_INVALID_CHANGES",
            "detail": "Either 'changes' or 'copy_from' must be provided.",
        }
    src_ws_root: Path = ws_root
    src_ref_s = ""
    src_rev_arg: Optional[str] = None
    copy_props_arg: Any = None
    if copy_from is not None:
        if not isinstance(copy_from, dict):
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_INVALID_CHANGES",
                "detail": "copy_from must be an object containing source_ref and optional source_workspace/source_revision/properties.",
            }
        extra_cf = sorted(k for k in copy_from.keys() if k not in _EDIT_COPY_ALLOWED_KEYS)
        if extra_cf:
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_UNKNOWN_FIELD",
                "detail": f"Unsupported fields in copy_from: {', '.join(extra_cf)}.",
            }
        src_ref_s = str(copy_from.get("source_ref") or "").strip()
        if not src_ref_s:
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_INVALID_ARGUMENT",
                "detail": "copy_from.source_ref must be an inspected object ref.",
            }
        raw_sw = copy_from.get("source_workspace")
        if raw_sw is not None and str(raw_sw).strip():
            src_ws_root = pio.assert_no_symlink_lineage(str(raw_sw), label="source_edit_workspace")
        raw_sr = copy_from.get("source_revision")
        if raw_sr is not None and str(raw_sr).strip():
            src_rev_arg = pio.edit_ws_validate_revision_id(raw_sr)
        copy_props_arg = copy_from.get("properties")

    lock_roots = sorted({ws_root.resolve(), src_ws_root.resolve()}, key=lambda p: str(p).lower())
    with contextlib.ExitStack() as lock_stack:
        for lr in lock_roots:
            lock_stack.enter_context(pio.edit_ws_lock(lr, timeout_sec=timeout_sec))
        same_ws = ws_root.resolve() == src_ws_root.resolve()
        ws_revs_to_verify = [base_rev]
        resolved_src_rev: Optional[str] = None
        if copy_from is not None:
            m_src_scope = re.match(r"^(w[0-9a-f]{8})-(r\d+)-", src_ref_s)
            if not m_src_scope:
                ws_tmp = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[base_rev])
                base_out["workspace_id"] = ws_tmp.get("workspace_id")
                base_out["current_revision"] = ws_tmp.get("current_revision")
                return {
                    **base_out,
                    "status": "rejected",
                    "error_code": "ERR_TARGET_SCOPE_MISMATCH",
                    "detail": f"Source ref '{src_ref_s}' is not a valid revision-scoped object ref.",
                }
            ref_rev = m_src_scope.group(2)
            if src_rev_arg is not None and src_rev_arg != ref_rev:
                ws_tmp = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[base_rev])
                base_out["workspace_id"] = ws_tmp.get("workspace_id")
                base_out["current_revision"] = ws_tmp.get("current_revision")
                return {
                    **base_out,
                    "status": "rejected",
                    "error_code": "ERR_TARGET_SCOPE_MISMATCH",
                    "detail": (
                        f"copy_from.source_revision {src_rev_arg!r} does not match revision {ref_rev!r} "
                        f"embedded in source_ref '{src_ref_s}'."
                    ),
                }
            resolved_src_rev = src_rev_arg or ref_rev
            if same_ws:
                ws_revs_to_verify = sorted({base_rev, resolved_src_rev})

        ws = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=ws_revs_to_verify)
        base_out["workspace_id"] = ws.get("workspace_id")
        base_out["current_revision"] = ws.get("current_revision")
        if base_rev not in (ws.get("revisions") or {}):
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_REVISION_MISSING",
                "detail": (
                    f"base_revision {base_rev!r} is not registered in this workspace "
                    f"(known revisions: {sorted((ws.get('revisions') or {}).keys())})."
                ),
            }
        manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, base_rev)
        if ws.get("current_revision") != base_rev:
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_PLAN_STALE",
                "detail": (
                    f"base_revision {base_rev} is not the current revision ({ws.get('current_revision')}); "
                    "refresh object refs with inspect-project."
                ),
            }
        inv = manifest.get("inventory") or {}
        refs = inv.get("refs") or {}
        ref_s = str(target_ref or "").strip()
        expected_scope = _edit_workspace_scope_token(ws, ws_root)
        inv_scope = str(inv.get("scope_token") or "")
        if inv_scope != expected_scope:
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_SCOPE_MISMATCH",
                "detail": (
                    f"Revision {base_rev} inventory scope {inv_scope!r} is missing or does not match workspace scope "
                    f"{expected_scope!r}; re-inspect the project into a fresh workspace."
                ),
            }
        m_scope = re.match(r"^(w[0-9a-f]{8})-", ref_s)
        if not m_scope or m_scope.group(1) != expected_scope:
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_SCOPE_MISMATCH",
                "detail": (
                    f"Object ref '{ref_s}' is not bound to this workspace/source scope "
                    f"(expected prefix '{expected_scope}-{base_rev}-...')."
                ),
            }
        if ref_s not in refs or not isinstance(refs.get(ref_s), dict):
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_NOT_FOUND",
                "detail": f"Object ref '{ref_s}' is unknown in revision {base_rev} (refs are workspace- and revision-scoped; index base is 1).",
            }
        if refs[ref_s].get("kind") not in ("plot", "legend", "axis"):
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_NOT_EDITABLE",
                "detail": (
                    f"'{ref_s}' is a page ref, not an editable curve, legend, or axis; "
                    f"use a plot ref like '{expected_scope}-{base_rev}-g1-l1-p1', "
                    f"a legend ref like '{expected_scope}-{base_rev}-g1-l1-legend', "
                    f"or an axis ref like '{expected_scope}-{base_rev}-g1-l1-axis-x'."
                ),
            }
        target = _edit_plan_target_from_ref(inv, ref_s)
        if target is None:
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_NOT_FOUND",
                "detail": f"Object ref '{ref_s}' could not be resolved against the revision inventory.",
            }
        if not target.get("editable"):
            reasons = target.get("reject_reasons") or []
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_NOT_EDITABLE",
                "detail": "; ".join(f"{r.get('code')}: {r.get('detail')}" for r in reasons) or "Target is not editable.",
                "reasons": reasons,
                "target": target,
            }

        source_provenance: Optional[Dict[str, Any]] = None
        copied_props: Optional[List[str]] = None
        skipped_props: Optional[List[Dict[str, Any]]] = None
        effective_changes: Any = changes
        if copy_from is not None:
            assert resolved_src_rev is not None
            src_ws = ws if same_ws else pio.edit_ws_load(src_ws_root, verify_files=True, verify_revisions=[resolved_src_rev])
            if resolved_src_rev not in (src_ws.get("revisions") or {}):
                return {
                    **base_out,
                    "status": "rejected",
                    "error_code": "ERR_REVISION_MISSING",
                    "detail": (
                        f"source_revision {resolved_src_rev!r} is not registered in source workspace "
                        f"{src_ws.get('workspace_id')!r}."
                    ),
                }
            if same_ws and resolved_src_rev == base_rev and src_ref_s == ref_s:
                return {
                    **base_out,
                    "status": "rejected",
                    "error_code": "ERR_NO_OP",
                    "detail": f"Source ref '{src_ref_s}' is identical to target ref '{ref_s}' in revision {base_rev}.",
                    "target": target,
                }
            src_manifest = manifest if (same_ws and resolved_src_rev == base_rev) else pio.edit_ws_read_revision_manifest(src_ws_root, src_ws, resolved_src_rev)
            src_inv = src_manifest.get("inventory") or {}
            src_refs = src_inv.get("refs") or {}
            src_expected_scope = _edit_workspace_scope_token(src_ws, src_ws_root)
            src_inv_scope = str(src_inv.get("scope_token") or "")
            if src_inv_scope != src_expected_scope or not src_ref_s.startswith(f"{src_expected_scope}-{resolved_src_rev}-"):
                return {
                    **base_out,
                    "status": "rejected",
                    "error_code": "ERR_TARGET_SCOPE_MISMATCH",
                    "detail": (
                        f"Source ref '{src_ref_s}' does not match source workspace scope "
                        f"'{src_expected_scope}-{resolved_src_rev}-...'."
                    ),
                }
            if src_ref_s not in src_refs or not isinstance(src_refs.get(src_ref_s), dict):
                return {
                    **base_out,
                    "status": "rejected",
                    "error_code": "ERR_TARGET_NOT_FOUND",
                    "detail": f"Source ref '{src_ref_s}' was not found in source revision {resolved_src_rev}.",
                }
            if src_refs[src_ref_s].get("kind") not in ("plot", "legend", "axis"):
                return {
                    **base_out,
                    "status": "rejected",
                    "error_code": "ERR_COPY_INCOMPATIBLE_TARGET",
                    "detail": f"Source ref '{src_ref_s}' has non-style kind {src_refs[src_ref_s].get('kind')!r}.",
                }
            src_target = _edit_plan_target_from_ref(src_inv, src_ref_s)
            if src_target is None:
                return {
                    **base_out,
                    "status": "rejected",
                    "error_code": "ERR_TARGET_NOT_FOUND",
                    "detail": f"Source ref '{src_ref_s}' could not be resolved against source inventory.",
                }
            src_values, src_unavailable = _edit_copy_source_style_values(src_target)
            effective_changes, copied_props, skipped_props, syn_err = _edit_synthesize_copy_changes(
                target, src_target, src_values, src_unavailable, copy_props_arg
            )
            if syn_err is not None:
                rej: Dict[str, Any] = {
                    **base_out,
                    "status": "rejected",
                    "error_code": syn_err["code"],
                    "detail": syn_err["detail"],
                    "target": target,
                }
                if skipped_props:
                    rej["skipped_properties"] = skipped_props
                return rej
            source_provenance = {
                "source_workspace_id": src_ws.get("workspace_id"),
                "source_workspace_uuid": src_ws.get("workspace_uuid"),
                "source_revision": resolved_src_rev,
                "source_ref": src_ref_s,
                "source_kind": src_target.get("kind"),
                "source_binding_fingerprint": src_target.get("binding_fingerprint"),
                "cross_workspace": not same_ws,
                "copied_properties": list(copied_props or []),
                "skipped_properties": list(skipped_props or []),
            }

        norm_changes, err = _edit_validate_changes(effective_changes, target)
        if err is not None:
            rej_val: Dict[str, Any] = {
                **base_out,
                "status": "rejected",
                "error_code": err["code"],
                "detail": err["detail"],
                "target": target,
            }
            if skipped_props:
                rej_val["skipped_properties"] = skipped_props
            return rej_val
        linked: List[Dict[str, Any]] = []
        changed_props_set = {str(ch.get("property") or "") for ch in norm_changes}
        if target.get("kind") == "legend":
            if (
                ("position_preset" in changed_props_set or "anchor_page_pct" in changed_props_set)
                and target.get("attach") != 1
            ):
                linked.append(
                    {
                        "type": "legend_coordinate_system",
                        "layer_num": target["layer_num"],
                        "note": (
                            f"Legend attachment was {target.get('attach')!r}; moving will normalize it to page-% "
                            "(Attach=1, Units=Page) while preserving Legend.Text and \\l(i) swatches verbatim."
                        ),
                    }
                )
        elif target.get("kind") == "axis":
            ax_name = str(target.get("axis") or "")
            if "limits" in changed_props_set and target.get("opposite_synced") is True:
                lim_val = next(c["value"] for c in norm_changes if c["property"] == "limits")
                linked.append(
                    {
                        "type": "opposite_axis_sync",
                        "layer_num": target["layer_num"],
                        "axis": f"{ax_name}2",
                        "note": (
                            f"Opposite axis {ax_name}2 is synchronized with {ax_name} and will move to match "
                            f"limits={lim_val}."
                        ),
                    }
                )
            if "title_text" in changed_props_set and str(target.get("title_raw_text") or "").strip().startswith("%("):
                linked.append(
                    {
                        "type": "axis_title_auto_link_decoupling",
                        "layer_num": target["layer_num"],
                        "title_name": target.get("title_name"),
                        "note": (
                            f"Axis title '{target.get('title_name')}' was linked to dynamic worksheet header "
                            f"{target.get('title_raw_text')!r}; setting static title_text replaces the formula link."
                        ),
                    }
                )
        else:
            layer_entry = _edit_find_layer_entry(inv, int(target["page_index"]), int(target["layer_num"])) or {}
            legend = layer_entry.get("legend") if isinstance(layer_entry.get("legend"), dict) else {}
            legend_raw = str(legend.get("raw_text") or "")
            swatch_tok = _edit_legend_match_plot_swatch(
                legend_raw, int(target["layer_num"]), int(target["plot_num"])
            )
            if swatch_tok and norm_changes:
                linked.append(
                    {
                        "type": "legend_line_swatch",
                        "layer_num": target["layer_num"],
                        "plot_num": target["plot_num"],
                        "note": (
                            f"Legend line sample {swatch_tok} follows the plot style automatically; "
                            "legend text and position stay unchanged."
                        ),
                    }
                )
            if (
                target.get("kind") == "line_symbol"
                and "line_color" in changed_props_set
                and "symbol_color" not in changed_props_set
            ):
                plot_rec = _edit_find_plot_entry(inv, refs[ref_s]) or {}
                if plot_rec.get("theme_symbol_edge_color_int") == -9:
                    linked.append(
                        {
                            "type": "line_symbol_color_decoupling",
                            "layer_num": target["layer_num"],
                            "plot_num": target["plot_num"],
                            "note": (
                                f"Symbol.EdgeColor was Auto (-9, following Line.Color={target.get('symbol_color')}); "
                                f"only line_color will change and symbol_color will be explicitly preserved as "
                                f"{target.get('symbol_color')}."
                            ),
                        }
                    )
        old_values = {ch["property"]: ch["expected"] for ch in norm_changes}
        new_values = {ch["property"]: ch["value"] for ch in norm_changes}
        digest = _edit_compute_plan_digest(
            workspace_id=ws.get("workspace_id"),
            base_revision=base_rev,
            target_ref=ref_s,
            binding_fingerprint=target.get("binding_fingerprint"),
            changes=norm_changes,
            source_provenance=source_provenance,
        )
        plan_id = "pl-" + digest[:16]
        plan: Dict[str, Any] = {
            "schema_version": EDIT_PLAN_SCHEMA,
            "plan_id": plan_id,
            "workspace_id": ws.get("workspace_id"),
            "workspace_path": str(ws_root),
            "base_revision": base_rev,
            "target_ref": ref_s,
            "target": target,
            "changes": norm_changes,
            "old_values": old_values,
            "new_values": new_values,
            "linked_objects": linked,
            "status": "ready",
            "created_at": _edit_now_iso(),
            "request_digest": digest,
        }
        if source_provenance is not None:
            plan["source_provenance"] = source_provenance
        plan_path = pio.edit_ws_save_plan(ws_root, plan)
        out_res: Dict[str, Any] = {
            **base_out,
            "status": "success",
            "plan_id": plan_id,
            "plan_path": str(plan_path),
            "plan_digest": digest,
            "target": target,
            "changes": norm_changes,
            "old_values": old_values,
            "new_values": new_values,
            "linked_objects": linked,
        }
        if source_provenance is not None:
            out_res["source_provenance"] = source_provenance
            out_res["copied_properties"] = list(copied_props or [])
            out_res["skipped_properties"] = list(skipped_props or [])
        return out_res


def _edit_apply_live_change(
    op: Any,
    gp: Any,
    layer_num: int,
    plot_num: int,
    change: Dict[str, Any],
    *,
    kind: str = "line",
    cur_props: Optional[Dict[str, Any]] = None,
) -> None:
    """Apply a single validated change (delegates to `_edit_apply_live_changes`)."""
    _edit_apply_live_changes(op, gp, layer_num, plot_num, [change], kind=kind, cur_props=cur_props or {})


def _edit_apply_live_changes(
    op: Any,
    gp: Any,
    layer_num: int,
    plot_num: int,
    changes: Sequence[Dict[str, Any]],
    *,
    kind: str,
    cur_props: Dict[str, Any],
) -> None:
    import origin_builder as ob

    ob.activate_layer(op, gp, layer_num)
    gl = gp[layer_num - 1]
    ch_map: Dict[str, Any] = {}
    for ch in changes:
        prop = str(ch.get("property") or "")
        if prop not in _EDIT_ALLOWED_PROPERTIES:
            raise ValueError(f"ERR_UNSUPPORTED_PROPERTY: Unsupported edit property {prop!r}.")
        ch_map[prop] = ch.get("value")
    if not ch_map:
        return
    parts: List[str] = [f"range __so_ed_rp = [{gp.name}]{int(layer_num)}!{int(plot_num)};"]
    if kind == "line_symbol":
        if "line_color" in ch_map or "symbol_color" in ch_map:
            final_line = str(ch_map.get("line_color") or cur_props.get("line_color") or "")
            final_sym = str(ch_map.get("symbol_color") or cur_props.get("symbol_color") or "")
            if not final_line or not final_sym:
                raise ValueError("ERR_PLOT_READBACK_UNKNOWN: Missing live color state before applying line_symbol color change.")
            # On line_symbol plots, `set -c` writes both Symbol.EdgeColor and Line.Color, whereas `set -cl` writes
            # only Line.Color. Writing `-c <sym>` first then `-cl <line>` decouples Auto (-9) and guarantees zero cross-talk.
            parts.append(f"set __so_ed_rp -c {_edit_hex_to_lt_color(final_sym)};")
            parts.append(f"set __so_ed_rp -cl {_edit_hex_to_lt_color(final_line)};")
        if "line_width_pt" in ch_map:
            parts.append(f"set __so_ed_rp -w {int(round(float(ch_map['line_width_pt']) * 500.0))};")
        if "line_style" in ch_map:
            parts.append(f"set __so_ed_rp -d {int(_EDIT_LINE_STYLE_TO_CODE[str(ch_map['line_style'])])};")
        if "symbol_size_pt" in ch_map:
            parts.append(f"set __so_ed_rp -z {float(ch_map['symbol_size_pt']):g};")
    elif kind == "scatter":
        if "symbol_color" in ch_map:
            parts.append(f"set __so_ed_rp -c {_edit_hex_to_lt_color(str(ch_map['symbol_color']))};")
        if "symbol_size_pt" in ch_map:
            parts.append(f"set __so_ed_rp -z {float(ch_map['symbol_size_pt']):g};")
    elif kind == "line":
        if "line_color" in ch_map:
            parts.append(f"set __so_ed_rp -c {_edit_hex_to_lt_color(str(ch_map['line_color']))};")
        if "line_width_pt" in ch_map:
            parts.append(f"set __so_ed_rp -w {int(round(float(ch_map['line_width_pt']) * 500.0))};")
        if "line_style" in ch_map:
            parts.append(f"set __so_ed_rp -d {int(_EDIT_LINE_STYLE_TO_CODE[str(ch_map['line_style'])])};")
    elif kind == "pattern":
        dp = gl.plot_list()[int(plot_num) - 1]
        dp_obj = getattr(dp, "obj", None)
        tr = getattr(dp_obj, "Theme", None) if dp_obj is not None else None
        pat = getattr(tr, "Pattern", None) if tr is not None else None
        if pat is None:
            raise ValueError("ERR_PLOT_READBACK_UNKNOWN: Bar plot lacks Theme.Pattern node.")
        if "fill_color" in ch_map:
            fill_node = getattr(pat, "Fill", None)
            if fill_node is None:
                raise ValueError("ERR_PLOT_READBACK_UNKNOWN: Bar plot lacks Theme.Pattern.Fill node.")
            fill_node.SetIntValue(int(ot.hex_to_origin_rgb_int(str(ch_map["fill_color"]))), "FillColor")
            fill_node.SetIntValue(0, "ShadingMode")
        if "border_color" in ch_map or "border_width_pt" in ch_map:
            bdr_node = getattr(pat, "Border", None)
            if bdr_node is None:
                raise ValueError("ERR_PLOT_READBACK_UNKNOWN: Bar plot lacks Theme.Pattern.Border node.")
            if "border_color" in ch_map:
                bdr_node.SetIntValue(int(ot.hex_to_origin_rgb_int(str(ch_map["border_color"]))), "Color")
            if "border_width_pt" in ch_map:
                bdr_node.SetDoubleValue(float(ch_map["border_width_pt"]), "Width")
        dp_obj.Theme = tr
        return
    else:
        raise ValueError(f"ERR_PLOT_KIND_UNSUPPORTED: Unsupported curve kind {kind!r}.")
    parts.append("del -v __so_ed_rp;")
    gl.lt_exec(" ".join(parts))


def _edit_verify_readback(plan: Dict[str, Any], style_rec: Dict[str, Any], live: Dict[str, Any]) -> Tuple[bool, List[Dict[str, Any]]]:
    kind = str(live.get("kind") or (plan.get("target") or {}).get("kind") or "line")
    resolved = _edit_resolve_plot_props(kind, style_rec, live)
    checks: List[Dict[str, Any]] = []
    ok = True
    for ch in plan.get("changes") or []:
        prop = str(ch.get("property") or "")
        if prop in ("line_color", "symbol_color", "fill_color", "border_color"):
            got = resolved.get(prop)
            good = isinstance(got, str) and ot.normalize_hex(got) == ch.get("value")
            checks.append({"property": prop, "expected": ch.get("value"), "observed": got, "ok": bool(good)})
        elif prop in ("line_width_pt", "border_width_pt"):
            got = resolved.get(prop)
            good = (
                isinstance(got, (int, float))
                and not isinstance(got, bool)
                and abs(float(got) - float(ch.get("value"))) <= 0.02
            )
            checks.append({"property": prop, "expected": ch.get("value"), "observed": got, "ok": bool(good)})
        elif prop == "line_style":
            got = resolved.get("line_style")
            good = isinstance(got, str) and got == ch.get("value")
            checks.append({"property": "line_style", "expected": ch.get("value"), "observed": got, "ok": bool(good)})
        elif prop == "symbol_size_pt":
            got = resolved.get("symbol_size_pt")
            good = (
                isinstance(got, (int, float))
                and not isinstance(got, bool)
                and abs(float(got) - float(ch.get("value"))) <= _EDIT_SYMBOL_SIZE_TOL_PT
            )
            checks.append({"property": "symbol_size_pt", "expected": ch.get("value"), "observed": got, "ok": bool(good)})
        else:
            good = False
            checks.append({"property": prop, "expected": ch.get("value"), "observed": None, "ok": False})
        ok = ok and bool(good)
    return ok, checks


def _edit_apply_legend_live_changes(
    op: Any,
    gp: Any,
    layer_num: int,
    changes: Sequence[Dict[str, Any]],
    *,
    rect_page_pct: Any,
) -> Dict[str, Any]:
    import origin_builder as ob

    ob.activate_layer(op, gp, layer_num)
    gl = gp[layer_num - 1]
    go = None
    for item in gl.obj.GraphObjects:
        if str(getattr(item, "Name", "") or "").strip().lower() == "legend":
            go = item
            break
    if go is None:
        raise ValueError(f"ERR_LEGEND_NOT_FOUND: Legend object missing on '{gp.name}' layer {layer_num}.")
    orig_raw_text = str(getattr(go, "Text", "") or "")
    ch_map = {str(ch.get("property") or ""): ch.get("value") for ch in changes}
    applied_meta: Dict[str, Any] = {"orig_raw_text": orig_raw_text}

    if "font_size_pt" in ch_map:
        fval = float(ch_map["font_size_pt"])
        gl.lt_exec(f"Legend.fsize={fval:.4g};")
        op.wait("r")

    if "position_preset" in ch_map:
        preset = str(ch_map["position_preset"])
        pw_lt = oc.lt_float_safe(op, "page.width")
        ph_lt = oc.lt_float_safe(op, "page.height")
        wd = oc.lt_float_safe(op, "Legend.width")
        ht = oc.lt_float_safe(op, "Legend.height")
        if not all(v is not None and math.isfinite(v) and float(v) > 0.0 for v in (pw_lt, ph_lt, wd, ht)):
            raise RuntimeError("ERR_LEGEND_READBACK_UNKNOWN: Could not read live Legend dimensions before corner placement.")
        live_size = [round(float(wd) / float(pw_lt) * 100.0, 3), round(float(ht) / float(ph_lt) * 100.0, 3)]
        anch_xy, err_pos = _edit_compute_legend_corner_anchor(rect_page_pct, live_size, preset)
        if err_pos or anch_xy is None:
            raise RuntimeError(err_pos or "ERR_LEGEND_MOVE_FAILED: Could not compute corner anchor.")
        try:
            aln_cur = _edit_theme_child(go.Theme, "Alignment")
            cur_h_al = _edit_theme_node_int(aln_cur, "Horizontal")
        except Exception:
            cur_h_al = 0
        if cur_h_al == 1:
            left_lu = (float(anch_xy[0]) / 100.0) * float(pw_lt)
            top_lu = (float(anch_xy[1]) / 100.0) * float(ph_lt)
            gl.lt_exec(f"Legend.attach=1; Legend.left={left_lu:.2f}; Legend.top={top_lu:.2f};")
        else:
            ok_pos = oc.set_grobj_page_pct(
                op, gp.name, layer_num - 1, "Legend", float(anch_xy[0]), float(anch_xy[1]), left_pct=float(anch_xy[0])
            )
            if not ok_pos:
                raise RuntimeError("ERR_LEGEND_MOVE_FAILED: set_grobj_page_pct returned False for Legend.")
        applied_meta["computed_anchor_page_pct"] = [anch_xy[0], anch_xy[1]]
        op.wait("r")
    elif "anchor_page_pct" in ch_map:
        anch = ch_map["anchor_page_pct"]
        ok_pos = oc.set_grobj_page_pct(
            op, gp.name, layer_num - 1, "Legend", float(anch[0]), float(anch[1]), left_pct=float(anch[0])
        )
        if not ok_pos:
            raise RuntimeError("ERR_LEGEND_MOVE_FAILED: set_grobj_page_pct returned False for Legend.")
        applied_meta["computed_anchor_page_pct"] = [float(anch[0]), float(anch[1])]
        op.wait("r")

    after_raw_text = str(getattr(go, "Text", "") or "")
    if after_raw_text != orig_raw_text:
        raise RuntimeError(
            f"ERR_LEGEND_TEXT_MUTATED: Legend.Text changed during native edit ({orig_raw_text!r} -> {after_raw_text!r})."
        )
    return applied_meta


def _edit_verify_legend_readback(
    plan: Dict[str, Any],
    live_after: Dict[str, Any],
    *,
    orig_raw_text: str,
    rect_page_pct: Any,
    computed_anchor: Optional[Sequence[float]] = None,
) -> Tuple[bool, List[Dict[str, Any]]]:
    checks: List[Dict[str, Any]] = []
    txt_ok = str(live_after.get("raw_text") or "") == orig_raw_text
    checks.append(
        {
            "property": "raw_text_preserved",
            "expected": orig_raw_text,
            "observed": live_after.get("raw_text"),
            "ok": txt_ok,
        }
    )
    ok = txt_ok
    pos_preset_after = _edit_infer_legend_position_preset(rect_page_pct, live_after.get("lt_bbox_pct"))
    for ch in plan.get("changes") or []:
        prop = str(ch.get("property") or "")
        val = ch.get("value")
        if prop == "font_size_pt":
            got = live_after.get("font_size_pt")
            good = (
                isinstance(got, (int, float))
                and not isinstance(got, bool)
                and abs(float(got) - float(val)) <= _EDIT_LEGEND_FONT_TOL_PT
            )
            checks.append({"property": "font_size_pt", "expected": val, "observed": got, "ok": bool(good)})
        elif prop == "position_preset":
            good = pos_preset_after == val
            chk: Dict[str, Any] = {
                "property": "position_preset",
                "expected": val,
                "observed": pos_preset_after,
            }
            if isinstance(computed_anchor, (list, tuple)) and len(computed_anchor) == 2:
                lt_bb_after = live_after.get("lt_bbox_pct")
                if (
                    live_after.get("h_align") == 1
                    and isinstance(lt_bb_after, (list, tuple))
                    and len(lt_bb_after) == 4
                ):
                    got_a = [round(float(lt_bb_after[0]), 2), round(float(lt_bb_after[1]), 2)]
                else:
                    got_a = live_after.get("anchor_page_pct")
                anch_ok = (
                    isinstance(got_a, (list, tuple))
                    and len(got_a) == 2
                    and abs(float(got_a[0]) - float(computed_anchor[0])) <= _EDIT_LEGEND_POS_TOL_PCT
                    and abs(float(got_a[1]) - float(computed_anchor[1])) <= _EDIT_LEGEND_POS_TOL_PCT
                )
                good = good and bool(anch_ok)
                chk["computed_anchor"] = list(computed_anchor)
                chk["observed_anchor"] = got_a
            chk["ok"] = bool(good)
            checks.append(chk)
        elif prop == "anchor_page_pct":
            got_a = live_after.get("anchor_page_pct")
            good = (
                isinstance(got_a, (list, tuple))
                and len(got_a) == 2
                and abs(float(got_a[0]) - float(val[0])) <= _EDIT_LEGEND_POS_TOL_PCT
                and abs(float(got_a[1]) - float(val[1])) <= _EDIT_LEGEND_POS_TOL_PCT
            )
            checks.append({"property": "anchor_page_pct", "expected": val, "observed": got_a, "ok": bool(good)})
        else:
            good = False
            checks.append({"property": prop, "expected": val, "observed": None, "ok": False})
        ok = ok and bool(good)
    return ok, checks


def _edit_apply_axis_live_changes(
    op: Any,
    gp: Any,
    layer_num: int,
    axis_name: str,
    changes: Sequence[Dict[str, Any]],
    *,
    title_name: Optional[str] = None,
) -> Dict[str, Any]:
    import origin_builder as ob

    ob.activate_layer(op, gp, layer_num)
    gl = gp[layer_num - 1]
    gnm = str(title_name or _EDIT_AXIS_TITLE_OBJ[axis_name])
    ch_map = {str(ch.get("property") or ""): ch.get("value") for ch in changes}
    meta: Dict[str, Any] = {"axis": axis_name, "title_name": gnm}

    if "limits" in ch_map:
        lo, hi = ch_map["limits"]
        gl.axis(axis_name).limits = (float(lo), float(hi))
        op.wait("r")

    if "title_text" in ch_map or "title_font_size_pt" in ch_map:
        go = None
        for item in gl.obj.GraphObjects:
            if str(getattr(item, "Name", "") or "").strip() == gnm:
                go = item
                break
        if go is None:
            raise ValueError(f"ERR_AXIS_TITLE_NOT_FOUND: Axis title '{gnm}' missing on '{gp.name}' layer {layer_num}.")
        if "title_text" in ch_map:
            go.Text = str(ch_map["title_text"])
        if "title_font_size_pt" in ch_map:
            fval = float(ch_map["title_font_size_pt"])
            gl.lt_exec(f"{gnm}.fsize={fval:.4g};")
        op.wait("r")
    return meta


def _edit_verify_axis_readback(
    plan: Dict[str, Any],
    live_lay_snap: Dict[str, Any],
    live_axis_after: Dict[str, Any],
    axis_name: str,
) -> Tuple[bool, List[Dict[str, Any]]]:
    checks: List[Dict[str, Any]] = []
    ok = True
    t_live = ((live_axis_after.get("titles") or {}).get(axis_name)) if isinstance(live_axis_after.get("titles"), dict) else {}
    if not isinstance(t_live, dict):
        t_live = {}
    lim_obs = live_lay_snap.get(f"{axis_name}lim")
    inv_obs = bool(live_lay_snap.get(f"{axis_name}_invert"))
    if isinstance(lim_obs, (list, tuple)) and len(lim_obs) == 2:
        try:
            if float(lim_obs[0]) > float(lim_obs[1]):
                inv_obs = True
        except (TypeError, ValueError):
            pass
    for ch in plan.get("changes") or []:
        prop = str(ch.get("property") or "")
        val = ch.get("value")
        if prop == "limits":
            want_inv = float(val[0]) > float(val[1])
            good = (
                _edit_limits_close(
                    lim_obs,
                    val,
                    rel_tol=_EDIT_AXIS_LIMIT_READBACK_REL_TOL,
                    zero_span_tol=_EDIT_AXIS_LIMIT_READBACK_ZERO_SPAN_TOL,
                    span_cap_tol=_EDIT_AXIS_LIMIT_READBACK_SPAN_CAP_TOL,
                )
                and inv_obs == want_inv
            )
            checks.append({"property": "limits", "expected": val, "observed": lim_obs, "invert": inv_obs, "ok": bool(good)})
        elif prop == "title_text":
            got_txt = t_live.get("raw_text")
            good = got_txt == val
            checks.append({"property": "title_text", "expected": val, "observed": got_txt, "ok": bool(good)})
        elif prop == "title_font_size_pt":
            got_fs = t_live.get("font_size_pt")
            good = (
                isinstance(got_fs, (int, float))
                and not isinstance(got_fs, bool)
                and abs(float(got_fs) - float(val)) <= _EDIT_AXIS_FONT_TOL_PT
            )
            checks.append({"property": "title_font_size_pt", "expected": val, "observed": got_fs, "ok": bool(good)})
        else:
            good = False
            checks.append({"property": prop, "expected": val, "observed": None, "ok": False})
        ok = ok and bool(good)
    return ok, checks


def _edit_target_applied(plan: Dict[str, Any], cand_inv: Dict[str, Any]) -> bool:
    target = plan.get("target") or {}
    t_kind = str(target.get("kind") or "")
    if t_kind == "legend":
        ly = _edit_find_layer_entry(
            cand_inv, int(target.get("page_index") or 0), int(target.get("layer_num") or 0)
        )
        if ly is None or not isinstance(ly.get("legend"), dict):
            return False
        leg = ly["legend"]
        if str(leg.get("raw_text") or "") != str(target.get("raw_text") or ""):
            return False
        for ch in plan.get("changes") or []:
            prop = str(ch.get("property") or "")
            val = ch.get("value")
            if prop == "font_size_pt":
                got = leg.get("font_size_pt")
                if not isinstance(got, (int, float)) or isinstance(got, bool) or abs(float(got) - float(val)) > _EDIT_LEGEND_FONT_TOL_PT:
                    return False
            elif prop == "position_preset":
                if leg.get("position_preset") != val:
                    return False
            elif prop == "anchor_page_pct":
                got_a = leg.get("anchor_page_pct")
                if (
                    not isinstance(got_a, (list, tuple))
                    or len(got_a) != 2
                    or abs(float(got_a[0]) - float(val[0])) > _EDIT_LEGEND_POS_TOL_PCT
                    or abs(float(got_a[1]) - float(val[1])) > _EDIT_LEGEND_POS_TOL_PCT
                ):
                    return False
            else:
                return False
        return True
    if t_kind == "axis":
        ly = _edit_find_layer_entry(
            cand_inv, int(target.get("page_index") or 0), int(target.get("layer_num") or 0)
        )
        ax_name = str(target.get("axis") or "")
        ax_obj = ((ly.get("axis_objects") or {}).get(ax_name)) if (ly and isinstance(ly.get("axis_objects"), dict)) else None
        if not isinstance(ax_obj, dict):
            return False
        for ch in plan.get("changes") or []:
            prop = str(ch.get("property") or "")
            val = ch.get("value")
            if prop == "limits":
                if not _edit_limits_close(
                    ax_obj.get("limits"),
                    val,
                    rel_tol=_EDIT_AXIS_LIMIT_READBACK_REL_TOL,
                    zero_span_tol=_EDIT_AXIS_LIMIT_READBACK_ZERO_SPAN_TOL,
                    span_cap_tol=_EDIT_AXIS_LIMIT_READBACK_SPAN_CAP_TOL,
                ):
                    return False
                if bool(ax_obj.get("invert")) != (float(val[0]) > float(val[1])):
                    return False
            elif prop == "title_text":
                if ax_obj.get("title_raw_text") != val:
                    return False
            elif prop == "title_font_size_pt":
                got_fs = ax_obj.get("title_font_size_pt")
                if not isinstance(got_fs, (int, float)) or isinstance(got_fs, bool) or abs(float(got_fs) - float(val)) > _EDIT_AXIS_FONT_TOL_PT:
                    return False
            else:
                return False
        return True
    found = None
    for p in cand_inv.get("pages") or []:
        if int(p.get("page_index") or 0) != int(target.get("page_index") or 0):
            continue
        for ly in p.get("layers") or []:
            if int(ly.get("layer_num") or 0) != int(target.get("layer_num") or 0):
                continue
            for pl in ly.get("plots") or []:
                if int(pl.get("plot_num") or 0) == int(target.get("plot_num") or 0):
                    found = pl
    if found is None:
        return False
    for ch in plan.get("changes") or []:
        prop = str(ch.get("property") or "")
        if prop in ("line_color", "symbol_color", "fill_color", "border_color"):
            got = found.get(prop)
            if not isinstance(got, str) or ot.normalize_hex(got) != ch.get("value"):
                return False
        elif prop in ("line_width_pt", "border_width_pt"):
            got = found.get(prop)
            if not isinstance(got, (int, float)) or isinstance(got, bool) or abs(float(got) - float(ch.get("value"))) > 0.02:
                return False
        elif prop == "line_style":
            got = found.get("line_style")
            if got is None and isinstance(found.get("line_style_code"), int):
                got = _EDIT_CODE_TO_LINE_STYLE.get(int(found["line_style_code"]))
            if got != ch.get("value"):
                return False
        elif prop == "symbol_size_pt":
            got = found.get("symbol_size_pt")
            if not isinstance(got, (int, float)) or isinstance(got, bool) or abs(float(got) - float(ch.get("value"))) > _EDIT_SYMBOL_SIZE_TOL_PT:
                return False
        else:
            return False
    return True


def _edit_reconcile_axis_audit_gsnap(
    gsnap: Dict[str, Any],
    *,
    base_inv: Optional[Dict[str, Any]],
    plan: Optional[Dict[str, Any]],
    page_index: int,
    prior_reconciled: Optional[Dict[str, Any]] = None,
    out_reconciled: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Reconcile phantom UNITS_SCALE axis-title shifts along edited limits axes across revisions.

    Changing layer limits moves Origin UNITS_SCALE title anchors in the edited axis
    coordinate while real rendered pixels keep the frame-anchored title inside the page.
    Once a limits edit triggers this shift on a page/layer, later reopened snapshots of
    other edits also observe those shifted cached anchors, so prior pre-drift baselines
    must be carried forward by revision. Always preserve real rendered width/height (bbox
    span) and any non-reconciled coordinates so genuine text overflows still fail.
    """
    if not isinstance(gsnap, dict):
        return gsnap

    def _num_seq(seq: Any, length: int) -> bool:
        return (
            isinstance(seq, (list, tuple))
            and len(seq) == length
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in seq)
        )

    page_short_name = str(gsnap.get("short_name") or gsnap.get("graph_name") or "").strip()
    norm_prior = _edit_normalize_reconciled_axis_titles(prior_reconciled)
    page_targets: Dict[str, Dict[str, Dict[str, float]]] = copy.deepcopy(norm_prior.get(page_short_name) or {})

    target_meta = (plan.get("target") or {}) if isinstance(plan, dict) else {}
    is_axis_edit_for_page = (
        isinstance(plan, dict)
        and isinstance(base_inv, dict)
        and str(target_meta.get("kind") or "") == "axis"
        and int(target_meta.get("page_index") or 0) == int(page_index)
        and str(target_meta.get("axis") or "") in ("x", "y")
    )
    is_limits_edit_for_page = is_axis_edit_for_page and any(
        isinstance(ch, dict) and ch.get("property") == "limits" for ch in (plan.get("changes") or [])
    )
    is_title_edit_for_page = is_axis_edit_for_page and any(
        isinstance(ch, dict) and ch.get("property") in ("title_text", "title_font_size_pt") for ch in (plan.get("changes") or [])
    )
    if is_limits_edit_for_page or is_title_edit_for_page:
        ax = str(target_meta.get("axis") or "")
        target_lnum = int(target_meta.get("layer_num") or 0)
        target_title_nm = str(target_meta.get("title_name") or _EDIT_AXIS_TITLE_OBJ.get(ax, ""))
        if target_lnum > 0:
            base_layer = _edit_find_layer_entry(base_inv, int(page_index), target_lnum) or {}
            base_vos = base_layer.get("visual_objects") or []
            base_by_name = {
                str(v.get("name") or ""): v
                for v in base_vos
                if isinstance(v, dict)
                and str(v.get("kind") or "").lower() == "axis_title"
                and str(v.get("name") or "") in ("XB", "YL", "XT", "YR")
            }
            dim_idx = 0 if ax == "x" else 1
            t_lay_key = str(target_lnum)
            lay_rec = page_targets.setdefault(t_lay_key, {})
            for lay in gsnap.get("layers") or []:
                if not isinstance(lay, dict) or int(lay.get("layer_num") or 0) != target_lnum:
                    continue
                rect = lay.get("rect_page_pct") if _num_seq(lay.get("rect_page_pct"), 4) else base_layer.get("rect_page_pct")
                axis_center = (float(rect[dim_idx]) + 0.5 * float(rect[dim_idx + 2])) if _num_seq(rect, 4) else None
                if is_limits_edit_for_page:
                    for vo in lay.get("visual_objects") or []:
                        if (
                            not isinstance(vo, dict)
                            or str(vo.get("kind") or "").lower() != "axis_title"
                            or str(vo.get("name") or "") not in ("XB", "YL", "XT", "YR")
                        ):
                            continue
                        vo_name = str(vo.get("name") or "")
                        vo_axes = lay_rec.setdefault(vo_name, {})
                        if ax in vo_axes:
                            continue
                        b_vo = base_by_name.get(vo_name)
                        if isinstance(b_vo, dict) and _num_seq(b_vo.get("anchor_page_pct"), 2):
                            vo_axes[ax] = round(float(b_vo["anchor_page_pct"][dim_idx]), 4)
                        elif axis_center is not None and (
                            (ax == "x" and vo_name in ("XB", "XT")) or (ax == "y" and vo_name in ("YL", "YR"))
                        ):
                            vo_axes[ax] = round(float(axis_center), 4)
                if _num_seq(rect, 4):
                    fl_r, ft_r, fw_r, fh_r = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
                    ax_titles_base = base_layer.get("axis_titles") if isinstance(base_layer.get("axis_titles"), dict) else {}
                    ax_titles_cur = lay.get("axis_titles") if isinstance(lay.get("axis_titles"), dict) else {}
                    if is_limits_edit_for_page:
                        placeholder_defaults = (
                            (("YL", max(2.0, fl_r - 8.5)), ("YR", min(98.0, fl_r + fw_r + 8.5)))
                            if ax == "x"
                            else (("XB", min(98.0, ft_r + fh_r + 8.5)), ("XT", max(2.0, ft_r - 8.5)))
                        )
                        for p_name, p_default_val in placeholder_defaults:
                            if p_name in lay_rec and ax in lay_rec[p_name]:
                                continue
                            t_meta = ax_titles_base.get(p_name) or ax_titles_cur.get(p_name)
                            if not isinstance(t_meta, dict) or not bool(t_meta.get("show", True)):
                                continue
                            raw_t = str(t_meta.get("raw_text") or "").strip()
                            if raw_t.startswith("%(?"):
                                lay_rec.setdefault(p_name, {})[ax] = round(float(p_default_val), 4)
                    # When decoupling an auto-linked opposite/template placeholder (`YR`/`XT`/`YL`/`XB` with `%(?...`)
                    # whose cached UNITS_SCALE anchor lies far outside the page (e.g. Origin doubley template YR x=471%),
                    # reconcile its perpendicular anchor to the frame edge while preserving real rendered bbox span.
                    if is_title_edit_for_page and target_title_nm in ("XB", "YL", "XT", "YR"):
                        b_tmeta = ax_titles_base.get(target_title_nm) if isinstance(ax_titles_base.get(target_title_nm), dict) else {}
                        was_placeholder = str(b_tmeta.get("raw_text") or "").strip().startswith("%(?")
                        if was_placeholder:
                            perp_ax = "x" if target_title_nm in ("YL", "YR") else "y"
                            perp_idx = 0 if perp_ax == "x" else 1
                            perp_default = {
                                "YL": max(2.0, fl_r - 8.5),
                                "YR": min(98.0, fl_r + fw_r + 8.5),
                                "XB": min(98.0, ft_r + fh_r + 8.5),
                                "XT": max(2.0, ft_r - 8.5),
                            }[target_title_nm]
                            for vo in lay.get("visual_objects") or []:
                                if (
                                    isinstance(vo, dict)
                                    and str(vo.get("kind") or "").lower() == "axis_title"
                                    and str(vo.get("name") or "") == target_title_nm
                                    and _num_seq(vo.get("anchor_page_pct"), 2)
                                ):
                                    obs_p = float(vo["anchor_page_pct"][perp_idx])
                                    if obs_p < -2.5 or obs_p > 102.5:
                                        lay_rec.setdefault(target_title_nm, {})[perp_ax] = round(float(perp_default), 4)
                                    break
            if not lay_rec:
                page_targets.pop(t_lay_key, None)

    if not page_targets:
        return gsnap

    if out_reconciled is not None and page_short_name:
        out_reconciled[page_short_name] = copy.deepcopy(page_targets)

    new_layers: List[Any] = []
    changed = False
    for lay in gsnap.get("layers") or []:
        if not isinstance(lay, dict):
            new_layers.append(lay)
            continue
        lkey = str(int(lay.get("layer_num") or 0))
        lay_targets = page_targets.get(lkey)
        if not lay_targets:
            new_layers.append(lay)
            continue
        new_vos: List[Any] = []
        layer_changed = False
        for vo in lay.get("visual_objects") or []:
            if (
                not isinstance(vo, dict)
                or str(vo.get("kind") or "").lower() != "axis_title"
                or str(vo.get("name") or "") not in ("XB", "YL", "XT", "YR")
            ):
                new_vos.append(vo)
                continue
            vo_name = str(vo.get("name") or "")
            vo_axes = lay_targets.get(vo_name)
            if not vo_axes:
                new_vos.append(vo)
                continue
            c_anch = list(vo["anchor_page_pct"]) if _num_seq(vo.get("anchor_page_pct"), 2) else None
            c_bb = list(vo["bbox_page_pct"]) if _num_seq(vo.get("bbox_page_pct"), 4) else None
            if c_anch is None and c_bb is None:
                new_vos.append(vo)
                continue
            vo_changed = False
            for dim_ax in ("x", "y"):
                if dim_ax not in vo_axes:
                    continue
                target_val = float(vo_axes[dim_ax])
                dim_idx = 0 if dim_ax == "x" else 1
                bb_lo_idx, bb_hi_idx = (0, 2) if dim_ax == "x" else (1, 3)
                if c_anch is not None:
                    cur_val = float(c_anch[dim_idx])
                else:
                    cur_val = 0.5 * (float(c_bb[bb_lo_idx]) + float(c_bb[bb_hi_idx]))
                delta = target_val - cur_val
                if abs(delta) <= 1e-4:
                    continue
                if c_anch is not None:
                    c_anch[dim_idx] = round(target_val, 4)
                if c_bb is not None:
                    c_bb[bb_lo_idx] = round(float(c_bb[bb_lo_idx]) + delta, 4)
                    c_bb[bb_hi_idx] = round(float(c_bb[bb_hi_idx]) + delta, 4)
                vo_changed = True
            if not vo_changed:
                new_vos.append(vo)
                continue
            new_vo = dict(vo)
            if c_anch is not None:
                new_vo["anchor_page_pct"] = c_anch
            if c_bb is not None:
                new_vo["bbox_page_pct"] = c_bb
            new_vos.append(new_vo)
            layer_changed = True
            changed = True
        if layer_changed:
            new_layers.append({**lay, "visual_objects": new_vos})
        else:
            new_layers.append(lay)
    if not changed:
        return gsnap
    return {**gsnap, "layers": new_layers}


def _edit_audit_reopened(
    cand_inv: Dict[str, Any],
    capture: Dict[str, Any],
    saved_path: str | Path,
    previews: Dict[str, Any],
    *,
    base_inv: Optional[Dict[str, Any]] = None,
    plan: Optional[Dict[str, Any]] = None,
    base_reconciled_axis_titles: Optional[Dict[str, Any]] = None,
    out_reconciled: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    try:
        import validator as _val_mod

        audit_fn = getattr(_val_mod, "audit_rendered_deliverables", None)
    except Exception as exc:
        return {
            "passed": False,
            "status": "error",
            "blocking_errors": [{"code": "ERR_AUDIT_UNAVAILABLE", "detail": str(exc)}],
            "warnings": [],
            "warning_count": 0,
            "axis_title_reconciled": False,
        }
    if not callable(audit_fn):
        return {
            "passed": False,
            "status": "error",
            "blocking_errors": [{"code": "ERR_AUDIT_UNAVAILABLE", "detail": "audit_rendered_deliverables is unavailable."}],
            "warnings": [],
            "warning_count": 0,
            "axis_title_reconciled": False,
        }
    graph_snaps = capture.get("graph_snaps") or {}
    entries: List[Dict[str, Any]] = []
    reconciled_pages: List[Dict[str, Any]] = []
    carried = _edit_normalize_reconciled_axis_titles(base_reconciled_axis_titles)
    merged_reconciled: Dict[str, Any] = copy.deepcopy(carried)
    target_meta_rec = (plan.get("target") or {}) if isinstance(plan, dict) else {}
    plan_has_limits = isinstance(plan, dict) and any(
        isinstance(ch, dict) and ch.get("property") == "limits" for ch in (plan.get("changes") or [])
    )
    for gi, pg in enumerate(cand_inv.get("pages") or []):
        gsnap = graph_snaps.get(pg.get("short_name"))
        if not isinstance(gsnap, dict):
            continue
        pidx_cur = int(pg.get("page_index") or (gi + 1))
        gsnap_audit = _edit_reconcile_axis_audit_gsnap(
            gsnap,
            base_inv=base_inv,
            plan=plan,
            page_index=pidx_cur,
            prior_reconciled=carried,
            out_reconciled=merged_reconciled,
        )
        if gsnap_audit is not gsnap:
            if (
                str(target_meta_rec.get("kind") or "") == "axis"
                and int(target_meta_rec.get("page_index") or 0) == pidx_cur
                and plan_has_limits
            ):
                reconciled_pages.append(
                    {
                        "page_short_name": pg.get("short_name"),
                        "page_index": pidx_cur,
                        "layer_num": target_meta_rec.get("layer_num"),
                        "axis": target_meta_rec.get("axis"),
                    }
                )
            else:
                pg_key = str(pg.get("short_name") or gsnap.get("short_name") or gsnap.get("graph_name") or "")
                reconciled_pages.append(
                    {
                        "page_short_name": pg.get("short_name"),
                        "page_index": pidx_cur,
                        "inherited": True,
                        "layers": sorted(int(k) for k in (merged_reconciled.get(pg_key) or {}).keys()),
                    }
                )
        entries.append(
            {
                **gsnap_audit,
                "role": ("primary" if gi == 0 else "selected"),
                "panel_layers": {},
                "axis_targets": _build_axis_targets_from_graph_snap(gsnap_audit),
            }
        )
    if out_reconciled is not None:
        out_reconciled.clear()
        out_reconciled.update(_edit_normalize_reconciled_axis_titles(merged_reconciled))
    files: List[str] = [str(saved_path)]
    for pv in (previews or {}).values():
        if not isinstance(pv, dict):
            continue
        for key in ("png", "preview"):
            if pv.get(key):
                files.append(str(pv[key]))
    snap = _build_opju_snapshot(
        capture="reopen_verified",
        project_path=str(saved_path),
        reopen_verified=True,
        primary_graph=(entries[0].get("graph_name") if entries else None),
        graph_entries=entries,
        exports=[],
    )
    try:
        res = audit_fn(files, opju_snapshot=snap)
    except Exception as exc:
        return {
            "passed": False,
            "status": "error",
            "blocking_errors": [{"code": "ERR_AUDIT_EXCEPTION", "detail": str(exc)}],
            "warnings": [],
            "warning_count": 0,
            "axis_title_reconciled": False,
        }
    blocking = [
        dict(b) if isinstance(b, dict) else {"code": "ERR_AUDIT", "detail": str(b)}
        for b in (res.get("blocking_errors") or [])
    ]
    warnings_l = [
        dict(w) if isinstance(w, dict) else {"code": "WARN_AUDIT", "detail": str(w)}
        for w in (res.get("warnings") or [])
    ]
    passed = bool(res.get("passed")) and not blocking
    out_audit: Dict[str, Any] = {
        "passed": passed,
        "status": str(res.get("status") or ("ok" if passed else "error")),
        "blocking_errors": blocking[:20],
        "warnings": warnings_l[:20],
        "warning_count": len(warnings_l),
        "axis_title_reconciled": bool(reconciled_pages),
    }
    if reconciled_pages:
        out_audit["axis_title_reconciled_details"] = reconciled_pages
    return out_audit


_EDIT_PREVIEW_DIFF_THRESHOLD = 16
_EDIT_PREVIEW_REGION_PAD_PCT = 0.8


def _edit_load_preview_rgb(path: Any) -> Tuple[Optional[Any], Optional[str]]:
    try:
        import numpy as np
        from PIL import Image

        with Image.open(path) as im:
            im.load()
            arr = np.asarray(im.convert("RGB"), dtype=np.int16)
        return arr, None
    except Exception as exc:
        return None, f"unreadable preview image ({type(exc).__name__}: {exc})"


def _edit_compare_preview_images(before_path: Any, after_path: Any) -> Dict[str, Any]:
    """Compare two full-page (margin=2) preview images. Any unreadable/missing/shape-changed case is explicit."""
    import numpy as np

    out: Dict[str, Any] = {"comparable": False}
    b_p = Path(before_path) if before_path is not None else None
    a_p = Path(after_path) if after_path is not None else None
    if b_p is None or not b_p.is_file():
        out["error"] = f"before preview image is missing: {before_path}"
        return out
    if a_p is None or not a_p.is_file():
        out["error"] = f"after preview image is missing: {after_path}"
        return out
    a, err_a = _edit_load_preview_rgb(b_p)
    if err_a is not None:
        out["error"] = f"before {err_a}"
        return out
    b, err_b = _edit_load_preview_rgb(a_p)
    if err_b is not None:
        out["error"] = f"after {err_b}"
        return out
    assert a is not None and b is not None
    out["comparable"] = True
    out["shape_before"] = [int(a.shape[0]), int(a.shape[1])]
    out["shape_after"] = [int(b.shape[0]), int(b.shape[1])]
    if a.shape != b.shape:
        out.update(
            {
                "shape_changed": True,
                "byte_identical": False,
                "changed_pixels": None,
                "changed_fraction": None,
                "note": "preview image dimensions changed; cannot compare or localize pixel changes",
            }
        )
        return out
    out["shape_changed"] = False
    if tc.sha256_file(b_p) == tc.sha256_file(a_p):
        out.update(
            {
                "byte_identical": True,
                "changed_pixels": 0,
                "total_pixels": int(a.shape[0]) * int(a.shape[1]),
                "changed_fraction": 0.0,
                "max_abs_diff": 0,
                "mean_abs_diff": 0.0,
                "changed_bbox_px": None,
                "changed_bbox_pct": None,
            }
        )
        return out
    diff = np.abs(a - b)
    dmax = diff.max(axis=2)
    changed = dmax > _EDIT_PREVIEW_DIFF_THRESHOLD
    h, w = changed.shape
    rec: Dict[str, Any] = {
        "byte_identical": False,
        "changed_pixels": int(changed.sum()),
        "total_pixels": int(h * w),
        "changed_fraction": round(float(changed.mean()), 6),
        "max_abs_diff": int(dmax.max()),
        "mean_abs_diff": round(float(diff.mean()), 4),
        "changed_bbox_px": None,
        "changed_bbox_pct": None,
    }
    ys, xs = np.nonzero(changed)
    if len(xs):
        rec["changed_bbox_px"] = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]
        rec["changed_bbox_pct"] = [
            round(float(xs.min()) / w * 100.0, 3),
            round(float(ys.min()) / h * 100.0, 3),
            round(float(xs.max()) / w * 100.0, 3),
            round(float(ys.max()) / h * 100.0, 3),
        ]
    out.update(rec)
    return out


def _edit_target_page_allowed_regions(
    page: Dict[str, Any],
    target_layer: Dict[str, Any],
    target_plot: Dict[str, Any],
    changes: Sequence[Dict[str, Any]],
) -> Tuple[Optional[List[List[float]]], Optional[str]]:
    """Allowed changed-pixel regions (page %, [x0, y0, x1, y1]) on the edited page:
    the target curve band inside its layer frame plus the linked legend swatch zone."""
    rect = target_layer.get("rect_page_pct")
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return None, "target layer has no verified rect_page_pct; cannot localize pixel changes"
    try:
        left, top, width, height = [float(v) for v in rect]
    except (TypeError, ValueError):
        return None, "target layer rect_page_pct is not numeric"
    if width <= 0.0 or height <= 0.0:
        return None, "target layer rect_page_pct is degenerate"
    # snapshot_graph_bindings stores rect_page_pct as [left_pct, top_pct, width_pct, height_pct]
    x0, y0, x1, y1 = left, top, left + width, top + height
    if x0 < 0.0 or y0 < 0.0 or x1 > 100.0 or y1 > 100.0:
        return None, f"target layer rect_page_pct is outside the page: {[x0, y0, x1, y1]}"
    page_w_in = float(page.get("width_in") or 0.0)
    if not math.isfinite(page_w_in) or page_w_in <= 0.0:
        page_w_in = 8.0
    page_h_in = float(page.get("height_in") or 0.0)
    if not math.isfinite(page_h_in) or page_h_in <= 0.0:
        page_h_in = 6.0
    max_w_pt = float(target_plot.get("line_width_pt") or 0.5)
    max_sym_pt = 0.0
    if str(target_plot.get("kind") or "") in ("scatter", "line_symbol"):
        try:
            max_sym_pt = max(max_sym_pt, float(target_plot.get("symbol_size_pt") or 0.0))
        except (TypeError, ValueError):
            pass
    for ch in changes:
        if ch.get("property") in ("line_width_pt", "border_width_pt"):
            try:
                max_w_pt = max(max_w_pt, float(ch.get("value")))
            except (TypeError, ValueError):
                pass
        elif ch.get("property") == "symbol_size_pt":
            try:
                max_sym_pt = max(max_sym_pt, float(ch.get("value")))
            except (TypeError, ValueError):
                pass
    half_extent_pt = max(max_w_pt * 0.5 + 2.5, max_sym_pt * 0.65 + 2.0)
    pad_y_pct = half_extent_pt / 72.0 / page_h_in * 100.0 + 0.4
    pad_x_pct = half_extent_pt / 72.0 / page_w_in * 100.0 + 0.3
    ylim = target_layer.get("ylim")
    y_bounds = target_plot.get("y_data_bounds")
    band: List[float]
    if str(target_plot.get("kind") or "") == "pattern":
        # Column/bar bodies extend from baseline (0 or axis bottom) to data max and span bar width horizontally.
        band = [
            max(0.0, x0 - pad_x_pct),
            max(0.0, y0 - pad_y_pct),
            min(100.0, x1 + pad_x_pct),
            min(100.0, y1 + pad_y_pct),
        ]
    elif (
        isinstance(ylim, (list, tuple))
        and len(ylim) == 2
        and isinstance(y_bounds, (list, tuple))
        and len(y_bounds) == 2
        and math.isfinite(float(ylim[0]))
        and math.isfinite(float(ylim[1]))
        and float(ylim[1]) != float(ylim[0])
        and math.isfinite(float(y_bounds[0]))
        and math.isfinite(float(y_bounds[1]))
    ):
        lo, hi = float(ylim[0]), float(ylim[1])
        v_lo, v_hi = sorted((float(y_bounds[0]), float(y_bounds[1])))

        def _y_pct(val: float) -> float:
            frac = (val - lo) / (hi - lo)
            if bool(target_layer.get("y_invert")):
                return y0 + frac * (y1 - y0)
            return y1 - frac * (y1 - y0)

        ya, yb = sorted((_y_pct(v_lo), _y_pct(v_hi)))
        band_x0, band_x1 = x0 - pad_x_pct, x1 + pad_x_pct
        xlim = target_layer.get("xlim")
        x_bounds = target_plot.get("x_data_bounds")
        if (
            str(target_layer.get("x_scale") or "linear").strip().lower() == "linear"
            and isinstance(xlim, (list, tuple))
            and len(xlim) == 2
            and isinstance(x_bounds, (list, tuple))
            and len(x_bounds) == 2
            and all(
                not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(float(v))
                for v in (xlim[0], xlim[1], x_bounds[0], x_bounds[1])
            )
            and float(xlim[1]) != float(xlim[0])
        ):
            xlo, xhi = float(xlim[0]), float(xlim[1])
            ux_lo, ux_hi = sorted((float(x_bounds[0]), float(x_bounds[1])))

            def _x_pct(val: float) -> float:
                frac = (val - xlo) / (xhi - xlo)
                if bool(target_layer.get("x_invert")) and xlo < xhi:
                    frac = 1.0 - frac
                return x0 + frac * (x1 - x0)

            xa, xb = sorted((_x_pct(ux_lo), _x_pct(ux_hi)))
            cx0, cx1 = max(x0, xa), min(x1, xb)
            if cx1 >= cx0:
                band_x0 = cx0 - pad_x_pct
                band_x1 = cx1 + pad_x_pct
        band = [band_x0, ya - pad_y_pct, band_x1, yb + pad_y_pct]
    else:
        return None, "target layer ylim or plot y_data_bounds missing/degenerate; cannot localize curve band"
    regions: List[List[float]] = [[max(0.0, band[0]), max(0.0, band[1]), min(100.0, band[2]), min(100.0, band[3])]]

    def _append_legend_region(leg: Dict[str, Any]) -> None:
        lbox, lerr = _edit_legend_pixel_box(leg)
        if lbox is not None and lerr is None:
            regions.append(lbox)
            return
        bbox = leg.get("bbox_page_pct")
        if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
            try:
                lx0, ly0, lx1, ly1 = [float(v) for v in bbox]
                regions.append([max(0.0, lx0 - 3.0), max(0.0, ly0 - 3.0), min(100.0, lx1 + 3.0), min(100.0, ly1 + 3.0)])
            except (TypeError, ValueError):
                pass

    legend = target_layer.get("legend") if isinstance(target_layer.get("legend"), dict) else {}
    if bool(legend.get("show")) and bool(target_plot.get("legend_swatch")):
        _append_legend_region(legend)
    target_lnum = int(target_layer.get("layer_num") or 0)
    target_pnum = int(target_plot.get("plot_num") or 0)
    for other_layer in page.get("layers") or []:
        if not isinstance(other_layer, dict):
            continue
        if int(other_layer.get("layer_num") or 0) == target_lnum:
            continue
        other_leg = other_layer.get("legend") if isinstance(other_layer.get("legend"), dict) else {}
        if bool(other_leg.get("show")) and _edit_legend_has_plot_swatch(
            str(other_leg.get("raw_text") or ""),
            target_lnum,
            target_pnum,
            require_layer_prefix=True,
        ):
            _append_legend_region(other_leg)
    return regions, None


def _edit_legend_pixel_box(legend: Dict[str, Any]) -> Tuple[Optional[List[float]], Optional[str]]:
    lt_bb = legend.get("lt_bbox_pct")
    if not isinstance(lt_bb, (list, tuple)) or len(lt_bb) != 4:
        return None, "legend has no verified lt_bbox_pct; cannot localize legend pixels"
    try:
        lx0, ly0, lx1, ly1 = [float(v) for v in lt_bb]
    except (TypeError, ValueError):
        return None, "legend lt_bbox_pct is not numeric"
    if not all(math.isfinite(v) for v in (lx0, ly0, lx1, ly1)) or lx1 <= lx0 or ly1 <= ly0:
        return None, "legend lt_bbox_pct is degenerate"
    lw = lx1 - lx0
    lh = ly1 - ly0
    if legend.get("attach") == 1:
        if legend.get("h_align") == 1:
            box = [lx0 - 0.18 * lw - 1.8, ly0 - 1.2, lx1 + 0.18 * lw + 1.8, ly1 + 3.2]
        else:
            box = [lx0 - 1.8, ly0 - 1.2, lx1 + 0.30 * lw + 1.8, ly1 + 3.2]
    else:
        box = [lx0 - 3.2, ly0 - 1.5, lx1 + 0.55 * lw + 3.5, ly1 + 0.65 * lh + 3.2]
    return [max(0.0, min(100.0, box[0])), max(0.0, min(100.0, box[1])), max(0.0, min(100.0, box[2])), max(0.0, min(100.0, box[3]))], None


def _edit_legend_allowed_regions(
    base_layer: Dict[str, Any],
    cand_layer: Dict[str, Any],
) -> Tuple[Optional[List[List[float]]], Optional[str]]:
    """Allowed changed-pixel regions (page %) for legend edits: strictly old legend bbox union new legend bbox."""
    b_leg = base_layer.get("legend") if isinstance(base_layer.get("legend"), dict) else {}
    c_leg = cand_layer.get("legend") if isinstance(cand_layer.get("legend"), dict) else {}
    b_box, b_err = _edit_legend_pixel_box(b_leg)
    if b_err or b_box is None:
        return None, f"base {b_err or 'legend bbox missing'}"
    c_box, c_err = _edit_legend_pixel_box(c_leg)
    if c_err or c_box is None:
        return None, f"candidate {c_err or 'legend bbox missing'}"
    return [b_box, c_box], None


def _edit_axis_allowed_regions(
    page: Dict[str, Any],
    target_layer: Dict[str, Any],
    axis_name: str,
    changes: Sequence[Dict[str, Any]],
) -> Tuple[Optional[List[List[float]]], Optional[str]]:
    """Allowed changed-pixel regions (page %) for axis limits and XB/YL title edits."""
    rect = target_layer.get("rect_page_pct")
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return None, "target layer has no verified rect_page_pct; cannot localize axis pixels"
    try:
        fl, ft, fw, fh = [float(v) for v in rect]
    except (TypeError, ValueError):
        return None, "target layer rect_page_pct is not numeric"
    if not all(math.isfinite(v) for v in (fl, ft, fw, fh)) or fw <= 0.0 or fh <= 0.0:
        return None, "target layer rect_page_pct is degenerate"
    x0, y0, x1, y1 = fl, ft, fl + fw, ft + fh
    if x0 < 0.0 or y0 < 0.0 or x1 > 100.0 or y1 > 100.0:
        return None, f"target layer rect_page_pct is outside the page: {[x0, y0, x1, y1]}"
    target_lnum = int(target_layer.get("layer_num") or 0)
    other_rects: List[Tuple[float, float, float, float]] = []
    for ly in page.get("layers") or []:
        if int(ly.get("layer_num") or 0) == target_lnum:
            continue
        orc = ly.get("rect_page_pct")
        if isinstance(orc, (list, tuple)) and len(orc) == 4:
            try:
                ol, ot_, ow, oh = [float(v) for v in orc]
                if all(math.isfinite(v) for v in (ol, ot_, ow, oh)) and ow > 0.0 and oh > 0.0:
                    other_rects.append((ol, ot_, ol + ow, ot_ + oh))
            except (TypeError, ValueError):
                pass
    props = {str(ch.get("property") or "") for ch in changes}
    ax_objs = target_layer.get("axis_objects") if isinstance(target_layer.get("axis_objects"), dict) else {}
    ax_entry = ax_objs.get(axis_name) if isinstance(ax_objs.get(axis_name), dict) else {}
    title_nm = str(ax_entry.get("title_name") or _EDIT_AXIS_TITLE_OBJ.get(axis_name, ""))
    regions: List[List[float]] = []
    if "limits" in props:
        regions.append([max(0.0, x0 - 1.2), max(0.0, y0 - 1.2), min(100.0, x1 + 1.2), min(100.0, y1 + 1.2)])
        if axis_name == "x":
            if title_nm == "XT":
                regions.append([max(0.0, x0 - 4.5), max(0.0, y0 - 7.5), min(100.0, x1 + 4.5), y0])
                regions.append([max(0.0, x0 - 3.0), y1, min(100.0, x1 + 3.0), min(100.0, y1 + 2.5)])
            else:
                regions.append([max(0.0, x0 - 4.5), y1, min(100.0, x1 + 4.5), min(100.0, y1 + 7.5)])
                regions.append([max(0.0, x0 - 3.0), max(0.0, y0 - 2.5), min(100.0, x1 + 3.0), y0])
        elif axis_name == "y":
            if title_nm == "YR":
                regions.append([x1, max(0.0, y0 - 2.5), min(100.0, x1 + 10.0), min(100.0, y1 + 2.5)])
                regions.append([max(0.0, x0 - 2.5), max(0.0, y0 - 2.0), x0, min(100.0, y1 + 2.0)])
            else:
                regions.append([max(0.0, x0 - 10.0), max(0.0, y0 - 2.5), x0, min(100.0, y1 + 2.5)])
                regions.append([x1, max(0.0, y0 - 2.0), min(100.0, x1 + 2.5), min(100.0, y1 + 2.0)])
    if "title_text" in props or "title_font_size_pt" in props:
        if axis_name == "x":
            if title_nm == "XT":
                tx0, ty0, tx1, ty1 = max(0.0, x0 - 15.0), 0.0, min(100.0, x1 + 15.0), max(0.0, y0 - 0.5)
                for ox0, oy0, ox1, oy1 in other_rects:
                    if ox1 > tx0 and ox0 < tx1 and oy1 <= y0:
                        ty0 = max(ty0, min(ty1 - 1.0, oy1 + 0.5))
                regions.append([tx0, ty0, tx1, ty1])
            else:
                bx0, by0, bx1, by1 = max(0.0, x0 - 15.0), min(100.0, y1 + 0.5), min(100.0, x1 + 15.0), 100.0
                for ox0, oy0, ox1, _oy1 in other_rects:
                    if ox1 > bx0 and ox0 < bx1 and oy0 >= y1:
                        by1 = min(by1, max(by0 + 1.0, oy0 - 0.5))
                regions.append([bx0, by0, bx1, by1])
        elif axis_name == "y":
            if title_nm == "YR":
                rx0, ry0, rx1, ry1 = min(100.0, x1 + 0.5), max(0.0, y0 - 12.0), 100.0, min(100.0, y1 + 12.0)
                for ox0, oy0, _ox1, oy1 in other_rects:
                    if oy1 > ry0 and oy0 < ry1 and ox0 >= x1:
                        rx1 = min(rx1, max(rx0 + 1.0, ox0 - 0.5))
                regions.append([rx0, ry0, rx1, ry1])
            else:
                lx0, ly0, lx1, ly1 = 0.0, max(0.0, y0 - 12.0), max(0.0, x0 - 0.5), min(100.0, y1 + 12.0)
                for _ox0, oy0, ox1, oy1 in other_rects:
                    if oy1 > ly0 and oy0 < ly1 and ox1 <= x0:
                        lx0 = max(lx0, min(lx1 - 1.0, ox1 + 0.5))
                regions.append([lx0, ly0, lx1, ly1])
    if not regions:
        return None, "no axis pixel regions computed for requested changes"
    return regions, None


def _edit_preview_region_audit(
    before_path: Any,
    after_path: Any,
    allowed_regions: Sequence[Sequence[float]],
    *,
    pad_pct: float = _EDIT_PREVIEW_REGION_PAD_PCT,
) -> Dict[str, Any]:
    """Count changed pixels outside the allowed curve band / legend swatch (page coordinates, margin=2 export)."""
    import numpy as np

    a, err_a = _edit_load_preview_rgb(before_path) if before_path is not None and Path(before_path).is_file() else (None, "before preview image is missing")
    if err_a is not None:
        return {"ok": False, "error": f"before {err_a}"}
    b, err_b = _edit_load_preview_rgb(after_path) if after_path is not None and Path(after_path).is_file() else (None, "after preview image is missing")
    if err_b is not None:
        return {"ok": False, "error": f"after {err_b}"}
    assert a is not None and b is not None
    if a.shape != b.shape:
        return {"ok": False, "error": "preview image dimensions changed"}
    mask = np.abs(a - b).max(axis=2) > _EDIT_PREVIEW_DIFF_THRESHOLD
    h, w = mask.shape
    allowed = np.zeros((h, w), dtype=bool)
    for r in allowed_regions:
        rx0 = max(0, int(math.floor((float(r[0]) - pad_pct) / 100.0 * w)))
        ry0 = max(0, int(math.floor((float(r[1]) - pad_pct) / 100.0 * h)))
        rx1 = min(w, int(math.ceil((float(r[2]) + pad_pct) / 100.0 * w)))
        ry1 = min(h, int(math.ceil((float(r[3]) + pad_pct) / 100.0 * h)))
        if rx1 > rx0 and ry1 > ry0:
            allowed[ry0:ry1, rx0:rx1] = True
    changed_total = int(mask.sum())
    inside = int((mask & allowed).sum())
    outside = int((mask & ~allowed).sum())
    out: Dict[str, Any] = {
        "ok": outside == 0 and changed_total > 0,
        "changed_pixels": changed_total,
        "inside_allowed_pixels": inside,
        "outside_allowed_pixels": outside,
        "allowed_regions_pct": [[round(float(v), 3) for v in r] for r in allowed_regions],
        "region_pad_pct": pad_pct,
    }
    if changed_total == 0:
        out["error"] = "no visible pixel change on the edited page (edit not rendered?)"
        return out
    if outside > 0:
        ys, xs = np.nonzero(mask & ~allowed)
        out["error"] = (
            f"{outside} changed pixel(s) outside the target curve band / legend swatch "
            f"(bbox_pct={[round(float(xs.min())/w*100,2), round(float(ys.min())/h*100,2), round(float(xs.max())/w*100,2), round(float(ys.max())/h*100,2)]})"
        )
    return out


def _edit_execute_staged_change(
    *,
    ws_root: Path,
    ws: Dict[str, Any],
    base_manifest: Dict[str, Any],
    plan: Dict[str, Any],
    new_rev: str,
    staged_proj: Path,
) -> Dict[str, Any]:
    import origin_builder as ob

    base_inv = base_manifest.get("inventory") or {}
    previews_base = base_manifest.get("previews") or {}
    target = plan.get("target") or {}
    gname = str(target.get("page_short_name") or "")
    g_fld = ""
    for p in base_inv.get("pages") or []:
        if int(p.get("page_index") or 0) == int(target.get("page_index") or 0):
            g_fld = str(p.get("pe_folder") or "")
            break
    lnum = int(target.get("layer_num") or 0)
    pnum = int(target.get("plot_num") or 0)
    staged_dir = staged_proj.parent
    base_rev = str(plan.get("base_revision") or "")
    out: Dict[str, Any] = {"ok": False, "error_code": None, "detail": "", "stage": "init"}
    forbidden = [str((ws.get("source") or {}).get("path") or "")]
    for rec in (ws.get("revisions") or {}).values():
        try:
            forbidden.append(str(pio.edit_ws_member_path(ws_root, str(rec.get("project_rel") or ""))))
        except Exception:
            pass
    try:
        with _edit_tracked_origin_session({"entered": False}) as op:
            out["stage"] = "open"
            ob.open_working_project(op, staged_proj, readonly=False)
            gp = _edit_find_graph(op, gname, g_fld)
            if gp is None:
                out["error_code"] = "ERR_TARGET_NOT_FOUND"
                out["detail"] = f"Graph page '{gname}' was not found in the staged project copy."
                return out
            if lnum < 1 or lnum > len(gp):
                out["error_code"] = "ERR_TARGET_NOT_FOUND"
                out["detail"] = f"Layer {lnum} does not exist on graph '{gname}'."
                return out
            target_kind = str(target.get("kind") or "")
            gl = gp[lnum - 1]
            out["stage"] = "precheck"
            if target_kind == "legend":
                live_gsnap = pio.snapshot_graph_bindings(op, gp)
                live_layers = live_gsnap.get("layers") or []
                live_lay = live_layers[lnum - 1] if lnum - 1 < len(live_layers) and isinstance(live_layers[lnum - 1], dict) else {}
                pw_in = float(live_gsnap.get("page_width_in") or 8.0)
                ph_in = float(live_gsnap.get("page_height_in") or 6.0)
                live_leg = _edit_legend_live_state(op, gp, gl, lnum - 1, lnum, live_lay, pw_in=pw_in, ph_in=ph_in)
                live_fp = _edit_compute_legend_fingerprint(
                    page_short=str(gp.name or gname),
                    layer_num=lnum,
                    raw_text=str(live_leg.get("raw_text") or ""),
                )
                if target.get("binding_fingerprint") and live_fp != str(target.get("binding_fingerprint")):
                    out["error_code"] = "ERR_PLAN_STALE"
                    out["detail"] = (
                        f"Live legend fingerprint on staged copy ({live_fp}) disagrees with planned fingerprint "
                        f"({target.get('binding_fingerprint')}); refusing to edit."
                    )
                    return out
                live_rect = live_lay.get("rect_page_pct")
                leg_reasons = _edit_legend_gates(
                    live_leg,
                    layer_is_2d=bool(live_lay.get("is_2d_cartesian")),
                    layer_is_overlay=bool(live_lay.get("is_typography_overlay")),
                    rect_page_pct=live_rect,
                )
                live_leg_props = _edit_legend_editable_properties(live_leg, leg_reasons)
                req_leg_props = [str(ch.get("property") or "") for ch in (plan.get("changes") or [])]
                if not live_leg_props or any(p not in live_leg_props for p in req_leg_props):
                    out["error_code"] = "ERR_TARGET_NOT_EDITABLE"
                    out["detail"] = "; ".join(f"{r['code']}: {r['detail']}" for r in leg_reasons)
                    return out
                live_preset = _edit_infer_legend_position_preset(live_rect, live_leg.get("lt_bbox_pct"))
                pre_err_leg: Optional[Tuple[str, str]] = None
                for ch in plan.get("changes") or []:
                    prop = str(ch.get("property") or "")
                    if prop == "font_size_pt":
                        cur_fs = live_leg.get("font_size_pt")
                        if (
                            not isinstance(cur_fs, (int, float))
                            or isinstance(cur_fs, bool)
                            or abs(float(cur_fs) - float(ch.get("expected"))) > _EDIT_LEGEND_FONT_TOL_PT
                        ):
                            pre_err_leg = (
                                "ERR_EXPECTED_VALUE_MISMATCH",
                                f"Live font_size_pt {cur_fs!r} differs from expected {ch.get('expected')!r} before editing.",
                            )
                            break
                    elif prop == "position_preset":
                        if live_preset != ch.get("expected"):
                            pre_err_leg = (
                                "ERR_EXPECTED_VALUE_MISMATCH",
                                f"Live position_preset {live_preset!r} differs from expected {ch.get('expected')!r} before editing.",
                            )
                            break
                    elif prop == "anchor_page_pct":
                        cur_a = live_leg.get("anchor_page_pct")
                        exp_a = ch.get("expected")
                        if (
                            not isinstance(cur_a, (list, tuple))
                            or len(cur_a) != 2
                            or abs(float(cur_a[0]) - float(exp_a[0])) > _EDIT_LEGEND_POS_TOL_PCT
                            or abs(float(cur_a[1]) - float(exp_a[1])) > _EDIT_LEGEND_POS_TOL_PCT
                        ):
                            pre_err_leg = (
                                "ERR_EXPECTED_VALUE_MISMATCH",
                                f"Live anchor_page_pct {cur_a!r} differs from expected {exp_a!r} before editing.",
                            )
                            break
                    else:
                        pre_err_leg = ("ERR_UNSUPPORTED_PROPERTY", f"Unsupported legend edit property {prop!r}.")
                        break
                if pre_err_leg is not None:
                    out["error_code"], out["detail"] = pre_err_leg
                    return out
                out["stage"] = "apply"
                applied_meta = _edit_apply_legend_live_changes(
                    op,
                    gp,
                    lnum,
                    plan.get("changes") or [],
                    rect_page_pct=live_rect,
                )
                live_leg_after = _edit_legend_live_state(op, gp, gl, lnum - 1, lnum, live_lay, pw_in=pw_in, ph_in=ph_in)
                rb_ok, rb_checks = _edit_verify_legend_readback(
                    plan,
                    live_leg_after,
                    orig_raw_text=str(applied_meta["orig_raw_text"]),
                    rect_page_pct=live_rect,
                    computed_anchor=applied_meta.get("computed_anchor_page_pct"),
                )
            elif target_kind == "axis":
                ax_name = str(target.get("axis") or "")
                gnm = str(target.get("title_name") or _EDIT_AXIS_TITLE_OBJ.get(ax_name, ""))
                if ax_name not in _EDIT_AXIS_NAMES or not gnm:
                    out["error_code"] = "ERR_TARGET_NOT_FOUND"
                    out["detail"] = f"Invalid axis target {ax_name!r}."
                    return out
                live_gsnap = pio.snapshot_graph_bindings(op, gp)
                live_layers = live_gsnap.get("layers") or []
                pw_in = float(live_gsnap.get("page_width_in") or 8.0)
                ph_in = float(live_gsnap.get("page_height_in") or 6.0)
                page_layers_live: List[Dict[str, Any]] = []
                for li, lsnap in enumerate(live_layers):
                    ln = int(lsnap.get("layer_num", li + 1)) if isinstance(lsnap, dict) else li + 1
                    try:
                        al = _edit_axis_live_state(op, gp, gp[li], ln, lsnap if isinstance(lsnap, dict) else {}, pw_in=pw_in, ph_in=ph_in)
                    except Exception as exc:
                        al = {"capture_error": str(exc), "titles": {}}
                    page_layers_live.append(
                        {
                            "layer_num": ln,
                            "plot_count": (
                                int(lsnap.get("plot_count") or len(lsnap.get("plots") or ()))
                                if isinstance(lsnap, dict)
                                else 0
                            ),
                            "is_typography_overlay": bool(lsnap.get("is_typography_overlay")) if isinstance(lsnap, dict) else False,
                            "axis_live": al,
                        }
                    )
                _edit_annotate_page_axis_links(page_layers_live)
                ob.activate_layer(op, gp, lnum)
                live_lay = live_layers[lnum - 1] if lnum - 1 < len(live_layers) and isinstance(live_layers[lnum - 1], dict) else {}
                live_ax_st = page_layers_live[lnum - 1]["axis_live"]
                live_scale = str(live_lay.get(f"{ax_name}_scale") or "linear").strip().lower()
                live_fp = _edit_compute_axis_fingerprint(
                    page_short=str(gp.name or gname),
                    layer_num=lnum,
                    axis_name=ax_name,
                    scale=live_scale,
                    title_name=gnm,
                )
                if target.get("binding_fingerprint") and live_fp != str(target.get("binding_fingerprint")):
                    out["error_code"] = "ERR_PLAN_STALE"
                    out["detail"] = (
                        f"Live axis fingerprint on staged copy ({live_fp}) disagrees with planned fingerprint "
                        f"({target.get('binding_fingerprint')}); refusing to edit."
                    )
                    return out
                live_lims = live_lay.get(f"{ax_name}lim")
                live_axes_map = live_lay.get("axes") if isinstance(live_lay.get("axes"), dict) else {}
                t_live = ((live_ax_st.get("titles") or {}).get(ax_name)) if isinstance(live_ax_st.get("titles"), dict) else {}
                if not isinstance(t_live, dict):
                    t_live = {}
                live_ax_obj: Dict[str, Any] = {
                    "axis": ax_name,
                    "title_name": gnm,
                    "limits": live_lims,
                    "scale": live_scale,
                    "opposite_synced": _edit_axis_opposite_synced(live_axes_map, ax_name, live_lims),
                    "linked": bool(live_ax_st.get(f"{ax_name}_linked")),
                    "linked_unknown": bool(live_ax_st.get(f"{ax_name}_linked_unknown")),
                    "layer_scale_k": live_ax_st.get("layer_scale_k"),
                    "title_present": bool(t_live.get("present")),
                    "title_show": bool(t_live.get("show")),
                    "title_raw_text": t_live.get("raw_text"),
                    "title_font_size_pt": t_live.get("font_size_pt"),
                    "title_rotate_deg": t_live.get("rotate_deg"),
                }
                if live_ax_st.get("capture_error"):
                    live_ax_obj["capture_error"] = live_ax_st["capture_error"]
                ax_props_live, ax_reasons_live = _edit_axis_gates(
                    live_ax_obj,
                    layer_is_2d=bool(live_lay.get("is_2d_cartesian")),
                    layer_is_overlay=bool(live_lay.get("is_typography_overlay")),
                    rect_page_pct=live_lay.get("rect_page_pct"),
                )
                pre_err_ax: Optional[Tuple[str, str]] = None
                if not ax_props_live:
                    pre_err_ax = (
                        "ERR_TARGET_NOT_EDITABLE",
                        "; ".join(f"{r['code']}: {r['detail']}" for r in ax_reasons_live) or "Live axis is not editable.",
                    )
                else:
                    live_ax_obj["reject_reasons"] = ax_reasons_live
                    for ch in plan.get("changes") or []:
                        prop = str(ch.get("property") or "")
                        if prop not in ax_props_live:
                            pre_err_ax = _edit_axis_disallowed_reason(live_ax_obj, prop)
                            break
                        if prop == "limits":
                            if not _edit_limits_close(live_lims, ch.get("expected")):
                                pre_err_ax = (
                                    "ERR_EXPECTED_VALUE_MISMATCH",
                                    f"Live limits {live_lims!r} differs from expected {ch.get('expected')!r} before editing.",
                                )
                                break
                        elif prop == "title_text":
                            cur_tt = str(t_live.get("raw_text") or "")
                            if cur_tt != str(ch.get("expected") or ""):
                                pre_err_ax = (
                                    "ERR_EXPECTED_VALUE_MISMATCH",
                                    f"Live title_text {cur_tt!r} differs from expected {ch.get('expected')!r} before editing.",
                                )
                                break
                        elif prop == "title_font_size_pt":
                            cur_tf = t_live.get("font_size_pt")
                            if (
                                not isinstance(cur_tf, (int, float))
                                or isinstance(cur_tf, bool)
                                or abs(float(cur_tf) - float(ch.get("expected"))) > _EDIT_AXIS_FONT_TOL_PT
                            ):
                                pre_err_ax = (
                                    "ERR_EXPECTED_VALUE_MISMATCH",
                                    f"Live title_font_size_pt {cur_tf!r} differs from expected {ch.get('expected')!r} before editing.",
                                )
                                break
                        else:
                            pre_err_ax = ("ERR_UNSUPPORTED_PROPERTY", f"Unsupported axis edit property {prop!r}.")
                            break
                if pre_err_ax is not None:
                    out["error_code"], out["detail"] = pre_err_ax
                    return out
                out["stage"] = "apply"
                _edit_apply_axis_live_changes(op, gp, lnum, ax_name, plan.get("changes") or [], title_name=gnm)
                live_lay_after = (pio.snapshot_graph_bindings(op, gp).get("layers") or [])[lnum - 1]
                live_ax_after = _edit_axis_live_state(op, gp, gl, lnum, live_lay_after, pw_in=pw_in, ph_in=ph_in)
                rb_ok, rb_checks = _edit_verify_axis_readback(plan, live_lay_after, live_ax_after, ax_name)
            else:
                if pnum < 1 or pnum > len(gl.plot_list()):
                    out["error_code"] = "ERR_TARGET_NOT_FOUND"
                    out["detail"] = f"Layer {lnum} / plot {pnum} does not exist on graph '{gname}'."
                    return out
                live_gsnap = pio.snapshot_graph_bindings(op, gp)
                live_layers = live_gsnap.get("layers") or []
                live_lay = live_layers[lnum - 1] if lnum - 1 < len(live_layers) and isinstance(live_layers[lnum - 1], dict) else {}
                live_plots_b = live_lay.get("plots") or []
                live_b = live_plots_b[pnum - 1] if pnum - 1 < len(live_plots_b) and isinstance(live_plots_b[pnum - 1], dict) else {}
                live_fp = _edit_compute_binding_fingerprint(
                    page_short=str(gp.name or gname),
                    layer_num=lnum,
                    plot_num=pnum,
                    range_string=str(live_b.get("range_string") or ""),
                    book=str(live_b.get("book") or ""),
                    sheet=str(live_b.get("sheet") or ""),
                    x_col=str(live_b.get("x_col") or ""),
                    y_col=str(live_b.get("y_col") or ""),
                    dataset_name=str(live_b.get("dataset_name") or live_b.get("name") or ""),
                )
                if target.get("binding_fingerprint") and live_fp != str(target.get("binding_fingerprint")):
                    out["error_code"] = "ERR_PLAN_STALE"
                    out["detail"] = (
                        f"Live binding fingerprint on staged copy ({live_fp}) disagrees with planned fingerprint "
                        f"({target.get('binding_fingerprint')}); refusing to edit."
                    )
                    return out
                live = _edit_plot_live_state(gl.plot_list()[pnum - 1])
                try:
                    style_now = pio._read_layer_plots_style(op, gp, gl, lnum)
                except Exception:
                    style_now = []
                cur_style = style_now[pnum - 1] if pnum - 1 < len(style_now) and isinstance(style_now[pnum - 1], dict) else {}
                live_kind = str(live.get("kind") or "unknown")
                planned_kind = str(target.get("kind") or "line")
                cur_props = _edit_resolve_plot_props(live_kind, cur_style, live)
                pre_err: Optional[Tuple[str, str]] = None
                colormap_low = str(live.get("colormap") or "").strip().lower()
                has_line = live_kind in ("line", "line_symbol")
                has_symbol = live_kind in ("scatter", "line_symbol")
                has_pattern = live_kind == "pattern"
                if live_kind not in _EDIT_EDITABLE_KINDS or live_kind != planned_kind:
                    pre_err = (
                        "ERR_TARGET_NOT_EDITABLE",
                        f"Live curve kind is '{live_kind}', expected '{planned_kind}'.",
                    )
                elif (
                    live.get("group_state") not in (0,)
                    or live.get("colorinc") not in (0,)
                    or colormap_low not in ("", "classic")
                ):
                    pre_err = (
                        "ERR_TARGET_NOT_EDITABLE",
                        "Live project state is not an ungrouped solid-color plot "
                        f"(group={live.get('group_state')}, colorinc={live.get('colorinc')}, "
                        f"colormap={live.get('colormap')!r}).",
                    )
                elif has_line and (live.get("theme_line_color_int") is None or live.get("theme_line_connect") == 0):
                    pre_err = (
                        "ERR_TARGET_NOT_EDITABLE",
                        f"Live line state is not editable (solid_color={live.get('theme_line_color_int')!r}, "
                        f"line_connect={live.get('theme_line_connect')!r}).",
                    )
                elif has_pattern and (
                    (isinstance(live.get("theme_pattern_shading_mode"), int) and live.get("theme_pattern_shading_mode") != 0)
                    or live.get("solid_fill_color_hex") is None
                    or live.get("solid_border_color_hex") is None
                ):
                    pre_err = (
                        "ERR_TARGET_NOT_EDITABLE",
                        "Live bar/pattern state is not a solid-fill plot with readable fill/border colors "
                        f"(shading={live.get('theme_pattern_shading_mode')!r}, fill={live.get('solid_fill_color_hex')!r}, "
                        f"border={live.get('solid_border_color_hex')!r}).",
                    )
                elif has_symbol and (
                    live.get("solid_symbol_color_hex") is None
                    or live.get("theme_symbol_fill_color_int") != -9
                    or live.get("theme_symbol_type") != 0
                    or live.get("theme_symbol_size_unit") != 0
                ):
                    pre_err = (
                        "ERR_TARGET_NOT_EDITABLE",
                        "Live symbol state is not a single-color fixed-pt standard symbol "
                        f"(solid_symbol={live.get('solid_symbol_color_hex')!r}, fill={live.get('theme_symbol_fill_color_int')!r}, "
                        f"type={live.get('theme_symbol_type')!r}, size_unit={live.get('theme_symbol_size_unit')!r}).",
                    )
                else:
                    for ch in plan.get("changes") or []:
                        prop = str(ch.get("property") or "")
                        if prop in ("line_color", "symbol_color", "fill_color", "border_color"):
                            cur_c = cur_props.get(prop)
                            if not isinstance(cur_c, str) or ot.normalize_hex(cur_c) != ch.get("expected"):
                                pre_err = (
                                    "ERR_EXPECTED_VALUE_MISMATCH",
                                    f"Live {prop} {cur_c!r} differs from expected {ch.get('expected')!r} before editing.",
                                )
                                break
                        elif prop in ("line_width_pt", "border_width_pt"):
                            cur_w = cur_props.get(prop)
                            if not isinstance(cur_w, (int, float)) or isinstance(cur_w, bool) or abs(float(cur_w) - float(ch.get("expected"))) > 0.005:
                                pre_err = (
                                    "ERR_EXPECTED_VALUE_MISMATCH",
                                    f"Live {prop} {cur_w!r} differs from expected {ch.get('expected')!r} before editing.",
                                )
                                break
                        elif prop == "line_style":
                            cur_ls = cur_props.get("line_style")
                            if cur_ls != ch.get("expected"):
                                pre_err = (
                                    "ERR_EXPECTED_VALUE_MISMATCH",
                                    f"Live line_style {cur_ls!r} differs from expected {ch.get('expected')!r} before editing.",
                                )
                                break
                        elif prop == "symbol_size_pt":
                            cur_sz = cur_props.get("symbol_size_pt")
                            if (
                                not isinstance(cur_sz, (int, float))
                                or isinstance(cur_sz, bool)
                                or abs(float(cur_sz) - float(ch.get("expected"))) > _EDIT_SYMBOL_SIZE_TOL_PT
                            ):
                                pre_err = (
                                    "ERR_EXPECTED_VALUE_MISMATCH",
                                    f"Live symbol_size_pt {cur_sz!r} differs from expected {ch.get('expected')!r} before editing.",
                                )
                                break
                        else:
                            pre_err = ("ERR_UNSUPPORTED_PROPERTY", f"Unsupported edit property {prop!r}.")
                            break
                if pre_err is not None:
                    out["error_code"], out["detail"] = pre_err
                    return out
                out["stage"] = "apply"
                _edit_apply_live_changes(
                    op,
                    gp,
                    lnum,
                    pnum,
                    plan.get("changes") or [],
                    kind=live_kind,
                    cur_props=cur_props,
                )
                op.wait("r")
                try:
                    rb = pio._read_layer_plots_style(op, gp, gl, lnum)
                except Exception:
                    rb = []
                rb_rec = rb[pnum - 1] if pnum - 1 < len(rb) and isinstance(rb[pnum - 1], dict) else {}
                live_after = _edit_plot_live_state(gl.plot_list()[pnum - 1])
                rb_ok, rb_checks = _edit_verify_readback(plan, rb_rec, live_after)
            if not rb_ok:
                out["error_code"] = "ERR_EDIT_READBACK_MISMATCH"
                out["detail"] = "In-session readback after the native edit did not match the requested value."
                out["readback_checks"] = rb_checks
                return out
            out["in_session_readback"] = rb_checks
            out["stage"] = "save"
            saved = ob.save_working_project(op, staged_proj, forbidden_paths=tuple(f for f in forbidden if f))
            out["stage"] = "reopen"
            try:
                op.new()
            except Exception:
                pass
            pio.reopen_project_readonly(op, saved, open_fn=ob.open_working_project)
            out["stage"] = "reopen_capture"
            capture2 = _edit_capture_project_state(op, staged_dir, new_rev)
            cand_inv = _edit_build_inventory(new_rev, capture2, scope_token=_edit_workspace_scope_token(ws, ws_root))
            diffs = _edit_diff_inventories(base_inv, cand_inv)
            unexpected = [
                d
                for d in diffs
                if not _edit_diff_allowed(d, plan, target, base_inv=base_inv, cand_inv=cand_inv)
            ]
            out["diff"] = diffs
            if unexpected:
                out["error_code"] = "ERR_UNEXPECTED_SIDE_EFFECT"
                out["detail"] = (
                    f"{len(unexpected)} unexpected difference(s) between base and reopened candidate; "
                    f"promotion refused (first: {unexpected[:3]})."
                )
                return out
            if not _edit_target_applied(plan, cand_inv):
                out["error_code"] = "ERR_EDIT_NOT_APPLIED"
                out["detail"] = (
                    "Reopened candidate does not read back the requested value on the target legend."
                    if target_kind == "legend"
                    else (
                        "Reopened candidate does not read back the requested value on the target axis."
                        if target_kind == "axis"
                        else "Reopened candidate does not read back the requested value on the target curve."
                    )
                )
                return out
            out["stage"] = "previews"
            previews2 = _edit_export_previews(op, cand_inv.get("pages") or [], staged_dir)
            out["stage"] = "audit"
            reconciled_axis_titles: Dict[str, Any] = {}
            audit = _edit_audit_reopened(
                cand_inv,
                capture2,
                saved,
                previews2,
                base_inv=base_inv,
                plan=plan,
                base_reconciled_axis_titles=base_manifest.get("audit_reconciled_axis_titles"),
                out_reconciled=reconciled_axis_titles,
            )
            out["stage"] = "done"
            out.update(
                {
                    "ok": True,
                    "candidate_inventory": cand_inv,
                    "candidate_previews": previews2,
                    "audit": audit,
                    "audit_reconciled_axis_titles": reconciled_axis_titles,
                    "reopen_verified": True,
                    "saved_project": str(saved),
                }
            )
            return out
    except Exception as exc:
        out["error_code"] = _extract_error_code(exc, "ERR_EDIT_EXECUTION")
        out["detail"] = str(exc)
        out["exception_stage"] = out.get("stage")
        return out


def _edit_build_apply_receipt(
    ws_root: Path,
    ws: Dict[str, Any],
    rev_id: str,
    manifest: Dict[str, Any],
    rid: str,
    effective_digest: str,
) -> Dict[str, Any]:
    """Canonical committed receipt for an apply revision (shared by first commit and crash recovery)."""
    rec = (ws.get("revisions") or {}).get(rev_id) or {}
    edit = manifest.get("edit") or {}
    base_rev = str(manifest.get("parent") or edit.get("base_revision") or "")
    parent_manifest: Dict[str, Any] = {}
    if base_rev and base_rev in (ws.get("revisions") or {}):
        try:
            parent_manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, base_rev)
        except Exception:
            parent_manifest = {}

    def _public_previews(m: Dict[str, Any], rev_label: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for g, pv in (m.get("previews") or {}).items():
            if isinstance(pv, dict):
                out[g] = {
                    "page_index": pv.get("page_index"),
                    "preview_rel": f"revisions/{rev_label}/{pv['preview_rel']}" if pv.get("preview_rel") else None,
                    "preview_sha256": pv.get("preview_sha256"),
                }
        return out

    return {
        "schema_version": EDIT_REQUEST_SCHEMA,
        "kind": "apply",
        "workspace_id": ws.get("workspace_id"),
        "workspace_path": str(ws_root),
        "request_id": rid,
        "request_digest": effective_digest,
        "plan_id": edit.get("plan_id"),
        "plan_digest": edit.get("plan_digest"),
        "status": "committed",
        "execution_mode": "origin_native",
        "base_revision": base_rev,
        "revision": rev_id,
        "parent_revision": base_rev,
        "target": edit.get("target"),
        "changes": edit.get("changes"),
        "old_values": edit.get("old_values"),
        "new_values": edit.get("new_values"),
        "diff": edit.get("diff") or [],
        "reopen_verified": bool(edit.get("reopen_verified")),
        "audit": edit.get("audit") or {},
        "preview_comparison": edit.get("preview_comparison") or {},
        "previews": {
            "before": _public_previews(parent_manifest, base_rev),
            "after": _public_previews(manifest, rev_id),
        },
        "project_rel": rec.get("project_rel"),
        "project_sha256": rec.get("project_sha256"),
        "manifest_rel": rec.get("manifest_rel"),
        "executed_at": edit.get("executed_at"),
        "committed_at": _edit_now_iso(),
    }


def _edit_recover_apply_request(
    ws_root: Path,
    ws: Dict[str, Any],
    rid: str,
    effective_digest: str,
    base_out: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Recover a committed apply whose receipt was not written (crash between ledger update and receipt).

    Handles two interrupted windows:
      (a) `workspace.json` already registers a revision carrying this `request_id`;
      (b) `revisions/<rev>/` was renamed into place but the ledger update never happened.
    Returns a replay payload, an explicit error payload, or None to continue as a fresh attempt.
    """
    # (a) registered revision for this request
    for rev_id, rec in sorted((ws.get("revisions") or {}).items()):
        if not isinstance(rec, dict) or rec.get("request_id") != rid:
            continue
        try:
            pio.edit_ws_verify_revision_files(ws_root, rev_id, rec)
            manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, rev_id)
            pio.edit_ws_verify_preview_files(ws_root, rev_id, manifest.get("previews") or {})
        except Exception as exc:
            return {
                **base_out,
                "status": "error",
                "error_code": _extract_error_code(exc, "ERR_RECEIPT_ARTIFACTS_MISSING"),
                "detail": f"Revision {rev_id} recorded for request {rid!r} no longer verifies: {exc}",
            }
        edit = manifest.get("edit") or {}
        if str(edit.get("request_digest") or "") != effective_digest:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_REQUEST_ID_CONFLICT",
                "detail": (
                    f"request_id {rid!r} already produced revision {rev_id} for a different effective request; "
                    "use a new request_id."
                ),
            }
        receipt = _edit_build_apply_receipt(ws_root, ws, rev_id, manifest, rid, effective_digest)
        pio.edit_ws_save_request(ws_root, rid, receipt)
        payload = dict(receipt)
        payload.update(
            {
                "status": "success",
                "idempotent_replay": True,
                "recovered": "registered_revision_receipt_rebuilt",
                "current_revision": ws.get("current_revision"),
            }
        )
        return payload

    # (b) revision directory renamed into place before the ledger update — MUST verify against pre-promotion seal
    rev_root = pio.edit_ws_paths(ws_root)["revisions"]
    if not rev_root.is_dir():
        return None
    registered = set((ws.get("revisions") or {}).keys())
    orphan_ids = sorted(
        d.name
        for d in rev_root.iterdir()
        if d.is_dir() and d.name not in registered and pio._EDIT_WS_REV_RE.fullmatch(d.name)
    )
    for rev_id in orphan_ids:
        seal = pio.edit_ws_load_pending_commit(ws_root, rev_id)
        if seal is None:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_WORKSPACE_CORRUPT",
                "detail": (
                    f"Unregistered revision directory {rev_id} exists without a pre-promotion commit seal; "
                    "refusing to trust unverified disk files."
                ),
            }
        if str(seal.get("request_id") or "") != rid:
            continue
        if str(seal.get("request_digest") or "") != effective_digest:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_REQUEST_ID_CONFLICT",
                "detail": f"request_id {rid!r} matches pending commit {rev_id} with a different request digest.",
            }
        try:
            verified = pio.edit_ws_verify_pending_commit_dir(ws_root, rev_id, seal)
        except Exception as exc:
            return {
                **base_out,
                "status": "error",
                "error_code": _extract_error_code(exc, "ERR_WORKSPACE_CORRUPT"),
                "detail": str(exc),
            }
        manifest = verified["manifest"]
        edit = manifest.get("edit") or {}
        if str(edit.get("request_id") or "") != rid or str(edit.get("request_digest") or "") != effective_digest:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_WORKSPACE_CORRUPT",
                "detail": f"Orphan manifest in {rev_id} disagrees with pre-promotion seal for request {rid!r}.",
            }
        parent = str(seal.get("parent") or manifest.get("parent") or "")
        if str(ws.get("current_revision") or "") != parent:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_WORKSPACE_CORRUPT",
                "detail": (
                    f"Unregistered revision {rev_id} exists but the current revision is {ws.get('current_revision')!r} "
                    f"(expected parent {parent!r}); manual inspection required."
                ),
            }
        ws["revisions"][rev_id] = {
            "parent": parent,
            "request_id": rid,
            "plan_id": seal.get("plan_id") or edit.get("plan_id"),
            "kind": str(seal.get("kind") or "edit"),
            "project_rel": f"revisions/{rev_id}/{pio._EDIT_WS_PROJECT_NAME}",
            "project_sha256": verified["project_sha256"],
            "manifest_rel": f"revisions/{rev_id}/manifest.json",
            "manifest_sha256": verified["manifest_sha256"],
            "created_at": str(seal.get("created_at") or manifest.get("created_at") or _edit_now_iso()),
        }
        ws["current_revision"] = rev_id
        try:
            ws["next_revision"] = max(int(ws.get("next_revision") or 0), int(rev_id[1:]) + 1)
        except ValueError:
            pass
        ws["updated_at"] = _edit_now_iso()
        pio.edit_ws_atomic_write_json(pio.edit_ws_paths(ws_root)["workspace_json"], ws)
        pio.edit_ws_clear_pending_commit(ws_root, rev_id)
        pio.edit_ws_verify_revision_files(ws_root, rev_id, ws["revisions"][rev_id])
        receipt = _edit_build_apply_receipt(ws_root, ws, rev_id, manifest, rid, effective_digest)
        pio.edit_ws_save_request(ws_root, rid, receipt)
        payload = dict(receipt)
        payload.update(
            {
                "status": "success",
                "idempotent_replay": True,
                "recovered": "orphan_revision_registered",
                "current_revision": rev_id,
            }
        )
        return payload
    return None


def edit_apply_plan(
    workspace_dir: str | Path,
    plan_id: str,
    request_id: str,
    *,
    timeout_sec: float = 5.0,
) -> Dict[str, Any]:
    """Apply a bound edit plan on a staged copy, reopen-verify, diff, audit and commit a new revision."""
    ws_root = pio.assert_no_symlink_lineage(workspace_dir, label="edit_workspace")
    with pio.edit_ws_lock(ws_root, timeout_sec=timeout_sec):
        rid = pio.edit_ws_validate_request_id(request_id)
        plan = pio.edit_ws_load_plan(ws_root, plan_id)
        base_rev = str(plan.get("base_revision") or "")
        ws = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[base_rev] if base_rev else None)
        if plan.get("schema_version") != EDIT_PLAN_SCHEMA or plan.get("status") != "ready":
            raise ValueError(f"ERR_INVALID_PLAN: Plan {plan_id!r} is not a ready schema v{EDIT_PLAN_SCHEMA} plan.")
        if plan.get("workspace_id") != ws.get("workspace_id"):
            raise ValueError(
                f"ERR_INVALID_PLAN: Plan {plan_id!r} belongs to workspace {plan.get('workspace_id')!r}, "
                f"not {ws.get('workspace_id')!r}."
            )
        norm_changes = plan.get("changes") or []
        plan_provenance = plan.get("source_provenance")
        expected_plan_digest = _edit_compute_plan_digest(
            workspace_id=ws.get("workspace_id"),
            base_revision=base_rev,
            target_ref=plan.get("target_ref"),
            binding_fingerprint=(plan.get("target") or {}).get("binding_fingerprint"),
            changes=norm_changes,
            source_provenance=plan_provenance,
        )
        if plan.get("request_digest") != expected_plan_digest or plan_id != "pl-" + expected_plan_digest[:16]:
            raise ValueError(
                f"ERR_INVALID_PLAN: Plan {plan_id!r} digest verification failed (plan file may have been tampered with)."
            )
        eff_digest_src: Dict[str, Any] = {
            "base_revision": base_rev,
            "target_ref": plan.get("target_ref"),
            "changes": norm_changes,
        }
        if plan_provenance is not None:
            eff_digest_src["source_provenance"] = plan_provenance
        effective_digest = _edit_sha(eff_digest_src)
        base_out: Dict[str, Any] = {
            "execution_mode": "origin_native",
            "workspace_id": ws.get("workspace_id"),
            "workspace_path": str(ws_root),
            "request_id": rid,
            "plan_id": plan_id,
        }
        existing = pio.edit_ws_load_request(ws_root, rid)
        attempt_count = 1
        if existing is not None:
            if existing.get("request_digest") != effective_digest:
                return {
                    **base_out,
                    "status": "error",
                    "error_code": "ERR_REQUEST_ID_CONFLICT",
                    "detail": (
                        f"request_id {rid!r} was already used for a different effective request; "
                        "use a new request_id for a new edit."
                    ),
                }
            if existing.get("status") == "committed":
                rev_ex = str(existing.get("revision") or "")
                rec_ex = (ws.get("revisions") or {}).get(rev_ex)
                if not isinstance(rec_ex, dict):
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": "ERR_RECEIPT_ARTIFACTS_MISSING",
                        "detail": f"Receipt {rid!r} references missing revision {rev_ex!r}.",
                    }
                try:
                    pio.edit_ws_verify_revision_files(ws_root, rev_ex, rec_ex)
                    precs = existing.get("previews") or {}
                    pio.edit_ws_verify_preview_files(ws_root, rev_ex, precs.get("after") or {})
                except Exception as exc:
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": _extract_error_code(exc, "ERR_RECEIPT_ARTIFACTS_MISSING"),
                        "detail": f"Committed artifacts for receipt {rid!r} no longer verify: {exc}",
                    }
                payload = dict(existing)
                payload["status"] = "success"
                payload["idempotent_replay"] = True
                payload["current_revision"] = ws.get("current_revision")
                return payload
            if existing.get("status") in ("failed", "in_progress"):
                recovered_first = _edit_recover_apply_request(ws_root, ws, rid, effective_digest, base_out)
                if recovered_first is not None:
                    return recovered_first
                prev_attempts = int(existing.get("attempt_count") or 1)
                if prev_attempts >= 2:
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": "ERR_RETRY_LIMIT_EXCEEDED",
                        "detail": (
                            f"request_id {rid!r} already exhausted its single automatic recovery retry "
                            f"(attempts={prev_attempts}); inspect failure details and issue a new request_id."
                        ),
                        "last_error_code": existing.get("error_code"),
                        "preserved_staging_rel": existing.get("preserved_staging_rel"),
                        "current_revision": ws.get("current_revision"),
                    }
                attempt_count = prev_attempts + 1

        recovered_payload = _edit_recover_apply_request(ws_root, ws, rid, effective_digest, base_out)
        if recovered_payload is not None:
            return recovered_payload

        # Fresh attempt (no receipt, or previous attempt recorded as failed/aborted without promotion).
        if ws.get("current_revision") != base_rev:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_PLAN_STALE",
                "detail": (
                    f"Plan {plan_id!r} is bound to base revision {base_rev!r} but the workspace current revision is "
                    f"{ws.get('current_revision')!r}; re-run plan-edit against the current revision."
                ),
            }
        manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, base_rev)
        inv = manifest.get("inventory") or {}
        refs = inv.get("refs") or {}
        ref_s = str(plan.get("target_ref") or "")
        ref_rec = refs.get(ref_s)
        target_now = _edit_plan_target_from_ref(inv, ref_s) if isinstance(ref_rec, dict) else None
        if target_now is None:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_TARGET_NOT_FOUND",
                "detail": f"Plan target ref '{ref_s}' no longer resolves in base revision {base_rev}.",
            }
        planned_target = plan.get("target") or {}
        if str(planned_target.get("kind") or "") == "legend":
            _stale_fields: Tuple[str, ...] = (
                "kind",
                "raw_text",
                "font_size_pt",
                "position_preset",
                "anchor_page_pct",
                "editable_properties",
            )
        elif str(planned_target.get("kind") or "") == "axis":
            _stale_fields = (
                "kind",
                "axis",
                "limits",
                "scale",
                "invert",
                "title_raw_text",
                "title_font_size_pt",
                "editable_properties",
            )
        else:
            _stale_fields = (
                "kind",
                "line_color",
                "line_width_pt",
                "line_style",
                "symbol_color",
                "symbol_size_pt",
                "editable_properties",
            )
        if (
            target_now.get("binding_fingerprint") != planned_target.get("binding_fingerprint")
            or not target_now.get("editable")
            or {k: target_now.get(k) for k in _stale_fields}
            != {k: planned_target.get(k) for k in _stale_fields}
        ):
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_PLAN_STALE",
                "detail": "Target object or its observed values no longer match the plan; re-run plan-edit.",
            }
        src_rec = ws.get("source") or {}
        src_path = Path(str(src_rec.get("path") or ""))
        src_recorded = str(src_rec.get("sha256") or "")
        try:
            src_live = tc.sha256_file(src_path)
        except OSError as exc:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_SOURCE_CHANGED",
                "detail": f"Original project is unreadable or was removed ({src_path}): {exc}; re-run inspect-project.",
            }
        if src_recorded and src_live != src_recorded:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_SOURCE_CHANGED",
                "detail": (
                    "Original project changed after it was inspected "
                    f"(recorded {src_recorded[:12]}..., live {src_live[:12]}...); re-run inspect-project in a new workspace."
                ),
            }

        new_rev = pio.edit_ws_next_revision_id(ws)
        stage_key = pio.edit_ws_stage_key(new_rev, rid, attempt=attempt_count)
        rid_hash = pio.edit_ws_stage_key(new_rev, rid).split("___", 1)[1]
        preserved_interrupted_rel: Optional[str] = None
        if attempt_count > 1 and existing is not None and existing.get("status") == "in_progress":
            rec_skey = existing.get("stage_key")
            if isinstance(rec_skey, str):
                cand_skey = rec_skey.strip()
                if (
                    cand_skey != stage_key
                    and pio._EDIT_WS_STAGE_RE.fullmatch(cand_skey)
                    and "___" in cand_skey
                    and cand_skey.split("___", 1)[1].split("_t", 1)[0] == rid_hash
                ):
                    rel_cands = [f"staging/{cand_skey}"]
                    if "_t" not in cand_skey:
                        rel_cands.append(f"staging/_interrupted_{cand_skey}_try{attempt_count - 1}")
                    for rel_cand in rel_cands:
                        try:
                            if pio.edit_ws_member_path(ws_root, rel_cand).is_dir():
                                preserved_interrupted_rel = rel_cand
                                break
                        except OSError:
                            continue
        # Preflight native dependency import before mutating staging/receipts so missing
        # origin_builder/numpy/pandas fails cleanly without leaving an in_progress receipt.
        import origin_builder as _ob_preflight  # noqa: F401

        pio.edit_ws_purge_staging(ws_root, stage_key)
        in_prog_receipt: Dict[str, Any] = {
            "schema_version": EDIT_REQUEST_SCHEMA,
            "kind": "apply",
            "workspace_id": ws.get("workspace_id"),
            "request_id": rid,
            "request_digest": effective_digest,
            "plan_id": plan_id,
            "status": "in_progress",
            "attempt_count": attempt_count,
            "execution_mode": "origin_native",
            "base_revision": base_rev,
            "target_revision": new_rev,
            "stage_key": stage_key,
            "preserved_staging_rel": preserved_interrupted_rel,
            "started_at": _edit_now_iso(),
        }
        pio.edit_ws_save_request(ws_root, rid, in_prog_receipt)
        staged_proj = pio.edit_ws_stage_project(ws_root, ws, base_rev, new_rev, stage_key=stage_key)
        res = _edit_execute_staged_change(
            ws_root=ws_root,
            ws=ws,
            base_manifest=manifest,
            plan=plan,
            new_rev=new_rev,
            staged_proj=staged_proj,
        )
        if not res.get("ok"):
            failed_stage = str(res.get("exception_stage") or res.get("stage") or "")
            preserved_rel: Optional[str] = None
            if failed_stage in ("save", "reopen", "reopen_capture", "previews", "audit"):
                staged_dir_cur = pio.edit_ws_member_path(ws_root, f"staging/{stage_key}")
                if staged_dir_cur.is_dir():
                    keep_name = f"_failed_{stage_key}_try{attempt_count}"
                    keep_dir = pio.edit_ws_member_path(ws_root, f"staging/{keep_name}")
                    if keep_dir.exists():
                        shutil.rmtree(keep_dir, ignore_errors=True)
                    try:
                        os.rename(str(staged_dir_cur), str(keep_dir))
                        preserved_rel = f"staging/{keep_name}"
                    except OSError:
                        pio.edit_ws_purge_staging(ws_root, stage_key)
            else:
                pio.edit_ws_purge_staging(ws_root, stage_key)
            fail_receipt = {
                "schema_version": EDIT_REQUEST_SCHEMA,
                "kind": "apply",
                "workspace_id": ws.get("workspace_id"),
                "request_id": rid,
                "request_digest": effective_digest,
                "plan_id": plan_id,
                "status": "failed",
                "attempt_count": attempt_count,
                "execution_mode": "origin_native",
                "base_revision": base_rev,
                "revision": None,
                "parent_revision": base_rev,
                "error_code": res.get("error_code"),
                "detail": res.get("detail"),
                "failed_stage": failed_stage,
                "preserved_staging_rel": preserved_rel,
                "readback_checks": res.get("in_session_readback") or res.get("readback_checks"),
                "diff": res.get("diff"),
                "attempted_at": _edit_now_iso(),
                "current_revision": ws.get("current_revision"),
            }
            pio.edit_ws_save_request(ws_root, rid, fail_receipt)
            return {
                **base_out,
                "status": "error",
                "error_code": res.get("error_code"),
                "detail": res.get("detail"),
                "failed_stage": fail_receipt["failed_stage"],
                "attempt_count": attempt_count,
                "preserved_staging_rel": preserved_rel,
                "promoted": False,
                "current_revision": ws.get("current_revision"),
                "readback_checks": fail_receipt.get("readback_checks"),
                "diff": res.get("diff"),
            }
        cand_inv = res["candidate_inventory"]
        previews2 = res["candidate_previews"] or {}
        previews_base = manifest.get("previews") or {}
        base_previews_abs: Dict[str, Path] = {}
        for gname_k, bpv in previews_base.items():
            if isinstance(bpv, dict) and bpv.get("preview_rel"):
                base_previews_abs[gname_k] = pio.edit_ws_member_path(ws_root, f"revisions/{base_rev}/{bpv['preview_rel']}")
        target_meta = plan.get("target") or {}
        target_page_idx = int(target_meta.get("page_index") or 0)
        target_lnum = int(target_meta.get("layer_num") or 0)
        target_page = next(
            (p for p in cand_inv.get("pages") or [] if int(p.get("page_index") or 0) == target_page_idx),
            None,
        )
        base_layer = _edit_find_layer_entry(inv, target_page_idx, target_lnum) or {}
        target_layer = _edit_find_layer_entry(cand_inv, target_page_idx, target_lnum) or {}
        comparisons: Dict[str, Any] = {}
        unexplained: List[str] = []
        allowed_regions: Optional[List[List[float]]] = None
        region_error: Optional[str] = None
        if str(target_meta.get("kind") or "") == "legend":
            if target_page is None or not target_layer:
                region_error = "target page/layer missing from the reopened candidate inventory"
            else:
                allowed_regions, region_error = _edit_legend_allowed_regions(base_layer, target_layer)
        elif str(target_meta.get("kind") or "") == "axis":
            if target_page is None or not target_layer:
                region_error = "target page/layer missing from the reopened candidate inventory"
            else:
                allowed_regions, region_error = _edit_axis_allowed_regions(
                    target_page, target_layer, str(target_meta.get("axis") or ""), norm_changes
                )
        else:
            target_plot = None
            for pl in target_layer.get("plots") or []:
                if int(pl.get("plot_num") or 0) == int(target_meta.get("plot_num") or 0):
                    target_plot = pl
            if target_page is None or target_plot is None:
                region_error = "target page/layer/plot missing from the reopened candidate inventory"
            else:
                allowed_regions, region_error = _edit_target_page_allowed_regions(
                    target_page, target_layer, target_plot, norm_changes
                )
        if region_error:
            unexplained.append(f"pixel localization unavailable: {region_error}")
        for gname_k, cpv in previews2.items():
            b_abs = base_previews_abs.get(gname_k)
            if not isinstance(cpv, dict):
                unexplained.append(f"{gname_k}: preview record is malformed")
                comparisons[gname_k] = {"comparable": False, "error": "malformed preview record"}
                continue
            if cpv.get("error") or not cpv.get("preview_rel"):
                err = cpv.get("error") or "preview export produced no image"
                unexplained.append(f"{gname_k}: {err}")
                comparisons[gname_k] = {"comparable": False, "error": err}
                continue
            c_abs = pio.edit_ws_member_path(ws_root, f"staging/{stage_key}/{cpv['preview_rel']}")
            stats = _edit_compare_preview_images(b_abs, c_abs)
            is_target_page = int(cpv.get("page_index") or 0) == target_page_idx
            stats["target_page"] = is_target_page
            if not stats.get("comparable"):
                unexplained.append(f"{gname_k}: {stats.get('error') or 'preview comparison failed'}")
            elif stats.get("shape_changed"):
                unexplained.append(
                    f"{gname_k}: preview dimensions changed {stats.get('shape_before')} -> {stats.get('shape_after')}"
                )
            elif is_target_page:
                if allowed_regions is not None:
                    reg = _edit_preview_region_audit(b_abs, c_abs, allowed_regions)
                    stats["region_audit"] = reg
                    if not reg.get("ok"):
                        unexplained.append(f"{gname_k}: {reg.get('error') or 'region audit failed'}")
            else:
                if int(stats.get("changed_pixels") or 0) != 0:
                    unexplained.append(
                        f"{gname_k}: non-target page preview changed ({stats.get('changed_pixels')} pixel(s), "
                        f"fraction={stats.get('changed_fraction')})"
                    )
            comparisons[gname_k] = stats
        for gname_k in base_previews_abs:
            if gname_k not in previews2:
                unexplained.append(f"{gname_k}: after-preview missing")
        audit = res.get("audit") or {}
        audit_ok = bool(audit.get("passed"))
        if unexplained or not audit_ok:
            preserved_rel2: Optional[str] = None
            staged_dir_cur2 = pio.edit_ws_member_path(ws_root, f"staging/{stage_key}")
            if staged_dir_cur2.is_dir():
                keep_name2 = f"_failed_{stage_key}_try{attempt_count}"
                keep_dir2 = pio.edit_ws_member_path(ws_root, f"staging/{keep_name2}")
                if keep_dir2.exists():
                    shutil.rmtree(keep_dir2, ignore_errors=True)
                try:
                    os.rename(str(staged_dir_cur2), str(keep_dir2))
                    preserved_rel2 = f"staging/{keep_name2}"
                except OSError:
                    pio.edit_ws_purge_staging(ws_root, stage_key)
            code = "ERR_UNEXPECTED_PREVIEW_CHANGE" if unexplained else "ERR_EDIT_AUDIT_FAILED"
            detail = (
                "Preview verification failed: " + "; ".join(unexplained[:4])
                if unexplained
                else f"Post-edit audit failed: {(audit.get('blocking_errors') or [{}])[0]}"
            )
            fail_receipt = {
                "schema_version": EDIT_REQUEST_SCHEMA,
                "kind": "apply",
                "workspace_id": ws.get("workspace_id"),
                "request_id": rid,
                "request_digest": effective_digest,
                "plan_id": plan_id,
                "status": "failed",
                "attempt_count": attempt_count,
                "execution_mode": "origin_native",
                "base_revision": base_rev,
                "revision": None,
                "parent_revision": base_rev,
                "error_code": code,
                "detail": detail,
                "preserved_staging_rel": preserved_rel2,
                "audit": audit,
                "preview_comparison": comparisons,
                "diff": res.get("diff"),
                "attempted_at": _edit_now_iso(),
                "current_revision": ws.get("current_revision"),
            }
            pio.edit_ws_save_request(ws_root, rid, fail_receipt)
            return {
                **base_out,
                "status": "error",
                "error_code": code,
                "detail": detail,
                "attempt_count": attempt_count,
                "preserved_staging_rel": preserved_rel2,
                "promoted": False,
                "audit": audit,
                "preview_comparison": comparisons,
                "current_revision": ws.get("current_revision"),
            }
        edit_info = {
            "request_id": rid,
            "request_digest": effective_digest,
            "plan_id": plan_id,
            "plan_digest": plan.get("request_digest"),
            "base_revision": base_rev,
            "target_ref": ref_s,
            "target": plan.get("target"),
            "changes": norm_changes,
            "old_values": plan.get("old_values"),
            "new_values": plan.get("new_values"),
            "diff": res.get("diff") or [],
            "reopen_verified": True,
            "audit": audit,
            "preview_comparison": comparisons,
            "pixel_values": {
                "origin_native": True,
                "readback": res.get("in_session_readback") or [],
            },
            "executed_at": _edit_now_iso(),
        }
        manifest2 = _edit_build_manifest(
            new_rev,
            kind="edit",
            parent=base_rev,
            ws=ws,
            inventory=cand_inv,
            previews=previews2,
            edit_info=edit_info,
            audit_reconciled_axis_titles=res.get("audit_reconciled_axis_titles"),
        )
        ws = pio.edit_ws_commit_revision(
            ws_root,
            ws,
            rev_id=new_rev,
            staged_project=staged_proj,
            manifest=manifest2,
            kind="edit",
            parent=base_rev,
            request_id=rid,
            plan_id=plan_id,
            stage_key=stage_key,
            set_current=True,
        )
        receipt = _edit_build_apply_receipt(ws_root, ws, new_rev, manifest2, rid, effective_digest)
        pio.edit_ws_save_request(ws_root, rid, receipt)
        payload = dict(receipt)
        payload.update({"status": "success", "idempotent_replay": False, "current_revision": new_rev})
        return payload


def _edit_finalize_undo_receipt(
    ws_root: Path,
    ws: Dict[str, Any],
    target_rev: str,
    undid_rev: str,
    rid: str,
    eff_digest: str,
) -> Dict[str, Any]:
    manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, target_rev)
    recs = ws.get("revisions") or {}
    previews_public = {
        gname_k: {
            "page_index": pv.get("page_index"),
            "preview_rel": f"revisions/{target_rev}/{pv['preview_rel']}" if isinstance(pv, dict) and pv.get("preview_rel") else None,
            "preview_sha256": pv.get("preview_sha256") if isinstance(pv, dict) else None,
        }
        for gname_k, pv in (manifest.get("previews") or {}).items()
        if isinstance(pv, dict)
    }
    return {
        "schema_version": EDIT_REQUEST_SCHEMA,
        "kind": "undo",
        "already_current": False,
        "workspace_id": ws.get("workspace_id"),
        "workspace_path": str(ws_root),
        "request_id": rid,
        "request_digest": eff_digest,
        "status": "committed",
        "execution_mode": "offline_undo",
        "undid_revision": undid_rev,
        "revision": target_rev,
        "previous_revision": undid_rev,
        "revisions_preserved": sorted(recs.keys()),
        "previews": previews_public,
        "project_rel": (recs.get(target_rev) or {}).get("project_rel"),
        "project_sha256": (recs.get(target_rev) or {}).get("project_sha256"),
        "undo_at": _edit_now_iso(),
    }


def edit_undo_change(
    workspace_dir: str | Path,
    expected_revision: str,
    request_id: str,
    *,
    timeout_sec: float = 5.0,
) -> Dict[str, Any]:
    """Repoint the workspace current revision to the verified parent revision of `expected_revision`.

    A write-ahead `pending` receipt is persisted before the pointer switch, so a crash between the
    switch and the final receipt is finalized on retry instead of stepping back a second time.
    """
    ws_root = pio.assert_no_symlink_lineage(workspace_dir, label="edit_workspace")
    exp_s = pio.edit_ws_validate_revision_id(expected_revision)
    rid = pio.edit_ws_validate_request_id(request_id)
    with pio.edit_ws_lock(ws_root, timeout_sec=timeout_sec):
        ws = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[exp_s])
        eff_digest = _edit_sha({"kind": "undo", "workspace_id": ws.get("workspace_id"), "expected_revision": exp_s})
        base_out: Dict[str, Any] = {
            "execution_mode": "offline_undo",
            "workspace_id": ws.get("workspace_id"),
            "workspace_path": str(ws_root),
            "request_id": rid,
            "expected_revision": exp_s,
        }
        existing = pio.edit_ws_load_request(ws_root, rid)
        if existing is not None:
            if existing.get("request_digest") != eff_digest:
                return {
                    **base_out,
                    "status": "error",
                    "error_code": "ERR_REQUEST_ID_CONFLICT",
                    "detail": f"request_id {rid!r} was already used for a different effective request.",
                }
            if existing.get("status") == "committed":
                tgt = str(existing.get("revision") or "")
                rec_t = (ws.get("revisions") or {}).get(tgt)
                if not isinstance(rec_t, dict):
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": "ERR_RECEIPT_ARTIFACTS_MISSING",
                        "detail": f"Undo receipt {rid!r} references missing revision {tgt!r}.",
                    }
                pio.edit_ws_verify_revision_files(ws_root, tgt, rec_t)
                pio.edit_ws_verify_preview_files(ws_root, tgt, existing.get("previews") or {})
                payload = dict(existing)
                payload["status"] = "success"
                payload["idempotent_replay"] = True
                payload["current_revision"] = ws.get("current_revision")
                payload["already_current"] = ws.get("current_revision") == tgt
                return payload
            if existing.get("status") == "pending":
                tgt = str(existing.get("revision") or "")
                recs_now = ws.get("revisions") or {}
                if tgt not in recs_now:
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": "ERR_UNDO_PARENT_MISSING",
                        "detail": f"Pending undo {rid!r} references unregistered revision {tgt!r}.",
                    }
                cur_now = ws.get("current_revision")
                if cur_now not in (exp_s, tgt):
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": "ERR_REVISION_CONFLICT",
                        "detail": (
                            f"Pending undo {rid!r} expected current revision {exp_s!r} or {tgt!r}, "
                            f"but the workspace is at {cur_now!r}; manual inspection required."
                        ),
                        "current_revision": cur_now,
                    }
                try:
                    pio.edit_ws_verify_revision_files(ws_root, tgt, recs_now[tgt])
                    tgt_manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, tgt)
                    pio.edit_ws_verify_preview_files(ws_root, tgt, tgt_manifest.get("previews") or {})
                except Exception as exc:
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": _extract_error_code(exc, "ERR_RECEIPT_ARTIFACTS_MISSING"),
                        "detail": f"Pending undo target revision {tgt!r} failed artifact verification: {exc}",
                        "current_revision": cur_now,
                    }
                if cur_now == exp_s:
                    pio.edit_ws_switch_current(ws_root, ws, tgt)
                    already = False
                else:
                    already = True
                receipt = _edit_finalize_undo_receipt(ws_root, ws, tgt, exp_s, rid, eff_digest)
                pio.edit_ws_save_request(ws_root, rid, receipt)
                payload = dict(receipt)
                payload.update(
                    {
                        "status": "success",
                        "idempotent_replay": True,
                        "recovered": "pending_undo_receipt_finalized",
                        "current_revision": tgt,
                        "already_current": already,
                    }
                )
                return payload
        cur = ws.get("current_revision")
        if exp_s != cur:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_REVISION_CONFLICT",
                "detail": f"expected current revision {exp_s!r}, but the workspace current revision is {cur!r}.",
                "current_revision": cur,
            }
        recs = ws.get("revisions") or {}
        cur_rec = recs.get(exp_s) or {}
        parent = cur_rec.get("parent")
        if not parent:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_UNDO_NO_PARENT",
                "detail": f"Revision {exp_s!r} has no parent revision to undo to (already at the initial snapshot).",
                "current_revision": cur,
            }
        if parent not in recs:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_UNDO_PARENT_MISSING",
                "detail": f"Parent revision {parent!r} of {exp_s!r} is not registered in the workspace ledger.",
                "current_revision": cur,
            }
        parent_manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, parent)
        try:
            pio.edit_ws_verify_preview_files(ws_root, parent, parent_manifest.get("previews") or {})
        except Exception as exc:
            return {
                **base_out,
                "status": "error",
                "error_code": _extract_error_code(exc, "ERR_RECEIPT_ARTIFACTS_MISSING"),
                "detail": f"Parent revision {parent!r} failed preview verification: {exc}",
                "current_revision": cur,
            }
        pending_receipt: Dict[str, Any] = {
            "schema_version": EDIT_REQUEST_SCHEMA,
            "kind": "undo",
            "workspace_id": ws.get("workspace_id"),
            "workspace_path": str(ws_root),
            "request_id": rid,
            "request_digest": eff_digest,
            "status": "pending",
            "execution_mode": "offline_undo",
            "undid_revision": exp_s,
            "revision": parent,
            "previous_revision": exp_s,
            "started_at": _edit_now_iso(),
        }
        pio.edit_ws_save_request(ws_root, rid, pending_receipt)
        ws = pio.edit_ws_switch_current(ws_root, ws, parent)
        receipt = _edit_finalize_undo_receipt(ws_root, ws, parent, exp_s, rid, eff_digest)
        pio.edit_ws_save_request(ws_root, rid, receipt)
        payload = dict(receipt)
        payload.update({"status": "success", "idempotent_replay": False, "current_revision": parent, "already_current": False})
        return payload


# ---------------------------------------------------------------------------
# Shared Edit Workspace CLI (SSOT for run_pipeline fast path & main())
# ---------------------------------------------------------------------------

EDIT_CLI_SUBCOMMANDS = ("inspect-project", "preview-graph", "plan-edit", "apply-edit", "undo-edit")


def add_edit_subparsers(sub: Any) -> None:
    """Register the 5 copy-first edit workspace subcommands onto an argparse subparser group."""
    p_einspect = sub.add_parser(
        "inspect-project",
        help="Copy-first inspect an Origin project into an edit workspace (creates revision r0 with object refs and previews)",
    )
    p_einspect.add_argument(
        "project",
        nargs="?",
        default=None,
        help="Path to the user .opju/.opj project (read-only; optional when --from-active-origin is set)",
    )
    p_einspect.add_argument(
        "--from-active-origin",
        dest="from_active_origin",
        action="store_true",
        default=False,
        help="Read-only snapshot from the currently saved active OriginPro GUI window (never modifies or closes it)",
    )
    p_einspect.add_argument("--workspace", required=True, help="Workspace directory that stores revision snapshots, plans and receipts")
    p_einspect.add_argument(
        "--workspace-id",
        dest="workspace_id",
        default=None,
        help="Optional workspace identifier (default: workspace directory name)",
    )

    p_epreview = sub.add_parser("preview-graph", help="Return the stored thumbnail path of one graph page in a workspace revision")
    p_epreview.add_argument("--workspace", required=True)
    p_epreview.add_argument("--revision", required=True, help="Workspace revision id (e.g. r0)")
    p_epreview.add_argument("--page", required=True, help="Page ref (e.g. r0-g2), plot/legend ref, or graph page short name")

    p_eplan = sub.add_parser("plan-edit", help="Validate an edit request or selective style copy against a revision-scoped object ref and write a bound edit plan")
    p_eplan.add_argument("--workspace", required=True)
    p_eplan.add_argument("--base-revision", dest="base_revision", required=True, help="Base revision id the target ref was issued for")
    p_eplan.add_argument("--target", dest="target_ref", required=True, help="Plot, legend, or axis ref from inspect-project (e.g. <scope>-r0-g1-l1-p1, -legend, -axis-x)")
    p_eplan.add_argument("--changes", default=None, help="JSON array of {property, expected, value} changes, or @path/to/changes.json")
    p_eplan.add_argument("--copy-from-ref", dest="copy_from_ref", default=None, help="Source object ref for selective style copy (data, limits, title_text excluded)")
    p_eplan.add_argument("--copy-from-workspace", dest="copy_from_workspace", default=None, help="Optional source workspace directory for cross-project style copy")
    p_eplan.add_argument("--copy-from-revision", dest="copy_from_revision", default=None, help="Optional source revision id (defaults to revision encoded in --copy-from-ref)")
    p_eplan.add_argument("--copy-properties", dest="copy_properties", default=None, help="Optional JSON array or comma-separated list of style properties to copy")

    p_eapply = sub.add_parser(
        "apply-edit",
        help="Apply a bound edit plan on a staged copy with reopen verification, structural diff, audit and atomic revision commit",
    )
    p_eapply.add_argument("--workspace", required=True)
    p_eapply.add_argument("--plan-id", dest="plan_id", required=True)
    p_eapply.add_argument("--request-id", dest="request_id", required=True)

    p_eundo = sub.add_parser("undo-edit", help="Switch the workspace current revision back to the verified parent revision")
    p_eundo.add_argument("--workspace", required=True)
    p_eundo.add_argument("--expect-current", dest="expected_revision", required=True, help="Current revision id the undo expects")
    p_eundo.add_argument("--request-id", dest="request_id", required=True)


def dispatch_edit_cli_args(args: Any) -> Dict[str, Any]:
    """Execute one parsed edit workspace CLI command and return its JSON-serializable payload."""
    if args.cmd == "inspect-project":
        proj_arg = getattr(args, "project", None)
        active_meta: Optional[Dict[str, Any]] = None
        if bool(getattr(args, "from_active_origin", False)):
            if proj_arg:
                raise ValueError("ERR_INVALID_ARGUMENT: Pass either a project path or --from-active-origin, not both.")
            probe = oc.inspect_active_origin_readonly()
            if probe.get("status") != "ok":
                return probe
            proj_arg = str(probe["project_path"])
            active_meta = {
                "from_active_origin": True,
                "active_window": probe.get("active_window"),
                "modified": False,
            }
        elif not proj_arg:
            raise ValueError("ERR_INVALID_ARGUMENT: project path is required unless --from-active-origin is set.")
        res = inspect_edit_project(
            proj_arg,
            args.workspace,
            workspace_id=args.workspace_id,
        )
        if active_meta is not None and isinstance(res, dict):
            res["active_origin_snapshot"] = active_meta
        return res
    if args.cmd == "preview-graph":
        return edit_preview_graph(args.workspace, args.revision, args.page)
    if args.cmd == "plan-edit":
        raw_changes: Any = None
        if getattr(args, "changes", None) is not None:
            raw_ch = str(args.changes).strip()
            if raw_ch.startswith("@"):
                raw_changes = json.loads(Path(raw_ch[1:]).resolve().read_text(encoding="utf-8"))
            else:
                raw_changes = json.loads(raw_ch)
        copy_from_payload: Optional[Dict[str, Any]] = None
        has_copy_args = any(
            getattr(args, attr, None) is not None
            for attr in ("copy_from_ref", "copy_from_workspace", "copy_from_revision", "copy_properties")
        )
        if has_copy_args:
            copy_from_payload = {"source_ref": getattr(args, "copy_from_ref", None)}
            if getattr(args, "copy_from_workspace", None) is not None:
                copy_from_payload["source_workspace"] = args.copy_from_workspace
            if getattr(args, "copy_from_revision", None) is not None:
                copy_from_payload["source_revision"] = args.copy_from_revision
            raw_cp = getattr(args, "copy_properties", None)
            if raw_cp is not None:
                s_cp = str(raw_cp).strip()
                if s_cp.startswith("["):
                    copy_from_payload["properties"] = json.loads(s_cp)
                elif s_cp:
                    copy_from_payload["properties"] = [item.strip() for item in s_cp.split(",") if item.strip()]
                else:
                    copy_from_payload["properties"] = []
        return edit_plan_change(
            args.workspace,
            args.base_revision,
            args.target_ref,
            raw_changes,
            copy_from=copy_from_payload,
        )
    if args.cmd == "apply-edit":
        return edit_apply_plan(args.workspace, args.plan_id, args.request_id)
    if args.cmd == "undo-edit":
        return edit_undo_change(args.workspace, args.expected_revision, args.request_id)
    raise ValueError(f"ERR_UNKNOWN_COMMAND: Unsupported edit CLI command {args.cmd!r}.")


def format_edit_cli_exception(exc: BaseException, *, cmd: Optional[str] = None) -> Dict[str, Any]:
    """Format edit CLI exceptions with schema parity to `run_pipeline._format_cli_exception`."""
    msg = str(exc).strip() or exc.__class__.__name__
    err_code = "ERR_PIPELINE_RUNTIME"
    field_path: Optional[str] = None
    hint = "Inspect the message above and verify workspace, revision, target ref, and JSON arguments."

    if isinstance(exc, UnicodeDecodeError):
        err_code = "ERR_CONFIG_ENCODING"
        field_path = "changes"
        hint = "Re-save the changes file as UTF-8 without BOM."
    elif isinstance(exc, json.JSONDecodeError):
        err_code = "ERR_CONFIG_JSON_SYNTAX"
        field_path = f"line {exc.lineno}, col {exc.colno}"
        hint = "Fix JSON syntax (check commas, quotes, and escape Windows backslashes as '/' or '\\')."
    elif isinstance(exc, FileNotFoundError):
        err_code = "ERR_FILE_NOT_FOUND"
        hint = "Verify the file path exists and the workspace/plan has been created."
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
        elif isinstance(exc, (ValueError, TypeError)):
            err_code = "ERR_CONFIG_VALIDATION"

    session_entered = bool(getattr(exc, "_origin_session_entered", False))
    out: Dict[str, Any] = {
        "status": "error",
        "execution_mode": "origin_native" if session_entered else "error",
        "native_origin_executed": session_entered,
        "error_code": err_code,
        "exception_type": exc.__class__.__name__,
        "message": msg,
        "hint": hint,
    }
    if cmd:
        out["command"] = cmd
    if field_path:
        out["field_path"] = field_path
    return out


def run_edit_cli(argv: Sequence[str]) -> int:
    """Authoritative zero-numpy/zero-pandas CLI entry for the 5 edit subcommands (never falls through)."""
    import argparse

    parser = argparse.ArgumentParser(prog="run_pipeline.py")
    parser.add_argument("--debug-traceback", action="store_true", default=False)
    sub = parser.add_subparsers(dest="cmd", required=True)
    add_edit_subparsers(sub)
    args = parser.parse_args(list(argv))
    try:
        out = dispatch_edit_cli_args(args)
    except Exception as exc:
        if args.debug_traceback:
            raise
        err_out = format_edit_cli_exception(exc, cmd=args.cmd)
        print(json.dumps(err_out, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if (isinstance(out, dict) and out.get("status") == "success") else 2
