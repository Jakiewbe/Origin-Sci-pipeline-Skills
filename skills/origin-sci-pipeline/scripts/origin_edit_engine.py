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
#   * Only plain 2D, ungrouped, solid-color plots (unlocked worksheet columns) and single live 2D layer legends
#     (non-rotated, left/top aligned, no inline font overrides) are editable.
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
)
_EDIT_LEGEND_PROPERTIES = (
    "position_preset",
    "anchor_page_pct",
    "font_size_pt",
)
_EDIT_ALL_ALLOWED_PROPERTIES = _EDIT_ALLOWED_PROPERTIES + _EDIT_LEGEND_PROPERTIES
_EDIT_LEGEND_PRESETS = ("top_right", "top_left", "bottom_right", "bottom_left")
_EDIT_LEGEND_ALL_EXPECTED_PRESETS = _EDIT_LEGEND_PRESETS + ("custom",)
_EDIT_LEGEND_FONT_MIN_PT = 4.0
_EDIT_LEGEND_FONT_MAX_PT = 72.0
_EDIT_LEGEND_FONT_TOL_PT = 0.02
_EDIT_LEGEND_POS_TOL_PCT = 0.15
_EDIT_LEGEND_INLINE_FONT_RE = re.compile(r"\\(?:f:[^()]+|p\d+(?:\.\d+)?|z\d+(?:\.\d+)?)\(", re.IGNORECASE)
_EDIT_EDITABLE_KINDS = ("line", "scatter", "line_symbol")
_EDIT_KIND_PROPERTIES: Dict[str, Tuple[str, ...]] = {
    "line": ("line_color", "line_width_pt", "line_style"),
    "scatter": ("symbol_color", "symbol_size_pt"),
    "line_symbol": ("line_color", "line_width_pt", "line_style", "symbol_color", "symbol_size_pt"),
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
    if lx0 >= fl - tol and lx1 <= fl + fw + tol and ly0 >= ft - tol and ly1 <= ft + fh + tol:
        cx = 0.5 * (lx0 + lx1)
        cy = 0.5 * (ly0 + ly1)
        mx = fl + 0.5 * fw
        my = ft + 0.5 * fh
        if cy >= my:
            return "bottom_right" if cx >= mx else "bottom_left"
        return "top_right" if cx >= mx else "top_left"
    return "custom"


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

    if kind == "scatter":
        primary_color = symbol_color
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
        "primary_color": primary_color,
    }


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

    sh_lt = oc.lt_float_safe(op, "Legend.show")
    if sh_lt is not None and math.isfinite(sh_lt):
        st["show"] = bool(int(round(sh_lt)) != 0)
    else:
        try:
            st["show"] = bool(int(getattr(primary_go, "Show", 0)) != 0)
        except Exception:
            st["show"] = False

    bg_v = oc.lt_float_safe(op, "Legend.background")
    bx_v = oc.lt_float_safe(op, "Legend.box")
    bg_i = int(round(bg_v)) if (bg_v is not None and math.isfinite(bg_v)) else 0
    bx_i = int(round(bx_v)) if (bx_v is not None and math.isfinite(bx_v)) else 0
    st["box_frame"] = bool(bg_i in (1, 2, 3, 4) or bx_i != 0)

    try:
        th = primary_go.Theme
    except Exception:
        th = None
    fnt_node = _edit_theme_child(th, "Font") if th is not None else None
    aln_node = _edit_theme_child(th, "Alignment") if th is not None else None
    dim_node = _edit_theme_child(th, "Dimension") if th is not None else None

    th_fsize = _edit_theme_node_double(fnt_node, "Size")
    lt_fsize = oc.lt_float_safe(op, "Legend.fsize")
    lt_fs_ok = lt_fsize is not None and math.isfinite(lt_fsize) and lt_fsize > 0.0
    th_fs_ok = th_fsize is not None and math.isfinite(th_fsize) and th_fsize > 0.0
    if lt_fs_ok and th_fs_ok:
        if abs(float(lt_fsize) - float(th_fsize)) <= 0.05:
            st["font_size_pt"] = round(float(lt_fsize), 2)
    elif lt_fs_ok:
        st["font_size_pt"] = round(float(lt_fsize), 2)
    elif th_fs_ok:
        st["font_size_pt"] = round(float(th_fsize), 2)

    st["h_align"] = _edit_theme_node_int(aln_node, "Horizontal")
    st["v_align"] = _edit_theme_node_int(aln_node, "Vertical")
    st["dim_units"] = _edit_theme_node_int(dim_node, "Units")
    th_angle = _edit_theme_node_int(th, "Angle") if th is not None else None
    lt_rot = oc.lt_float_safe(op, "Legend.rotate")
    if lt_rot is not None and math.isfinite(lt_rot):
        st["rotate_deg"] = int(round(lt_rot))
    else:
        st["rotate_deg"] = th_angle

    att_lt = oc.lt_float_safe(op, "Legend.attach")
    if att_lt is not None and math.isfinite(att_lt):
        st["attach"] = int(round(att_lt))

    lf_fixed = oc.lt_float_safe(op, "layer.fixed")
    layer_fixed = int(round(lf_fixed)) if (lf_fixed is not None and math.isfinite(lf_fixed)) else None
    st["layer_fixed"] = layer_fixed
    lf_fac = oc.lt_float_safe(op, "layer.factor")
    factor_f = float(lf_fac) if (lf_fac is not None and math.isfinite(lf_fac) and lf_fac > 0.0) else 1.0
    rect_in = lay_snap.get("rect_in")
    if layer_fixed == 1:
        st["layer_scale_k"] = round(factor_f, 4)
    elif (
        layer_fixed == 0
        and isinstance(rect_in, (list, tuple))
        and len(rect_in) == 4
        and pw_in > 0.0
        and ph_in > 0.0
    ):
        st["layer_scale_k"] = round(
            ot.compute_origin_layer_scale(float(rect_in[2]), float(rect_in[3]), float(pw_in), float(ph_in)) * factor_f,
            4,
        )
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
                raise RuntimeError(
                    f"ERR_CAPTURE_INCOMPLETE: Failed to read legend state on '{gn}' layer {lay_num}: {exc}"
                ) from exc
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
    if kind == "unknown":
        reasons.append({"code": "ERR_PLOT_KIND_UNKNOWN", "detail": "Curve type could not be read from the plot theme."})
    elif kind not in _EDIT_EDITABLE_KINDS:
        reasons.append(
            {
                "code": "ERR_PLOT_KIND_UNSUPPORTED",
                "detail": f"Only plain 2D line, scatter, or line_symbol plots are editable; this curve is '{kind}'.",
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


def _edit_plot_editable_properties(kind: str, editable: bool, line_style: Optional[str]) -> List[str]:
    if not editable:
        return []
    return [p for p in _EDIT_KIND_PROPERTIES.get(kind, ()) if not (p == "line_style" and line_style is None)]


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
                    "fill_color": s.get("fill_color"),
                    "border_color": s.get("border_color"),
                    "shading_mode": s.get("shading_mode"),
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
                    "legend_swatch": (f"\\l({pnum})" in legend_raw),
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
            leg_editable = len(leg_reasons) == 0
            leg_props = list(_EDIT_LEGEND_PROPERTIES) if leg_editable else []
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
            layers_out.append(
                {
                    "layer_num": lnum,
                    "is_2d_cartesian": bool(layer.get("is_2d_cartesian")),
                    "is_typography_overlay": bool(layer.get("is_typography_overlay")),
                    "plot_count": int(layer.get("plot_count") or n_plots),
                    "rect_page_pct": rect_pct,
                    "rect_in": layer.get("rect_in"),
                    "axis_titles": layer.get("axis_titles") or {},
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
    _edit_deep_diff(_edit_comparable(base_inv), _edit_comparable(cand_inv), "", diffs)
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
            if not has_pos or isinstance(cand, bool) or not isinstance(cand, (int, float)):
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
            return has_pos and cand == 7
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
            if not has_pos or isinstance(cand, bool) or not isinstance(cand, (int, float)):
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


def _edit_diff_allowed(
    diff_item: Dict[str, Any],
    plan: Dict[str, Any],
    target_meta: Dict[str, Any],
    *,
    base_inv: Optional[Dict[str, Any]] = None,
    cand_inv: Optional[Dict[str, Any]] = None,
) -> bool:
    path = str(diff_item.get("path") or "")
    if str(target_meta.get("kind") or "") == "legend":
        return _edit_legend_diff_allowed(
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
    applicable_props = (
        _EDIT_LEGEND_PROPERTIES
        if target_kind == "legend"
        else _EDIT_KIND_PROPERTIES.get(target_kind, ())
    )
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
        if prop in seen_props:
            return [], {"code": "ERR_DUPLICATE_CHANGE", "detail": f"Property {prop!r} appears more than once."}
        seen_props.add(str(prop))
        if prop in ("line_color", "symbol_color"):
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
        elif prop == "line_width_pt":
            exp_w, err_we = _edit_number_pt(ch.get("expected"), "expected")
            if err_we:
                return [], {"code": err_we.split(":", 1)[0], "detail": err_we}
            val_w, err_wv = _edit_number_pt(ch.get("value"), "value")
            if err_wv:
                return [], {"code": err_wv.split(":", 1)[0], "detail": err_wv}
            assert exp_w is not None and val_w is not None
            if math.isclose(exp_w, val_w, rel_tol=0.0, abs_tol=1e-9):
                return [], {"code": "ERR_NO_OP", "detail": "line_width_pt expected value equals requested value (no-op)."}
            observed_w = target_ref.get("line_width_pt")
            if not isinstance(observed_w, (int, float)) or isinstance(observed_w, bool) or abs(float(observed_w) - exp_w) > 0.005:
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"line_width_pt expected={exp_w} does not match the inspected value "
                        f"{observed_w if observed_w is not None else 'unknown'} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": "line_width_pt", "expected": exp_w, "value": val_w})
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
            "anchor_page_pct": leg.get("anchor_page_pct"),
            "lt_bbox_pct": leg.get("lt_bbox_pct"),
            "size_page_pct": leg.get("size_page_pct"),
            "position_preset": leg.get("position_preset"),
            "rect_page_pct": ly.get("rect_page_pct"),
            "editable": editable,
            "editable_properties": list(_EDIT_LEGEND_PROPERTIES) if editable else [],
            "reject_reasons": leg.get("reject_reasons") or [],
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


def _edit_build_manifest(
    revision: str,
    *,
    kind: str,
    parent: Optional[str],
    ws: Dict[str, Any],
    inventory: Dict[str, Any],
    previews: Dict[str, Any],
    edit_info: Optional[Dict[str, Any]] = None,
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
                        "line_style": cp.get("line_style"),
                        "symbol_color": pl.get("symbol_color"),
                        "symbol_size_pt": pl.get("symbol_size_pt"),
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
    if (not m_scope) and re.fullmatch(r"r\d+-g\d+(-l\d+-(?:p\d+|legend))?", ref):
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


def edit_plan_change(
    workspace_dir: str | Path,
    base_revision: str,
    target_ref: str,
    changes: Any,
    *,
    timeout_sec: float = 5.0,
) -> Dict[str, Any]:
    """Validate an edit request against a revision-scoped object ref and persist a bound edit plan (no COM, no writes)."""
    ws_root = pio.assert_no_symlink_lineage(workspace_dir, label="edit_workspace")
    base_rev = pio.edit_ws_validate_revision_id(base_revision)
    with pio.edit_ws_lock(ws_root, timeout_sec=timeout_sec):
        ws = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[base_rev])
        base_out: Dict[str, Any] = {
            "execution_mode": "offline_plan",
            "workspace_id": ws.get("workspace_id"),
            "base_revision": base_rev,
            "target_ref": target_ref,
            "current_revision": ws.get("current_revision"),
        }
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
        if refs[ref_s].get("kind") not in ("plot", "legend"):
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_NOT_EDITABLE",
                "detail": (
                    f"'{ref_s}' is a page ref, not an editable curve or legend; "
                    f"use a plot ref like '{expected_scope}-{base_rev}-g1-l1-p1' or a legend ref like '{expected_scope}-{base_rev}-g1-l1-legend'."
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
        norm_changes, err = _edit_validate_changes(changes, target)
        if err is not None:
            return {
                **base_out,
                "status": "rejected",
                "error_code": err["code"],
                "detail": err["detail"],
                "target": target,
            }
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
        else:
            layer_entry = _edit_find_layer_entry(inv, int(target["page_index"]), int(target["layer_num"])) or {}
            legend = layer_entry.get("legend") if isinstance(layer_entry.get("legend"), dict) else {}
            legend_raw = str(legend.get("raw_text") or "")
            for ch in norm_changes:
                if f"\\l({int(target['plot_num'])})" in legend_raw:
                    linked.append(
                        {
                            "type": "legend_line_swatch",
                            "layer_num": target["layer_num"],
                            "plot_num": target["plot_num"],
                            "note": (
                                f"Legend line sample \\l({int(target['plot_num'])}) follows the plot style automatically; "
                                "legend text and position stay unchanged."
                            ),
                        }
                    )
                    break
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
        digest_src = {
            "workspace_id": ws.get("workspace_id"),
            "base_revision": base_rev,
            "target_ref": ref_s,
            "binding_fingerprint": target.get("binding_fingerprint"),
            "changes": norm_changes,
        }
        digest = _edit_sha(digest_src)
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
        plan_path = pio.edit_ws_save_plan(ws_root, plan)
        return {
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
        if prop in ("line_color", "symbol_color"):
            got = resolved.get(prop)
            good = isinstance(got, str) and ot.normalize_hex(got) == ch.get("value")
            checks.append({"property": prop, "expected": ch.get("value"), "observed": got, "ok": bool(good)})
        elif prop == "line_width_pt":
            got = resolved.get("line_width_pt")
            good = (
                isinstance(got, (int, float))
                and not isinstance(got, bool)
                and abs(float(got) - float(ch.get("value"))) <= 0.02
            )
            checks.append({"property": "line_width_pt", "expected": ch.get("value"), "observed": got, "ok": bool(good)})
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
            checks.append({"property": "position_preset", "expected": val, "observed": pos_preset_after, "ok": bool(good)})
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


def _edit_target_applied(plan: Dict[str, Any], cand_inv: Dict[str, Any]) -> bool:
    target = plan.get("target") or {}
    if str(target.get("kind") or "") == "legend":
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
        if prop in ("line_color", "symbol_color"):
            got = found.get(prop)
            if not isinstance(got, str) or ot.normalize_hex(got) != ch.get("value"):
                return False
        elif prop == "line_width_pt":
            got = found.get("line_width_pt")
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


def _edit_audit_reopened(
    cand_inv: Dict[str, Any],
    capture: Dict[str, Any],
    saved_path: str | Path,
    previews: Dict[str, Any],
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
        }
    if not callable(audit_fn):
        return {
            "passed": False,
            "status": "error",
            "blocking_errors": [{"code": "ERR_AUDIT_UNAVAILABLE", "detail": "audit_rendered_deliverables is unavailable."}],
            "warnings": [],
            "warning_count": 0,
        }
    graph_snaps = capture.get("graph_snaps") or {}
    entries: List[Dict[str, Any]] = []
    for gi, pg in enumerate(cand_inv.get("pages") or []):
        gsnap = graph_snaps.get(pg.get("short_name"))
        if not isinstance(gsnap, dict):
            continue
        entries.append(
            {
                **gsnap,
                "role": ("primary" if gi == 0 else "selected"),
                "panel_layers": {},
                "axis_targets": _build_axis_targets_from_graph_snap(gsnap),
            }
        )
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
    return {
        "passed": passed,
        "status": str(res.get("status") or ("ok" if passed else "error")),
        "blocking_errors": blocking[:20],
        "warnings": warnings_l[:20],
        "warning_count": len(warnings_l),
    }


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
        if ch.get("property") == "line_width_pt":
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
    pad_x_pct = (
        half_extent_pt / 72.0 / page_w_in * 100.0 + 0.3
        if max_sym_pt > 0.0
        else 0.3
    )
    ylim = target_layer.get("ylim")
    y_bounds = target_plot.get("y_data_bounds")
    band: List[float]
    if (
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
        band = [x0 - pad_x_pct, ya - pad_y_pct, x1 + pad_x_pct, yb + pad_y_pct]
    else:
        return None, "target layer ylim or plot y_data_bounds missing/degenerate; cannot localize curve band"
    regions: List[List[float]] = [[max(0.0, band[0]), max(0.0, band[1]), min(100.0, band[2]), min(100.0, band[3])]]
    legend = target_layer.get("legend") if isinstance(target_layer.get("legend"), dict) else {}
    bbox = legend.get("bbox_page_pct")
    if bool(legend.get("show")) and bool(target_plot.get("legend_swatch")) and isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        try:
            lx0, ly0, lx1, ly1 = [float(v) for v in bbox]
            # Legend bbox readback can drift slightly (~0.6% empirically) against the exported raster;
            # pad by 3.0% of the page so only the legend swatch zone is permitted without opening a wide band.
            regions.append([max(0.0, lx0 - 3.0), max(0.0, ly0 - 3.0), min(100.0, lx1 + 3.0), min(100.0, ly1 + 3.0)])
        except (TypeError, ValueError):
            pass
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
        box = [lx0 - 1.8, ly0 - 1.2, lx1 + 2.2, ly1 + 3.2]
    else:
        box = [lx0 - 3.2, ly0 - 1.5, lx1 + 0.35 * lw + 2.5, ly1 + 0.65 * lh + 3.2]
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
                if leg_reasons:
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
                )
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
                        if prop in ("line_color", "symbol_color"):
                            cur_c = cur_props.get(prop)
                            if not isinstance(cur_c, str) or ot.normalize_hex(cur_c) != ch.get("expected"):
                                pre_err = (
                                    "ERR_EXPECTED_VALUE_MISMATCH",
                                    f"Live {prop} {cur_c!r} differs from expected {ch.get('expected')!r} before editing.",
                                )
                                break
                        elif prop == "line_width_pt":
                            cur_w = cur_props.get("line_width_pt")
                            if not isinstance(cur_w, (int, float)) or isinstance(cur_w, bool) or abs(float(cur_w) - float(ch.get("expected"))) > 0.005:
                                pre_err = (
                                    "ERR_EXPECTED_VALUE_MISMATCH",
                                    f"Live line_width_pt {cur_w!r} differs from expected {ch.get('expected')!r} before editing.",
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
                    else "Reopened candidate does not read back the requested value on the target curve."
                )
                return out
            out["stage"] = "previews"
            previews2 = _edit_export_previews(op, cand_inv.get("pages") or [], staged_dir)
            out["stage"] = "audit"
            audit = _edit_audit_reopened(cand_inv, capture2, saved, previews2)
            out["stage"] = "done"
            out.update(
                {
                    "ok": True,
                    "candidate_inventory": cand_inv,
                    "candidate_previews": previews2,
                    "audit": audit,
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
        expected_plan_digest = _edit_sha(
            {
                "workspace_id": ws.get("workspace_id"),
                "base_revision": base_rev,
                "target_ref": plan.get("target_ref"),
                "binding_fingerprint": (plan.get("target") or {}).get("binding_fingerprint"),
                "changes": norm_changes,
            }
        )
        if plan.get("request_digest") != expected_plan_digest or plan_id != "pl-" + expected_plan_digest[:16]:
            raise ValueError(
                f"ERR_INVALID_PLAN: Plan {plan_id!r} digest verification failed (plan file may have been tampered with)."
            )
        effective_digest = _edit_sha(
            {
                "base_revision": base_rev,
                "target_ref": plan.get("target_ref"),
                "changes": norm_changes,
            }
        )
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
    p_einspect.add_argument("project", help="Path to the user .opju/.opj project (read-only; the source file is never modified)")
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

    p_eplan = sub.add_parser("plan-edit", help="Validate an edit request against a revision-scoped object ref and write a bound edit plan")
    p_eplan.add_argument("--workspace", required=True)
    p_eplan.add_argument("--base-revision", dest="base_revision", required=True, help="Base revision id the target ref was issued for")
    p_eplan.add_argument("--target", dest="target_ref", required=True, help="Plot or legend ref from inspect-project (e.g. <scope>-r0-g1-l1-p1 or <scope>-r0-g1-l1-legend)")
    p_eplan.add_argument("--changes", required=True, help="JSON array of {property, expected, value} changes, or @path/to/changes.json")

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
        return inspect_edit_project(
            args.project,
            args.workspace,
            workspace_id=args.workspace_id,
        )
    if args.cmd == "preview-graph":
        return edit_preview_graph(args.workspace, args.revision, args.page)
    if args.cmd == "plan-edit":
        raw_ch = str(args.changes).strip()
        if raw_ch.startswith("@"):
            raw_changes = json.loads(Path(raw_ch[1:]).resolve().read_text(encoding="utf-8"))
        else:
            raw_changes = json.loads(raw_ch)
        return edit_plan_change(
            args.workspace,
            args.base_revision,
            args.target_ref,
            raw_changes,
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
