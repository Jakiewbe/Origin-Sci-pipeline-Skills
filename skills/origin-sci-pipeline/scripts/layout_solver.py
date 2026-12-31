"""
layout_solver.py - Pure-Python Physical Multi-Panel & LayoutPage Geometry Solver for SciOrigin.

Zero dependency on matplotlib, Origin COM runtime, or optional discipline packs.
Provides:
  1. Unified multi-panel `FigureSpec` layout planning (`LayoutSpec`, `LayoutPlan`,
     `solve_figure_layout_inches`, `compute_panel_data_bounds`) with shared-axis group
     validation and exact plot-area track alignment (`<= 1e-4 in`).
  2. Cross-OPJU `LayoutPage` composition geometry (`solve_compose_layout_mm`,
     `fit_object_in_slot_mm`, `quantize_mm_to_lu`, `_format_compose_panel_tag`) using
     shared-edge Decimal `ROUND_HALF_UP` quantization (`1 LU = 1/1000 in`).
  3. Isometric `4:3` physical frame bounds (`ISO_4_3_STEPS`, `pick_iso_4_3_step`,
     `compute_isometric_4_3_bounds`).
  4. Pure typography & native legend row-packing metrics (`estimate_origin_rich_text_em`,
     `compute_legend_swatch_metrics_pct`, `pack_horizontal_legend_rows`,
     `split_horizontal_legend_swatch_segments`) shared across `origin_builder` layout & export shield.
"""
from __future__ import annotations

import copy
import math
import re
import sys
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import origin_theme as ot


def to_jsonable(obj: Any) -> Any:
    """Recursively convert dataclasses, tuples, and numpy scalars/arrays into pure Python JSON types."""
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return float(obj)
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return obj.to_dict()
    if hasattr(obj, "tolist") and callable(obj.tolist):
        return to_jsonable(obj.tolist())
    if hasattr(obj, "item") and callable(obj.item):
        return to_jsonable(obj.item())
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    return obj


_to_jsonable = to_jsonable

MM_PER_INCH = 25.4
_MIN_LAYOUT_TRACK_IN = 0.25

_LAYOUT_SPEC_ALLOWED_KEYS = frozenset(
    {
        "type",
        "direction",
        "nrows",
        "ncols",
        "share_x",
        "share_y",
        "gap_mm",
        "ratios",
        "width_ratios",
        "height_ratios",
        "align",
        "inner_x_labels",
        "inner_y_labels",
        "margins_mm",
        "legend",
        "legend_band_mm",
        "panel_tags",
        "shared_x_title",
        "shared_y_title",
        "export_standalone_panels",
    }
)


def _normalize_share_axis_mode(raw: Any, *, axis: str) -> str:
    if raw is None or raw is False:
        return "none"
    if raw is True:
        return "all"
    tok = str(raw).strip().lower()
    if tok in ("false", "off", "0", "none", ""):
        return "none"
    if tok in ("true", "on", "1", "all"):
        return "all"
    if axis == "x" and tok in ("col", "column", "cols"):
        return "col"
    if axis == "y" and tok in ("row", "rows"):
        return "row"
    expected = ("none", "col", "all") if axis == "x" else ("none", "row", "all")
    raise ValueError(f"LayoutSpec.share_{axis} must be bool or one of {expected}, got {raw!r}.")


def _normalize_inner_label_mode(raw: Any, *, field_name: str) -> str:
    if raw is None:
        return "auto"
    tok = str(raw).strip().lower()
    alias_map = {
        "hidden": "hide",
        "off": "hide",
        "visible": "show",
        "ticks": "ticks_only",
    }
    tok = alias_map.get(tok, tok)
    if tok not in ("auto", "hide", "ticks_only", "show"):
        raise ValueError(
            f"LayoutSpec.{field_name} must be one of ('auto', 'hide', 'ticks_only', 'show') "
            f"(alias 'hidden' accepted), got {raw!r}."
        )
    return tok


def _normalize_gap_mm(raw: Any) -> Tuple[float, float]:
    if raw is None:
        return (5.0, 5.0)
    if isinstance(raw, bool):
        raise ValueError("LayoutSpec.gap_mm must be a non-negative number, [row, col], or {'row','col'}, not bool.")
    if isinstance(raw, (int, float)):
        v = float(raw)
        if not math.isfinite(v) or v < 0.0:
            raise ValueError(f"LayoutSpec.gap_mm must be finite and >= 0, got {raw!r}.")
        return (v, v)
    if isinstance(raw, (list, tuple)):
        if len(raw) != 2 or any(isinstance(x, bool) for x in raw):
            raise ValueError(f"LayoutSpec.gap_mm sequence must be [row_mm, col_mm], got {raw!r}.")
        rg, cg = float(raw[0]), float(raw[1])
        if not (math.isfinite(rg) and math.isfinite(cg)) or rg < 0.0 or cg < 0.0:
            raise ValueError(f"LayoutSpec.gap_mm values must be finite and >= 0, got {raw!r}.")
        return (rg, cg)
    if isinstance(raw, dict):
        bad_k = sorted(k for k in raw.keys() if k not in ("row", "col"))
        if bad_k:
            raise ValueError(f"Unknown key(s) in LayoutSpec.gap_mm: {bad_k}")
        r_raw = raw.get("row", 5.0)
        c_raw = raw.get("col", 5.0)
        if isinstance(r_raw, bool) or isinstance(c_raw, bool):
            raise ValueError("LayoutSpec.gap_mm dict values must be numeric, not bool.")
        rg, cg = float(r_raw), float(c_raw)
        if not (math.isfinite(rg) and math.isfinite(cg)) or rg < 0.0 or cg < 0.0:
            raise ValueError(f"LayoutSpec.gap_mm values must be finite and >= 0, got {raw!r}.")
        return (rg, cg)
    raise TypeError(f"LayoutSpec.gap_mm must be float, [row, col], or dict, got {type(raw).__name__}.")


def _normalize_positive_ratios(raw: Any, *, field_name: str) -> Optional[Tuple[float, ...]]:
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ValueError(f"LayoutSpec.{field_name} must be a non-empty list of positive finite numbers.")
    out: List[float] = []
    for idx, val in enumerate(raw):
        if isinstance(val, bool):
            raise ValueError(f"LayoutSpec.{field_name}[{idx}] must be numeric, not bool.")
        fv = float(val)
        if not math.isfinite(fv) or fv <= 0.0:
            raise ValueError(f"LayoutSpec.{field_name}[{idx}] must be finite and > 0, got {val!r}.")
        out.append(fv)
    return tuple(out)


@dataclass(frozen=True)
class LayoutSpec:
    type: str = "grid"
    direction: Optional[str] = None
    nrows: Optional[int] = None
    ncols: Optional[int] = None
    share_x: str = "none"
    share_y: str = "none"
    gap_mm: Tuple[float, float] = (5.0, 5.0)
    ratios: Optional[Tuple[float, ...]] = None
    width_ratios: Optional[Tuple[float, ...]] = None
    height_ratios: Optional[Tuple[float, ...]] = None
    align: str = "plot_area"
    inner_x_labels: str = "auto"
    inner_y_labels: str = "auto"
    margins_mm: Optional[Dict[str, float]] = None
    legend: str = "per_panel"
    legend_band_mm: Optional[float] = None
    panel_tags: str = "top_left"
    shared_x_title: Optional[str] = None
    shared_y_title: Optional[str] = None
    export_standalone_panels: bool = False

    def __post_init__(self) -> None:
        t_norm = str(self.type or "").strip().lower()
        if t_norm not in ("stack", "grid"):
            raise ValueError(f"LayoutSpec.type must be 'stack' or 'grid', got {self.type!r}.")
        object.__setattr__(self, "type", t_norm)

        if t_norm == "stack":
            dir_raw = "vertical" if self.direction is None else str(self.direction).strip().lower()
            if dir_raw not in ("vertical", "horizontal"):
                raise ValueError(
                    f"LayoutSpec.direction must be 'vertical' or 'horizontal' for type='stack', got {self.direction!r}."
                )
            object.__setattr__(self, "direction", dir_raw)
            if self.nrows is not None or self.ncols is not None:
                raise ValueError("LayoutSpec.nrows/ncols are only valid when type='grid'.")
            if self.width_ratios is not None or self.height_ratios is not None:
                raise ValueError("LayoutSpec.width_ratios/height_ratios are only valid when type='grid'; use 'ratios' for stack.")
        else:
            if self.direction is not None:
                raise ValueError("LayoutSpec.direction is only valid when type='stack' (rejected on type='grid').")
            if self.ratios is not None:
                raise ValueError("LayoutSpec.ratios is only valid when type='stack'; use width_ratios/height_ratios for grid.")
            for dim_k in ("nrows", "ncols"):
                dv = getattr(self, dim_k)
                if dv is not None:
                    if isinstance(dv, bool) or not isinstance(dv, int) or dv < 1:
                        raise ValueError(f"LayoutSpec.{dim_k} must be a positive int, got {dv!r}.")

        object.__setattr__(self, "share_x", _normalize_share_axis_mode(self.share_x, axis="x"))
        object.__setattr__(self, "share_y", _normalize_share_axis_mode(self.share_y, axis="y"))
        object.__setattr__(self, "gap_mm", _normalize_gap_mm(self.gap_mm))
        object.__setattr__(self, "ratios", _normalize_positive_ratios(self.ratios, field_name="ratios"))
        object.__setattr__(self, "width_ratios", _normalize_positive_ratios(self.width_ratios, field_name="width_ratios"))
        object.__setattr__(self, "height_ratios", _normalize_positive_ratios(self.height_ratios, field_name="height_ratios"))

        al_norm = str(self.align or "plot_area").strip().lower()
        if al_norm != "plot_area":
            raise ValueError(f"LayoutSpec.align must be 'plot_area', got {self.align!r}.")
        object.__setattr__(self, "align", al_norm)

        object.__setattr__(self, "inner_x_labels", _normalize_inner_label_mode(self.inner_x_labels, field_name="inner_x_labels"))
        object.__setattr__(self, "inner_y_labels", _normalize_inner_label_mode(self.inner_y_labels, field_name="inner_y_labels"))

        if self.margins_mm is not None:
            if not isinstance(self.margins_mm, dict):
                raise TypeError(f"LayoutSpec.margins_mm must be a dict or None, got {type(self.margins_mm).__name__}.")
            bad_mk = sorted(k for k in self.margins_mm.keys() if k not in ("left", "right", "top", "bottom"))
            if bad_mk:
                raise ValueError(f"Unknown key(s) in LayoutSpec.margins_mm: {bad_mk}")
            clean_m: Dict[str, float] = {}
            for mk, mv in self.margins_mm.items():
                if isinstance(mv, bool):
                    raise ValueError(f"LayoutSpec.margins_mm[{mk!r}] must be numeric, not bool.")
                fv = float(mv)
                if not math.isfinite(fv) or fv < 0.0:
                    raise ValueError(f"LayoutSpec.margins_mm[{mk!r}] must be finite and >= 0, got {mv!r}.")
                clean_m[mk] = fv
            object.__setattr__(self, "margins_mm", clean_m)

        leg_norm = str(self.legend or "per_panel").strip().lower()
        if leg_norm not in ("per_panel", "shared_top", "shared_bottom", "none"):
            raise ValueError(
                f"LayoutSpec.legend must be one of ('per_panel', 'shared_top', 'shared_bottom', 'none'), got {self.legend!r}."
            )
        object.__setattr__(self, "legend", leg_norm)

        if self.legend_band_mm is not None:
            if isinstance(self.legend_band_mm, bool):
                raise ValueError("LayoutSpec.legend_band_mm must be numeric, not bool.")
            lb_val = float(self.legend_band_mm)
            if not math.isfinite(lb_val) or lb_val <= 0.0:
                raise ValueError(f"LayoutSpec.legend_band_mm must be finite and > 0, got {self.legend_band_mm!r}.")
            object.__setattr__(self, "legend_band_mm", lb_val)

        pt_norm = str(self.panel_tags or "top_left").strip().lower()
        if pt_norm not in ("top_left", "none"):
            raise ValueError(f"LayoutSpec.panel_tags must be 'top_left' or 'none', got {self.panel_tags!r}.")
        object.__setattr__(self, "panel_tags", pt_norm)

        if self.shared_x_title is not None:
            sx = str(self.shared_x_title).strip()
            object.__setattr__(self, "shared_x_title", sx if sx else None)
        if self.shared_y_title is not None:
            sy = str(self.shared_y_title).strip()
            object.__setattr__(self, "shared_y_title", sy if sy else None)
        object.__setattr__(self, "export_standalone_panels", bool(self.export_standalone_panels))

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LayoutSpec":
        if isinstance(data, cls):
            return data
        if not isinstance(data, dict):
            raise TypeError(f"LayoutSpec.from_dict expects a dict, got {type(data).__name__}.")
        if "type" not in data or not str(data.get("type") or "").strip():
            raise ValueError("LayoutSpec requires explicit 'type' ('stack' or 'grid').")
        bad_keys = sorted(k for k in data.keys() if k not in _LAYOUT_SPEC_ALLOWED_KEYS)
        if bad_keys:
            raise ValueError(f"Unknown key(s) in layout spec: {bad_keys}")
        return cls(**copy.deepcopy(data))

    def to_dict(self) -> Dict[str, Any]:
        return _to_jsonable(self.__dict__)


@dataclass(frozen=True)
class AxisPlan:
    share_group: Optional[str]
    limits: Tuple[float, float]
    major_step: Optional[float]
    invert: bool
    scale: str
    label_mode: str
    show_title: bool
    tick_positions: Optional[Tuple[float, ...]] = None
    tick_labels: Optional[Tuple[str, ...]] = None

    def to_dict(self) -> Dict[str, Any]:
        return _to_jsonable(self.__dict__)


@dataclass(frozen=True)
class PanelPlacement:
    panel_id: str
    rect_in: Tuple[float, float, float, float]
    rect_pct: Tuple[float, float, float, float]
    x_plan: AxisPlan
    y1_plan: AxisPlan
    tag_anchor_in: Optional[Tuple[float, float]]
    yl_align_group: Optional[str]
    row: int = 0
    col: int = 0
    row_span: int = 1
    col_span: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return _to_jsonable(self.__dict__)


@dataclass(frozen=True)
class LayoutPlan:
    page_w_in: float
    page_h_in: float
    margins_in: Tuple[float, float, float, float]
    row_gap_in: float
    col_gap_in: float
    col_tracks_in: Tuple[Tuple[float, float], ...]
    row_tracks_in: Tuple[Tuple[float, float], ...]
    placements: Tuple[PanelPlacement, ...]
    legend_rect_in: Optional[Tuple[float, float, float, float]]
    warnings: Tuple[str, ...]

    def placement_by_id(self, panel_id: str) -> PanelPlacement:
        for pl in self.placements:
            if pl.panel_id == panel_id:
                return pl
        raise KeyError(f"PanelPlacement {panel_id!r} not found in LayoutPlan.")

    def to_dict(self) -> Dict[str, Any]:
        return _to_jsonable(self.__dict__)


def _apply_layout_to_figure_spec(
    fig_spec: Any,
    layout: LayoutSpec,
    *,
    explicit_panel_coords: Optional[Dict[str, Dict[str, bool]]] = None,
) -> None:
    """Normalize FigureSpec grid dimensions, ratios, and panel coordinates according to `layout`."""
    panels = fig_spec.panels
    n_p = len(panels)
    if n_p == 0:
        raise ValueError("FigureSpec.panels must contain at least one PanelSpec.")

    if layout.type == "stack":
        direction = layout.direction or "vertical"
        for idx, p in enumerate(panels):
            if p.row_span != 1 or p.col_span != 1:
                raise ValueError(
                    f"ERR_LAYOUT_CONFLICT: Panel '{p.panel_id}' has span ({p.row_span}x{p.col_span}); "
                    "stack layout requires 1x1 spans."
                )
            exp_flags = (explicit_panel_coords or {}).get(p.panel_id, {})
            if direction == "vertical":
                if (exp_flags.get("col") and p.col != 0) or (not exp_flags and p.col != 0):
                    raise ValueError(
                        f"ERR_LAYOUT_CONFLICT: Panel '{p.panel_id}' has col={p.col}, conflicting with vertical stack."
                    )
                if exp_flags.get("row") and p.row != idx:
                    raise ValueError(
                        f"ERR_LAYOUT_CONFLICT: Panel '{p.panel_id}' has explicit row={p.row}, conflicting with vertical stack index {idx}."
                    )
                p.row = idx
                p.col = 0
            else:
                if (exp_flags.get("row") and p.row != 0) or (not exp_flags and p.row != 0):
                    raise ValueError(
                        f"ERR_LAYOUT_CONFLICT: Panel '{p.panel_id}' has row={p.row}, conflicting with horizontal stack."
                    )
                if exp_flags.get("col") and p.col != idx:
                    raise ValueError(
                        f"ERR_LAYOUT_CONFLICT: Panel '{p.panel_id}' has explicit col={p.col}, conflicting with horizontal stack index {idx}."
                    )
                p.row = 0
                p.col = idx

        if direction == "vertical":
            fig_spec.nrows = n_p
            fig_spec.ncols = 1
            fig_spec.width_ratios = [1.0]
            if layout.ratios is not None:
                if len(layout.ratios) != n_p:
                    raise ValueError(
                        f"ERR_LAYOUT_CONFLICT: len(layout.ratios)={len(layout.ratios)} must match len(panels)={n_p}."
                    )
                fig_spec.height_ratios = [float(r) for r in layout.ratios]
            else:
                fig_spec.height_ratios = [1.0] * n_p
        else:
            fig_spec.nrows = 1
            fig_spec.ncols = n_p
            fig_spec.height_ratios = [1.0]
            if layout.ratios is not None:
                if len(layout.ratios) != n_p:
                    raise ValueError(
                        f"ERR_LAYOUT_CONFLICT: len(layout.ratios)={len(layout.ratios)} must match len(panels)={n_p}."
                    )
                fig_spec.width_ratios = [float(r) for r in layout.ratios]
            else:
                fig_spec.width_ratios = [1.0] * n_p
        return

    # layout.type == "grid"
    inferred_rows = max((p.row + p.row_span for p in panels), default=1)
    inferred_cols = max((p.col + p.col_span for p in panels), default=1)
    nrows = layout.nrows if layout.nrows is not None else max(fig_spec.nrows, inferred_rows)
    ncols = layout.ncols if layout.ncols is not None else max(fig_spec.ncols, inferred_cols)

    # If multiple panels were all left at default (0, 0) without explicit coords, auto-place row-major
    all_default_origin = (
        n_p > 1
        and all(p.row == 0 and p.col == 0 and p.row_span == 1 and p.col_span == 1 for p in panels)
        and not any((explicit_panel_coords or {}).get(p.panel_id, {}).get("row") or (explicit_panel_coords or {}).get(p.panel_id, {}).get("col") for p in panels)
    )
    if all_default_origin:
        if layout.nrows is None and layout.ncols is None and nrows * ncols < n_p:
            ncols = int(math.ceil(math.sqrt(n_p)))
            nrows = int(math.ceil(n_p / ncols))
        elif layout.nrows is not None and layout.ncols is None and nrows * ncols < n_p:
            ncols = int(math.ceil(n_p / nrows))
        elif layout.ncols is not None and layout.nrows is None and nrows * ncols < n_p:
            nrows = int(math.ceil(n_p / ncols))
        for idx, p in enumerate(panels):
            p.row = idx // ncols
            p.col = idx % ncols

    fig_spec.nrows = nrows
    fig_spec.ncols = ncols

    if layout.width_ratios is not None:
        if len(layout.width_ratios) != ncols:
            raise ValueError(
                f"ERR_LAYOUT_CONFLICT: len(layout.width_ratios)={len(layout.width_ratios)} != ncols={ncols}."
            )
        fig_spec.width_ratios = [float(r) for r in layout.width_ratios]
    elif len(fig_spec.width_ratios) != ncols:
        fig_spec.width_ratios = [1.0] * ncols

    if layout.height_ratios is not None:
        if len(layout.height_ratios) != nrows:
            raise ValueError(
                f"ERR_LAYOUT_CONFLICT: len(layout.height_ratios)={len(layout.height_ratios)} != nrows={nrows}."
            )
        fig_spec.height_ratios = [float(r) for r in layout.height_ratios]
    elif len(fig_spec.height_ratios) != nrows:
        fig_spec.height_ratios = [1.0] * nrows

    # Validate bounds & non-overlapping cell occupancy (empty cells allowed)
    occupied: Dict[Tuple[int, int], str] = {}
    for p in panels:
        if p.row + p.row_span > nrows or p.col + p.col_span > ncols:
            raise ValueError(
                f"ERR_LAYOUT_OUT_OF_BOUNDS: Panel '{p.panel_id}' span "
                f"(row={p.row}+{p.row_span}, col={p.col}+{p.col_span}) exceeds {nrows}x{ncols} grid."
            )
        for rr in range(p.row, p.row + p.row_span):
            for cc in range(p.col, p.col + p.col_span):
                if (rr, cc) in occupied:
                    raise ValueError(
                        f"ERR_LAYOUT_OVERLAP: Panels '{occupied[(rr, cc)]}' and '{p.panel_id}' overlap at grid cell ({rr}, {cc})."
                    )
                occupied[(rr, cc)] = p.panel_id


def compute_panel_data_bounds(
    panel: Any,
    y_axis: str = "y1",
) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    """
    Pure-Python data-range extractor shared by `solve_figure_layout_inches` and renderers.
    Returns ascending finite `((x_min, x_max), (y_min, y_max))` across all layers bound to `y_axis`.
    """
    xs: List[float] = []
    ys: List[float] = []

    def _finite_floats(seq: Any) -> List[float]:
        out: List[float] = []
        if not isinstance(seq, (list, tuple)):
            return out
        for v in seq:
            if isinstance(v, bool) or v is None:
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fv):
                out.append(fv)
        return out

    for ly in panel.layers:
        if ly.y_axis != y_axis:
            continue
        if ly.mark == "bar_stacked_100pct":
            ys.extend([0.0, 100.0])
            n_c = len(ly.categories or (ly.series[0].y if ly.series and ly.series[0].y else []))
            if n_c > 0:
                xs.extend([0.5, float(n_c) + 0.5])
            continue
        if ly.mark == "bar_stacked":
            if ly.series and all(s.y for s in ly.series):
                n_pts = len(ly.series[0].y or [])
                totals = [sum((s.y or [0.0])[i] for s in ly.series) for i in range(n_pts)]
                ys.extend([0.0] + totals)
                xs.extend([0.5, float(n_pts) + 0.5])
            continue
        if ly.mark in ("stat_distribution", "stat_box_jitter", "violin_box"):
            n_g = len(ly.series)
            if n_g > 0:
                xs.extend([0.5, float(n_g) + 0.5])
            for s in ly.series:
                v_arr = _finite_floats(s.y)
                if v_arr:
                    ys.extend(v_arr)
                    if ly.mark == "violin_box" and len(v_arr) >= 2:
                        mean_v = sum(v_arr) / len(v_arr)
                        sd_v = math.sqrt(sum((vv - mean_v) ** 2 for vv in v_arr) / (len(v_arr) - 1))
                        ys.extend([min(v_arr) - 0.35 * sd_v, max(v_arr) + 0.35 * sd_v])
            continue
        if ly.mark == "bar_dot_error":
            n_g = len(ly.categories) if ly.categories else len(ly.series)
            if n_g > 0:
                xs.extend([0.5, float(n_g) + 0.5])
            ys.append(0.0)
            for s in ly.series:
                if s.y:
                    ys.extend(_finite_floats(s.y))
                    if s.y_err:
                        for yv, ev in zip(s.y, s.y_err):
                            ys.extend([float(yv) - float(ev), float(yv) + float(ev)])
                raw_pts = s.meta.get("raw_points")
                if isinstance(raw_pts, (list, tuple)):
                    for rp in raw_pts:
                        if isinstance(rp, (list, tuple)):
                            ys.extend(_finite_floats(rp))
                        else:
                            ys.extend(_finite_floats([rp]))
            continue
        if ly.mark == "forest_ci":
            for s in ly.series:
                xs.extend(_finite_floats(s.x))
                for ci_k in ("ci_low", "ci_high"):
                    xs.extend(_finite_floats(s.meta.get(ci_k)))
                k_items = len(s.y or s.x or ly.categories or [])
                if k_items > 0:
                    ys.extend([0.5, float(k_items) + 0.5])
            for g in panel.guides:
                if g.kind == "vline" and g.value is not None:
                    xs.append(float(g.value))
            continue
        if ly.mark == "dumbbell_slope":
            for s in ly.series:
                xs.extend(_finite_floats(s.x))
                if s.meta.get("baseline") is not None:
                    xs.extend(_finite_floats([s.meta["baseline"]]))
                k_items = len(s.y or s.x or ly.categories or [])
                if k_items > 0:
                    ys.extend([0.5, float(k_items) + 0.5])
            continue
        if ly.mark == "ridge_joyplot":
            for s in ly.series:
                xs.extend(_finite_floats(s.x))
                ys.extend(_finite_floats(s.y))
                if s.meta.get("baseline_y") is not None:
                    ys.extend(_finite_floats([s.meta["baseline_y"]]))
            continue
        if ly.mark == "bubble_4d":
            for s in ly.series:
                xv_b = _finite_floats(s.x)
                if xv_b:
                    x_sp_b = _scale_safe_positive_span(max(xv_b) - min(xv_b), *xv_b)
                    xs.extend([min(xv_b) - 0.08 * x_sp_b, max(xv_b) + 0.08 * x_sp_b])
                yv_b = _finite_floats(s.y)
                if yv_b:
                    y_sp_b = _scale_safe_positive_span(max(yv_b) - min(yv_b), *yv_b)
                    ys.extend([min(yv_b) - 0.08 * y_sp_b, max(yv_b) + 0.08 * y_sp_b])
            continue
        if ly.mark == "energy_step":
            n_m = len(ly.categories) if ly.categories else max((len(s.y or []) for s in ly.series), default=2)
            hw_e = float(ly.style_overrides.get("plateau_half_width", 0.28))
            xs.extend([1.0 - hw_e - 0.25, float(n_m) + hw_e + 0.25])
            for s in ly.series:
                ys.extend(_finite_floats(s.y))
                for seg_key in ("connector_segments", "ts_segments"):
                    for _sx_p, sy_p in (s.meta.get(seg_key) or []):
                        ys.extend(_finite_floats(sy_p))
            continue
        if ly.mark == "km_step":
            for s in ly.series:
                xs.extend(_finite_floats(s.x))
                ys.extend(_finite_floats(s.y))
                ys.extend(_finite_floats(s.y_low))
                ys.extend(_finite_floats(s.y_high))
            ar_tbl = panel.meta.get("at_risk_table")
            if isinstance(ar_tbl, dict):
                xs.extend(_finite_floats(ar_tbl.get("times")))
            continue
        if ly.mark == "vector_quiver":
            for s in ly.series:
                xs.extend(_finite_floats(s.x))
                ys.extend(_finite_floats(s.y))
                xs.extend(_finite_floats(s.meta.get("x_end")))
                ys.extend(_finite_floats(s.meta.get("y_end")))
            continue
        if ly.mark in ("contour_pseudocolor", "matrix_heatmap") and ly.series:
            s0 = ly.series[0]
            if ly.mark == "matrix_heatmap" and s0.matrix_z is not None:
                ny_m = len(s0.matrix_z)
                nx_m = len(s0.matrix_z[0]) if ny_m else 0
                if nx_m > 0 and ny_m > 0:
                    xs.extend([0.5, float(nx_m) + 0.5])
                    ys.extend([0.5, float(ny_m) + 0.5])
                continue
            mx = _finite_floats(s0.matrix_x)
            if mx:
                xs.extend([min(mx), max(mx)])
            my = _finite_floats(s0.matrix_y)
            if my:
                ys.extend([min(my), max(my)])
            elif s0.matrix_y:
                ys.extend([1.0, float(len(s0.matrix_y))])
            continue

        for s in ly.series:
            if s.y:
                ys.extend(_finite_floats(s.y))
                if s.y_err:
                    for yv, ev in zip(s.y, s.y_err):
                        ys.extend([float(yv) - float(ev), float(yv) + float(ev)])
                ys.extend(_finite_floats(s.y_low))
                ys.extend(_finite_floats(s.y_high))
            if s.x:
                num_x = _finite_floats(s.x)
                if len(num_x) == len(s.x):
                    xs.extend(num_x)
                else:
                    xs.extend([0.5, float(len(s.x)) + 0.5])
            elif ly.categories:
                xs.extend([0.5, float(len(ly.categories)) + 0.5])

    for g in panel.guides:
        if g.kind == "slope_triangle" and g.axis == y_axis and g.x is not None and g.y is not None:
            gx1 = float(g.x)
            gx2 = float(g.x2 if g.x2 is not None else (g.x_end if g.x_end is not None else gx1))
            gy1 = float(g.y)
            xs.extend([gx1, gx2])
            ys.append(gy1)
            if g.y_end is not None:
                ys.append(float(g.y_end))
            elif g.value is not None:
                m_sl = float(g.value)
                is_lx = panel.x_axis.scale == "log10"
                is_ly = (
                    (panel.y2_axis.scale == "log10")
                    if (y_axis == "y2" and panel.y2_axis is not None)
                    else (panel.y1_axis.scale == "log10")
                )
                try:
                    if is_lx and is_ly and gx1 > 0 and gx2 > 0 and gy1 > 0:
                        ys.append(gy1 * ((gx2 / gx1) ** m_sl))
                    elif (not is_lx) and is_ly and gy1 > 0:
                        ys.append(10.0 ** (math.log10(gy1) + m_sl * (gx2 - gx1)))
                    elif is_lx and (not is_ly) and gx1 > 0 and gx2 > 0:
                        ys.append(gy1 + m_sl * (math.log10(gx2) - math.log10(gx1)))
                    else:
                        ys.append(gy1 + m_sl * (gx2 - gx1))
                except Exception:
                    pass

    sig_bracket_ys = [
        float(g.value)
        for g in panel.guides
        if g.kind == "sig_bracket" and g.axis == y_axis and g.value is not None
    ]
    if sig_bracket_ys:
        max_sig_y = max(sig_bracket_ys)
        min_base_y = min(ys) if ys else 0.0
        raw_sig_sp = max(max_sig_y - min(0.0, min_base_y), (max(ys) - min_base_y) if ys else 0.0)
        base_span = _scale_safe_positive_span(raw_sig_sp, max_sig_y, min_base_y)
        ys.append(max_sig_y + 0.14 * base_span)

    if not xs:
        if panel.x_axis.limits is not None:
            xs = [float(panel.x_axis.limits[0]), float(panel.x_axis.limits[1])]
        elif panel.x_axis.categories:
            xs = [0.5, float(len(panel.x_axis.categories)) + 0.5]
        else:
            xs = [0.0, 1.0]

    target_y_ax = panel.y2_axis if (y_axis == "y2" and panel.y2_axis is not None) else panel.y1_axis
    if not ys:
        if target_y_ax.limits is not None:
            ys = [float(target_y_ax.limits[0]), float(target_y_ax.limits[1])]
        else:
            ys = [0.0, 1.0]

    return (min(xs), max(xs)), (min(ys), max(ys))


def solve_figure_layout_inches(
    fig_spec: Any,
    runtime_spec: Optional[Dict[str, Any]] = None,
) -> LayoutPlan:
    """
    Pure-Python physical inch layout solver for `FigureSpec` + `LayoutSpec` (`align="plot_area"`).
    Guarantees bit-identical column/row plot-area inch tracks across shared panels (`<= 1e-4 in`),
    auto-scales margins from `runtime_spec` across 55 mm..264 mm canvases, enforces shared-axis
    compatibility (scale/invert/kind/unit/explicit-limits), and computes unified `AxisPlan` bounds.
    """
    rs = runtime_spec if isinstance(runtime_spec, dict) and runtime_spec else ot.resolve_runtime_spec(
        fig_spec.theme if fig_spec.theme else fig_spec.style_preset,
        journal_spec=fig_spec.journal_spec,
    )
    layout = fig_spec.layout
    if layout is None:
        layout = LayoutSpec(
            type="grid",
            nrows=fig_spec.nrows,
            ncols=fig_spec.ncols,
            width_ratios=tuple(fig_spec.width_ratios) if fig_spec.width_ratios else None,
            height_ratios=tuple(fig_spec.height_ratios) if fig_spec.height_ratios else None,
        )

    panels = fig_spec.panels
    if not panels:
        raise ValueError("FigureSpec.panels must contain at least one PanelSpec.")

    # Reject unsupported coordinate system + layout combinations
    for p in panels:
        if p.coord in ("ternary", "polar", "radar"):
            if layout.share_x != "none" or layout.share_y != "none" or p.share_x_with or p.share_y_with:
                raise ValueError(
                    f"ERR_LAYOUT_UNSUPPORTED: Shared axes are not supported on panel '{p.panel_id}' with coord={p.coord!r}."
                )
            if layout.gap_mm[0] == 0.0 and layout.gap_mm[1] == 0.0 and len(panels) > 1:
                raise ValueError(
                    f"ERR_LAYOUT_UNSUPPORTED: Zero-gap layout is not supported on panel '{p.panel_id}' with coord={p.coord!r}."
                )

    nrows = int(fig_spec.nrows)
    ncols = int(fig_spec.ncols)
    width_ratios = [float(r) for r in (fig_spec.width_ratios or [1.0] * ncols)]
    height_ratios = [float(r) for r in (fig_spec.height_ratios or [1.0] * nrows)]
    if len(width_ratios) != ncols or len(height_ratios) != nrows:
        raise ValueError(
            f"ERR_LAYOUT_CONFLICT: ratios ({len(height_ratios)}x{len(width_ratios)}) do not match grid ({nrows}x{ncols})."
        )

    # Validate non-overlapping bounds
    occupied: Dict[Tuple[int, int], str] = {}
    for p in panels:
        if p.row < 0 or p.col < 0 or p.row + p.row_span > nrows or p.col + p.col_span > ncols:
            raise ValueError(
                f"ERR_LAYOUT_OUT_OF_BOUNDS: Panel '{p.panel_id}' span "
                f"(row={p.row}+{p.row_span}, col={p.col}+{p.col_span}) exceeds {nrows}x{ncols} grid."
            )
        for rr in range(p.row, p.row + p.row_span):
            for cc in range(p.col, p.col + p.col_span):
                if (rr, cc) in occupied:
                    raise ValueError(
                        f"ERR_LAYOUT_OVERLAP: Panels '{occupied[(rr, cc)]}' and '{p.panel_id}' overlap at ({rr}, {cc})."
                    )
                occupied[(rr, cc)] = p.panel_id

    page_w_in = float(fig_spec.width_mm) / MM_PER_INCH
    page_h_in = float(fig_spec.height_mm) / MM_PER_INCH
    if not (math.isfinite(page_w_in) and math.isfinite(page_h_in)) or page_w_in <= 0.0 or page_h_in <= 0.0:
        raise ValueError(f"ERR_LAYOUT_INSUFFICIENT_SPACE: Non-positive figure size ({fig_spec.width_mm}x{fig_spec.height_mm} mm).")

    # Auto-derive margins from runtime_spec physical box proportions & typography scale
    rs_pw = max(1.0, float(rs.get("page_rect_w_in", 10.40)))
    rs_ph = max(1.0, float(rs.get("page_rect_h_in", 7.80)))
    rs_left = max(0.20, float(rs.get("box_rect_left_in", 2.15)))
    rs_top = max(0.10, float(rs.get("box_rect_top_in", 0.95)))
    rs_w = max(0.50, float(rs.get("box_rect_w_in", 6.40)))
    rs_h = max(0.50, float(rs.get("box_rect_h_in", 4.80)))
    rs_right = max(0.12, rs_pw - rs_left - rs_w)
    rs_bottom = max(0.20, rs_ph - rs_top - rs_h)

    axis_pt = max(6.0, float(rs.get("axis_title_pt", 28.0)))
    font_scale = axis_pt / 28.0

    has_right_edge_y2_or_cbar = any(
        (p.col + p.col_span == ncols)
        and (
            p.y2_axis is not None
            or p.z_axis is not None
            or any(ly.mark in ("contour_pseudocolor", "matrix_heatmap") for ly in p.layers)
        )
        for p in panels
    )

    m_left = min(rs_left, max(0.42, 2.15 * font_scale))
    m_top = min(rs_top, max(0.18, 0.95 * font_scale))
    m_bottom = min(rs_bottom, max(0.40, 2.05 * font_scale))
    if has_right_edge_y2_or_cbar:
        m_right = min(rs_right, max(0.52, 1.85 * font_scale))
    else:
        m_right = min(rs_right * 0.36, max(0.10, 0.65 * font_scale))

    if layout.panel_tags == "top_left":
        m_top = max(m_top, 0.14 + 0.22 * font_scale)
    if layout.shared_x_title:
        m_bottom = max(m_bottom, m_bottom + 0.12 * font_scale)
    if layout.shared_y_title:
        m_left = max(m_left, m_left + 0.12 * font_scale)

    # Reserve bottom clearance when bottom-row panels carry rotated or long categorical X tick labels
    max_rot_drop_in = 0.0
    tk_pt_ls = max(5.5, float(rs.get("tick_label_pt", axis_pt * 0.85)))
    for p in panels:
        if p.row + p.row_span != nrows:
            continue
        x_tp = getattr(p.x_axis, "tick_policy", None) if p.x_axis is not None else None
        raw_rot_p = x_tp.get("rotation") if isinstance(x_tp, dict) else None
        rot_p = abs(float(raw_rot_p)) if isinstance(raw_rot_p, (int, float)) and math.isfinite(float(raw_rot_p)) else 0.0
        cats_p: List[str] = list(getattr(p.x_axis, "categories", None) or [])
        if not cats_p:
            for ly_p in getattr(p, "layers", ()) or ():
                if getattr(ly_p, "categories", None):
                    cats_p = [str(c) for c in ly_p.categories]
                    break
        if cats_p:
            max_em_p = max((estimate_origin_rich_text_em(str(c)) for c in cats_p), default=0.0)
            if rot_p >= 12.0 or max_em_p >= 6.5:
                eff_rot = rot_p if rot_p >= 12.0 else 28.0
                rad_p = math.radians(min(60.0, eff_rot))
                drop_pt = max_em_p * tk_pt_ls * math.sin(rad_p) + 1.25 * tk_pt_ls * math.cos(rad_p) + 2.1 * axis_pt
                max_rot_drop_in = max(max_rot_drop_in, drop_pt / 72.0)

    # Gracefully scale auto-margins if explicit canvas is significantly more compact than runtime_spec canvas
    if page_w_in < 0.72 * rs_pw:
        m_left = min(m_left, page_w_in * 0.22)
        m_right = min(m_right, page_w_in * (0.20 if has_right_edge_y2_or_cbar else 0.08))
    if page_h_in < 0.72 * rs_ph:
        m_top = min(m_top, page_h_in * 0.12)
        m_bottom = min(m_bottom, page_h_in * 0.22)
    if max_rot_drop_in > 0.0:
        m_bottom = max(m_bottom, min(page_h_in * 0.30, max_rot_drop_in))

    if layout.margins_mm:
        if "left" in layout.margins_mm:
            m_left = layout.margins_mm["left"] / MM_PER_INCH
        if "right" in layout.margins_mm:
            m_right = layout.margins_mm["right"] / MM_PER_INCH
        if "top" in layout.margins_mm:
            m_top = layout.margins_mm["top"] / MM_PER_INCH
        if "bottom" in layout.margins_mm:
            m_bottom = layout.margins_mm["bottom"] / MM_PER_INCH

    legend_band_in = 0.0
    if layout.legend in ("shared_top", "shared_bottom"):
        if layout.legend_band_mm is not None:
            legend_band_in = layout.legend_band_mm / MM_PER_INCH
        else:
            legend_band_in = max(0.16, (10.0 / MM_PER_INCH) * font_scale)

    row_gap_in = float(layout.gap_mm[0]) / MM_PER_INCH
    col_gap_in = float(layout.gap_mm[1]) / MM_PER_INCH
    # When ncols > 1 uses the default 5.0 mm gap and inner columns have independent Y-axis labels,
    # auto-widen col_gap_in so Panel (b)'s Y ticks + rotated YL title never collide into Panel (a).
    if (
        ncols > 1
        and abs(float(layout.gap_mm[1]) - 5.0) <= 1e-6
        and layout.share_y == "none"
        and layout.inner_y_labels != "hide"
        and any(p.col > 0 and p.y1_axis is not None and bool(str(p.y1_axis.label or "").strip()) for p in panels)
    ):
        col_gap_in = max(col_gap_in, min(page_w_in * 0.14, max(0.55, 1.65 * font_scale)))

    avail_w_in = page_w_in - m_left - m_right - col_gap_in * (ncols - 1)
    avail_h_in = page_h_in - m_top - m_bottom - legend_band_in - row_gap_in * (nrows - 1)
    if avail_w_in <= 0.0 or avail_h_in <= 0.0:
        raise ValueError(
            f"ERR_LAYOUT_INSUFFICIENT_SPACE: Available plot area ({avail_w_in:.3f} x {avail_h_in:.3f} in) "
            f"is non-positive on {page_w_in:.3f} x {page_h_in:.3f} in page."
        )

    w_sum = sum(width_ratios)
    h_sum = sum(height_ratios)
    col_widths = [avail_w_in * (r / w_sum) for r in width_ratios]
    row_heights = [avail_h_in * (r / h_sum) for r in height_ratios]

    for c_i, cw in enumerate(col_widths):
        if cw <= _MIN_LAYOUT_TRACK_IN:
            raise ValueError(
                f"ERR_LAYOUT_INSUFFICIENT_SPACE: Column {c_i} track width {cw:.4f} in <= {_MIN_LAYOUT_TRACK_IN} in (6.35 mm)."
            )
    for r_i, rh in enumerate(row_heights):
        if rh <= _MIN_LAYOUT_TRACK_IN:
            raise ValueError(
                f"ERR_LAYOUT_INSUFFICIENT_SPACE: Row {r_i} track height {rh:.4f} in <= {_MIN_LAYOUT_TRACK_IN} in (6.35 mm)."
            )

    col_tracks_list: List[Tuple[float, float]] = []
    cur_x = m_left
    for cw in col_widths:
        col_tracks_list.append((round(cur_x, 6), round(cw, 6)))
        cur_x += cw + col_gap_in

    grid_top_in = m_top + (legend_band_in if layout.legend == "shared_top" else 0.0)
    row_tracks_list: List[Tuple[float, float]] = []
    cur_y = grid_top_in
    for rh in row_heights:
        row_tracks_list.append((round(cur_y, 6), round(rh, 6)))
        cur_y += rh + row_gap_in

    col_tracks_in = tuple(col_tracks_list)
    row_tracks_in = tuple(row_tracks_list)

    legend_rect_in: Optional[Tuple[float, float, float, float]] = None
    if layout.legend == "shared_top":
        legend_rect_in = (round(m_left, 6), round(m_top, 6), round(avail_w_in, 6), round(legend_band_in, 6))
    elif layout.legend == "shared_bottom":
        grid_bottom_in = row_tracks_in[-1][0] + row_tracks_in[-1][1]
        legend_rect_in = (round(m_left, 6), round(grid_bottom_in + m_bottom * 0.45, 6), round(avail_w_in, 6), round(legend_band_in, 6))

    # Build Union-Find share groups for X and Y1
    id_to_idx = {p.panel_id: i for i, p in enumerate(panels)}

    def _build_groups(mode: str, *, is_x: bool) -> Dict[int, List[int]]:
        parent = list(range(len(panels)))

        def _find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def _union(a: int, b: int) -> None:
            ra, rb = _find(a), _find(b)
            if ra != rb:
                if ra < rb:
                    parent[rb] = ra
                else:
                    parent[ra] = rb

        if mode == "all":
            for i in range(1, len(panels)):
                _union(0, i)
        elif mode == "col" and is_x:
            by_span: Dict[Tuple[int, int], int] = {}
            for i, p in enumerate(panels):
                key = (p.col, p.col + p.col_span)
                if key in by_span:
                    _union(by_span[key], i)
                else:
                    by_span[key] = i
        elif mode == "row" and not is_x:
            by_span_r: Dict[Tuple[int, int], int] = {}
            for i, p in enumerate(panels):
                key = (p.row, p.row + p.row_span)
                if key in by_span_r:
                    _union(by_span_r[key], i)
                else:
                    by_span_r[key] = i

        for i, p in enumerate(panels):
            peer = p.share_x_with if is_x else p.share_y_with
            if peer:
                if peer not in id_to_idx:
                    raise ValueError(
                        f"ERR_SHARED_AXIS_CONFLICT: Panel '{p.panel_id}' share_{'x' if is_x else 'y'}_with={peer!r} not found."
                    )
                _union(i, id_to_idx[peer])

        groups: Dict[int, List[int]] = {}
        for i in range(len(panels)):
            groups.setdefault(_find(i), []).append(i)
        return groups

    x_groups = _build_groups(layout.share_x, is_x=True)
    y_groups = _build_groups(layout.share_y, is_x=False)
    panel_x_group: Dict[int, Tuple[Optional[str], List[int]]] = {}
    panel_y_group: Dict[int, Tuple[Optional[str], List[int]]] = {}
    for g_idx, (_root, members) in enumerate(x_groups.items()):
        g_name = f"share_x_{g_idx}" if len(members) >= 2 else None
        for m in members:
            panel_x_group[m] = (g_name, members)
    for g_idx, (_root, members) in enumerate(y_groups.items()):
        g_name = f"share_y_{g_idx}" if len(members) >= 2 else None
        for m in members:
            panel_y_group[m] = (g_name, members)

    panel_bounds = [compute_panel_data_bounds(p, "y1") for p in panels]

    def _compat_axis_kind(kind: str) -> str:
        return "quantitative" if kind == "dual_y_left" else kind

    def _resolve_group_axis_limits(
        members: List[int],
        *,
        is_x: bool,
    ) -> Tuple[Tuple[float, float], Optional[float], bool, str, Optional[Tuple[float, ...]], Optional[Tuple[str, ...]]]:
        ax_list = [panels[m].x_axis if is_x else panels[m].y1_axis for m in members]
        ax_label = "X" if is_x else "Y1"
        p_ids = [panels[m].panel_id for m in members]

        scales = {ax.scale for ax in ax_list}
        if len(scales) > 1:
            raise ValueError(
                f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} has incompatible scales {sorted(scales)}."
            )
        scale = next(iter(scales))

        inverts = {bool(ax.invert) for ax in ax_list}
        if len(inverts) > 1:
            raise ValueError(
                f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} has incompatible invert flags {sorted(inverts)}."
            )
        invert = next(iter(inverts))

        kinds = {_compat_axis_kind(ax.axis_kind) for ax in ax_list}
        if len(kinds) > 1:
            raise ValueError(
                f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} has incompatible axis_kind {sorted(kinds)}."
            )
        kind = next(iter(kinds))

        if len(members) >= 2:
            units = {str(ax.unit).strip() for ax in ax_list if ax.unit is not None and str(ax.unit).strip()}
            if len(units) > 1:
                raise ValueError(
                    f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} has incompatible units {sorted(units)}."
                )

        if kind == "categorical":
            cat_lists = [tuple(ax.categories) for ax in ax_list if ax.categories]
            if len(set(cat_lists)) > 1:
                raise ValueError(
                    f"ERR_SHARED_AXIS_CONFLICT: Shared categorical {ax_label} group {p_ids} has mismatched categories."
                )

        custom_pos_list = [
            tuple(float(v) for v in ax.tick_positions)
            for ax in ax_list
            if getattr(ax, "tick_positions", None)
        ]
        custom_lbl_list = [
            tuple(str(v) for v in ax.tick_labels)
            for ax in ax_list
            if getattr(ax, "tick_labels", None)
        ]
        if len(custom_pos_list) >= 2:
            ref_tp = custom_pos_list[0]
            ref_tp_span = abs(max(ref_tp) - min(ref_tp))
            ref_tp_max_mag = max((abs(v) for v in ref_tp), default=0.0)
            tp_tol = (
                max(1e-9 * ref_tp_span, 1e-14 * ref_tp_max_mag)
                if ref_tp_span > 0.0
                else max(1e-12, 1e-12 * ref_tp_max_mag)
            )
            for tp_other in custom_pos_list[1:]:
                if len(tp_other) != len(ref_tp) or any(
                    abs(a - b) > tp_tol
                    for a, b in zip(ref_tp, tp_other)
                ):
                    raise ValueError(
                        f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} has mismatched tick_positions."
                    )
        if len(custom_lbl_list) >= 2 and len(set(custom_lbl_list)) > 1:
            raise ValueError(
                f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} has mismatched tick_labels."
            )
        grp_tpos: Optional[Tuple[float, ...]] = custom_pos_list[0] if custom_pos_list else None
        grp_tlbl: Optional[Tuple[str, ...]] = custom_lbl_list[0] if custom_lbl_list else None

        explicit_lims: List[Tuple[float, float]] = []
        for ax in ax_list:
            if ax.limits is not None:
                lo_e, hi_e = min(float(ax.limits[0]), float(ax.limits[1])), max(float(ax.limits[0]), float(ax.limits[1]))
                if scale == "log10" and (lo_e <= 0.0 or hi_e <= 0.0):
                    raise ValueError(
                        f"ERR_SHARED_AXIS_CONFLICT: Log10 {ax_label} axis requires strictly positive limits, got ({lo_e}, {hi_e})."
                    )
                explicit_lims.append((lo_e, hi_e))
        if len(explicit_lims) >= 2:
            ref_lo, ref_hi = explicit_lims[0]
            for lo_e, hi_e in explicit_lims[1:]:
                if not axis_limits_match((lo_e, hi_e), (ref_lo, ref_hi), scale=scale):
                    raise ValueError(
                        f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} has conflicting explicit limits {explicit_lims}."
                    )

        explicit_step = next((float(ax.major_step) for ax in ax_list if ax.major_step is not None), None)
        if grp_tpos is not None:
            if explicit_step is not None:
                raise ValueError(
                    f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} cannot combine explicit major_step={explicit_step} with custom tick_positions."
                )
            if any(bool(getattr(ax, "breaks", None)) for ax in ax_list):
                raise ValueError(
                    f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} cannot combine custom tick_positions with axis breaks."
                )
            if any(getattr(ax, "linked_top", None) is not None for ax in ax_list):
                raise ValueError(
                    f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} cannot combine custom tick_positions with linked_top."
                )
            if scale != "linear":
                raise ValueError(
                    f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} custom tick_positions requires scale='linear', got {scale!r}."
                )
            if kind == "categorical":
                raise ValueError(
                    f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} cannot combine custom tick_positions with axis_kind='categorical'."
                )
        if explicit_lims:
            lo_f, hi_f = explicit_lims[0]
            if grp_tpos is not None:
                m_span = abs(hi_f - lo_f)
                m_mag = max(abs(lo_f), abs(hi_f))
                m_tol = max(1e-7 * m_span, 1e-14 * m_mag) if m_span > 0.0 else max(1e-14 * m_mag, 1e-15)
                for idx_tp, pv in enumerate(grp_tpos):
                    if pv < lo_f - m_tol or pv > hi_f + m_tol:
                        raise ValueError(
                            f"ERR_SHARED_AXIS_CONFLICT: Shared {ax_label} group {p_ids} tick_positions[{idx_tp}]={pv} "
                            f"lies outside merged limits [{lo_f}, {hi_f}]."
                        )
            step_out = explicit_step
            if step_out is None and grp_tpos is None and scale == "linear" and kind != "categorical":
                rng = ot.compute_nice_axis_range(lo_f, hi_f, axis_kind="quantitative")
                step_out = abs(float(rng["inc"]))
            return (lo_f, hi_f), step_out, invert, scale, grp_tpos, grp_tlbl

        # Compute unified data range across all members
        lo_vals = [panel_bounds[m][0][0] if is_x else panel_bounds[m][1][0] for m in members]
        hi_vals = [panel_bounds[m][0][1] if is_x else panel_bounds[m][1][1] for m in members]
        g_lo, g_hi = min(lo_vals), max(hi_vals)

        if kind == "categorical":
            n_cat = max((len(ax.categories or []) for ax in ax_list), default=0)
            if n_cat <= 0:
                n_cat = max(1, int(round(g_hi)))
            rng_c = ot.compute_nice_axis_range(1.0, float(n_cat), axis_kind="categorical", n_categories=n_cat)
            return (float(rng_c["from"]), float(rng_c["to"])), float(rng_c["inc"]), invert, scale, grp_tpos, grp_tlbl

        if scale == "log10":
            if g_lo <= 0.0 or g_hi <= 0.0:
                raise ValueError(
                    f"ERR_SHARED_AXIS_CONFLICT: Log10 {ax_label} group {p_ids} has non-positive data bounds [{g_lo}, {g_hi}]."
                )
            dec_lo = 10.0 ** math.floor(math.log10(g_lo))
            dec_hi = 10.0 ** math.ceil(math.log10(g_hi))
            if dec_hi <= dec_lo:
                dec_hi = dec_lo * 10.0
            return (dec_lo, dec_hi), None, invert, scale, grp_tpos, grp_tlbl

        if grp_tpos is not None:
            flush_lo = min(g_lo, min(grp_tpos))
            flush_hi = max(g_hi, max(grp_tpos))
            return (flush_lo, flush_hi), None, invert, scale, grp_tpos, grp_tlbl

        rng = ot.compute_nice_axis_range(
            g_lo,
            g_hi,
            axis_kind="quantitative",
            reversed_axis=False,
            zero_anchor=False,
        )
        return (
            (float(rng["from"]), float(rng["to"])),
            abs(float(explicit_step if explicit_step is not None else rng["inc"])),
            invert,
            scale,
            grp_tpos,
            grp_tlbl,
        )

    x_group_resolved: Dict[int, Tuple[Tuple[float, float], Optional[float], bool, str, Optional[Tuple[float, ...]], Optional[Tuple[str, ...]]]] = {}
    for root, members in x_groups.items():
        x_group_resolved[root] = _resolve_group_axis_limits(members, is_x=True)
    y_group_resolved: Dict[int, Tuple[Tuple[float, float], Optional[float], bool, str, Optional[Tuple[float, ...]], Optional[Tuple[str, ...]]]] = {}
    for root, members in y_groups.items():
        y_lims_g, y_step_g, y_inv_g, y_sc_g, y_tpos_g, y_tlbl_g = _resolve_group_axis_limits(members, is_x=False)
        if y_sc_g != "log10":
            y2_align_targets: List[Tuple[float, float]] = []
            for m_idx in members:
                pm = panels[m_idx]
                if (
                    bool(getattr(pm, "align_zero", False))
                    and pm.y2_axis is not None
                    and pm.y2_axis.scale != "log10"
                    and bool(y_inv_g) == bool(pm.y2_axis.invert)
                    and any(ly.y_axis == "y2" for ly in pm.layers)
                ):
                    if pm.y2_axis.limits is not None:
                        y2_lo_m = min(float(pm.y2_axis.limits[0]), float(pm.y2_axis.limits[1]))
                        y2_hi_m = max(float(pm.y2_axis.limits[0]), float(pm.y2_axis.limits[1]))
                        y2_align_targets.append((y2_lo_m, y2_hi_m))
                    else:
                        _, (y2_dlo, y2_dhi) = compute_panel_data_bounds(pm, "y2")
                        if math.isfinite(y2_dlo) and math.isfinite(y2_dhi):
                            y2_nice_m = compute_quantitative_y_nice_bounds(
                                pm,
                                "y2",
                                y2_dlo,
                                y2_dhi,
                                invert=bool(pm.y2_axis.invert),
                                reserve_top_legend_space=False,
                            )
                            y2_align_targets.append(y2_nice_m)
            if y2_align_targets:
                y1_aligned_g, _ = align_shared_y1_with_y2_zero_bounds(y_lims_g, y2_align_targets)
                if y1_aligned_g != y_lims_g:
                    y_lims_g = y1_aligned_g
                    explicit_step_g = next(
                        (float(panels[m_i].y1_axis.major_step) for m_i in members if panels[m_i].y1_axis.major_step is not None),
                        None,
                    )
                    if explicit_step_g is None and y_tpos_g is None:
                        rng_ag = ot.compute_nice_axis_range(y_lims_g[0], y_lims_g[1], axis_kind="quantitative")
                        y_step_g = abs(float(rng_ag["inc"]))
        y_group_resolved[root] = (y_lims_g, y_step_g, y_inv_g, y_sc_g, y_tpos_g, y_tlbl_g)

    # Map panel index -> its group root for fast lookup
    x_root_by_idx = {m: root for root, members in x_groups.items() for m in members}
    y_root_by_idx = {m: root for root, members in y_groups.items() for m in members}

    # Count how many panels share each starting column (for YL vertical alignment grouping)
    col_counts: Dict[int, int] = {}
    for p in panels:
        col_counts[p.col] = col_counts.get(p.col, 0) + 1

    warnings_list: List[str] = []
    if ncols > 1 and layout.share_y == "none" and col_gap_in < 0.14 * font_scale:
        warnings_list.append(
            f"col_gap={layout.gap_mm[1]:g} mm may be tight for unshared inner Y labels across {ncols} columns."
        )

    placements_list: List[PanelPlacement] = []

    for i, p in enumerate(panels):
        left_in = col_tracks_in[p.col][0]
        right_edge_in = col_tracks_in[p.col + p.col_span - 1][0] + col_tracks_in[p.col + p.col_span - 1][1]
        width_in = round(right_edge_in - left_in, 6)

        top_in = row_tracks_in[p.row][0]
        bot_edge_in = row_tracks_in[p.row + p.row_span - 1][0] + row_tracks_in[p.row + p.row_span - 1][1]
        height_in = round(bot_edge_in - top_in, 6)

        rect_in = (left_in, top_in, width_in, height_in)
        rect_pct = tuple(round(v, 4) for v in ot.rect_in_to_page_pct(left_in, top_in, width_in, height_in, page_w_in, page_h_in))

        x_grp_name, x_members = panel_x_group[i]
        y_grp_name, y_members = panel_y_group[i]
        x_lims, x_step, x_inv, x_sc, x_tpos, x_tlbl = x_group_resolved[x_root_by_idx[i]]
        y_lims, y_step, y_inv, y_sc, y_tpos, y_tlbl = y_group_resolved[y_root_by_idx[i]]

        is_inner_x = len(x_members) >= 2 and any(
            m != i
            and panels[m].row >= p.row + p.row_span
            and panels[m].col < p.col + p.col_span
            and p.col < panels[m].col + panels[m].col_span
            for m in x_members
        )
        if is_inner_x:
            x_lbl_mode = "ticks_only" if layout.inner_x_labels == "auto" else layout.inner_x_labels
            show_x_title = (x_lbl_mode == "show") and not bool(layout.shared_x_title)
        else:
            x_lbl_mode = "show"
            show_x_title = not bool(layout.shared_x_title)

        is_inner_y = len(y_members) >= 2 and any(
            m != i
            and panels[m].col + panels[m].col_span <= p.col
            and panels[m].row < p.row + p.row_span
            and p.row < panels[m].row + panels[m].row_span
            for m in y_members
        )
        if is_inner_y:
            y_lbl_mode = "ticks_only" if layout.inner_y_labels == "auto" else layout.inner_y_labels
            show_y_title = (y_lbl_mode == "show") and not bool(layout.shared_y_title)
        else:
            y_lbl_mode = "show"
            show_y_title = not bool(layout.shared_y_title)

        x_plan = AxisPlan(
            share_group=x_grp_name,
            limits=x_lims,
            major_step=x_step,
            invert=x_inv,
            scale=x_sc,
            label_mode=x_lbl_mode,
            show_title=show_x_title,
            tick_positions=x_tpos,
            tick_labels=x_tlbl,
        )
        y1_plan = AxisPlan(
            share_group=y_grp_name,
            limits=y_lims,
            major_step=y_step,
            invert=y_inv,
            scale=y_sc,
            label_mode=y_lbl_mode,
            show_title=show_y_title,
            tick_positions=y_tpos,
            tick_labels=y_tlbl,
        )

        if layout.panel_tags == "top_left":
            has_y_lbl = (y_lbl_mode == "show")
            if p.col > 0:
                prev_right = col_tracks_in[p.col - 1][0] + col_tracks_in[p.col - 1][1]
                clear_pad = max(0.11, 0.38 * font_scale) if has_y_lbl else max(0.09, 0.30 * font_scale)
                min_safe_x = prev_right + clear_pad
                if has_y_lbl:
                    desired_x = left_in - min(1.55 * font_scale, max(0.08, 0.72 * col_gap_in))
                else:
                    desired_x = left_in - min(max(0.08, 0.24 * font_scale), 0.55 * col_gap_in)
                tag_x = min(left_in + width_in - 0.08, max(min_safe_x, desired_x))
            else:
                if has_y_lbl:
                    tag_x = max(0.08, left_in - 1.55 * font_scale)
                else:
                    tag_x = max(0.08, left_in - max(0.08, 0.24 * font_scale))

            if p.row > 0 and row_gap_in < max(0.10, 0.32 * font_scale):
                # Touching or ultra-tight row seam: place tag cleanly just below seam in left margin
                tag_y = min(page_h_in - 0.08, top_in + max(0.05, 0.16 * font_scale))
            else:
                tag_y = max(0.06, top_in - max(0.06, 0.20 * font_scale))
                if p.row > 0:
                    prev_bottom = row_tracks_in[p.row - 1][0] + row_tracks_in[p.row - 1][1]
                    tag_y = max(prev_bottom + min(0.5 * row_gap_in, max(0.05, 0.18 * font_scale)), tag_y)
            tag_anchor: Optional[Tuple[float, float]] = (round(tag_x, 6), round(tag_y, 6))
        else:
            tag_anchor = None
        yl_grp = f"col_{p.col}" if col_counts.get(p.col, 0) > 1 else None

        placements_list.append(
            PanelPlacement(
                panel_id=p.panel_id,
                rect_in=rect_in,
                rect_pct=rect_pct,  # type: ignore[arg-type]
                x_plan=x_plan,
                y1_plan=y1_plan,
                tag_anchor_in=tag_anchor,
                yl_align_group=yl_grp,
                row=p.row,
                col=p.col,
                row_span=p.row_span,
                col_span=p.col_span,
            )
        )

    return LayoutPlan(
        page_w_in=round(page_w_in, 6),
        page_h_in=round(page_h_in, 6),
        margins_in=(round(m_left, 6), round(m_right, 6), round(m_top, 6), round(m_bottom, 6)),
        row_gap_in=round(row_gap_in, 6),
        col_gap_in=round(col_gap_in, 6),
        col_tracks_in=col_tracks_in,
        row_tracks_in=row_tracks_in,
        placements=tuple(placements_list),
        legend_rect_in=legend_rect_in,
        warnings=tuple(warnings_list),
    )


# ---------------------------------------------------------------------------
# v9.0 Cross-OPJU LayoutPage Composition Solver (`compose_figure`)
# Pure Python, zero Origin COM / zero optional discipline imports.
# ---------------------------------------------------------------------------
_LU_THOUSAND = Decimal("1000")
_MM_PER_INCH_DEC = Decimal("25.4")


def _check_finite_number(val: Any, name: str, *, err_code: str = "ERR_COMPOSE_LAYOUT") -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{err_code}: {name} must be a finite number, got {type(val).__name__}: {val!r}.")
    fv = float(val)
    if not math.isfinite(fv):
        raise ValueError(f"{err_code}: {name} must be finite, got {val!r}.")
    return fv


def _check_strict_int(val: Any, name: str, *, min_val: int = 0, err_code: str = "ERR_COMPOSE_CONFIG") -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{err_code}: {name} must be an integer, got {type(val).__name__}: {val!r}.")
    if val < min_val:
        raise ValueError(f"{err_code}: {name} must be >= {min_val}, got {val}.")
    return int(val)


_AXIS_TITLE_BRACKETED_GROUP_RE = re.compile(r"\(([^()]*)\)|\[([^\[\]]*)\]")


def compose_axis_title_unit(label: str, unit: str) -> str:
    """
    Shared axis title + unit composition for general Cartesian axes across native Origin and offline previews.

    Empty label stays "" (never a bare "(unit)"); empty unit returns the label. A label that already
    contains the same unit inside a `(...)`/`[...]` group anywhere (e.g. `"Potential (V) vs. Li/Li+"`
    with `"V"`, `"capacity (mAh g^-1)"` with `"mAh g^-1"`) or ends with `"/unit"` (compared after Origin
    rich-text stripping, case- and whitespace-insensitive) is returned unchanged; non-unit qualifiers
    like `"Potential (vs. Li/Li+)"` with `"V"` still receive `" (V)"`. Backends format rich text.
    """
    lbl = str(label or "").strip()
    u = str(unit or "").strip()
    if not lbl or not u:
        return lbl
    plain_lbl = ot.strip_origin_rich_text(lbl).strip()
    if not plain_lbl:
        return lbl
    key_lbl = re.sub(r"\s+", "", plain_lbl).casefold()
    key_u = re.sub(r"\s+", "", ot.strip_origin_rich_text(u)).casefold()
    if not key_u:
        return lbl
    if key_lbl.endswith(f"/{key_u}"):
        return lbl
    for m_grp in _AXIS_TITLE_BRACKETED_GROUP_RE.finditer(plain_lbl):
        grp_txt = m_grp.group(1) if m_grp.group(1) is not None else m_grp.group(2)
        if re.sub(r"\s+", "", grp_txt or "").casefold() == key_u:
            return lbl
    return f"{lbl} ({u})"


def quantize_mm_to_lu(mm: float) -> int:
    """Convert millimeters to Origin LayoutPage logical units (1/1000 inch) using Decimal ROUND_HALF_UP."""
    fv = _check_finite_number(mm, "mm")
    dec = (Decimal(str(fv)) * _LU_THOUSAND) / _MM_PER_INCH_DEC
    return int(dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _quantize_rect_mm_to_lu(rect_mm: Sequence[float]) -> List[int]:
    """Shared-edge quantization: quantize L, T, R=L+W, B=T+H so adjacent slots never drift by 1 LU."""
    L, T, W, H = float(rect_mm[0]), float(rect_mm[1]), float(rect_mm[2]), float(rect_mm[3])
    L_lu = quantize_mm_to_lu(L)
    T_lu = quantize_mm_to_lu(T)
    R_lu = quantize_mm_to_lu(L + W)
    B_lu = quantize_mm_to_lu(T + H)
    return [L_lu, T_lu, R_lu - L_lu, B_lu - T_lu]


def fit_object_in_slot_mm(
    slot_mm: Sequence[float],
    intrinsic_wh: Tuple[float, float],
    *,
    fit_mode: str = "contain",
    align: str = "center",
    slot_lu_override: Optional[Sequence[int]] = None,
) -> Dict[str, Any]:
    """Fit an object with intrinsic `(w, h)` inside `[left, top, width, height]` mm slot."""
    if not isinstance(slot_mm, (list, tuple)) or len(slot_mm) != 4:
        raise ValueError("ERR_COMPOSE_LAYOUT: slot_mm must be a 4-element [L, T, W, H] sequence.")
    L = _check_finite_number(slot_mm[0], "slot_mm[0]")
    T = _check_finite_number(slot_mm[1], "slot_mm[1]")
    W = _check_finite_number(slot_mm[2], "slot_mm[2]")
    H = _check_finite_number(slot_mm[3], "slot_mm[3]")
    if W <= 0.0 or H <= 0.0:
        raise ValueError(f"ERR_COMPOSE_LAYOUT: slot_mm width/height must be positive, got ({W}, {H}).")

    if not isinstance(intrinsic_wh, (list, tuple)) or len(intrinsic_wh) != 2:
        raise ValueError("ERR_COMPOSE_LAYOUT: intrinsic_wh must be a 2-element (w, h) tuple.")
    iw = _check_finite_number(intrinsic_wh[0], "intrinsic_wh[0]")
    ih = _check_finite_number(intrinsic_wh[1], "intrinsic_wh[1]")
    if iw <= 0.0 or ih <= 0.0:
        raise ValueError(f"ERR_COMPOSE_LAYOUT: intrinsic_wh must be positive, got ({iw}, {ih}).")

    fm = str(fit_mode or "contain").strip().lower()
    if fm not in ("contain", "fill"):
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported fit_mode {fit_mode!r}; expected 'contain' or 'fill'.")
    al = str(align or "center").strip().lower()
    if al not in ("center", "top_left", "top", "left"):
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported align {align!r}; expected 'center'|'top_left'|'top'|'left'.")

    if slot_lu_override is not None:
        slot_lu = [int(v) for v in slot_lu_override]
    else:
        slot_lu = _quantize_rect_mm_to_lu((L, T, W, H))
    sL_lu, sT_lu, sW_lu, sH_lu = slot_lu
    sR_lu = sL_lu + sW_lu
    sB_lu = sT_lu + sH_lu

    if fm == "fill":
        obj_mm = [round(L, 6), round(T, 6), round(W, 6), round(H, 6)]
        obj_lu = list(slot_lu)
        sx = W / iw
        sy = H / ih
        distortion = max(sx / sy, sy / sx)
    else:
        scale = min(W / iw, H / ih)
        ow = iw * scale
        oh = ih * scale
        if al == "top_left":
            ol, ot_y = L, T
        elif al == "top":
            ol, ot_y = L + 0.5 * (W - ow), T
        elif al == "left":
            ol, ot_y = L, T + 0.5 * (H - oh)
        else:
            ol, ot_y = L + 0.5 * (W - ow), T + 0.5 * (H - oh)
        obj_mm = [round(ol, 6), round(ot_y, 6), round(ow, 6), round(oh, 6)]
        raw_lu = _quantize_rect_mm_to_lu((ol, ot_y, ow, oh))
        oL_lu = max(sL_lu, min(sR_lu - 1, raw_lu[0]))
        oT_lu = max(sT_lu, min(sB_lu - 1, raw_lu[1]))
        oR_lu = min(sR_lu, max(oL_lu + 1, raw_lu[0] + raw_lu[2]))
        oB_lu = min(sB_lu, max(oT_lu + 1, raw_lu[1] + raw_lu[3]))
        obj_lu = [oL_lu, oT_lu, oR_lu - oL_lu, oB_lu - oT_lu]
        distortion = 1.0

    if obj_lu[2] <= 0 or obj_lu[3] <= 0:
        raise ValueError(f"ERR_COMPOSE_LAYOUT: Quantized object rect has non-positive size: {obj_lu}.")
    return {
        "slot_lu": list(slot_lu),
        "object_mm": obj_mm,
        "object_lu": obj_lu,
        "distortion_ratio": round(float(distortion), 6),
        "fit_mode": fm,
        "align": al,
    }


def _alpha_tag_for_index(idx: int) -> str:
    chars: List[str] = []
    n = int(idx)
    while True:
        chars.append(chr(ord("a") + (n % 26)))
        n = n // 26 - 1
        if n < 0:
            break
    return "".join(reversed(chars))


def _format_compose_panel_tag(idx: int, style: str) -> str:
    base = _alpha_tag_for_index(idx)
    if style in ("upper", "upper_bold"):
        return base.upper()
    if style in ("paren_lower", "lower_bold"):
        return f"({base})" if style == "paren_lower" else base
    if style == "paren_upper":
        return f"({base.upper()})"
    return base


def solve_compose_layout_mm(
    canvas: Dict[str, Any],
    layout: Dict[str, Any],
    panels: Sequence[Dict[str, Any]],
    *,
    panel_tags: Optional[Dict[str, Any]] = None,
    intrinsic_sizes: Optional[Dict[str, Tuple[float, float]]] = None,
    panel_content_metrics: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Pure-Python deterministic LayoutPage geometry solver for `mode == 'compose_figure'`.
    Supports `grid`, structured `rows`, and `freeform` (with explicit `overlap_pairs`),
    plus `align_mode='plot_frame'` for locked equal-scale plot frames and transparent-margin
    overlap packing, quantizing all four slot edges via shared-edge
    `Q(mm) = ROUND_HALF_UP(mm * 1000 / 25.4)`.
    """
    if not isinstance(canvas, dict):
        raise ValueError("ERR_COMPOSE_CONFIG: canvas must be a dict.")
    if not isinstance(layout, dict):
        raise ValueError("ERR_COMPOSE_CONFIG: layout must be a dict.")
    if not isinstance(panels, (list, tuple)) or not panels:
        raise ValueError("ERR_COMPOSE_CONFIG: panels must be a non-empty list.")

    l_type = str(layout.get("type", "grid")).strip().lower()
    if l_type not in ("grid", "rows", "freeform"):
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported compose layout.type {l_type!r}; expected 'grid'|'rows'|'freeform'.")

    W = _check_finite_number(canvas.get("width_mm"), "canvas.width_mm", err_code="ERR_COMPOSE_CONFIG")
    H = _check_finite_number(canvas.get("height_mm"), "canvas.height_mm", err_code="ERR_COMPOSE_CONFIG")
    if W < 40.0 or W > 350.0 or H < 40.0 or H > 350.0:
        raise ValueError(f"ERR_COMPOSE_CONFIG: canvas width_mm/height_mm must be within [40, 350] mm, got ({W}, {H}).")

    raw_m = canvas.get("margin_mm")
    default_m = 0.0 if l_type == "freeform" else 3.0
    if raw_m is None:
        ml = mr = mt = mb = default_m
    elif isinstance(raw_m, (int, float)) and not isinstance(raw_m, bool):
        mv = _check_finite_number(raw_m, "canvas.margin_mm", err_code="ERR_COMPOSE_CONFIG")
        if mv < 0.0:
            raise ValueError(f"ERR_COMPOSE_CONFIG: canvas.margin_mm must be >= 0, got {mv}.")
        ml = mr = mt = mb = mv
    elif isinstance(raw_m, dict):
        req_mk = {"left", "right", "top", "bottom"}
        if set(raw_m.keys()) != req_mk:
            raise ValueError(f"ERR_COMPOSE_CONFIG: canvas.margin_mm dict must have exact keys {sorted(req_mk)}, got {sorted(raw_m.keys())}.")
        ml = _check_finite_number(raw_m["left"], "canvas.margin_mm.left", err_code="ERR_COMPOSE_CONFIG")
        mr = _check_finite_number(raw_m["right"], "canvas.margin_mm.right", err_code="ERR_COMPOSE_CONFIG")
        mt = _check_finite_number(raw_m["top"], "canvas.margin_mm.top", err_code="ERR_COMPOSE_CONFIG")
        mb = _check_finite_number(raw_m["bottom"], "canvas.margin_mm.bottom", err_code="ERR_COMPOSE_CONFIG")
        if min(ml, mr, mt, mb) < 0.0:
            raise ValueError(f"ERR_COMPOSE_CONFIG: canvas.margin_mm sides must be >= 0, got {(ml, mr, mt, mb)}.")
    else:
        raise ValueError(f"ERR_COMPOSE_CONFIG: canvas.margin_mm must be float or {{left,right,top,bottom}}, got {type(raw_m).__name__}.")

    raw_g = canvas.get("gap_mm")
    raw_gx = canvas.get("gap_x_mm")
    raw_gy = canvas.get("gap_y_mm")
    if l_type == "freeform":
        if raw_g is not None or raw_gx is not None or raw_gy is not None:
            raise ValueError("ERR_COMPOSE_CONFIG: canvas.gap_mm/gap_x_mm/gap_y_mm is not allowed when layout.type == 'freeform'.")
        gx = gy = 0.0
    else:
        if raw_g is None:
            gx = gy = 3.0
        elif isinstance(raw_g, (int, float)) and not isinstance(raw_g, bool):
            gv = _check_finite_number(raw_g, "canvas.gap_mm", err_code="ERR_COMPOSE_CONFIG")
            if gv < 0.0:
                raise ValueError(f"ERR_COMPOSE_CONFIG: canvas.gap_mm must be >= 0, got {gv}.")
            gx = gy = gv
        elif isinstance(raw_g, dict):
            if set(raw_g.keys()) != {"x", "y"}:
                raise ValueError(f"ERR_COMPOSE_CONFIG: canvas.gap_mm dict must have exact keys ['x', 'y'], got {sorted(raw_g.keys())}.")
            gx = _check_finite_number(raw_g["x"], "canvas.gap_mm.x", err_code="ERR_COMPOSE_CONFIG")
            gy = _check_finite_number(raw_g["y"], "canvas.gap_mm.y", err_code="ERR_COMPOSE_CONFIG")
            if gx < 0.0 or gy < 0.0:
                raise ValueError(f"ERR_COMPOSE_CONFIG: canvas.gap_mm values must be >= 0, got ({gx}, {gy}).")
        else:
            raise ValueError(f"ERR_COMPOSE_CONFIG: canvas.gap_mm must be float or {{x,y}}, got {type(raw_g).__name__}.")
        if raw_gx is not None:
            gx = _check_finite_number(raw_gx, "canvas.gap_x_mm", err_code="ERR_COMPOSE_CONFIG")
            if gx < 0.0:
                raise ValueError(f"ERR_COMPOSE_CONFIG: canvas.gap_x_mm must be >= 0, got {gx}.")
        if raw_gy is not None:
            gy = _check_finite_number(raw_gy, "canvas.gap_y_mm", err_code="ERR_COMPOSE_CONFIG")
            if gy < 0.0:
                raise ValueError(f"ERR_COMPOSE_CONFIG: canvas.gap_y_mm must be >= 0, got {gy}.")

    inner_w = W - ml - mr
    inner_h = H - mt - mb
    if inner_w <= 0.0 or inner_h <= 0.0:
        raise ValueError(f"ERR_COMPOSE_LAYOUT: Non-positive inner canvas ({inner_w:.3f} x {inner_h:.3f} mm).")

    page_w_lu = quantize_mm_to_lu(W)
    page_h_lu = quantize_mm_to_lu(H)

    # Verify panel_id uniqueness (case-insensitive & post-underscore normalization, closing F5)
    seen_pids_ci: Dict[str, str] = {}
    seen_pids_norm: Dict[str, str] = {}
    for idx, p in enumerate(panels):
        if not isinstance(p, dict):
            raise ValueError(f"ERR_COMPOSE_CONFIG: panels[{idx}] must be a dict.")
        raw_pid = p.get("panel_id")
        if not isinstance(raw_pid, str):
            raise ValueError(f"ERR_COMPOSE_CONFIG: panels[{idx}] missing non-empty string panel_id.")
        pid = raw_pid.strip()
        if not pid:
            raise ValueError(f"ERR_COMPOSE_CONFIG: panels[{idx}] missing non-empty panel_id.")
        pid_ci = pid.lower()
        if pid_ci in seen_pids_ci:
            raise ValueError(f"ERR_COMPOSE_CONFIG: Duplicate panel_id (case-insensitive): {pid!r} vs {seen_pids_ci[pid_ci]!r}.")
        pid_norm = re.sub(r"[^A-Za-z0-9_]+", "_", pid).strip("_").lower()
        if not pid_norm:
            raise ValueError(f"ERR_COMPOSE_CONFIG: panels[{idx}].panel_id normalizes to empty identifier: {raw_pid!r}.")
        if pid_norm in seen_pids_norm:
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: Panel IDs {raw_pid!r} and {seen_pids_norm[pid_norm]!r} collide after Origin object-name normalization."
            )
        seen_pids_ci[pid_ci] = pid
        seen_pids_norm[pid_norm] = raw_pid

    def _validate_positive_ratios(raw_r: Any, expected_len: int, name: str) -> List[float]:
        if raw_r is None:
            return [1.0] * expected_len
        if not isinstance(raw_r, (list, tuple)) or len(raw_r) != expected_len:
            raise ValueError(f"ERR_COMPOSE_CONFIG: {name} must have length {expected_len}.")
        out_r = [_check_finite_number(v, f"{name}[{i}]", err_code="ERR_COMPOSE_CONFIG") for i, v in enumerate(raw_r)]
        if any(v <= 0.0 for v in out_r):
            raise ValueError(f"ERR_COMPOSE_CONFIG: {name} entries must be > 0, got {out_r}.")
        return out_r

    def _compute_tracks(
        origin: float, inner_span: float, gap: float, ratios: List[float], label: str
    ) -> Tuple[List[float], List[float], List[int], List[int]]:
        """Compute unrounded track edges in mm AND directly quantized integer LU edges (closing F3)."""
        n = len(ratios)
        avail = inner_span - (n - 1) * gap
        if avail <= 0.0:
            raise ValueError(f"ERR_COMPOSE_LAYOUT: Available {label} span ({avail:.3f} mm) is non-positive for {n} tracks with gap {gap} mm.")
        r_sum = sum(ratios)
        lefts: List[float] = []
        rights: List[float] = []
        lefts_lu: List[int] = []
        rights_lu: List[int] = []
        acc = origin
        for i, rv in enumerate(ratios):
            sz = avail * (rv / r_sum)
            if sz <= 0.0:
                raise ValueError(f"ERR_COMPOSE_LAYOUT: Track {label}[{i}] has non-positive size.")
            l_val = acc
            r_val = (origin + inner_span) if i == (n - 1) else (acc + sz)
            lefts.append(l_val)
            rights.append(r_val)
            # Reuse the exact quantized shared edge when gap == 0 so adjacent cells have 0-LU drift
            if i > 0 and gap == 0.0:
                l_lu = rights_lu[i - 1]
            else:
                l_lu = quantize_mm_to_lu(l_val)
            r_lu = quantize_mm_to_lu(r_val)
            lefts_lu.append(l_lu)
            rights_lu.append(r_lu)
            acc = r_val + gap
        return lefts, rights, lefts_lu, rights_lu

    allowed_overlap_set: set[Tuple[str, str]] = set()
    overlap_pairs_norm: List[List[str]] = []
    panel_slots: List[Tuple[Optional[int], Optional[int], int, int, List[float], List[int]]] = []
    align_mode = str(layout.get("align_mode", "slot_outer") or "slot_outer").strip().lower()
    if align_mode not in ("slot_outer", "plot_frame"):
        raise ValueError(
            f"ERR_COMPOSE_CONFIG: Unsupported layout.align_mode {align_mode!r}; expected 'slot_outer' or 'plot_frame'."
        )
    raw_amo = layout.get("allow_margin_overlap")
    if raw_amo is not None and not isinstance(raw_amo, bool):
        raise ValueError("ERR_COMPOSE_CONFIG: layout.allow_margin_overlap must be bool.")
    allow_margin_overlap = bool(raw_amo) if raw_amo is not None else (align_mode == "plot_frame")

    if l_type == "grid":
        bad_lk = sorted(
            k
            for k in layout.keys()
            if k not in ("type", "rows", "cols", "row_ratios", "col_ratios", "align_mode", "allow_margin_overlap", "uniform_cols")
        )
        if bad_lk:
            raise ValueError(f"ERR_COMPOSE_CONFIG: Unknown key(s) in grid layout: {bad_lk}.")
        n_rows = _check_strict_int(layout.get("rows"), "layout.rows", min_val=1)
        n_cols = _check_strict_int(layout.get("cols"), "layout.cols", min_val=1)
        r_ratios = _validate_positive_ratios(layout.get("row_ratios"), n_rows, "layout.row_ratios")
        c_ratios = _validate_positive_ratios(layout.get("col_ratios"), n_cols, "layout.col_ratios")
        col_l, col_r, col_l_lu, col_r_lu = _compute_tracks(ml, inner_w, gx, c_ratios, "col")
        row_t, row_b, row_t_lu, row_b_lu = _compute_tracks(mt, inner_h, gy, r_ratios, "row")

        occ = [[False] * n_cols for _ in range(n_rows)]
        for p in panels:
            pid = str(p["panel_id"]).strip()
            rs = _check_strict_int(p.get("row_span", 1), f"panel '{pid}'.row_span", min_val=1)
            cs = _check_strict_int(p.get("col_span", 1), f"panel '{pid}'.col_span", min_val=1)
            has_r = p.get("row") is not None
            has_c = p.get("col") is not None
            if has_r != has_c:
                raise ValueError(f"ERR_COMPOSE_CONFIG: Panel '{pid}' in grid layout must specify both 'row' and 'col', or omit both.")
            if has_r and has_c:
                r0 = _check_strict_int(p["row"], f"panel '{pid}'.row", min_val=0)
                c0 = _check_strict_int(p["col"], f"panel '{pid}'.col", min_val=0)
                if r0 + rs > n_rows or c0 + cs > n_cols:
                    raise ValueError(
                        f"ERR_COMPOSE_LAYOUT: Panel '{pid}' span ({r0}:{r0+rs}, {c0}:{c0+cs}) out of grid ({n_rows}x{n_cols})."
                    )
                for rr in range(r0, r0 + rs):
                    for cc in range(c0, c0 + cs):
                        if occ[rr][cc]:
                            raise ValueError(f"ERR_COMPOSE_LAYOUT: Panel '{pid}' overlaps occupied grid cell ({rr}, {cc}).")
            else:
                found: Optional[Tuple[int, int]] = None
                for rr in range(0, n_rows - rs + 1):
                    for cc in range(0, n_cols - cs + 1):
                        if all(not occ[r_i][c_i] for r_i in range(rr, rr + rs) for c_i in range(cc, cc + cs)):
                            found = (rr, cc)
                            break
                    if found is not None:
                        break
                if found is None:
                    raise ValueError(
                        f"ERR_COMPOSE_LAYOUT: Auto-flow could not place panel '{pid}' ({rs}x{cs}) in {n_rows}x{n_cols} grid."
                    )
                r0, c0 = found
            for rr in range(r0, r0 + rs):
                for cc in range(c0, c0 + cs):
                    occ[rr][cc] = True
            slot_mm = [
                round(col_l[c0], 6),
                round(row_t[r0], 6),
                round(col_r[c0 + cs - 1] - col_l[c0], 6),
                round(row_b[r0 + rs - 1] - row_t[r0], 6),
            ]
            slot_lu = [
                col_l_lu[c0],
                row_t_lu[r0],
                col_r_lu[c0 + cs - 1] - col_l_lu[c0],
                row_b_lu[r0 + rs - 1] - row_t_lu[r0],
            ]
            panel_slots.append((r0, c0, rs, cs, slot_mm, slot_lu))

    elif l_type == "rows":
        bad_lk = sorted(
            k
            for k in layout.keys()
            if k not in ("type", "rows", "row_ratios", "align_mode", "allow_margin_overlap", "uniform_cols")
        )
        if bad_lk:
            raise ValueError(f"ERR_COMPOSE_CONFIG: Unknown key(s) in rows layout: {bad_lk}.")
        raw_rows = layout.get("rows")
        if not isinstance(raw_rows, list) or not raw_rows:
            raise ValueError("ERR_COMPOSE_CONFIG: layout.type='rows' requires non-empty list 'rows'.")
        n_rows = len(raw_rows)
        r_ratios = _validate_positive_ratios(layout.get("row_ratios"), n_rows, "layout.row_ratios")
        row_t, row_b, row_t_lu, row_b_lu = _compute_tracks(mt, inner_h, gy, r_ratios, "row")

        row_col_tracks: List[Tuple[List[float], List[float], List[int], List[int], int]] = []
        occ_rows: List[List[bool]] = []
        for r_idx, r_spec in enumerate(raw_rows):
            if not isinstance(r_spec, dict):
                raise ValueError(f"ERR_COMPOSE_CONFIG: layout.rows[{r_idx}] must be a dict.")
            bad_rk = sorted(k for k in r_spec.keys() if k not in ("cols", "col_ratios"))
            if bad_rk:
                raise ValueError(f"ERR_COMPOSE_CONFIG: Unknown key(s) in layout.rows[{r_idx}]: {bad_rk}.")
            rc = _check_strict_int(r_spec.get("cols"), f"layout.rows[{r_idx}].cols", min_val=1)
            cr = _validate_positive_ratios(r_spec.get("col_ratios"), rc, f"layout.rows[{r_idx}].col_ratios")
            cl, crr, cl_lu, crr_lu = _compute_tracks(ml, inner_w, gx, cr, f"row[{r_idx}].col")
            row_col_tracks.append((cl, crr, cl_lu, crr_lu, rc))
            occ_rows.append([False] * rc)

        for p in panels:
            pid = str(p["panel_id"]).strip()
            if p.get("row") is None:
                raise ValueError(f"ERR_COMPOSE_CONFIG: Panel '{pid}' in layout.type='rows' requires 0-based 'row'.")
            r0 = _check_strict_int(p["row"], f"panel '{pid}'.row", min_val=0)
            if r0 >= n_rows:
                raise ValueError(f"ERR_COMPOSE_LAYOUT: Panel '{pid}' row={r0} out of range (0..{n_rows - 1}).")
            rs = _check_strict_int(p.get("row_span", 1), f"panel '{pid}'.row_span", min_val=1)
            if rs != 1:
                raise ValueError(f"ERR_COMPOSE_LAYOUT: Panel '{pid}' row_span={rs} unsupported in layout.type='rows' (must be 1).")
            cs = _check_strict_int(p.get("col_span", 1), f"panel '{pid}'.col_span", min_val=1)
            cl, crr, cl_lu, crr_lu, rc = row_col_tracks[r0]
            if p.get("col") is not None:
                c0 = _check_strict_int(p["col"], f"panel '{pid}'.col", min_val=0)
                if c0 + cs > rc:
                    raise ValueError(f"ERR_COMPOSE_LAYOUT: Panel '{pid}' col span ({c0}:{c0+cs}) exceeds row {r0} cols={rc}.")
                if any(occ_rows[r0][cc] for cc in range(c0, c0 + cs)):
                    raise ValueError(f"ERR_COMPOSE_LAYOUT: Panel '{pid}' overlaps occupied slot in row {r0}.")
            else:
                found_c: Optional[int] = None
                for cc in range(0, rc - cs + 1):
                    if all(not occ_rows[r0][ci] for ci in range(cc, cc + cs)):
                        found_c = cc
                        break
                if found_c is None:
                    raise ValueError(f"ERR_COMPOSE_LAYOUT: Row {r0} has no open space for panel '{pid}' (col_span={cs}).")
                c0 = found_c
            for cc in range(c0, c0 + cs):
                occ_rows[r0][cc] = True
            slot_mm = [
                round(cl[c0], 6),
                round(row_t[r0], 6),
                round(crr[c0 + cs - 1] - cl[c0], 6),
                round(row_b[r0] - row_t[r0], 6),
            ]
            slot_lu = [
                cl_lu[c0],
                row_t_lu[r0],
                crr_lu[c0 + cs - 1] - cl_lu[c0],
                row_b_lu[r0] - row_t_lu[r0],
            ]
            panel_slots.append((r0, c0, 1, cs, slot_mm, slot_lu))

    else:  # freeform
        bad_lk = sorted(k for k in layout.keys() if k not in ("type", "overlap_pairs"))
        if bad_lk:
            raise ValueError(f"ERR_COMPOSE_CONFIG: Unknown key(s) in freeform layout: {bad_lk}.")
        raw_ov = layout.get("overlap_pairs")
        if raw_ov is not None:
            if not isinstance(raw_ov, list):
                raise ValueError("ERR_COMPOSE_CONFIG: layout.overlap_pairs must be a list of [panel_a, panel_b] pairs.")
            for oi, pair in enumerate(raw_ov):
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    raise ValueError(f"ERR_COMPOSE_CONFIG: layout.overlap_pairs[{oi}] must be a 2-element list.")
                a_raw, b_raw = str(pair[0] or "").strip(), str(pair[1] or "").strip()
                a_ci, b_ci = a_raw.lower(), b_raw.lower()
                if a_ci not in seen_pids_ci or b_ci not in seen_pids_ci:
                    raise ValueError(f"ERR_COMPOSE_CONFIG: layout.overlap_pairs[{oi}] references unknown panel_id: {pair!r}.")
                if a_ci == b_ci:
                    raise ValueError(f"ERR_COMPOSE_CONFIG: layout.overlap_pairs[{oi}] must name two distinct panels: {pair!r}.")
                key_pair = (min(a_ci, b_ci), max(a_ci, b_ci))
                if key_pair in allowed_overlap_set:
                    raise ValueError(f"ERR_COMPOSE_CONFIG: Duplicate pair in layout.overlap_pairs: {pair!r}.")
                allowed_overlap_set.add(key_pair)
                overlap_pairs_norm.append([seen_pids_ci[a_ci], seen_pids_ci[b_ci]])

        tol = 1e-6
        for p in panels:
            pid = str(p["panel_id"]).strip()
            rm = p.get("rect_mm")
            if not isinstance(rm, (list, tuple)) or len(rm) != 4:
                raise ValueError(f"ERR_COMPOSE_CONFIG: Panel '{pid}' in freeform layout requires rect_mm=[L, T, W, H].")
            pL = _check_finite_number(rm[0], f"panel '{pid}'.rect_mm[0]", err_code="ERR_COMPOSE_LAYOUT")
            pT = _check_finite_number(rm[1], f"panel '{pid}'.rect_mm[1]", err_code="ERR_COMPOSE_LAYOUT")
            pW = _check_finite_number(rm[2], f"panel '{pid}'.rect_mm[2]", err_code="ERR_COMPOSE_LAYOUT")
            pH = _check_finite_number(rm[3], f"panel '{pid}'.rect_mm[3]", err_code="ERR_COMPOSE_LAYOUT")
            if pW <= 0.0 or pH <= 0.0:
                raise ValueError(f"ERR_COMPOSE_LAYOUT: Panel '{pid}' rect_mm width/height must be positive, got ({pW}, {pH}).")
            if pL < ml - tol or pT < mt - tol or (pL + pW) > (W - mr) + tol or (pT + pH) > (H - mb) + tol:
                raise ValueError(
                    f"ERR_COMPOSE_LAYOUT: Panel '{pid}' rect_mm={rm} exceeds inner canvas [{ml}, {W - mr}] x [{mt}, {H - mb}] mm."
                )
            slot_lu = _quantize_rect_mm_to_lu((pL, pT, pW, pH))
            panel_slots.append((None, None, 1, 1, [round(pL, 6), round(pT, 6), round(pW, 6), round(pH, 6)], slot_lu))

    # Panel tag config (paired typography defaults: Times New Roman -> '(a)' bold; Arial -> 'A' regular; explicit overrides always win)
    pt_cfg = dict(panel_tags or {})
    tags_enabled = pt_cfg.get("enabled", True)
    if not isinstance(tags_enabled, bool):
        raise ValueError("ERR_COMPOSE_CONFIG: panel_tags.enabled must be bool.")
    tags_auto = pt_cfg.get("auto", True)
    if not isinstance(tags_auto, bool):
        raise ValueError("ERR_COMPOSE_CONFIG: panel_tags.auto must be bool.")
    tag_font = str(pt_cfg.get("font", "Times New Roman") or "Times New Roman").strip()
    if not tag_font:
        raise ValueError("ERR_COMPOSE_CONFIG: panel_tags.font must be non-empty string.")
    _is_arial_tag = ("arial" in tag_font.lower()) or ("helvetica" in tag_font.lower())
    _def_tag_style = "upper" if _is_arial_tag else "paren_lower"
    _def_tag_bold = False if _is_arial_tag else True
    tags_bold = pt_cfg.get("bold", _def_tag_bold)
    if not isinstance(tags_bold, bool):
        raise ValueError("ERR_COMPOSE_CONFIG: panel_tags.bold must be bool.")
    tag_style = str(pt_cfg.get("style", _def_tag_style)).strip().lower()
    if tag_style not in ("lower", "upper", "paren_lower", "paren_upper"):
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported panel_tags.style {tag_style!r}.")
    tag_size_pt = _check_finite_number(pt_cfg.get("size_pt", 10.0), "panel_tags.size_pt", err_code="ERR_COMPOSE_CONFIG")
    if tag_size_pt < 4.0 or tag_size_pt > 48.0:
        raise ValueError(f"ERR_COMPOSE_CONFIG: panel_tags.size_pt must be in [4.0, 48.0], got {tag_size_pt}.")
    tag_color = str(pt_cfg.get("color", "#000000") or "#000000").strip().upper()
    tag_anchor_mode = str(pt_cfg.get("anchor", "slot_top_left")).strip().lower()
    if tag_anchor_mode not in ("slot_top_left", "object_top_left", "frame_top_left", "column_left_above_frame"):
        raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported panel_tags.anchor {tag_anchor_mode!r}.")
    raw_off = pt_cfg.get("offset_mm", [0.8, 0.4])
    if not isinstance(raw_off, (list, tuple)) or len(raw_off) != 2:
        raise ValueError("ERR_COMPOSE_CONFIG: panel_tags.offset_mm must be [dx, dy].")
    off_dx = _check_finite_number(raw_off[0], "panel_tags.offset_mm[0]", err_code="ERR_COMPOSE_CONFIG")
    off_dy = _check_finite_number(raw_off[1], "panel_tags.offset_mm[1]", err_code="ERR_COMPOSE_CONFIG")
    if off_dx < -20.0 or off_dx > 20.0 or off_dy < -20.0 or off_dy > 20.0:
        raise ValueError("ERR_COMPOSE_CONFIG: panel_tags.offset_mm values must be within [-20.0, 20.0] mm.")

    intr_map = dict(intrinsic_sizes or {})
    cm_map = dict(panel_content_metrics or {})
    placements: List[Dict[str, Any]] = []
    placements_by_id: Dict[str, Dict[str, Any]] = {}
    advisories: List[str] = []
    seen_display_tags: set[str] = set()

    # Optional v9.7 plot-frame-locked & margin-aware placement for structured `grid` / `rows`
    # when live or pixel-detected content metrics (`frame_rect_frac`, `ink_rect_frac`) are provided.
    frame_aligned_rects: Dict[str, Dict[str, Any]] = {}
    margin_overlap_pairs: List[List[str]] = []
    if (
        align_mode == "plot_frame"
        and l_type in ("grid", "rows")
        and cm_map
        and all(
            str(p["panel_id"]).strip() in cm_map
            and str(p["panel_id"]).strip() in intr_map
            and (rs == 1 and cs == 1 and r0 is not None and c0 is not None)
            for p, (r0, c0, rs, cs, _, _) in zip(panels, panel_slots)
        )
    ):
        # Compute normalized frame/ink extensions in units of each panel's own plot-frame height (`fh_phys = 1.0`).
        per_p_m: Dict[str, Dict[str, float]] = {}
        rows_used: Dict[int, List[Tuple[int, str]]] = {}
        for p, (r0, c0, _rs, _cs, _, _) in zip(panels, panel_slots):
            pid_m = str(p["panel_id"]).strip()
            iw_n, ih_n = float(intr_map[pid_m][0]), float(intr_map[pid_m][1])
            cm_i = cm_map[pid_m]
            fx0, fy0, fw_f, fh_f = [float(v) for v in cm_i["frame_rect_frac"]]
            ink_f = cm_i.get("ink_rect_frac") or [fx0, fy0, fw_f, fh_f]
            ix0, iy0, iwf, ihf = [float(v) for v in ink_f]
            fh_phys = max(1e-6, fh_f * ih_n)
            per_p_m[pid_m] = {
                "fx0": fx0,
                "fy0": fy0,
                "fw": fw_f,
                "fh": fh_f,
                "ix0": ix0,
                "iy0": iy0,
                "iw": iwf,
                "ih": ihf,
                "frame_ar": (fw_f * iw_n) / fh_phys,
                "page_w_per_fh": iw_n / fh_phys,
                "page_h_per_fh": ih_n / fh_phys,
                "left_ext": max(0.0, (fx0 - ix0) * iw_n / fh_phys),
                "right_ext": max(0.0, ((ix0 + iwf) - (fx0 + fw_f)) * iw_n / fh_phys),
                "top_ext": max(0.0, (fy0 - iy0) * ih_n / fh_phys),
                "bot_ext": max(0.0, ((iy0 + ihf) - (fy0 + fh_f)) * ih_n / fh_phys),
                "page_left_ext": (fx0 * iw_n) / fh_phys,
                "page_right_ext": ((1.0 - (fx0 + fw_f)) * iw_n) / fh_phys,
                "page_top_ext": (fy0 * ih_n) / fh_phys,
                "page_bot_ext": ((1.0 - (fy0 + fh_f)) * ih_n) / fh_phys,
            }
            assert r0 is not None and c0 is not None
            rows_used.setdefault(r0, []).append((c0, pid_m))

        sorted_r_keys = sorted(rows_used.keys())
        n_r_used = len(sorted_r_keys)
        # Share column alignment across rows that have identical column counts (e.g. 2x2, 2x3).
        col_counts = {len(rows_used[rk]) for rk in sorted_r_keys}
        raw_uc_opt = layout.get("uniform_cols")
        if raw_uc_opt is not None and not isinstance(raw_uc_opt, bool):
            raise ValueError("ERR_COMPOSE_CONFIG: layout.uniform_cols must be bool.")
        uniform_cols = bool(raw_uc_opt) if raw_uc_opt is not None else (len(col_counts) == 1)
        row_top_ext: Dict[int, float] = {}
        row_bot_ext: Dict[int, float] = {}
        col_left_ext_global: Dict[int, float] = {}
        col_frame_ar_global: Dict[int, float] = {}
        col_right_ext_global: Dict[int, float] = {}
        # Reserve modest clean top clearance above top plot frame when tags anchor above frames.
        tag_head_mm = (tag_size_pt * 25.4 / 72.0 * 1.15) if (
            tags_enabled and tag_anchor_mode in ("frame_top_left", "column_left_above_frame")
        ) else 0.0

        for rk in sorted_r_keys:
            r_items = sorted(rows_used[rk], key=lambda t: t[0])
            row_top_ext[rk] = max(per_p_m[pm]["top_ext"] for _, pm in r_items)
            row_bot_ext[rk] = max(per_p_m[pm]["bot_ext"] for _, pm in r_items)
            for ck, pm in r_items:
                if uniform_cols:
                    col_left_ext_global[ck] = max(col_left_ext_global.get(ck, 0.0), per_p_m[pm]["left_ext"])
                    col_frame_ar_global[ck] = max(col_frame_ar_global.get(ck, 0.0), per_p_m[pm]["frame_ar"])
                    col_right_ext_global[ck] = max(col_right_ext_global.get(ck, 0.0), per_p_m[pm]["right_ext"])

        # Determine unified physical frame height `fh_mm` fitting both width & height
        # AND keeping all full outer object boxes strictly inside [0, W] x [0, H].
        fh_candidates: List[float] = []
        tot_h_units = sum(row_top_ext[rk] + 1.0 + row_bot_ext[rk] for rk in sorted_r_keys)
        avail_h_content = inner_h - max(0, n_r_used - 1) * gy - n_r_used * tag_head_mm
        if avail_h_content > 1.0 and tot_h_units > 1e-6:
            fh_candidates.append(avail_h_content / tot_h_units)

        # Also check outer page top/bottom protrusion on first & last rows
        first_rk, last_rk = sorted_r_keys[0], sorted_r_keys[-1]
        first_page_top = max(per_p_m[pm]["page_top_ext"] for _, pm in rows_used[first_rk])
        last_page_bot = max(per_p_m[pm]["page_bot_ext"] for _, pm in rows_used[last_rk])
        tot_h_outer_units = (
            max(first_page_top, row_top_ext[first_rk])
            + 1.0
            + (sum(row_bot_ext[sorted_r_keys[i]] + row_top_ext[sorted_r_keys[i + 1]] + 1.0 for i in range(n_r_used - 1)))
            + max(last_page_bot, row_bot_ext[last_rk])
        )
        avail_h_outer = H - max(0, n_r_used - 1) * gy - n_r_used * tag_head_mm
        if avail_h_outer > 1.0 and tot_h_outer_units > 1e-6:
            fh_candidates.append(avail_h_outer / tot_h_outer_units)

        first_col_global = min(col_left_ext_global.keys()) if col_left_ext_global else 0
        last_col_global = max(col_right_ext_global.keys()) if col_right_ext_global else 0
        first_c_l_global = max(
            (per_p_m[pm]["page_left_ext"] for rk2 in sorted_r_keys for ck2, pm in rows_used[rk2] if ck2 == first_col_global),
            default=0.0,
        )
        last_c_r_global = max(
            (per_p_m[pm]["page_right_ext"] for rk2 in sorted_r_keys for ck2, pm in rows_used[rk2] if ck2 == last_col_global),
            default=0.0,
        )

        for rk in sorted_r_keys:
            r_items = sorted(rows_used[rk], key=lambda t: t[0])
            nc_r = len(r_items)
            if uniform_cols:
                w_units_content = sum(
                    col_left_ext_global[ck] + col_frame_ar_global[ck] + col_right_ext_global[ck]
                    for ck, _ in r_items
                )
                first_c_l = first_c_l_global if r_items[0][0] == first_col_global else max(
                    per_p_m[pm]["page_left_ext"] for rk2 in sorted_r_keys for ck2, pm in rows_used[rk2] if ck2 == r_items[0][0]
                )
                last_c_r = last_c_r_global if r_items[-1][0] == last_col_global else max(
                    per_p_m[pm]["page_right_ext"] for rk2 in sorted_r_keys for ck2, pm in rows_used[rk2] if ck2 == r_items[-1][0]
                )
                w_units_outer = (
                    w_units_content
                    - col_left_ext_global[r_items[0][0]]
                    + max(col_left_ext_global[r_items[0][0]], first_c_l)
                    - col_right_ext_global[r_items[-1][0]]
                    + max(col_right_ext_global[r_items[-1][0]], last_c_r)
                )
            else:
                w_units_content = sum(
                    per_p_m[pm]["left_ext"] + per_p_m[pm]["frame_ar"] + per_p_m[pm]["right_ext"]
                    for _, pm in r_items
                )
                w_units_outer = (
                    w_units_content
                    - per_p_m[r_items[0][1]]["left_ext"]
                    + max(per_p_m[r_items[0][1]]["left_ext"], per_p_m[r_items[0][1]]["page_left_ext"])
                    - per_p_m[r_items[-1][1]]["right_ext"]
                    + max(per_p_m[r_items[-1][1]]["right_ext"], per_p_m[r_items[-1][1]]["page_right_ext"])
                )
            avail_w_content = inner_w - max(0, nc_r - 1) * gx
            avail_w_outer = W - max(0, nc_r - 1) * gx
            if avail_w_content > 1.0 and w_units_content > 1e-6:
                fh_candidates.append(avail_w_content / w_units_content)
            if avail_w_outer > 1.0 and w_units_outer > 1e-6:
                fh_candidates.append(avail_w_outer / w_units_outer)

        if fh_candidates and min(fh_candidates) > 2.0:
            fh_mm = min(fh_candidates) * 0.996  # tiny 0.4% quantization margin to avoid rounding clipping
            # Center the locked grid inside the page vertically and horizontally
            actual_h_mm = (
                sum((row_top_ext[rk] + 1.0 + row_bot_ext[rk]) * fh_mm + tag_head_mm for rk in sorted_r_keys)
                + max(0, n_r_used - 1) * gy
            )
            min_y_start = max(mt, first_page_top * fh_mm - row_top_ext[first_rk] * fh_mm - tag_head_mm)
            cur_y = max(min_y_start, 0.5 * (H - actual_h_mm))
            row_frame_y: Dict[int, float] = {}
            for rk in sorted_r_keys:
                row_frame_y[rk] = cur_y + tag_head_mm + row_top_ext[rk] * fh_mm
                cur_y = row_frame_y[rk] + (1.0 + row_bot_ext[rk]) * fh_mm + gy

            # When uniform_cols is enabled, compute a single global horizontal origin for the column
            # grid so every row shares identical column left-frame X coordinates even when rows have
            # different outer whitespace (`page_left_ext`).
            cur_x_uniform_global: Optional[float] = None
            if uniform_cols:
                sorted_cols_all = sorted(col_frame_ar_global.keys())
                full_row_w_mm = (
                    sum(
                        (col_left_ext_global[ck] + col_frame_ar_global[ck] + col_right_ext_global[ck]) * fh_mm
                        for ck in sorted_cols_all
                    )
                    + max(0, len(sorted_cols_all) - 1) * gx
                )
                min_x_u = max(ml, (first_c_l_global - col_left_ext_global[first_col_global]) * fh_mm)
                max_x_u = W - full_row_w_mm - max(0.0, (last_c_r_global - col_right_ext_global[last_col_global]) * fh_mm)
                centered_u = 0.5 * (W - full_row_w_mm)
                cur_x_uniform_global = max(min_x_u, min(max_x_u, centered_u)) if max_x_u >= min_x_u else min_x_u

            for rk in sorted_r_keys:
                r_items = sorted(rows_used[rk], key=lambda t: t[0])
                nc_r = len(r_items)
                if uniform_cols and cur_x_uniform_global is not None:
                    cur_x = cur_x_uniform_global
                else:
                    row_w_mm = (
                        sum(
                            (per_p_m[pm]["left_ext"] + per_p_m[pm]["frame_ar"] + per_p_m[pm]["right_ext"]) * fh_mm
                            for _, pm in r_items
                        )
                        + max(0, nc_r - 1) * gx
                    )
                    min_x_start = max(
                        ml,
                        (per_p_m[r_items[0][1]]["page_left_ext"] - per_p_m[r_items[0][1]]["left_ext"]) * fh_mm,
                    )
                    cur_x = max(min_x_start, 0.5 * (W - row_w_mm))
                for ck, pm in r_items:
                    m_p = per_p_m[pm]
                    col_l_ext = col_left_ext_global[ck] if uniform_cols else m_p["left_ext"]
                    col_f_ar = col_frame_ar_global[ck] if uniform_cols else m_p["frame_ar"]
                    col_r_ext = col_right_ext_global[ck] if uniform_cols else m_p["right_ext"]

                    fx_mm = cur_x + col_l_ext * fh_mm
                    fy_mm = row_frame_y[rk]
                    fw_mm = m_p["frame_ar"] * fh_mm

                    obj_w_mm = m_p["page_w_per_fh"] * fh_mm
                    obj_h_mm = m_p["page_h_per_fh"] * fh_mm
                    obj_l_mm = fx_mm - m_p["fx0"] * obj_w_mm
                    obj_t_mm = fy_mm - m_p["fy0"] * obj_h_mm
                    # Strictly clamp within [0, W] x [0, H] if floating-point rounding nudged < 0.1 mm
                    obj_l_mm = max(0.0, min(max(0.0, W - obj_w_mm), obj_l_mm))
                    obj_t_mm = max(0.0, min(max(0.0, H - obj_h_mm), obj_t_mm))

                    obj_lu_m = _quantize_rect_mm_to_lu((obj_l_mm, obj_t_mm, obj_w_mm, obj_h_mm))
                    # Clamp integer LU inside [0, page_w_lu] x [0, page_h_lu]
                    obj_lu_m[0] = max(0, min(page_w_lu - max(1, obj_lu_m[2]), obj_lu_m[0]))
                    obj_lu_m[1] = max(0, min(page_h_lu - max(1, obj_lu_m[3]), obj_lu_m[1]))

                    frame_mm_p = [round(fx_mm, 6), round(fy_mm, 6), round(fw_mm, 6), round(fh_mm, 6)]
                    col_ink_l_mm = round(cur_x, 6)
                    frame_aligned_rects[pm] = {
                        "object_mm": [round(obj_l_mm, 6), round(obj_t_mm, 6), round(obj_w_mm, 6), round(obj_h_mm, 6)],
                        "object_lu": obj_lu_m,
                        "frame_mm": frame_mm_p,
                        "frame_lu": _quantize_rect_mm_to_lu(tuple(frame_mm_p)),
                        "col_ink_left_mm": col_ink_l_mm,
                        "row_top_clear_mm": round(fy_mm - row_top_ext[rk] * fh_mm - tag_head_mm, 6),
                    }
                    cur_x += (col_l_ext + col_f_ar + col_r_ext) * fh_mm + gx

    for idx, (p, (r0, c0, rs, cs, slot_mm, slot_lu)) in enumerate(zip(panels, panel_slots)):
        pid = str(p["panel_id"]).strip()
        sL, sT, sW, sH = slot_lu
        if sW <= 0 or sH <= 0 or sL < 0 or sT < 0 or (sL + sW) > page_w_lu or (sT + sH) > page_h_lu:
            raise ValueError(
                f"ERR_COMPOSE_LAYOUT: Panel '{pid}' quantized slot_lu={slot_lu} out of canvas ({page_w_lu}x{page_h_lu})."
            )

        fm = str(p.get("fit_mode", "contain")).strip().lower()
        al = str(p.get("align", "center")).strip().lower()
        intr = intr_map.get(pid) or p.get("_intrinsic_size")
        fa_rec = frame_aligned_rects.get(pid)
        if fa_rec is not None:
            obj_mm = list(fa_rec["object_mm"])
            obj_lu = list(fa_rec["object_lu"])
            slot_mm = list(obj_mm)
            slot_lu = list(obj_lu)
            dist_ratio = 1.0
            intr_list: Optional[List[float]] = (
                [round(float(intr[0]), 6), round(float(intr[1]), 6)] if intr is not None else None
            )
        elif intr is not None:
            fitted = fit_object_in_slot_mm(
                slot_mm, (float(intr[0]), float(intr[1])), fit_mode=fm, align=al, slot_lu_override=slot_lu
            )
            obj_mm = fitted["object_mm"]
            obj_lu = fitted["object_lu"]
            dist_ratio = float(fitted["distortion_ratio"])
            intr_list = [round(float(intr[0]), 6), round(float(intr[1]), 6)]
            if fm == "fill" and dist_ratio > 1.05:
                advisories.append(
                    f"Panel '{pid}' fit_mode='fill' introduces {(dist_ratio - 1.0) * 100.0:.1f}% aspect-ratio distortion (ratio={dist_ratio:.3f})."
                )
        else:
            if fm not in ("contain", "fill"):
                raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported fit_mode {fm!r} on panel '{pid}'.")
            if al not in ("center", "top_left", "top", "left"):
                raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported align {al!r} on panel '{pid}'.")
            obj_mm = list(slot_mm)
            obj_lu = list(slot_lu)
            dist_ratio = 1.0
            intr_list = None

        # Tag text resolution (strip before duplicate check, closing F5)
        if not tags_enabled:
            tag_txt = ""
        elif "tag" in p and p["tag"] is not None:
            raw_t = str(p["tag"])
            tag_txt = raw_t.strip()
            if raw_t != "" and tag_txt == "":
                raise ValueError(f"ERR_COMPOSE_CONFIG: Panel '{pid}'.tag cannot be whitespace-only; use '' to suppress.")
        elif tags_auto:
            tag_txt = _format_compose_panel_tag(idx, tag_style)
        else:
            tag_txt = ""

        if tag_txt:
            if tag_txt in seen_display_tags:
                raise ValueError(f"ERR_COMPOSE_CONFIG: Duplicate display panel tag {tag_txt!r} on panel '{pid}'.")
            seen_display_tags.add(tag_txt)
            if fa_rec is not None and tag_anchor_mode == "column_left_above_frame":
                tx_mm = round(float(fa_rec["col_ink_left_mm"]) + off_dx, 6)
                ty_mm = round(float(fa_rec["row_top_clear_mm"]) + off_dy, 6)
            elif fa_rec is not None and tag_anchor_mode == "frame_top_left":
                tx_mm = round(float(fa_rec["frame_mm"][0]) + off_dx, 6)
                ty_mm = round(float(fa_rec["row_top_clear_mm"]) + off_dy, 6)
            elif pid in cm_map and tag_anchor_mode in ("frame_top_left", "column_left_above_frame"):
                fx0_t, fy0_t, _fw_t, _fh_t = [float(v) for v in cm_map[pid]["frame_rect_frac"]]
                ink_t = cm_map[pid].get("ink_rect_frac") or [fx0_t, fy0_t, _fw_t, _fh_t]
                base_x_t = (
                    float(obj_mm[0]) + float(ink_t[0]) * float(obj_mm[2])
                    if tag_anchor_mode == "column_left_above_frame"
                    else float(obj_mm[0]) + fx0_t * float(obj_mm[2])
                )
                base_y_t = float(obj_mm[1]) + min(fy0_t, float(ink_t[1])) * float(obj_mm[3]) - (tag_size_pt * 25.4 / 72.0 * 1.05)
                tx_mm = round(base_x_t + off_dx, 6)
                ty_mm = round(base_y_t + off_dy, 6)
            else:
                base_rect = obj_mm if tag_anchor_mode == "object_top_left" else slot_mm
                tx_mm = round(float(base_rect[0]) + off_dx, 6)
                ty_mm = round(float(base_rect[1]) + off_dy, 6)
            tx_lu = max(0, min(page_w_lu - 1, quantize_mm_to_lu(tx_mm)))
            ty_lu = max(0, min(page_h_lu - 1, quantize_mm_to_lu(ty_mm)))
            tag_anchor_mm: Optional[List[float]] = [tx_mm, ty_mm]
            tag_anchor_lu: Optional[List[int]] = [tx_lu, ty_lu]
        else:
            tag_anchor_mm = None
            tag_anchor_lu = None

        entry: Dict[str, Any] = {
            "panel_id": pid,
            "kind": str(p.get("kind") or ""),
            "row": r0,
            "col": c0,
            "row_span": rs,
            "col_span": cs,
            "slot_mm": slot_mm,
            "slot_lu": slot_lu,
            "object_mm": obj_mm,
            "object_lu": obj_lu,
            "frame_mm": list(fa_rec["frame_mm"]) if fa_rec is not None else None,
            "frame_lu": list(fa_rec["frame_lu"]) if fa_rec is not None else None,
            "intrinsic_size": intr_list,
            "fit_mode": fm,
            "align": al,
            "distortion_ratio": dist_ratio,
            "tag": tag_txt,
            "tag_font": tag_font,
            "tag_bold": tags_bold,
            "tag_size_pt": tag_size_pt,
            "tag_color": tag_color,
            "tag_anchor_mm": tag_anchor_mm,
            "tag_anchor_lu": tag_anchor_lu,
        }
        placements.append(entry)
        placements_by_id[pid] = entry

    # Post-quantization pairwise overlap guard in integer LU space (touching edges allowed!).
    # When `align_mode == 'plot_frame'` (and `allow_margin_overlap` is True), adjacent outer GraphPage
    # paper margins are allowed to overlap while plot frames remain strictly non-overlapping; record
    # those pairs explicitly into `overlap_pairs_norm` so downstream LayoutPage audits recognize them.
    for i in range(len(placements)):
        pi = placements[i]
        l1, t1, w1, h1 = pi["slot_lu"]
        for j in range(i + 1, len(placements)):
            pj = placements[j]
            pair_key = (min(pi["panel_id"].lower(), pj["panel_id"].lower()), max(pi["panel_id"].lower(), pj["panel_id"].lower()))
            if pair_key in allowed_overlap_set:
                continue
            l2, t2, w2, h2 = pj["slot_lu"]
            if l1 < (l2 + w2) and l2 < (l1 + w1) and t1 < (t2 + h2) and t2 < (t1 + h1):
                if allow_margin_overlap and pi.get("frame_lu") and pj.get("frame_lu"):
                    fl1, ft1, fw1, fh1 = pi["frame_lu"]
                    fl2, ft2, fw2, fh2 = pj["frame_lu"]
                    frames_overlap = fl1 < (fl2 + fw2) and fl2 < (fl1 + fw1) and ft1 < (ft2 + fh2) and ft2 < (ft1 + fh1)
                    if not frames_overlap:
                        allowed_overlap_set.add(pair_key)
                        pair_disp = [pi["panel_id"], pj["panel_id"]]
                        overlap_pairs_norm.append(pair_disp)
                        margin_overlap_pairs.append(pair_disp)
                        continue
                raise ValueError(
                    f"ERR_COMPOSE_LAYOUT: Panels '{pi['panel_id']}' ({pi['slot_lu']}) and "
                    f"'{pj['panel_id']}' ({pj['slot_lu']}) overlap in quantized layout space."
                )

    return {
        "schema_version": 1,
        "layout_type": l_type,
        "align_mode": align_mode,
        "allow_margin_overlap": allow_margin_overlap,
        "canvas_mm": {
            "width_mm": round(W, 6),
            "height_mm": round(H, 6),
            "margin_mm": {"left": round(ml, 6), "right": round(mr, 6), "top": round(mt, 6), "bottom": round(mb, 6)},
            "gap_mm": {"x": round(gx, 6), "y": round(gy, 6)},
        },
        "canvas_lu": {"width_lu": page_w_lu, "height_lu": page_h_lu},
        "panel_tags": {
            "enabled": tags_enabled,
            "auto": tags_auto,
            "style": tag_style,
            "font": tag_font,
            "bold": tags_bold,
            "size_pt": tag_size_pt,
            "color": tag_color,
            "anchor": tag_anchor_mode,
            "offset_mm": [off_dx, off_dy],
        },
        "overlap_pairs": overlap_pairs_norm,
        "margin_overlap_pairs": margin_overlap_pairs,
        "advisories": advisories,
        "placements": placements,
        "placements_by_id": placements_by_id,
    }


ISO_4_3_STEPS: Tuple[float, ...] = (
    0.05,
    0.1,
    0.2,
    0.25,
    0.3,
    0.5,
    1.0,
    2.0,
    2.5,
    3.0,
    5.0,
    10.0,
    15.0,
    20.0,
    25.0,
    30.0,
    50.0,
    75.0,
    100.0,
    150.0,
    200.0,
    250.0,
    300.0,
    500.0,
    750.0,
    1000.0,
    1500.0,
    2000.0,
    2500.0,
    3000.0,
    5000.0,
    10000.0,
)


def pick_iso_4_3_step(req_x_span: float, req_y_span: float) -> float:
    """Pick a clean shared `step` so `(4 * step) >= req_x_span` and `(3 * step) >= req_y_span`."""
    need = max(float(req_x_span) / 4.0, float(req_y_span) / 3.0, 1e-6)
    for st in ISO_4_3_STEPS:
        if st + 1e-9 >= need:
            return float(st)
    return float(math.ceil(need / 5000.0) * 5000.0)


def compute_isometric_4_3_bounds(
    xs: Sequence[float],
    ys: Sequence[float],
) -> Tuple[Tuple[float, float], Tuple[float, float], float]:
    """
    Compute physical 1:1 Ohm/inch bounds `(x_bounds, y_bounds, step)` inside a `4:3` (`6.40 x 4.80 in`) frame
    so `X_span : Y_span == 4 : 3` (`x_max = 4 * step`, `y_max = 3 * step` when `min >= 0`).
    """
    if not xs or not ys:
        return (0.0, 4.0), (0.0, 3.0), 1.0
    min_x, max_x = float(min(xs)), float(max(xs))
    min_y, max_y = float(min(ys)), float(max(ys))

    if min_x >= 0.0 and min_y >= 0.0:
        if max_y > 2.2 * max(max_x, 1.0):
            # Blocking-electrode low-frequency capacitive spike: frame the semicircle + Warburg transition cleanly
            cap_y = min(max_y * 1.08, max(900.0, max_x * 1.45))
            vis_xs = [float(xv) for xv, yv in zip(xs, ys) if float(yv) <= cap_y * 1.05]
            req_x = max(max(vis_xs) if vis_xs else max_x, max_x * 0.85) * 1.08
            req_y = cap_y
        else:
            req_x = max(max_x * 1.08, 1e-6)
            req_y = max(max_y * 1.08, 1e-6)
        step = pick_iso_4_3_step(req_x, req_y)
        return (0.0, round(4.0 * step, 6)), (0.0, round(3.0 * step, 6)), step

    sp_x = max((max_x - min_x) * 1.12, 1e-6)
    sp_y = max((max_y - min_y) * 1.12, 1e-6)
    step = pick_iso_4_3_step(sp_x, sp_y)
    x0 = 0.0 if min_x >= 0.0 else math.floor(min_x / step) * step
    y0 = 0.0 if min_y >= 0.0 else math.floor(min_y / step) * step
    while (x0 + 4.0 * step < max_x * 1.04) or (y0 + 3.0 * step < max_y * 1.04):
        step = pick_iso_4_3_step(4.0 * step * 1.05, 3.0 * step * 1.05)
        x0 = 0.0 if min_x >= 0.0 else math.floor(min_x / step) * step
        y0 = 0.0 if min_y >= 0.0 else math.floor(min_y / step) * step
    return (round(x0, 6), round(x0 + 4.0 * step, 6)), (round(y0, 6), round(y0 + 3.0 * step, 6)), step


# ---------------------------------------------------------------------------
# 4. Shared Pure Typography & Native Legend Row-Packing Metrics
# ---------------------------------------------------------------------------


def estimate_origin_rich_text_em(
    text: str,
    *,
    upper_em: float = 0.64,
    lower_em: float = 0.50,
) -> float:
    """Estimate visual character width in `em` after stripping Origin rich-text escape wrappers."""
    vis = ot.strip_origin_rich_text(str(text or "")).strip()
    return sum(
        0.30
        if ch in " .,'|!"
        else (
            0.36
            if ch in "iltf()-/"
            else (upper_em if (ch.isupper() or ch.isdigit() or ch in "%+*=#") else lower_em)
        )
        for ch in vis
    )


def compute_legend_swatch_metrics_pct(
    fontsize_pt: float,
    *,
    pw_in: float,
    ph_in: float,
    units_per_in: float,
    w_pct: float,
    h_pct: float,
    has_box_swatch: bool = False,
    is_slide_scale: bool = False,
) -> Dict[str, float]:
    """Compute pure page-% swatch width, label gap, and vertical row step for an Origin native Legend."""
    fs = float(fontsize_pt)
    unit_to_pct_w = 100.0 / (float(pw_in) * float(units_per_in))
    cap_to_pct_h = 100.0 / (float(ph_in) * 78.0)
    sw_w = max(6.2 if w_pct >= 40.0 else 3.8, 2.55 * fs * unit_to_pct_w)
    txt_gap = 0.65 if w_pct < 40.0 else 0.90
    step_mult = 1.84 if has_box_swatch else 1.48
    base_step_floor = (3.0 if h_pct < 45.0 else 4.2) if is_slide_scale else (2.1 if h_pct < 45.0 else 2.9)
    row_step = max(base_step_floor, fs * step_mult * cap_to_pct_h)
    return {
        "unit_to_pct_w": unit_to_pct_w,
        "cap_to_pct_h": cap_to_pct_h,
        "sw_w": sw_w,
        "txt_gap": txt_gap,
        "step_mult": step_mult,
        "row_step": row_step,
    }


def pack_horizontal_legend_rows(
    rich_entries: Sequence[Tuple[str, str]],
    *,
    fs_pt: float,
    sw_w_pct: float,
    txt_gap_pct: float,
    inter_gap_pct: float,
    max_row_span_pct: float,
    unit_to_pct_w: float,
    txt_w_floor_pct: float = 2.0,
    ncols: Optional[int] = None,
    balanced: bool = True,
) -> Tuple[List[str], float]:
    """
    Pack `(plot_token, formatted_rich_label)` entries into horizontal `\\l(tok) label` rows
    bounded by `max_row_span_pct`. Supports explicit `ncols` and automatic balanced multi-row
    splitting (e.g., 4 entries -> 2x2 instead of 3+1 orphan row when multi-row is required).
    Returns `(packed_row_strings, max_packed_row_width_pct)`.
    """
    entries_list = list(rich_entries)
    if not entries_list:
        return [], 0.0

    item_widths: List[float] = []
    item_tokens: List[str] = []
    for p_tok, rl in entries_list:
        em_sum = estimate_origin_rich_text_em(rl)
        iw = sw_w_pct + txt_gap_pct + max(txt_w_floor_pct, (em_sum + 0.15) * fs_pt * unit_to_pct_w) + inter_gap_pct
        item_widths.append(iw)
        item_tokens.append(f"\\l({p_tok}) {rl}")

    def _chunk_by_ncols(k: int) -> Tuple[List[str], float]:
        r_strs: List[str] = []
        r_max_w = 0.0
        for i0 in range(0, len(item_tokens), k):
            sl_tok = item_tokens[i0 : i0 + k]
            sl_w = sum(item_widths[i0 : i0 + k]) - inter_gap_pct
            r_strs.append("     ".join(sl_tok))
            r_max_w = max(r_max_w, max(0.0, sl_w))
        return r_strs, r_max_w

    if ncols is not None and int(ncols) >= 1:
        return _chunk_by_ncols(int(ncols))

    rows_str: List[str] = []
    row_counts: List[int] = []
    cur_tokens: List[str] = []
    cur_w_acc = 0.0
    max_row_w = 0.0
    for tok_s, iw in zip(item_tokens, item_widths):
        eff_w = iw - inter_gap_pct
        if cur_tokens and (cur_w_acc + eff_w > max_row_span_pct):
            max_row_w = max(max_row_w, max(0.0, cur_w_acc - inter_gap_pct))
            rows_str.append("     ".join(cur_tokens))
            row_counts.append(len(cur_tokens))
            cur_tokens = [tok_s]
            cur_w_acc = iw
        else:
            cur_tokens.append(tok_s)
            cur_w_acc += iw
    if cur_tokens:
        max_row_w = max(max_row_w, max(0.0, cur_w_acc - inter_gap_pct))
        rows_str.append("     ".join(cur_tokens))
        row_counts.append(len(cur_tokens))

    # Re-balance multi-row layouts that leave an orphan trailing row (e.g. 3+1 -> 2+2, 4+1 -> 3+2)
    if balanced and len(row_counts) >= 2 and (max(row_counts) - min(row_counts)) >= 2:
        n_rows_cur = len(row_counts)
        bal_cols = int(math.ceil(len(item_tokens) / float(n_rows_cur)))
        if 1 <= bal_cols < max(row_counts):
            bal_rows, bal_max_w = _chunk_by_ncols(bal_cols)
            if len(bal_rows) == n_rows_cur and bal_max_w <= max_row_span_pct * 1.02:
                return bal_rows, bal_max_w

    return rows_str, max_row_w


def split_horizontal_legend_swatch_segments(
    line_str: str,
    *,
    phys_fs_pt: float,
    w_pct: float,
    unit_to_pct_w: float,
    inter_gap_pct: float = 2.7,
    has_box_swatch: bool = False,
) -> Tuple[List[str], List[float], float]:
    """
    Split a multi-swatch horizontal legend row (`\\l(1.1) A   \\l(1.2) B`) into individual swatch
    items and their page-% advance widths for zero-overline COM export shielding.
    """
    sw_parts = [sp.strip() for sp in re.split(r"(?=\\l\(\d+(?:\.\d+)?\))", str(line_str or "")) if sp.strip()]
    if len(sw_parts) < 2:
        return sw_parts, [], 0.0
    gap_eff = max(float(inter_gap_pct), 3.2) if has_box_swatch else float(inter_gap_pct)
    sw_sym_w = max(6.2 if w_pct >= 40.0 else 3.8, (3.10 if has_box_swatch else 2.55) * phys_fs_pt * unit_to_pct_w)
    seg_widths: List[float] = []
    for sp_s in sw_parts:
        em_s = estimate_origin_rich_text_em(sp_s)
        seg_widths.append(sw_sym_w + 0.65 + max(2.0, (em_s + 0.15) * phys_fs_pt * unit_to_pct_w) + gap_eff)
    tot_row_w = sum(seg_widths) - gap_eff
    return sw_parts, seg_widths, tot_row_w


def align_horizontal_legend_grid(
    row_splits: Sequence[Tuple[List[str], List[float], float]],
    *,
    inter_gap_pct: float = 2.7,
) -> List[Tuple[List[str], List[float], float]]:
    """
    Align multi-row horizontal legend swatch segments onto a strict vertical column grid
    by taking the maximum advance width per column across all multi-item rows.
    """
    multi_rows = [r for r in row_splits if len(r[0]) >= 2]
    if len(multi_rows) < 2:
        return list(row_splits)
    max_cols = max(len(r[0]) for r in multi_rows)
    if max_cols < 2:
        return list(row_splits)
    col_ws = [0.0] * max_cols
    for _parts, seg_ws, _tot in multi_rows:
        for ci, cw in enumerate(seg_ws):
            if cw > col_ws[ci]:
                col_ws[ci] = cw
    grid_tot_w = max(0.0, sum(col_ws) - float(inter_gap_pct))
    out: List[Tuple[List[str], List[float], float]] = []
    for parts, seg_ws, tot in row_splits:
        if len(parts) >= 2:
            out.append((parts, [col_ws[ci] for ci in range(len(parts))], grid_tot_w))
        else:
            out.append((parts, seg_ws, tot))
    return out


def estimate_legend_block_pct(
    labels: Sequence[str],
    fontsize_pt: float,
    *,
    pw_in: float = 8.0,
    ph_in: float = 6.0,
    units_per_in: float = 72.0,
    w_pct: float = 76.0,
    h_pct: float = 74.0,
    horizontal: bool = False,
    has_box_swatch: bool = False,
    is_slide_scale: bool = False,
) -> Dict[str, float]:
    """
    Estimate physical page-% width/height, layer-fraction `(box_w_frac, box_h_frac)`, and row count
    for an Origin native `Legend` block across vertical corner and horizontal `interior_top` layouts.
    """
    clean_labels = [str(lbl) for lbl in (labels or ()) if str(lbl or "").strip()]
    if not clean_labels:
        return {
            "width_pct": 0.0,
            "height_pct": 0.0,
            "box_w_frac": 0.0,
            "box_h_frac": 0.0,
            "n_rows": 0,
        }
    fs = max(4.0, float(fontsize_pt))
    eff_w = max(1.0, float(w_pct))
    eff_h = max(1.0, float(h_pct))
    m = compute_legend_swatch_metrics_pct(
        fs,
        pw_in=max(1.0, float(pw_in)),
        ph_in=max(1.0, float(ph_in)),
        units_per_in=max(36.0, float(units_per_in)),
        w_pct=eff_w,
        h_pct=eff_h,
        has_box_swatch=bool(has_box_swatch),
        is_slide_scale=bool(is_slide_scale),
    )
    sw_w = m["sw_w"]
    txt_gap = m["txt_gap"]
    row_step = m["row_step"]
    unit_to_pct_w = m["unit_to_pct_w"]

    if horizontal:
        n_e = len(clean_labels)
        inter_gap = 1.6 if eff_w < 40.0 else (1.9 if n_e >= 5 else 2.7)
        txt_w_floor = 3.0 if is_slide_scale else 2.0
        max_row_span = max(12.0, eff_w - 3.2)
        rich_entries = [(f"1.{idx}", lbl) for idx, lbl in enumerate(clean_labels, start=1)]
        packed_rows, max_packed_w = pack_horizontal_legend_rows(
            rich_entries,
            fs_pt=fs,
            sw_w_pct=sw_w,
            txt_gap_pct=txt_gap,
            inter_gap_pct=inter_gap,
            max_row_span_pct=max_row_span,
            unit_to_pct_w=unit_to_pct_w,
            txt_w_floor_pct=txt_w_floor,
        )
        n_rows = max(1, len(packed_rows))
        width_pct = float(max_packed_w)
        height_pct = float(n_rows * row_step + 0.6)
    else:
        max_em_v = 2.2
        for lbl in clean_labels:
            max_em_v = max(max_em_v, estimate_origin_rich_text_em(lbl, upper_em=0.65, lower_em=0.51))
        pad_blk = 1.2 if eff_w < 40.0 else 1.8
        width_pct = float(sw_w + txt_gap + (max_em_v + 0.20) * fs * unit_to_pct_w + pad_blk)
        n_rows = len(clean_labels)
        height_pct = float(n_rows * row_step + 0.8)

    box_w_frac = min(0.95, max(0.08, width_pct / eff_w))
    box_h_frac = min(0.92, max(0.06, height_pct / eff_h))
    return {
        "width_pct": round(width_pct, 4),
        "height_pct": round(height_pct, 4),
        "box_w_frac": round(box_w_frac, 4),
        "box_h_frac": round(box_h_frac, 4),
        "n_rows": n_rows,
    }


AXIS_SPAN_EPS = 1e-30
AXIS_REL_SPAN_EPS = 1e-14


def has_valid_axis_span(
    axis_from: Optional[float],
    axis_to: Optional[float],
    *,
    is_log: bool = False,
) -> bool:
    """
    Canonical SSOT predicate for finite, non-degenerate, LabTalk-representable 1D axis span
    across write, export shield, and OPJU audit (requiring both `> 1e-30` absolute span and
    `> 1e-14 * max(|from|, |to|)` relative ULP span so non-zero offset midpoints never round onto endpoints).
    """
    if (
        axis_from is None
        or axis_to is None
        or isinstance(axis_from, bool)
        or isinstance(axis_to, bool)
        or not math.isfinite(float(axis_from))
        or not math.isfinite(float(axis_to))
    ):
        return False
    a, b = float(axis_from), float(axis_to)
    if is_log:
        if a <= 0.0 or b <= 0.0:
            return False
        la, lb = math.log10(a), math.log10(b)
        return abs(lb - la) > max(1e-14, AXIS_REL_SPAN_EPS * max(abs(la), abs(lb)))
    span = abs(b - a)
    scale_mag = max(abs(a), abs(b))
    return span > AXIS_SPAN_EPS and span > (AXIS_REL_SPAN_EPS * scale_mag)


def frac_to_axis_data(
    frac: float,
    axis_from: float,
    axis_to: float,
    invert: bool = False,
    is_log: bool = False,
) -> float:
    """
    Canonical 1D scale bijection (`FrameFrac [0..1] -> DataCoord`) across linear, inverted,
    and `log10` axes. Accepts either signed `(layer.x.from, layer.x.to)` directly or sorted
    `(lo, hi)` with `invert=True`.
    """
    a, b = (
        (float(axis_to), float(axis_from))
        if (invert and float(axis_from) < float(axis_to))
        else (float(axis_from), float(axis_to))
    )
    if not has_valid_axis_span(a, b, is_log=is_log):
        return a
    f = float(frac)
    if is_log:
        la, lb = math.log10(a), math.log10(b)
        return 10.0 ** (la + f * (lb - la))
    return a + f * (b - a)


def axis_data_to_frac(
    val: float,
    axis_from: float,
    axis_to: float,
    invert: bool = False,
    is_log: bool = False,
) -> float:
    """
    Exact inverse of `frac_to_axis_data` (`DataCoord -> FrameFrac [0..1]`), preserving precision
    across micro-ranges (e.g. BJH `0..0.018`, nano/atto-current `0..1e-12` / `0..1e-18`),
    narrow spans (EPR `3410..3610`), inverted spectroscopy axes (XPS `1300..0`), and `log10` axes.
    """
    a, b = (
        (float(axis_to), float(axis_from))
        if (invert and float(axis_from) < float(axis_to))
        else (float(axis_from), float(axis_to))
    )
    if not has_valid_axis_span(a, b, is_log=is_log):
        return 0.5
    v = float(val)
    if is_log:
        if v <= 0.0:
            return 0.5
        la, lb, lv = math.log10(a), math.log10(b), math.log10(v)
        return (lv - la) / (lb - la)
    return (v - a) / (b - a)


def _scale_safe_positive_span(raw_span: float, *ref_vals: float) -> float:
    """Return `raw_span` when strictly positive (preserving sub-micro/sub-nano scales), falling back only on degenerate 0-span."""
    sp = float(raw_span)
    if math.isfinite(sp) and sp > 0.0:
        return sp
    mag = max((abs(float(v)) for v in ref_vals if v is not None and math.isfinite(float(v))), default=0.0)
    return (mag * 0.1) if mag > 0.0 else 1.0


def expand_visual_top_headroom_bounds(
    lo: float,
    hi: float,
    *,
    data_min: Optional[float] = None,
    data_max: Optional[float] = None,
    headroom_frac: float = 0.0,
    invert: bool = False,
    is_log: bool = False,
) -> Tuple[float, float]:
    """
    Single-source visual-top headroom expansion for linear Y axes (shared by Origin native renderer
    and offline preview).

    Supports BOTH conventions cleanly without sign drift:
    - Data-ordered bounds `(lo <= hi)` with `invert=False` -> expands `hi` upward (`hi + frac * span`).
    - Data-ordered bounds `(lo <= hi)` with `invert=True` -> visual top is `lo`; expands `lo` downward (`lo - frac * span`).
    - Already-inverted axis limits `(lo > hi)` (e.g., Matplotlib inverted `ylim`) -> visual top is `hi`; expands `hi` downward (`hi - frac * span`).
    """
    a = float(lo)
    b = float(hi)
    frac = float(headroom_frac or 0.0)
    if is_log or frac <= 0.0 or not (math.isfinite(a) and math.isfinite(b) and math.isfinite(frac)):
        return a, b

    if a > b:
        # Already inverted limits: `a` = visual bottom, `b` = visual top (smaller value)
        anchor_top = b if data_min is None else min(float(data_min), a)
        span = _scale_safe_positive_span(max(a - anchor_top, a - b), a, b, anchor_top)
        req_top = anchor_top - frac * span
        return a, min(b, req_top)

    if invert:
        # Data-ordered bounds on an inverted Y axis: `a` = visual top (smaller value), `b` = visual bottom
        anchor_top = a if data_min is None else min(float(data_min), b)
        span = _scale_safe_positive_span(max(b - anchor_top, b - a), a, b, anchor_top)
        req_top = anchor_top - frac * span
        return min(a, req_top), b

    # Normal ascending Y axis: `a` = visual bottom, `b` = visual top (larger value)
    anchor_top = b if data_max is None else max(float(data_max), a)
    span = _scale_safe_positive_span(max(anchor_top - a, b - a), a, b, anchor_top)
    req_top = anchor_top + frac * span
    return a, max(b, req_top)


def align_dual_y_zero_bounds(
    bounds1: Tuple[float, float],
    bounds2: Tuple[float, float],
) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    """
    Single-source joint solver aligning `0.0` at the exact same relative axis fraction
    `-lo / (hi - lo)` across two linear dual-Y bounds without clipping data or headroom.

    Inputs may be ascending or descending; returns ascending `(lo1, hi1), (lo2, hi2)` pairs
    satisfying `lo1 <= 0 <= hi1`, `lo2 <= 0 <= hi2`, and `-lo1 / (hi1 - lo1) == -lo2 / (hi2 - lo2)`.
    """
    lo1, hi1 = min(float(bounds1[0]), float(bounds1[1])), max(float(bounds1[0]), float(bounds1[1]))
    lo2, hi2 = min(float(bounds2[0]), float(bounds2[1])), max(float(bounds2[0]), float(bounds2[1]))
    if not (math.isfinite(lo1) and math.isfinite(hi1) and math.isfinite(lo2) and math.isfinite(hi2)):
        return (lo1, hi1), (lo2, hi2)
    if hi1 <= lo1 or hi2 <= lo2:
        return (lo1, hi1), (lo2, hi2)

    if lo1 > 0.0:
        lo1 = 0.0
    elif hi1 < 0.0:
        hi1 = 0.0
    if lo2 > 0.0:
        lo2 = 0.0
    elif hi2 < 0.0:
        hi2 = 0.0

    if hi1 > 0.0 and hi2 > 0.0:
        r_star = max((-lo1) / hi1, (-lo2) / hi2)
        lo1 = min(lo1, -r_star * hi1)
        lo2 = min(lo2, -r_star * hi2)
    elif hi1 == 0.0 and hi2 == 0.0:
        pass
    elif hi1 == 0.0 and hi2 > 0.0:
        r2 = (-lo2) / hi2
        if r2 > 0.0:
            hi1 = (-lo1) / r2
        else:
            hi1 = -lo1
            lo2 = -hi2
    elif hi2 == 0.0 and hi1 > 0.0:
        r1 = (-lo1) / hi1
        if r1 > 0.0:
            hi2 = (-lo2) / r1
        else:
            hi2 = -lo2
            lo1 = -hi1

    return (float(lo1), float(hi1)), (float(lo2), float(hi2))


def axis_limits_match(
    lim_a: Tuple[float, float],
    lim_b: Tuple[float, float],
    *,
    scale: str = "linear",
) -> bool:
    """
    Scale- and span-aware equality for shared-axis limits and rendered axis readback audits.
    - `log10`: compares in decade space (`<= 1e-5` decades), rejecting `[1, 1e6]` vs `[1e-6, 1e6]`.
    - `linear`: strictly bounded by `1e-6 * span` (never inflated by large offsets like `1e12`
      and never floored at `1e-9` so sub-nano ranges like `[-8e-10, 1.8e-9]` remain exact).
    """
    lo_a, hi_a = min(float(lim_a[0]), float(lim_a[1])), max(float(lim_a[0]), float(lim_a[1]))
    lo_b, hi_b = min(float(lim_b[0]), float(lim_b[1])), max(float(lim_b[0]), float(lim_b[1]))
    if not (math.isfinite(lo_a) and math.isfinite(hi_a) and math.isfinite(lo_b) and math.isfinite(hi_b)):
        return False
    if str(scale or "linear").strip().lower() == "log10":
        if lo_a <= 0.0 or hi_a <= 0.0 or lo_b <= 0.0 or hi_b <= 0.0:
            return False
        return (
            abs(math.log10(lo_a) - math.log10(lo_b)) <= 1e-5
            and abs(math.log10(hi_a) - math.log10(hi_b)) <= 1e-5
        )
    span = max(hi_a - lo_a, hi_b - lo_b)
    tol = 1e-6 * span
    return abs(lo_a - lo_b) <= tol and abs(hi_a - hi_b) <= tol


def compute_quantitative_y_nice_bounds(
    panel: Any,
    y_axis_filter: str,
    y_lo: float,
    y_hi: float,
    *,
    invert: bool = False,
    reserve_top_legend_space: bool = False,
) -> Tuple[float, float]:
    """
    Single-source quantitative Y-axis nice bounds shared by `solve_figure_layout_inches` and
    `origin_renderer._infer_panel_xy_bounds` so below-labels, negative bars, error bars, and
    above-labels produce identical limits in LayoutPlan and native rendering.
    """
    ax_layers = [ly for ly in (getattr(panel, "layers", None) or []) if ly.y_axis == y_axis_filter]
    if any(ly.mark == "bar_stacked_100pct" for ly in ax_layers):
        ry_100 = ot.compute_nice_axis_range(
            0.0,
            100.0,
            is_100pct_stacked=True,
            top_legend_headroom=bool(reserve_top_legend_space and not invert),
        )
        return float(ry_100["from"]), float(ry_100["to"])

    if any(ly.mark == "km_step" for ly in ax_layers):
        return (0.0, 105.0 if float(y_hi) > 1.5 else 1.05)
    if any(ly.mark in ("stat_distribution", "stat_box_jitter", "violin_box") for ly in ax_layers):
        lo_s, hi_s = float(y_lo), float(y_hi)
        if hi_s <= lo_s:
            hi_s = lo_s + _scale_safe_positive_span(0.0, lo_s)
        ry_st = ot.compute_nice_axis_range(
            lo_s - 0.04 * (hi_s - lo_s),
            hi_s,
            axis_kind="quantitative",
            zero_anchor=False,
            zero_breath_frac=0.0,
            top_legend_headroom=bool(reserve_top_legend_space and not invert),
        )
        return float(ry_st["from"]), float(ry_st["to"])

    lo_v, hi_v = float(y_lo), float(y_hi)
    if hi_v <= lo_v:
        hi_v = lo_v + _scale_safe_positive_span(0.0, lo_v)
    span = hi_v - lo_v

    has_bar_mark = any("bar" in ly.mark for ly in ax_layers)
    has_yerr_nonbar = (not has_bar_mark) and any(
        any(s.y_err is not None and any(abs(float(e)) > 0.0 for e in s.y_err) for s in ly.series)
        for ly in ax_layers
    )
    has_lbl = any(
        (
            ly.show_value_labels
            or ly.label_placement is not None
            or any(s.show_value_labels or s.label_placement is not None for s in ly.series)
        )
        for ly in ax_layers
    )
    has_below_lbl = any(
        (
            (s.show_value_labels or ly.show_value_labels or s.label_placement is not None or ly.label_placement is not None)
            and str(s.label_placement or ly.label_placement or "").strip().lower() == "below"
        )
        for ly in ax_layers
        for s in ly.series
    )
    has_above_lbl = any(
        (
            (s.show_value_labels or ly.show_value_labels or s.label_placement is not None or ly.label_placement is not None)
            and str(s.label_placement or ly.label_placement or "above").strip().lower() in ("above", "outside_top", "auto")
        )
        for ly in ax_layers
        for s in ly.series
    )
    align_zero_p = bool(getattr(panel, "align_zero", False))
    zero_anchor_y = bool(align_zero_p or ((lo_v >= 0.0 or hi_v <= 0.0) and has_bar_mark))
    touches_zero = (not has_bar_mark) and (not align_zero_p) and (lo_v >= 0.0) and (lo_v <= 0.05 * span)
    y_lo_eff = lo_v
    y_hi_eff = hi_v
    zero_anchor_below = False
    if has_bar_mark and lo_v < 0.0:
        bar_full_sp = _scale_safe_positive_span(max(0.0, hi_v) - lo_v, hi_v, lo_v)
        y_lo_eff = lo_v - (0.24 if has_lbl else 0.10) * bar_full_sp
        y_hi_eff = max(0.0, hi_v)
    elif has_below_lbl and not has_bar_mark:
        y_lo_pad_b = lo_v - 0.12 * span
        if lo_v >= 0.08 * span:
            y_lo_eff = max(0.0, y_lo_pad_b)
            zero_anchor_below = (y_lo_eff == 0.0)
        else:
            y_lo_eff = y_lo_pad_b
        touches_zero = False
    elif has_yerr_nonbar and not zero_anchor_y and not touches_zero:
        y_lo_pad = lo_v - 0.06 * span
        y_lo_eff = max(0.0, y_lo_pad) if lo_v > 0.0 else y_lo_pad
    if has_above_lbl and not has_bar_mark and not reserve_top_legend_space:
        y_hi_eff = max(y_hi_eff, hi_v + 0.075 * span)
    ry = ot.compute_nice_axis_range(
        y_lo_eff,
        y_hi_eff,
        axis_kind="quantitative",
        zero_anchor=bool(((zero_anchor_y or touches_zero) and not has_below_lbl) or zero_anchor_below),
        zero_breath_frac=(0.05 if touches_zero else 0.0),
        top_legend_headroom=bool((not invert) and (reserve_top_legend_space or (has_bar_mark and has_lbl and hi_v > 0.0))),
    )
    return float(ry["from"]), float(ry["to"])


def align_shared_y1_with_y2_zero_bounds(
    y1_bounds: Tuple[float, float],
    y2_bounds_list: Sequence[Tuple[float, float]],
) -> Tuple[Tuple[float, float], List[Tuple[float, float]]]:
    """
    Jointly align a shared linear `y1` axis against one or more paired `y2` axes so every panel
    in a shared-Y group keeps identical `y1` limits AND matches `-lo / (hi - lo)` with its own `y2`.
    """
    y1_cur = (min(float(y1_bounds[0]), float(y1_bounds[1])), max(float(y1_bounds[0]), float(y1_bounds[1])))
    y2_cur = [
        (min(float(b[0]), float(b[1])), max(float(b[0]), float(b[1])))
        for b in y2_bounds_list
    ]
    for idx in range(len(y2_cur)):
        y1_cur, y2_cur[idx] = align_dual_y_zero_bounds(y1_cur, y2_cur[idx])
    for idx in range(len(y2_cur)):
        y1_cur, y2_cur[idx] = align_dual_y_zero_bounds(y1_cur, y2_cur[idx])
    return y1_cur, y2_cur


def compute_colorbar_title_x_pct(
    spec_x_pct: float,
    bar_w_pct: float,
    *,
    max_cb_chars: int,
    cbar_tick_fs: float,
    cbar_title_fs: float,
    page_w_in: float,
    upi: float = 72.0,
    n_lines: int = 1,
    max_right_pct: float = 98.5,
) -> float:
    """
    Compute the physical page-% X center for a rotated 90° `CBarTitle` beside `SPECTRUM1`,
    scaled from actual tick/title point sizes and page width so both 10.4 in single-panel
    presentations and compact multi-panel journal layouts clear ticks without encroaching
    on adjacent columns.
    """
    unit_to_pct_w = 100.0 / max(1.0, float(page_w_in) * max(1.0, float(upi)))
    tk_pt = max(1.0, float(cbar_tick_fs))
    tit_pt = max(1.0, float(cbar_title_fs))
    n_ch = max(1, int(max_cb_chars))
    lines_i = max(1, int(n_lines))
    tick_gap_pct = 0.55 * tk_pt * unit_to_pct_w
    tick_text_pct = n_ch * 0.56 * tk_pt * unit_to_pct_w
    title_gap_and_half_pct = (0.85 + 0.65 * lines_i) * tit_pt * unit_to_pct_w
    raw_x = float(spec_x_pct) + float(bar_w_pct) + tick_gap_pct + tick_text_pct + title_gap_and_half_pct
    right_cap = float(max_right_pct) - (0.68 * lines_i) * tit_pt * unit_to_pct_w
    return float(min(right_cap, raw_x))
