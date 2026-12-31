"""
chart_grammar.py - Declarative Scientific Chart Grammar & Mode Compiler for SciOrigin.

Pure-Python module (zero matplotlib dependency, zero Origin COM session startup).
Compiles declarative `task_config.json` dictionaries (and optional pre-loaded tables)
into validated `FigureSpec -> PanelSpec -> LayerSpec / AxisSpec / InsetSpec / GuideSpec`
trees ready for OriginPro native `.opju` builders and Source-Data Excel exporters.
"""
from __future__ import annotations

import copy
import importlib
import math
import numbers
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import origin_theme as ot
from layout_solver import (
    AxisPlan,
    ISO_4_3_STEPS,
    LayoutPlan,
    LayoutSpec,
    MM_PER_INCH,
    PanelPlacement,
    _LAYOUT_SPEC_ALLOWED_KEYS,
    _MIN_LAYOUT_TRACK_IN,
    _alpha_tag_for_index,
    _apply_layout_to_figure_spec,
    _check_finite_number,
    _check_strict_int,
    _format_compose_panel_tag,
    _normalize_gap_mm,
    _normalize_inner_label_mode,
    _normalize_positive_ratios,
    _normalize_share_axis_mode,
    align_dual_y_zero_bounds,
    align_shared_y1_with_y2_zero_bounds,
    axis_limits_match,
    expand_visual_top_headroom_bounds,
    _quantize_rect_mm_to_lu,
    _to_jsonable,
    axis_data_to_frac,
    compose_axis_title_unit,
    compute_isometric_4_3_bounds,
    compute_panel_data_bounds,
    fit_object_in_slot_mm,
    frac_to_axis_data,
    pick_iso_4_3_step,
    quantize_mm_to_lu,
    solve_compose_layout_mm,
    solve_figure_layout_inches,
)


def _lazy_import_sibling(mod_name: str) -> Any:
    """Lazily import a sibling module in `scripts/` while keeping top-level imports zero-discipline."""
    sc_dir = str(SCRIPT_DIR)
    if sc_dir not in sys.path:
        sys.path.insert(0, sc_dir)
    return importlib.import_module(mod_name)

SUPPORTED_LAYER_MARKS = (
    "line_scatter",
    "scatter",
    "bar_grouped_gradient",
    "bar_stacked",
    "bar_stacked_100pct",
    "contour_pseudocolor",
    "matrix_heatmap",
    "waterfall",
    "deconv_envelope",
    "stat_distribution",
    "stat_box_jitter",
    "line_band",
    "bar_dot_error",
    "violin_box",
    "forest_ci",
    "step_line",
    "energy_step",
    "km_step",
    "ternary_scatter",
    "polar_line",
    "vector_quiver",
    "surface_4d",
    "waterfall_3d",
    "ridge_joyplot",
    "bubble_4d",
    "dumbbell_slope",
    "pie",
    "pie_2d",
    "pie_3d",
)
VALID_MARKS = SUPPORTED_LAYER_MARKS

SUPPORTED_GUIDE_KINDS = (
    "vline",
    "hline",
    "span_v",
    "span_h",
    "peak_tag",
    "peak_callout",
    "trend_arrow",
    "text",
    "sig_bracket",
    "slope_triangle",
    "equiv_circuit",
)
VALID_GUIDE_KINDS = SUPPORTED_GUIDE_KINDS

SUPPORTED_PANEL_COORDS = (
    "cartesian",
    "ternary",
    "polar",
    "radar",
    "pie",
    "3d_surface",
)

VALID_LABEL_PLACEMENTS = (
    "auto",
    "above",
    "below",
    "inside",
    "outside_top",
)

VALID_EQUIV_CIRCUIT_PRESETS = (
    "randles_warburg",
    "randles_cpe",
    "two_rc_cpe",
)

SUPPORTED_GRAMMAR_MODES = (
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
    "surface_4d_colormap",
    "marginal_joint_lshape",
    "lshape_operando_triple",
    "ridge_joyplot",
    "bubble_4d_scatter",
    "parity_residual_plot",
    "dumbbell_slope_plot",
    "band_structure",
)
CHART_MODES = SUPPORTED_GRAMMAR_MODES

SUPPORTED_KINETICS_SUBTYPES = (
    "pulse_align",
    "galvanostatic_dqdv",
    "ragone",
)

ORIGIN_PLOT_ID_BY_MARK: Dict[str, int] = {
    "line_scatter": 202,
    "scatter": 201,
    "bar_grouped_gradient": 203,
    "bar_stacked": 213,
    "bar_stacked_100pct": 213,
    "contour_pseudocolor": 226,
    "matrix_heatmap": 105,
    "waterfall": 200,
    "deconv_envelope": 200,
    "stat_distribution": 206,
    "stat_box_jitter": 206,
    "line_band": 202,
    "bar_dot_error": 203,
    "violin_box": 206,
    "forest_ci": 201,
    "step_line": 200,
    "energy_step": 200,
    "km_step": 200,
    "ternary_scatter": 245,
    "polar_line": 192,
    "vector_quiver": 218,
    "surface_4d": 103,
    "waterfall_3d": 242,
    "ridge_joyplot": 200,
    "bubble_4d": 201,
    "dumbbell_slope": 202,
    "pie": 225,
    "pie_2d": 196,
    "pie_3d": 225,
}

ORIGIN_TEMPLATE_BY_MARK: Dict[str, Optional[str]] = {
    "line_scatter": None,
    "scatter": None,
    "bar_grouped_gradient": "COLUMN",
    "bar_stacked": "STACKCOLUMN",
    "bar_stacked_100pct": "StackColP",
    "contour_pseudocolor": "CONTOUR",
    "matrix_heatmap": "Heat_Map_With_Labels",
    "waterfall": None,
    "deconv_envelope": None,
    "stat_distribution": "BOX+DATA+OVERLAP",
    "stat_box_jitter": "BOX+DATA+OVERLAP",
    "line_band": None,
    "bar_dot_error": "COLUMN",
    "violin_box": "Violin",
    "forest_ci": None,
    "step_line": None,
    "energy_step": None,
    "km_step": None,
    "ternary_scatter": "Ternary",
    "polar_line": "Polar",
    "vector_quiver": "VECTXYXY",
    "surface_4d": "glCMAPProject",
    "waterfall_3d": "glWater3D",
    "ridge_joyplot": None,
    "bubble_4d": None,
    "dumbbell_slope": None,
    "pie": "PIE",
    "pie_2d": "PIE",
    "pie_3d": "PIE",
}

LAYER_MARK_ALIASES: Dict[str, str] = {
    "line": "line_scatter",
    "lines": "line_scatter",
    "line_only": "line_scatter",
    "bar": "bar_grouped_gradient",
    "bars": "bar_grouped_gradient",
    "column": "bar_grouped_gradient",
    "columns": "bar_grouped_gradient",
    "grouped_bar": "bar_grouped_gradient",
    "stacked_bar": "bar_stacked",
    "stacked_bar_100": "bar_stacked_100pct",
    "100pct_stacked_bar": "bar_stacked_100pct",
    "box": "stat_box_jitter",
    "boxplot": "stat_box_jitter",
    "violin": "violin_box",
    "heatmap": "matrix_heatmap",
    "errorbar": "line_scatter",
    "error_bar": "line_scatter",
    "area": "line_band",
    "band": "line_band",
    "step": "step_line",
    "contour": "contour_pseudocolor",
    "contour_2d": "contour_pseudocolor",
}

_PURE_LINE_MARK_ALIASES = frozenset({"line", "lines", "line_only"})


def normalize_layer_mark(raw_mark: Any, *, has_yerr: bool = False) -> Tuple[str, Dict[str, Any]]:
    """Normalize natural mark aliases (e.g. 'line', 'bar', 'box', 'heatmap') before validation.

    Returns `(canonical_mark, implied_defaults)`. Unknown marks are returned normalized as-is
    so `LayerSpec.validate()` emits a clear error for `validate` to enrich with suggestions.
    """
    tok = re.sub(r"[\s\-]+", "_", str(raw_mark if raw_mark is not None else "line_scatter").strip().lower())
    if not tok:
        tok = "line_scatter"
    if tok in _PURE_LINE_MARK_ALIASES:
        return "line_scatter", {"marker_style": "none"}
    if tok in ("errorbar", "error_bar"):
        return "line_scatter", ({"has_yerr": True} if has_yerr else {})
    if tok in LAYER_MARK_ALIASES:
        return LAYER_MARK_ALIASES[tok], {}
    return tok, {}


def _validate_marker_every(value: Any, *, field_name: str = "marker_every") -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be a positive integer >= 1, got {value!r}")
    return int(value)


def _validate_y_headroom_pct(value: Any, *, field_name: str = "y_headroom_pct") -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number in [0, 100], got {value!r}")
    fv = float(value)
    if not math.isfinite(fv) or fv < 0.0 or fv > 100.0:
        raise ValueError(f"{field_name} must be a finite number in [0, 100], got {value!r}")
    return fv


def _as_float_list(seq: Optional[Sequence[Any]], field_name: str = "values") -> Optional[List[float]]:
    if seq is None:
        return None
    if hasattr(seq, "tolist") and callable(seq.tolist):
        seq = seq.tolist()
    out: List[float] = []
    for idx, val in enumerate(seq):
        try:
            fv = float(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field_name}[{idx}] must be numeric, got {val!r}") from exc
        if not math.isfinite(fv):
            raise ValueError(f"{field_name}[{idx}] must be finite, got {val!r}")
        out.append(fv)
    return out


def _as_any_list(seq: Optional[Sequence[Any]]) -> Optional[List[Any]]:
    if seq is None:
        return None
    if hasattr(seq, "tolist") and callable(seq.tolist):
        seq = seq.tolist()
    return [_to_jsonable(v) for v in seq]


def _as_2d_float_matrix(mat: Optional[Sequence[Sequence[Any]]]) -> Optional[List[List[float]]]:
    if mat is None:
        return None
    if hasattr(mat, "tolist") and callable(mat.tolist):
        mat = mat.tolist()
    rows: List[List[float]] = []
    expected_cols: Optional[int] = None
    for r_i, row in enumerate(mat):
        if hasattr(row, "tolist") and callable(row.tolist):
            row = row.tolist()
        f_row = _as_float_list(row, field_name=f"matrix_z[{r_i}]") or []
        if not f_row:
            raise ValueError(f"matrix_z[{r_i}] cannot be empty.")
        if expected_cols is None:
            expected_cols = len(f_row)
        elif len(f_row) != expected_cols:
            raise ValueError(
                f"matrix_z must be rectangular: row 0 has {expected_cols} cols, row {r_i} has {len(f_row)} cols."
            )
        rows.append(f_row)
    if not rows:
        raise ValueError("matrix_z cannot be empty.")
    return rows


# ---------------------------------------------------------------------------
# Declarative Chart Grammar Dataclasses
# ---------------------------------------------------------------------------


def _normalize_label_color_token(val: Optional[str]) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    sl = s.lower()
    if sl in ("series", "match_series"):
        return "series"
    if sl in ("auto_contrast", "contrast", "-9"):
        return "auto_contrast"
    return ot.normalize_hex(s)


def _normalize_label_placement_token(val: Optional[str]) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip().lower()
    if not s:
        return None
    alias_map = {
        "top": "above",
        "bottom": "below",
        "center": "inside",
        "middle": "inside",
        "outside": "outside_top",
        "bar_top": "outside_top",
    }
    s = alias_map.get(s, s)
    if s not in VALID_LABEL_PLACEMENTS:
        raise ValueError(
            f"label_placement must be one of {VALID_LABEL_PLACEMENTS}, got {val!r}"
        )
    return s


def _extract_label_style_kwargs(
    item: Mapping[str, Any],
    parent: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    p = parent or {}
    placement_raw = item.get("label_placement", p.get("label_placement"))
    fmt_raw = item.get("label_format", p.get("label_format"))
    col_raw = item.get("label_color", p.get("label_color"))
    fs_raw = item.get("label_fontsize_pt", p.get("label_fontsize_pt"))
    off_raw = item.get("label_offset_y", p.get("label_offset_y"))
    return {
        "label_placement": _normalize_label_placement_token(placement_raw),
        "label_format": str(fmt_raw) if fmt_raw is not None else None,
        "label_color": _normalize_label_color_token(col_raw),
        "label_fontsize_pt": float(fs_raw) if fs_raw is not None else None,
        "label_offset_y": int(round(float(off_raw))) if off_raw is not None else None,
        "_has_explicit_label_color": col_raw is not None,
    }


@dataclass
class SeriesSpec:
    name: str
    x: Optional[List[Any]] = None
    y: Optional[List[float]] = None
    y_err: Optional[List[float]] = None
    y_low: Optional[List[float]] = None
    y_high: Optional[List[float]] = None
    matrix_x: Optional[List[float]] = None
    matrix_y: Optional[List[Any]] = None
    matrix_z: Optional[List[List[float]]] = None
    role: Optional[str] = None
    color: Optional[str] = None
    gradient_top_color: Optional[str] = None
    gradient_bottom_color: Optional[str] = None
    label_color: Optional[str] = None
    line_style: str = "solid"
    line_width_pt: float = 2.8
    marker_style: str = "none"
    marker_size_pt: float = 6.0
    marker_every: Optional[int] = None
    fill_alpha: Optional[float] = None
    fill_to_baseline: bool = False
    fill_axis: Optional[str] = None
    fill_baseline: Optional[float] = None
    break_before_rows: Optional[List[int]] = None
    baseline_ref: Optional[str] = None
    stack_group: Optional[str] = None
    show_value_labels: bool = False
    value_format: str = "{:.2f}"
    label_placement: Optional[str] = None
    label_format: Optional[str] = None
    label_fontsize_pt: Optional[float] = None
    label_offset_y: Optional[int] = None
    x_unit: Optional[str] = None
    y_unit: Optional[str] = None
    z_unit: Optional[str] = None
    source_ref: Optional[Dict[str, Any]] = None
    meta: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.x = _as_any_list(self.x)
        self.y = _as_float_list(self.y, "y")
        self.y_err = _as_float_list(self.y_err, "y_err")
        self.y_low = _as_float_list(self.y_low, "y_low")
        self.y_high = _as_float_list(self.y_high, "y_high")
        self.matrix_x = _as_float_list(self.matrix_x, "matrix_x")
        self.matrix_y = _as_any_list(self.matrix_y)
        self.matrix_z = _as_2d_float_matrix(self.matrix_z)
        self.fill_to_baseline = bool(self.fill_to_baseline)
        if self.fill_axis is not None:
            fa_tok = str(self.fill_axis).strip().lower()
            if fa_tok not in ("x", "y"):
                raise ValueError(f"Series '{self.name}'.fill_axis must be 'x' or 'y', got {self.fill_axis!r}")
            self.fill_axis = fa_tok
        if self.fill_baseline is not None:
            fb_v = float(self.fill_baseline)
            if not math.isfinite(fb_v):
                raise ValueError(f"Series '{self.name}'.fill_baseline must be finite, got {self.fill_baseline!r}")
            self.fill_baseline = fb_v
        if self.break_before_rows is not None:
            if not isinstance(self.break_before_rows, (list, tuple)):
                raise ValueError(f"Series '{self.name}'.break_before_rows must be a list of integers.")
            clean_br: List[int] = []
            for br in self.break_before_rows:
                if isinstance(br, bool) or not isinstance(br, numbers.Integral) or int(br) < 0:
                    raise ValueError(
                        f"Series '{self.name}'.break_before_rows requires non-negative integer indices (no bool/float), got {br!r}"
                    )
                clean_br.append(int(br))
            self.break_before_rows = sorted(set(clean_br))
        if self.fill_to_baseline and self.fill_alpha is None:
            self.fill_alpha = 0.28
        self.marker_every = _validate_marker_every(self.marker_every, field_name=f"Series '{self.name}'.marker_every")
        self.label_placement = _normalize_label_placement_token(self.label_placement)
        if self.label_format is not None:
            self.label_format = str(self.label_format)
        if self.label_fontsize_pt is not None:
            self.label_fontsize_pt = float(self.label_fontsize_pt)
        if self.label_offset_y is not None:
            self.label_offset_y = int(round(float(self.label_offset_y)))
        self.validate()

    def validate(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("SeriesSpec.name must be a non-empty string.")
        if self.x is not None and self.y is not None and len(self.x) != len(self.y):
            raise ValueError(
                f"Series '{self.name}': len(x)={len(self.x)} does not match len(y)={len(self.y)}."
            )
        if self.y is not None and self.y_err is not None and len(self.y_err) != len(self.y):
            raise ValueError(
                f"Series '{self.name}': len(y_err)={len(self.y_err)} does not match len(y)={len(self.y)}."
            )
        if self.y is not None and self.y_low is not None and len(self.y_low) != len(self.y):
            raise ValueError(
                f"Series '{self.name}': len(y_low)={len(self.y_low)} does not match len(y)={len(self.y)}."
            )
        if self.y is not None and self.y_high is not None and len(self.y_high) != len(self.y):
            raise ValueError(
                f"Series '{self.name}': len(y_high)={len(self.y_high)} does not match len(y)={len(self.y)}."
            )
        if self.matrix_z is not None:
            ny = len(self.matrix_z)
            nx = len(self.matrix_z[0])
            if self.matrix_x is not None and len(self.matrix_x) != nx:
                raise ValueError(
                    f"Series '{self.name}': len(matrix_x)={len(self.matrix_x)} != matrix_z cols ({nx})."
                )
            if self.matrix_y is not None and len(self.matrix_y) != ny:
                raise ValueError(
                    f"Series '{self.name}': len(matrix_y)={len(self.matrix_y)} != matrix_z rows ({ny})."
                )
        for hex_field_name in ("color", "gradient_top_color", "gradient_bottom_color"):
            c_val = getattr(self, hex_field_name)
            if c_val is not None:
                setattr(self, hex_field_name, ot.normalize_hex(c_val))
        if self.label_color is not None:
            self.label_color = _normalize_label_color_token(self.label_color)
        if self.label_placement is not None:
            self.label_placement = _normalize_label_placement_token(self.label_placement)
        if self.label_fontsize_pt is not None and (not math.isfinite(self.label_fontsize_pt) or self.label_fontsize_pt <= 0.0):
            raise ValueError(f"Series '{self.name}': label_fontsize_pt must be > 0, got {self.label_fontsize_pt!r}")

    def to_dict(self) -> Dict[str, Any]:
        d = _to_jsonable(self.__dict__)
        if self.y_unit is not None and "unit" not in d:
            d["unit"] = self.y_unit
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SeriesSpec":
        d = copy.deepcopy(data)
        if "unit" in d and d.get("y_unit") is None:
            d["y_unit"] = d.pop("unit")
        else:
            d.pop("unit", None)
        if "marker" in d and d.get("marker_style") is None:
            d["marker_style"] = str(d.pop("marker"))
        else:
            d.pop("marker", None)
        if "values" in d and d.get("y") is None:
            d["y"] = d.pop("values")
        else:
            d.pop("values", None)
        if "errors" in d and d.get("y_err") is None:
            d["y_err"] = d.pop("errors")
        else:
            d.pop("errors", None)
        for col_extra in ("x_col", "y_col", "y_err_col", "yerr_col", "file", "table_key", "sheet"):
            d.pop(col_extra, None)
        return cls(**d)


def _normalize_axis_breaks(raw_breaks: Optional[Sequence[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    if not raw_breaks:
        return []
    if len(raw_breaks) > 1:
        raise ValueError(
            f"AxisSpec.breaks currently supports at most 1 break per axis (got {len(raw_breaks)}); "
            "split into separate panels or keep a single break."
        )
    out: List[Dict[str, Any]] = []
    for idx, b in enumerate(raw_breaks):
        if not isinstance(b, dict):
            raise TypeError(f"AxisSpec.breaks[{idx}] must be a dict, got {type(b).__name__}")
        raw_from = b.get("from", b.get("start"))
        raw_to = b.get("to", b.get("end"))
        if raw_from is None or raw_to is None:
            raise ValueError(f"AxisSpec.breaks[{idx}] requires numeric 'from' and 'to' fields.")
        b_from = float(raw_from)
        b_to = float(raw_to)
        if not (math.isfinite(b_from) and math.isfinite(b_to)):
            raise ValueError(f"AxisSpec.breaks[{idx}] 'from'/'to' must be finite, got ({b_from}, {b_to})")
        if abs(b_from - b_to) <= 1e-12:
            raise ValueError(f"AxisSpec.breaks[{idx}] requires 'from' != 'to', got {b_from}")
        pos_pct = float(b.get("position_pct", b.get("position", 48.0)))
        if not (5.0 <= pos_pct <= 95.0):
            raise ValueError(f"AxisSpec.breaks[{idx}] position_pct must be in [5, 95], got {pos_pct}")
        sc_after = str(b.get("scale_after", "linear")).strip().lower()
        if sc_after == "log":
            sc_after = "log10"
        if sc_after not in ot.VALID_AXIS_SCALES:
            raise ValueError(
                f"AxisSpec.breaks[{idx}] scale_after must be one of {ot.VALID_AXIS_SCALES}, got {sc_after!r}"
            )
        inc_before = float(b["inc_before"]) if b.get("inc_before") is not None else None
        inc_after = float(b["inc_after"]) if b.get("inc_after") is not None else None
        out.append(
            {
                "from": b_from,
                "to": b_to,
                "position_pct": pos_pct,
                "scale_after": sc_after,
                "inc_before": inc_before,
                "inc_after": inc_after,
            }
        )
    return out


def _normalize_linked_top(raw_linked: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if raw_linked is None:
        return None
    if not isinstance(raw_linked, dict):
        raise TypeError(f"AxisSpec.linked_top must be a dict or None, got {type(raw_linked).__name__}")
    lbl = str(raw_linked.get("label", "")).strip()
    formula = str(raw_linked.get("formula", "1239.84193/x")).strip()
    if not formula:
        raise ValueError("AxisSpec.linked_top requires a non-empty 'formula' string (e.g. '1239.84193/x').")
    m_step = float(raw_linked["major_step"]) if raw_linked.get("major_step") is not None else None
    rich_lbl = raw_linked.get("origin_rich_label") or ot.format_origin_axis_title(lbl, bold=True)
    return {
        "label": lbl,
        "formula": formula,
        "major_step": m_step,
        "origin_rich_label": rich_lbl,
    }


@dataclass
class AxisSpec:
    which: str = "x"
    label: str = ""
    unit: Optional[str] = None
    axis_kind: str = "quantitative"
    scale: str = "linear"
    limits: Optional[Tuple[float, float]] = None
    invert: bool = False
    categories: Optional[List[str]] = None
    tick_positions: Optional[List[float]] = None
    tick_labels: Optional[List[str]] = None
    color: str = "#111111"
    align_zero: bool = False
    major_step: Optional[float] = None
    origin_rich_label: Optional[str] = None
    tick_policy: Dict[str, Any] = field(default_factory=dict)
    breaks: List[Dict[str, Any]] = field(default_factory=list)
    linked_top: Optional[Dict[str, Any]] = None
    y_headroom_pct: Optional[float] = None
    show_ticks: Optional[bool] = None

    def __post_init__(self) -> None:
        w = str(self.which).strip().lower()
        if w in ("y", "left", "left_y"):
            w = "y1"
        elif w in ("right", "right_y"):
            w = "y2"
        self.which = w
        sc = str(self.scale).strip().lower()
        self.scale = "log10" if sc == "log" else sc
        self.color = ot.normalize_hex(self.color)
        if self.limits is not None:
            if len(self.limits) != 2:
                raise ValueError(f"AxisSpec.limits must have 2 elements, got {self.limits!r}")
            lim0, lim1 = float(self.limits[0]), float(self.limits[1])
            if lim0 > lim1:
                self.invert = True
            self.limits = (lim0, lim1)
        if self.categories is not None:
            self.categories = [str(c) for c in self.categories]
        if self.tick_positions is not None:
            if not isinstance(self.tick_positions, (list, tuple)) or not self.tick_positions:
                raise ValueError(f"AxisSpec({self.which}).tick_positions must be a non-empty list of numbers.")
            pos_clean: List[float] = []
            for idx_p, pv in enumerate(self.tick_positions):
                if isinstance(pv, bool) or not isinstance(pv, (int, float)):
                    raise ValueError(f"AxisSpec({self.which}).tick_positions[{idx_p}] must be numeric, got {pv!r}")
                fv = float(pv)
                if not math.isfinite(fv):
                    raise ValueError(f"AxisSpec({self.which}).tick_positions[{idx_p}] must be finite, got {pv!r}")
                pos_clean.append(fv)
            for idx_p in range(len(pos_clean) - 1):
                if pos_clean[idx_p + 1] <= pos_clean[idx_p]:
                    raise ValueError(
                        f"AxisSpec({self.which}).tick_positions must be strictly increasing without duplicates, "
                        f"got {pos_clean[idx_p]!r} followed by {pos_clean[idx_p + 1]!r}."
                    )
            self.tick_positions = pos_clean
        if self.tick_labels is not None:
            if self.tick_positions is None:
                raise ValueError(f"AxisSpec({self.which}).tick_labels requires tick_positions.")
            if not isinstance(self.tick_labels, (list, tuple)) or len(self.tick_labels) != len(self.tick_positions):
                raise ValueError(
                    f"AxisSpec({self.which}).tick_labels length ({len(self.tick_labels) if isinstance(self.tick_labels, (list, tuple)) else 'invalid'}) "
                    f"must match tick_positions length ({len(self.tick_positions)})."
                )
            self.tick_labels = [str(lbl) for lbl in self.tick_labels]
        if self.major_step is not None:
            self.major_step = float(self.major_step)
        self.y_headroom_pct = _validate_y_headroom_pct(self.y_headroom_pct, field_name=f"AxisSpec({self.which}).y_headroom_pct")
        self.breaks = _normalize_axis_breaks(self.breaks)
        self.linked_top = _normalize_linked_top(self.linked_top)
        if self.origin_rich_label is None:
            self.origin_rich_label = ot.format_origin_axis_title(self.label, bold=True)
        if self.axis_kind == "dual_y_right":
            base_policy = ot.resolve_axis_tick_policy(
                self.axis_kind, self.scale, right_axis_color=self.color
            )
        else:
            base_policy = ot.resolve_axis_tick_policy(
                self.axis_kind, self.scale, left_axis_color=self.color
            )
        if self.tick_policy:
            self.tick_policy = {**base_policy, **dict(self.tick_policy)}
        else:
            self.tick_policy = base_policy
        self.validate()

    def validate(self) -> None:
        if self.which not in ("x", "y1", "y2", "z"):
            raise ValueError(f"AxisSpec.which must be one of ('x', 'y1', 'y2', 'z'), got {self.which!r}")
        if self.scale not in ot.VALID_AXIS_SCALES:
            raise ValueError(f"AxisSpec.scale must be one of {ot.VALID_AXIS_SCALES}, got {self.scale!r}")
        if self.axis_kind not in ot.VALID_AXIS_KINDS:
            raise ValueError(
                f"AxisSpec.axis_kind must be one of {ot.VALID_AXIS_KINDS}, got {self.axis_kind!r}"
            )
        if self.limits is not None:
            lo, hi = self.limits
            if not (math.isfinite(lo) and math.isfinite(hi)):
                raise ValueError(f"AxisSpec.limits must be finite, got {self.limits!r}")
            if self.scale == "log10" and (lo <= 0.0 or hi <= 0.0):
                raise ValueError(f"Log10 axis '{self.which}' requires strictly positive limits, got {self.limits!r}")
        for idx, b in enumerate(self.breaks):
            if b["from"] == b["to"]:
                raise ValueError(f"AxisSpec.breaks[{idx}] requires 'from' != 'to'.")
        if self.linked_top is not None and self.which != "x":
            raise ValueError(f"AxisSpec.linked_top is only supported on 'x' axis, got {self.which!r}")
        if self.tick_positions is not None:
            if self.axis_kind == "categorical":
                raise ValueError(f"AxisSpec({self.which}): tick_positions cannot be combined with axis_kind='categorical'.")
            if self.categories is not None:
                raise ValueError(f"AxisSpec({self.which}): tick_positions cannot coexist with categories.")
            if self.major_step is not None:
                raise ValueError(f"AxisSpec({self.which}): tick_positions cannot coexist with major_step.")
            if self.breaks:
                raise ValueError(f"AxisSpec({self.which}): tick_positions cannot coexist with axis breaks.")
            if self.linked_top is not None:
                raise ValueError(f"AxisSpec({self.which}): tick_positions cannot coexist with linked_top.")
            if self.scale != "linear":
                raise ValueError(f"AxisSpec({self.which}): tick_positions requires scale='linear', got {self.scale!r}.")
            if self.limits is not None:
                lo_lim, hi_lim = min(self.limits[0], self.limits[1]), max(self.limits[0], self.limits[1])
                lim_span = abs(hi_lim - lo_lim)
                tol_lim = (1e-7 * lim_span) if lim_span > 0.0 else 0.0
                for idx_p, pv in enumerate(self.tick_positions):
                    if pv < lo_lim - tol_lim or pv > hi_lim + tol_lim:
                        raise ValueError(
                            f"AxisSpec({self.which}).tick_positions[{idx_p}]={pv} lies outside limits [{lo_lim}, {hi_lim}]."
                        )

    def to_dict(self) -> Dict[str, Any]:
        return _to_jsonable(self.__dict__)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AxisSpec":
        d = copy.deepcopy(data)
        if d.get("limits") is not None:
            d["limits"] = tuple(d["limits"])
        if d.get("rotation") is not None:
            tp = dict(d.get("tick_policy") or {}) if isinstance(d.get("tick_policy"), dict) else {}
            tp.setdefault("rotation", float(d.pop("rotation")))
            d["tick_policy"] = tp
        else:
            d.pop("rotation", None)
        allowed = set(cls.__dataclass_fields__.keys())
        d = {k: v for k, v in d.items() if k in allowed}
        return cls(**d)


@dataclass
class GuideSpec:
    kind: str = "vline"
    axis: str = "y1"
    value: Optional[float] = None
    start: Optional[float] = None
    end: Optional[float] = None
    anchor_pos: Optional[float] = None
    x: Optional[float] = None
    x2: Optional[float] = None
    y: Optional[float] = None
    x_end: Optional[float] = None
    y_end: Optional[float] = None
    tip_drop: Optional[float] = None
    label: str = ""
    color: str = "#3E86DE"
    line_style: str = "dashed"
    line_width_pt: float = 2.8
    font_size_pt: float = 20.0
    shoulder_y_frac: float = 0.77
    label_side: str = "right"
    meta: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        k_norm = str(self.kind).strip().lower()
        if k_norm in ("vspan_arrow", "vspan", "vertical_span"):
            k_norm = "span_v"
        elif k_norm in ("hspan_arrow", "hspan", "horizontal_span"):
            k_norm = "span_h"
        elif k_norm in ("bracket", "significance_bracket", "stat_bracket"):
            k_norm = "sig_bracket"
        elif k_norm in ("slope", "power_slope", "slope_guide"):
            k_norm = "slope_triangle"
        elif k_norm in ("peak_arrow", "deconv_peak"):
            k_norm = "peak_callout"
        elif k_norm in ("circuit", "eis_circuit", "equivalent_circuit"):
            k_norm = "equiv_circuit"
        self.kind = k_norm
        self.color = ot.normalize_hex(self.color)
        for attr in ("value", "start", "end", "anchor_pos", "x", "x2", "y", "x_end", "y_end", "tip_drop"):
            v = getattr(self, attr)
            if v is not None:
                setattr(self, attr, float(v))
        if self.meta is None:
            self.meta = {}
        if self.kind == "span_v":
            if self.x is None and self.anchor_pos is not None:
                self.x = self.anchor_pos
            elif self.anchor_pos is None and self.x is not None:
                self.anchor_pos = self.x
        elif self.kind in ("sig_bracket", "slope_triangle"):
            if self.x is None and self.start is not None:
                self.x = self.start
            if self.x2 is None and self.x_end is not None:
                self.x2 = self.x_end
            elif self.x2 is None and self.end is not None:
                self.x2 = self.end
            if self.x_end is None and self.x2 is not None:
                self.x_end = self.x2
        elif self.kind == "peak_callout":
            if self.x is None and self.value is not None:
                self.x = self.value
        elif self.kind == "equiv_circuit":
            preset_norm = str(self.meta.get("preset") or "randles_warburg").strip().lower()
            self.meta["preset"] = preset_norm
            self.meta["scale"] = float(self.meta.get("scale", 1.0))
            if self.x is None:
                self.x = 0.56
            if self.y is None:
                self.y = 0.80
        self.validate()

    def validate(self) -> None:
        if self.kind not in SUPPORTED_GUIDE_KINDS:
            raise ValueError(
                f"GuideSpec.kind must be one of {SUPPORTED_GUIDE_KINDS}, got {self.kind!r}"
            )
        if self.axis not in ("y1", "y2"):
            raise ValueError(f"GuideSpec.axis must be 'y1' or 'y2', got {self.axis!r}")
        if self.kind in ("vline", "hline") and self.value is None:
            raise ValueError(f"GuideSpec(kind={self.kind!r}) requires numeric `value`.")
        if self.kind in ("span_v", "span_h") and (self.start is None or self.end is None):
            raise ValueError(f"GuideSpec(kind={self.kind!r}) requires both `start` and `end`.")
        if self.kind == "sig_bracket" and (self.value is None or self.x is None or self.x2 is None):
            raise ValueError("GuideSpec(kind='sig_bracket') requires numeric `value` (y_bar), `x` (x1), and `x2`.")
        if self.kind == "slope_triangle":
            if self.x is None or self.y is None or self.x2 is None or self.value is None:
                raise ValueError(
                    "GuideSpec(kind='slope_triangle') requires numeric `x` (x_start), `y` (y_start), `x2` (x_end), and `value` (slope)."
                )
            if abs(self.x2 - self.x) <= 1e-12:
                raise ValueError("GuideSpec(kind='slope_triangle') requires `x` != `x2`.")
        if self.kind == "peak_callout" and self.x is None:
            raise ValueError("GuideSpec(kind='peak_callout') requires numeric `x` (peak position).")
        if self.kind == "equiv_circuit":
            preset = str(self.meta.get("preset") or "randles_warburg").strip().lower()
            if preset not in VALID_EQUIV_CIRCUIT_PRESETS:
                raise ValueError(
                    f"GuideSpec(kind='equiv_circuit') preset must be one of {VALID_EQUIV_CIRCUIT_PRESETS}, got {preset!r}"
                )
            sc = float(self.meta.get("scale", 1.0))
            if not math.isfinite(sc) or sc <= 0.0:
                raise ValueError(f"GuideSpec(kind='equiv_circuit') scale must be > 0, got {sc!r}")

    def to_dict(self) -> Dict[str, Any]:
        d = _to_jsonable(self.__dict__)
        if self.kind == "span_v" and self.start is not None and self.end is not None:
            d["y_start"] = self.start
            d["y_end"] = self.end
            d["span"] = round(abs(self.end - self.start), 6)
        elif self.kind == "span_h" and self.start is not None and self.end is not None:
            d["x_start"] = self.start
            d["x_end"] = self.end
            d["span"] = round(abs(self.end - self.start), 6)
        elif self.kind == "sig_bracket":
            d["x1"] = self.x
            d["x2"] = self.x2
            d["y_bar"] = self.value
            d["tip_drop"] = self.tip_drop
        elif self.kind == "slope_triangle":
            d["x_start"] = self.x
            d["y_start"] = self.y
            d["x_end"] = self.x2
            d["slope"] = self.value
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "GuideSpec":
        d = copy.deepcopy(data)
        raw_kind = str(d.get("kind", "vline")).strip().lower()
        is_slope = raw_kind in ("slope_triangle", "slope", "power_slope", "slope_guide")
        if d.get("x") is None and "x_start" in d and is_slope:
            d["x"] = d.pop("x_start")
        else:
            d.pop("x_start", None)
        if d.get("y") is None and "y_start" in d and is_slope:
            d["y"] = d.pop("y_start")
        elif d.get("start") is None and "y_start" in d:
            d["start"] = d.pop("y_start")
        else:
            d.pop("y_start", None)
        if d.get("end") is None and raw_kind in ("span_v", "vspan_arrow") and "y_end" in d:
            d["end"] = d.pop("y_end")
        if d.get("x") is None and "x1" in d:
            d["x"] = d.pop("x1")
        else:
            d.pop("x1", None)
        if d.get("value") is None and "y_bar" in d:
            d["value"] = d.pop("y_bar")
        else:
            d.pop("y_bar", None)
        if d.get("value") is None and "slope" in d:
            d["value"] = d.pop("slope")
        else:
            d.pop("slope", None)
        if d.get("x2") is None and (raw_kind in ("sig_bracket", "bracket", "significance_bracket", "stat_bracket") or is_slope) and "x_end" in d:
            d["x2"] = d.get("x_end")
        if "linestyle" in d and "line_style" not in d:
            d["line_style"] = d.pop("linestyle")
        meta_d = dict(d.get("meta") or {})
        for extra_meta_k in ("preset", "scale", "labels", "coord", "dx", "dy", "component"):
            if extra_meta_k in d and extra_meta_k not in meta_d:
                meta_d[extra_meta_k] = d.pop(extra_meta_k)
        if meta_d:
            d["meta"] = meta_d
        allowed = set(cls.__dataclass_fields__.keys())
        d = {k: v for k, v in d.items() if k in allowed}
        return cls(**d)


@dataclass
class LayerSpec:
    layer_id: str = "layer_1"
    mark: str = "line_scatter"
    y_axis: str = "y1"
    series: List[SeriesSpec] = field(default_factory=list)
    categories: Optional[List[str]] = None
    color_scheme: str = "paired_semantic"
    palette_colors: List[str] = field(default_factory=list)
    normalize_100: bool = False
    bar_width_ratio: float = 0.62
    divider_color: Optional[str] = None
    divider_linewidth_pt: float = 0.0
    edge_color: str = "#222222"
    edge_linewidth_pt: float = 1.2
    show_value_labels: bool = False
    value_label_size_pt: float = 22.0
    label_placement: Optional[str] = None
    label_format: Optional[str] = None
    label_color: Optional[str] = None
    label_fontsize_pt: Optional[float] = None
    label_offset_y: Optional[int] = None
    show_ribbon_links: bool = False
    z_levels_count: int = 32
    hide_contour_lines: bool = True
    origin_template: Optional[str] = None
    origin_plot_type: Optional[int] = None
    marker_every: Optional[int] = None
    style_overrides: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        raw_mark_in = self.mark
        ya = str(self.y_axis).strip().lower()
        if ya in ("y", "left", "left_y"):
            ya = "y1"
        elif ya in ("right", "right_y"):
            ya = "y2"
        self.y_axis = ya
        self.series = [
            s if isinstance(s, SeriesSpec) else SeriesSpec.from_dict(s)
            for s in self.series
        ]
        has_yerr_any = any(s.y_err is not None for s in self.series)
        canon_mark, implied = normalize_layer_mark(raw_mark_in, has_yerr=has_yerr_any)
        self.mark = canon_mark
        self.marker_every = _validate_marker_every(self.marker_every, field_name=f"LayerSpec '{self.layer_id}'.marker_every")
        if self.marker_every is not None:
            for s in self.series:
                if s.marker_every is None:
                    s.marker_every = self.marker_every
        if implied.get("marker_style") == "none":
            for s in self.series:
                if not s.marker_style or s.marker_style == "none":
                    s.marker_style = "none"
        if self.categories is not None:
            self.categories = [str(c) for c in self.categories]
        self.palette_colors = [ot.normalize_hex(c) for c in self.palette_colors]
        if self.divider_color is not None:
            self.divider_color = ot.normalize_hex(self.divider_color)
        self.edge_color = ot.normalize_hex(self.edge_color)
        self.label_placement = _normalize_label_placement_token(self.label_placement)
        self.label_color = _normalize_label_color_token(self.label_color)
        if self.label_format is not None:
            self.label_format = str(self.label_format)
        if self.label_fontsize_pt is not None:
            self.label_fontsize_pt = float(self.label_fontsize_pt)
        if self.label_offset_y is not None:
            self.label_offset_y = int(round(float(self.label_offset_y)))
        if self.origin_plot_type is None and self.mark in ORIGIN_PLOT_ID_BY_MARK:
            if implied.get("marker_style") == "none" and self.series and all(s.marker_style == "none" for s in self.series):
                self.origin_plot_type = 200
            else:
                self.origin_plot_type = ORIGIN_PLOT_ID_BY_MARK[self.mark]
        if self.origin_template is None and self.mark in ORIGIN_TEMPLATE_BY_MARK:
            self.origin_template = ORIGIN_TEMPLATE_BY_MARK[self.mark]
        if self.mark == "bar_stacked_100pct":
            self.normalize_100 = True
        self.validate()

    def validate(self) -> None:
        if self.mark not in SUPPORTED_LAYER_MARKS:
            raise ValueError(
                f"LayerSpec.mark must be one of {SUPPORTED_LAYER_MARKS}, got {self.mark!r}"
            )
        if self.y_axis not in ("y1", "y2"):
            raise ValueError(f"LayerSpec.y_axis must be 'y1' or 'y2', got {self.y_axis!r}")
        if self.color_scheme not in ot.VALID_COLOR_SCHEMES:
            raise ValueError(
                f"LayerSpec.color_scheme must be one of {ot.VALID_COLOR_SCHEMES}, got {self.color_scheme!r}"
            )
        if self.label_placement is not None:
            self.label_placement = _normalize_label_placement_token(self.label_placement)
        if self.label_color is not None:
            self.label_color = _normalize_label_color_token(self.label_color)
        if self.label_fontsize_pt is not None and (not math.isfinite(self.label_fontsize_pt) or self.label_fontsize_pt <= 0.0):
            raise ValueError(f"LayerSpec '{self.layer_id}': label_fontsize_pt must be > 0, got {self.label_fontsize_pt!r}")
        if not self.series:
            raise ValueError(f"LayerSpec '{self.layer_id}' ({self.mark}) must contain at least one SeriesSpec.")
        for s in self.series:
            s.validate()
        if self.mark in ("bar_stacked", "bar_stacked_100pct"):
            lengths = {len(s.y) for s in self.series if s.y is not None}
            if len(lengths) > 1:
                raise ValueError(
                    f"Stacked bar layer '{self.layer_id}' has mismatched series lengths: {sorted(lengths)}"
                )
            if self.categories is not None and lengths:
                only_len = next(iter(lengths))
                if only_len != len(self.categories):
                    raise ValueError(
                        f"Stacked bar layer '{self.layer_id}': len(categories)={len(self.categories)} != series length ({only_len})"
                    )
        if self.mark == "contour_pseudocolor":
            s0 = self.series[0]
            if s0.matrix_z is None and not s0.source_ref:
                raise ValueError(
                    f"Contour layer '{self.layer_id}' requires `matrix_z` data or `source_ref`."
                )

    def to_dict(self) -> Dict[str, Any]:
        d = copy.copy(self.__dict__)
        d["series"] = [s.to_dict() for s in self.series]
        # Expose 2D matrix convenience pointers at layer level for export_multi_chart_workbook
        if self.mark in ("contour_pseudocolor", "matrix_heatmap") and self.series:
            s0 = self.series[0]
            if s0.matrix_z is not None:
                d["matrix_x"] = s0.matrix_x
                d["matrix_y"] = s0.matrix_y
                d["matrix_z"] = s0.matrix_z
                d["z_unit"] = s0.z_unit
                if s0.meta.get("state_labels"):
                    d["y_labels"] = s0.meta["state_labels"]
        return _to_jsonable(d)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LayerSpec":
        d = copy.deepcopy(data)
        layer_default_marker = d.pop("marker_style", d.pop("marker", None))
        if d.pop("line_only", False) and layer_default_marker is None:
            layer_default_marker = "none"
        for extra_k in (
            "matrix_x",
            "matrix_y",
            "matrix_z",
            "z_unit",
            "y_labels",
            "input_file",
            "x_col",
            "sheet",
            "header_row",
            "clean_sample_prefix",
        ):
            d.pop(extra_k, None)
        raw_series = d.get("series", [])
        built_series: List[SeriesSpec] = []
        for s in raw_series:
            if isinstance(s, SeriesSpec):
                built_series.append(s)
            else:
                sd = dict(s)
                if layer_default_marker is not None and sd.get("marker_style") is None and sd.get("marker") is None:
                    sd["marker_style"] = str(layer_default_marker)
                built_series.append(SeriesSpec.from_dict(sd))
        d["series"] = built_series
        return cls(**d)


@dataclass
class InsetSpec:
    inset_id: str = "inset_1"
    mode: str = "zoom"
    bbox_pct: Tuple[float, float, float, float] = (46.0, 8.0, 46.0, 44.0)
    xlim: Optional[Tuple[float, float]] = None
    ylim: Optional[Tuple[float, float]] = None
    equal_aspect: bool = False
    show_zoom_box: bool = True
    zoom_box_color: str = "#6579BE"
    background_color: str = "#FFFFFF"
    box_linewidth_pt: float = 1.6
    x_axis: AxisSpec = field(default_factory=lambda: AxisSpec(which="x", axis_kind="inset"))
    y_axis: AxisSpec = field(default_factory=lambda: AxisSpec(which="y1", axis_kind="inset"))
    layers: List[LayerSpec] = field(default_factory=list)
    guides: List[GuideSpec] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.mode = str(self.mode).strip().lower()
        if len(self.bbox_pct) != 4:
            raise ValueError(f"InsetSpec.bbox_pct must be (left, top, width, height), got {self.bbox_pct!r}")
        self.bbox_pct = (
            float(self.bbox_pct[0]),
            float(self.bbox_pct[1]),
            float(self.bbox_pct[2]),
            float(self.bbox_pct[3]),
        )
        if self.xlim is not None:
            self.xlim = (float(self.xlim[0]), float(self.xlim[1]))
        if self.ylim is not None:
            self.ylim = (float(self.ylim[0]), float(self.ylim[1]))
        self.zoom_box_color = ot.normalize_hex(self.zoom_box_color)
        self.background_color = ot.normalize_hex(self.background_color)
        if isinstance(self.x_axis, dict):
            self.x_axis = AxisSpec.from_dict(self.x_axis)
        if isinstance(self.y_axis, dict):
            self.y_axis = AxisSpec.from_dict(self.y_axis)
        self.layers = [
            ly if isinstance(ly, LayerSpec) else LayerSpec.from_dict(ly)
            for ly in self.layers
        ]
        self.guides = [
            gd if isinstance(gd, GuideSpec) else GuideSpec.from_dict(gd)
            for gd in self.guides
        ]
        self.validate()

    def validate(self) -> None:
        if self.mode not in ("zoom", "subchart", "subpanel", "custom"):
            raise ValueError(
                f"InsetSpec.mode must be one of ('zoom', 'subchart', 'subpanel', 'custom'), got {self.mode!r}"
            )
        l_pct, t_pct, w_pct, h_pct = self.bbox_pct
        if not (0.0 <= l_pct < 100.0 and 0.0 <= t_pct < 100.0 and 0.0 < w_pct <= 100.0 and 0.0 < h_pct <= 100.0):
            raise ValueError(
                f"InsetSpec.bbox_pct must be parent-layer percentages in [0, 100], got {self.bbox_pct!r}"
            )
        if l_pct + w_pct > 102.0 or t_pct + h_pct > 102.0:
            raise ValueError(
                f"InsetSpec.bbox_pct overflows parent layer frame (>100%): {self.bbox_pct!r}"
            )
        if self.mode in ("subchart", "subpanel", "custom") and not self.layers:
            raise ValueError(f"InsetSpec '{self.inset_id}' with mode={self.mode!r} requires non-empty `layers`.")
        self.x_axis.validate()
        self.y_axis.validate()
        for ly in self.layers:
            ly.validate()
        for gd in self.guides:
            gd.validate()

    def to_dict(self) -> Dict[str, Any]:
        return _to_jsonable(self.__dict__)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "InsetSpec":
        d = copy.deepcopy(data)
        if d.get("bbox_pct") is not None:
            d["bbox_pct"] = tuple(d["bbox_pct"])
        if d.get("xlim") is not None:
            d["xlim"] = tuple(d["xlim"])
        if d.get("ylim") is not None:
            d["ylim"] = tuple(d["ylim"])
        return cls(**d)


@dataclass
class PanelSpec:
    panel_id: str = "panel_a"
    tag: Optional[str] = None
    row: int = 0
    col: int = 0
    row_span: int = 1
    col_span: int = 1
    coord: str = "cartesian"
    x_axis: AxisSpec = field(default_factory=lambda: AxisSpec(which="x"))
    y1_axis: AxisSpec = field(default_factory=lambda: AxisSpec(which="y1"))
    y2_axis: Optional[AxisSpec] = None
    z_axis: Optional[AxisSpec] = None
    layers: List[LayerSpec] = field(default_factory=list)
    insets: List[InsetSpec] = field(default_factory=list)
    guides: List[GuideSpec] = field(default_factory=list)
    equal_aspect: bool = False
    align_zero: bool = False
    legend_style: str = "corner_upper_left"
    box_linewidth_pt: float = 3.0
    share_x_with: Optional[str] = None
    share_y_with: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.coord = str(self.coord or "cartesian").strip().lower()
        if isinstance(self.x_axis, dict):
            self.x_axis = AxisSpec.from_dict(self.x_axis)
        if isinstance(self.y1_axis, dict):
            self.y1_axis = AxisSpec.from_dict(self.y1_axis)
        if isinstance(self.y2_axis, dict):
            self.y2_axis = AxisSpec.from_dict(self.y2_axis)
        if isinstance(self.z_axis, dict):
            self.z_axis = AxisSpec.from_dict(self.z_axis)
        self.layers = [
            ly if isinstance(ly, LayerSpec) else LayerSpec.from_dict(ly)
            for ly in self.layers
        ]
        self.insets = [
            ins if isinstance(ins, InsetSpec) else InsetSpec.from_dict(ins)
            for ins in self.insets
        ]
        self.guides = [
            gd if isinstance(gd, GuideSpec) else GuideSpec.from_dict(gd)
            for gd in self.guides
        ]
        self.validate()

    def validate(self) -> None:
        if not isinstance(self.panel_id, str) or not self.panel_id.strip():
            raise ValueError("PanelSpec.panel_id must be a non-empty string.")
        if self.coord not in SUPPORTED_PANEL_COORDS:
            raise ValueError(
                f"PanelSpec.coord must be one of {SUPPORTED_PANEL_COORDS}, got {self.coord!r}"
            )
        if self.row < 0 or self.col < 0 or self.row_span < 1 or self.col_span < 1:
            raise ValueError(
                f"Invalid grid placement for panel '{self.panel_id}': row={self.row}, col={self.col}, "
                f"row_span={self.row_span}, col_span={self.col_span}"
            )
        if not self.layers:
            raise ValueError(f"PanelSpec '{self.panel_id}' must contain at least one LayerSpec.")
        self.x_axis.validate()
        self.y1_axis.validate()
        has_y2_layer = any(ly.y_axis == "y2" for ly in self.layers)
        if has_y2_layer and self.y2_axis is None:
            raise ValueError(
                f"PanelSpec '{self.panel_id}' has layer(s) on y_axis='y2' but `y2_axis` is None."
            )
        if self.y2_axis is not None:
            self.y2_axis.validate()
        if self.z_axis is not None:
            self.z_axis.validate()
        for ly in self.layers:
            ly.validate()
        if any(ly.mark == "matrix_heatmap" for ly in self.layers):
            if self.x_axis.tick_positions is not None or self.y1_axis.tick_positions is not None:
                raise ValueError(
                    f"PanelSpec '{self.panel_id}': matrix_heatmap uses categorical grid cells and cannot use quantitative tick_positions."
                )
        if any(
            ly.mark == "contour_pseudocolor" and any(s.meta.get("state_labels") for s in ly.series)
            for ly in self.layers
        ):
            if self.y1_axis.tick_positions is not None:
                raise ValueError(
                    f"PanelSpec '{self.panel_id}': contour_pseudocolor with state_labels cannot combine y1_axis.tick_positions."
                )
        for ins in self.insets:
            ins.validate()
        for gd in self.guides:
            gd.validate()

    def to_dict(self) -> Dict[str, Any]:
        return _to_jsonable(self.__dict__)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PanelSpec":
        d = copy.deepcopy(data)
        allowed = set(cls.__dataclass_fields__.keys())
        d = {k: v for k, v in d.items() if k in allowed}
        return cls(**d)


@dataclass
class FigureSpec:
    title: str = "SciOrigin_Figure"
    mode: str = "chart_grammar"
    subtype: Optional[str] = None
    style_preset: str = ot.DEFAULT_STYLE_PRESET
    journal_spec: Optional[str] = None
    theme: Dict[str, Any] = field(default_factory=dict)
    nrows: int = 1
    ncols: int = 1
    width_ratios: List[float] = field(default_factory=lambda: [1.0])
    height_ratios: List[float] = field(default_factory=lambda: [1.0])
    width_mm: float = 140.0
    height_mm: float = 108.0
    panels: List[PanelSpec] = field(default_factory=list)
    layout: Optional[LayoutSpec] = None
    output_dir: Optional[str] = None
    build_opju: bool = True
    template_override: Optional[str] = None
    summary_metrics: Dict[str, Any] = field(default_factory=dict)
    audit_notes: List[str] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.panels = [
            p if isinstance(p, PanelSpec) else PanelSpec.from_dict(p)
            for p in self.panels
        ]
        if isinstance(self.layout, dict):
            self.layout = LayoutSpec.from_dict(self.layout)
        self.width_ratios = [float(r) for r in self.width_ratios]
        self.height_ratios = [float(r) for r in self.height_ratios]
        if self.meta is None:
            self.meta = {}
        if not self.theme:
            self.theme = ot.load_theme(self.style_preset, base_dir=self.meta.get("_config_dir"))
        if self.journal_spec:
            self.theme = ot.apply_journal_spec(self.theme, self.journal_spec)
            self.journal_spec = str(self.theme.get("journal_spec") or self.journal_spec)
            if self.journal_spec != "presentation_4_3" and "width_mm" in self.theme and "height_mm" in self.theme:
                has_explicit_flags = ("_explicit_width_mm" in self.meta) or ("_explicit_height_mm" in self.meta)
                if has_explicit_flags:
                    if not self.meta.get("_explicit_width_mm"):
                        self.width_mm = float(self.theme["width_mm"])
                    if not self.meta.get("_explicit_height_mm"):
                        self.height_mm = float(self.theme["height_mm"])
                elif (self.width_mm, self.height_mm) == (140.0, 108.0):
                    self.width_mm = float(self.theme["width_mm"])
                    self.height_mm = float(self.theme["height_mm"])
        if self.layout is not None:
            _apply_layout_to_figure_spec(self, self.layout)
        self.validate()

    def validate(self) -> None:
        if self.nrows < 1 or self.ncols < 1:
            raise ValueError(f"FigureSpec grid must be >= 1x1, got {self.nrows}x{self.ncols}")
        if len(self.width_ratios) != self.ncols:
            raise ValueError(
                f"len(width_ratios)={len(self.width_ratios)} must match ncols={self.ncols}"
            )
        if len(self.height_ratios) != self.nrows:
            raise ValueError(
                f"len(height_ratios)={len(self.height_ratios)} must match nrows={self.nrows}"
            )
        if not self.panels:
            raise ValueError("FigureSpec.panels must contain at least one PanelSpec.")
        seen_ids: set[str] = set()
        for p in self.panels:
            p.validate()
            if p.panel_id in seen_ids:
                raise ValueError(f"Duplicate panel_id {p.panel_id!r} in FigureSpec.")
            seen_ids.add(p.panel_id)
            if p.row + p.row_span > self.nrows or p.col + p.col_span > self.ncols:
                raise ValueError(
                    f"Panel '{p.panel_id}' span (row={p.row}+{p.row_span}, col={p.col}+{p.col_span}) "
                    f"exceeds FigureSpec grid ({self.nrows}x{self.ncols})."
                )

    def to_dict(self) -> Dict[str, Any]:
        d = _to_jsonable(self.__dict__)
        if self.layout is None:
            d.pop("layout", None)
        if self.summary_metrics and "metrics" not in d:
            d["metrics"] = _to_jsonable(self.summary_metrics)
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FigureSpec":
        d = copy.deepcopy(data)
        if "metrics" in d and not d.get("summary_metrics"):
            d["summary_metrics"] = d.pop("metrics")
        else:
            d.pop("metrics", None)
        if isinstance(d.get("layout"), dict):
            d["layout"] = LayoutSpec.from_dict(d["layout"])
        allowed = set(cls.__dataclass_fields__.keys())
        d = {k: v for k, v in d.items() if k in allowed}
        return cls(**d)


# ---------------------------------------------------------------------------
# Internal Helpers for Table Binding, Normalization & Kinetics Compilation
# ---------------------------------------------------------------------------


def _resolve_table_column_name(table_obj: Any, col_spec: Any) -> Optional[str]:
    """Return the actual column header string resolved from a DataFrame or dict-of-lists (supporting negative iloc indices)."""
    if table_obj is None or col_spec is None:
        return None
    if hasattr(table_obj, "iloc") and hasattr(table_obj, "columns"):
        if isinstance(col_spec, int) and not isinstance(col_spec, bool):
            ncols_t = len(table_obj.columns)
            if -ncols_t <= col_spec < ncols_t:
                return str(table_obj.columns[col_spec])
            return None
        col_str = str(col_spec).strip()
        if col_str in table_obj.columns:
            return col_str
        trimmed_map = {str(c).strip(): str(c) for c in table_obj.columns}
        return trimmed_map.get(col_str, col_str)
    if isinstance(table_obj, dict):
        return str(col_spec) if col_spec in table_obj else None
    return None


def _extract_column_from_table(table_obj: Any, col_spec: Any) -> Optional[List[Any]]:
    """Extract a column list from a pandas DataFrame or dict-of-lists if available."""
    if table_obj is None or col_spec is None:
        return None
    # pandas DataFrame duck-typing (without importing pandas eagerly if not needed)
    if hasattr(table_obj, "iloc") and hasattr(table_obj, "columns"):
        if isinstance(col_spec, int) and not isinstance(col_spec, bool):
            return table_obj.iloc[:, col_spec].tolist()
        col_str = str(col_spec).strip()
        if col_str in table_obj.columns:
            return table_obj[col_str].tolist()
        trimmed_map = {str(c).strip(): c for c in table_obj.columns}
        if col_str in trimmed_map:
            return table_obj[trimmed_map[col_str]].tolist()
        raise KeyError(f"Column {col_spec!r} not found in DataFrame columns {list(table_obj.columns)}")
    if isinstance(table_obj, dict):
        if col_spec in table_obj:
            val = table_obj[col_spec]
            return val.tolist() if hasattr(val, "tolist") else list(val)
    return None


def _lookup_loaded_table(loaded_tables: Optional[Dict[str, Any]], *keys: Optional[str]) -> Any:
    if not loaded_tables:
        return None
    for k in keys:
        if k and k in loaded_tables:
            return loaded_tables[k]
    return None


def _normalize_stacks_to_100pct(stacks_values: List[List[float]]) -> List[List[float]]:
    """Normalize positive row sums across stacked series to 0-100%; raise explicitly on negative or zero-sum rows."""
    n_cats = len(stacks_values[0])
    n_stacks = len(stacks_values)
    normed: List[List[float]] = [[] for _ in range(n_stacks)]
    for c_idx in range(n_cats):
        row_vals = [stacks_values[s_idx][c_idx] for s_idx in range(n_stacks)]
        if any(v < -1e-9 for v in row_vals):
            raise ValueError(
                f"100% stacked bar requires non-negative values; category index {c_idx} has {row_vals}"
            )
        clamped = [max(0.0, v) for v in row_vals]
        row_sum = sum(clamped)
        if row_sum <= 1e-12:
            raise ValueError(
                f"Zero-sum row at category index {c_idx} cannot be normalized to 100%."
            )
        for s_idx in range(n_stacks):
            normed[s_idx].append(round((clamped[s_idx] / row_sum) * 100.0, 6))
    return normed


def _build_guides_from_cfg(guides_cfg: Sequence[Dict[str, Any]], theme: Dict[str, Any]) -> List[GuideSpec]:
    out: List[GuideSpec] = []
    default_lw = float(theme.get("guide_linewidth", 2.8))
    default_fs = float(theme.get("title_annot_size", 20.0))
    default_y_frac = float(theme.get("peak_shoulder_y_frac", 0.77))
    for g in guides_cfg:
        raw_kind = str(g.get("kind", "vline")).lower()
        if raw_kind in ("vspan_arrow", "vspan", "vertical_span"):
            kind = "span_v"
        elif raw_kind in ("hspan_arrow", "hspan", "horizontal_span"):
            kind = "span_h"
        elif raw_kind in ("bracket", "significance_bracket", "stat_bracket"):
            kind = "sig_bracket"
        elif raw_kind in ("slope", "power_slope", "slope_guide", "slope_triangle"):
            kind = "slope_triangle"
        elif raw_kind in ("peak_callout", "peak_arrow", "deconv_peak"):
            kind = "peak_callout"
        elif raw_kind in ("equiv_circuit", "circuit", "eis_circuit", "equivalent_circuit"):
            kind = "equiv_circuit"
        else:
            kind = raw_kind
        val = g.get("value", g.get("slope", g.get("y_bar", g.get("pos"))))
        start_v = g.get("start", g.get("y_start") if kind != "slope_triangle" else None)
        end_v = g.get("end", g.get("y_end") if kind == "span_v" else None)
        anchor_v = g.get("anchor_pos", g.get("x") if kind == "span_v" else None)
        x_val = g.get("x", g.get("x_start", g.get("x1", anchor_v if kind == "span_v" else None)))
        if kind == "peak_callout" and x_val is None and val is not None:
            x_val = val
        x2_val = g.get("x2", g.get("x_end") if kind in ("sig_bracket", "slope_triangle") else None)
        y_val = g.get("y", g.get("y_start") if kind == "slope_triangle" else None)
        ls = g.get("line_style", g.get("linestyle", "dashed" if kind in ("vline", "hline") else "solid"))
        default_col = "#141A22" if kind == "equiv_circuit" else ("#111111" if kind in ("sig_bracket", "slope_triangle") else "#3E86DE")
        default_kind_lw = 1.6 if kind in ("sig_bracket", "slope_triangle", "equiv_circuit", "peak_callout") else (1.8 if kind.startswith("span") else default_lw)
        g_meta = dict(g.get("meta") or {})
        for extra_k in ("preset", "scale", "labels", "coord", "dx", "dy", "component"):
            if g.get(extra_k) is not None and extra_k not in g_meta:
                g_meta[extra_k] = g[extra_k]
        out.append(
            GuideSpec(
                kind=kind,
                axis=g.get("axis", "y1"),
                value=val,
                start=start_v,
                end=end_v,
                anchor_pos=anchor_v,
                x=x_val,
                x2=x2_val,
                y=y_val,
                x_end=g.get("x_end"),
                y_end=g.get("y_end") if kind != "span_v" else None,
                tip_drop=g.get("tip_drop"),
                label=str(g.get("label", "")),
                color=g.get("color", default_col),
                line_style=ls,
                line_width_pt=float(g.get("line_width_pt", default_kind_lw)),
                font_size_pt=float(g.get("font_size_pt", default_fs)),
                shoulder_y_frac=float(g.get("shoulder_y_frac", default_y_frac)),
                label_side=g.get("label_side", "right"),
                meta=g_meta,
            )
        )
    return out


def _compute_inline_dq_dv(
    capacity: Sequence[float],
    voltage: Sequence[float],
    min_dv: float = 2e-3,
) -> Tuple[List[float], List[float], List[float]]:
    """Pure-Python monotonic-binned finite-difference dQ/dV fallback when raw arrays are inline."""
    q_arr = [float(v) for v in capacity]
    v_arr = [float(v) for v in voltage]
    if len(q_arr) < 4 or len(q_arr) != len(v_arr):
        raise ValueError("Inline dQ/dV computation requires matching capacity & voltage arrays of length >= 4.")
    # Keep monotonic voltage step points >= min_dv to prevent division-by-zero spikes
    kept_q = [q_arr[0]]
    kept_v = [v_arr[0]]
    direction = -1.0 if v_arr[-1] < v_arr[0] else 1.0
    for q_i, v_i in zip(q_arr[1:], v_arr[1:]):
        if (v_i - kept_v[-1]) * direction >= min_dv:
            kept_q.append(q_i)
            kept_v.append(v_i)
    if len(kept_v) < 3:
        raise ValueError("Voltage array does not span enough monotonic steps above min_dv for dQ/dV.")
    v_mid: List[float] = []
    dqdv: List[float] = []
    for i in range(len(kept_v) - 1):
        dv = kept_v[i + 1] - kept_v[i]
        dq = kept_q[i + 1] - kept_q[i]
        v_mid.append(0.5 * (kept_v[i] + kept_v[i + 1]))
        dqdv.append(dq / dv)
    # 3-point moving smooth if >= 5 points
    if len(dqdv) >= 5:
        smoothed = [dqdv[0]]
        for i in range(1, len(dqdv) - 1):
            smoothed.append(0.25 * dqdv[i - 1] + 0.5 * dqdv[i] + 0.25 * dqdv[i + 1])
        smoothed.append(dqdv[-1])
        dqdv = smoothed
    # Locate dominant local extremum by |dQ/dV|
    peak_idx = max(range(len(dqdv)), key=lambda idx: abs(dqdv[idx]))
    peaks = [round(v_mid[peak_idx], 4)]
    return v_mid, dqdv, peaks


# ---------------------------------------------------------------------------
# Mode Compilers
# ---------------------------------------------------------------------------


def _compile_bar_grouped_gradient(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    clean_prefix = bool(cfg.get("clean_sample_prefix", theme.get("clean_sample_prefix", True)))
    tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "main")

    raw_cats = cfg.get("categories")
    if raw_cats is None and isinstance(tbl, dict) and "categories" in tbl:
        raw_cats = tbl["categories"]
    elif raw_cats is None and tbl is not None and cfg.get("x_col") is not None:
        raw_cats = _extract_column_from_table(tbl, cfg.get("x_col"))
    categories = [ot.clean_semantic_sample_name(str(c), clean_prefix) for c in raw_cats] if raw_cats is not None else None

    raw_series_list = cfg.get("series", [])
    if not raw_series_list and isinstance(tbl, dict) and "series" in tbl:
        raw_series_list = tbl["series"]
    if not raw_series_list:
        raise ValueError("Mode 'bar_grouped_gradient' requires non-empty `series`.")

    scheme = cfg.get("color_scheme", "paired_semantic")
    roles = [s.get("role") for s in raw_series_list]
    resolved_colors = ot.resolve_series_colors(len(raw_series_list), roles=roles, scheme=scheme)

    total_bars = len(raw_series_list) * (len(categories) if categories else 4)
    bar_cfg = theme.get("bar_style", {}).get("grouped_gradient", {})
    max_full_bars = int(bar_cfg.get("max_bars_for_full_label_size", 7))
    label_pt = float(
        cfg.get(
            "value_label_size_pt",
            bar_cfg.get("value_label_size_pt", 22.0)
            if total_bars <= max_full_bars
            else bar_cfg.get("dense_value_label_size_pt", 16.0),
        )
    )
    show_vals_default = bool(cfg.get("show_value_labels", True))

    compiled_series: List[SeriesSpec] = []
    for idx, s_item in enumerate(raw_series_list):
        s_tbl = _lookup_loaded_table(loaded_tables, s_item.get("table_key"), s_item.get("file")) or tbl
        vals = s_item.get("values", s_item.get("y"))
        if vals is None and s_tbl is not None and s_item.get("y_col") is not None:
            vals = _extract_column_from_table(s_tbl, s_item["y_col"])
        errs = s_item.get("errors", s_item.get("y_err"))
        err_col_ref = s_item.get("y_err_col", s_item.get("yerr_col"))
        if errs is None and s_tbl is not None and err_col_ref is not None:
            if s_item.get("y_col") is not None:
                yc_nm_b = _resolve_table_column_name(s_tbl, s_item["y_col"])
                ec_nm_b = _resolve_table_column_name(s_tbl, err_col_ref)
                if yc_nm_b and ec_nm_b and not error_col_unit_compatible(ec_nm_b, yc_nm_b):
                    raise ValueError(
                        f"ERR_UNIT_MISMATCH: bar error column '{ec_nm_b}' physical unit conflicts with value column '{yc_nm_b}'."
                    )
            errs = _extract_column_from_table(s_tbl, err_col_ref)

        c_hex = ot.normalize_hex(s_item["color"]) if s_item.get("color") else resolved_colors[idx]
        grad_info = ot.compute_gradient_pair_and_label_color(c_hex)

        s_meta: Dict[str, Any] = dict(s_item.get("meta", {}))
        # Single-series multi-sample semantic per-bar colors (e.g. Raman ID/IG across samples)
        if len(raw_series_list) == 1 and (
            s_item.get("bar_colors") or s_item.get("bar_roles") or cfg.get("per_bar_semantic", True)
        ):
            n_bars = len(vals) if vals is not None else (len(categories) if categories is not None else 0)
            if n_bars > 0:
                if s_item.get("bar_colors"):
                    b_cols = [ot.normalize_hex(bc) for bc in s_item["bar_colors"]]
                else:
                    b_roles = s_item.get("bar_roles")
                    b_scheme = "sequential_blue_red" if n_bars > 6 and not b_roles else scheme
                    b_cols = ot.resolve_series_colors(n_bars, roles=b_roles, scheme=b_scheme)
                    if not b_roles:
                        s_meta["_auto_bar_colors"] = True
                b_grads = [ot.compute_gradient_pair_and_label_color(bc).to_dict() for bc in b_cols]
                s_meta["origin_diagonal_columns"] = True
                s_meta["bar_colors"] = b_cols
                s_meta["bar_gradients"] = b_grads
                s_meta["bar_label_colors"] = [bg["label_hex"] for bg in b_grads]

        src_ref = None
        if cfg.get("input_file") or s_item.get("file") or s_item.get("y_col") is not None:
            src_ref = {
                "file": s_item.get("file") or cfg.get("input_file"),
                "sheet": s_item.get("sheet", cfg.get("sheet", 0)),
                "x_col": s_item.get("x_col", cfg.get("x_col", 0)),
                "y_col": s_item.get("y_col"),
                "y_err_col": s_item.get("y_err_col", s_item.get("yerr_col")),
            }

        lbl_kw = _extract_label_style_kwargs(s_item, cfg)
        if lbl_kw["_has_explicit_label_color"]:
            s_meta["_explicit_label_color"] = True
        eff_lbl_col = lbl_kw["label_color"] if lbl_kw["_has_explicit_label_color"] else grad_info.label_hex
        eff_show_lbl = bool(
            s_item.get(
                "show_value_labels",
                True if lbl_kw["label_placement"] is not None and "show_value_labels" not in cfg else show_vals_default,
            )
        )
        eff_vfmt = s_item.get("value_format", cfg.get("value_format", "{:.2f}"))
        if lbl_kw["label_format"] is not None and "value_format" not in s_item and "value_format" not in cfg:
            raw_lf = str(lbl_kw["label_format"]).strip()
            eff_vfmt = raw_lf if raw_lf.startswith("{") else ("{:" + raw_lf.lstrip(":") + "}")

        compiled_series.append(
            SeriesSpec(
                name=ot.clean_semantic_sample_name(s_item.get("name", f"Series {idx + 1}"), clean_prefix),
                x=categories if vals is not None and categories is not None else None,
                y=vals,
                y_err=errs,
                role=s_item.get("role"),
                color=c_hex,
                gradient_top_color=grad_info.top_hex,
                gradient_bottom_color=grad_info.bottom_hex,
                label_color=eff_lbl_col,
                show_value_labels=eff_show_lbl,
                value_format=eff_vfmt,
                label_placement=lbl_kw["label_placement"],
                label_format=lbl_kw["label_format"],
                label_fontsize_pt=lbl_kw["label_fontsize_pt"],
                label_offset_y=lbl_kw["label_offset_y"],
                y_unit=s_item.get("y_unit", cfg.get("y_unit")),
                source_ref=src_ref,
                meta=s_meta,
            )
        )

    ly_lbl_kw = _extract_label_style_kwargs(cfg)
    layer = LayerSpec(
        layer_id="bars_gradient",
        mark="bar_grouped_gradient",
        y_axis="y1",
        series=compiled_series,
        categories=categories,
        color_scheme=scheme,
        palette_colors=[s.color for s in compiled_series if s.color],
        edge_color=bar_cfg.get("edge_color", "#222222"),
        edge_linewidth_pt=float(bar_cfg.get("edge_linewidth_pt", 1.2)),
        show_value_labels=bool(show_vals_default or any(s.show_value_labels for s in compiled_series)),
        value_label_size_pt=float(ly_lbl_kw["label_fontsize_pt"] or label_pt),
        label_placement=ly_lbl_kw["label_placement"],
        label_format=ly_lbl_kw["label_format"],
        label_color=ly_lbl_kw["label_color"],
        label_fontsize_pt=ly_lbl_kw["label_fontsize_pt"],
        label_offset_y=ly_lbl_kw["label_offset_y"],
        origin_template="COLUMN",
        origin_plot_type=203,
        style_overrides=dict(cfg.get("style_overrides") or {}),
    )

    x_tp_bar: Dict[str, Any] = {}
    if isinstance(cfg.get("x_axis"), dict) and isinstance(cfg["x_axis"].get("tick_policy"), dict):
        x_tp_bar.update(cfg["x_axis"]["tick_policy"])
    if isinstance(cfg.get("x_axis"), dict) and cfg["x_axis"].get("rotation") is not None:
        x_tp_bar.setdefault("rotation", float(cfg["x_axis"]["rotation"]))
    elif cfg.get("x_rotation") is not None:
        x_tp_bar.setdefault("rotation", float(cfg["x_rotation"]))
    x_ax = AxisSpec(
        which="x",
        label=cfg.get("x_label", ""),
        axis_kind="categorical",
        categories=categories,
        tick_policy=x_tp_bar,
    )
    y_ax = AxisSpec(
        which="y1",
        label=cfg.get("y_label", "Value"),
        unit=cfg.get("y_unit"),
        axis_kind="quantitative",
        scale=cfg.get("y_scale", "linear"),
        limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else None,
        y_headroom_pct=cfg.get("y_headroom_pct"),
    )
    guides = _build_guides_from_cfg(cfg.get("guides", []), theme)

    panel = PanelSpec(
        panel_id="panel_main",
        x_axis=x_ax,
        y1_axis=y_ax,
        layers=[layer],
        guides=guides,
        legend_style="none" if len(compiled_series) == 1 else cfg.get("legend_style", "corner_upper_left"),
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
    )

    return FigureSpec(
        title=cfg.get("title", "Grouped_Gradient_Bar"),
        mode="bar_grouped_gradient",
        style_preset=cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        template_override=cfg.get("template_override"),
        meta=dict(cfg.get("meta") or {}),
    )


def _compile_bar_stacked_layer(
    cfg_block: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
    force_100pct: bool = False,
    y_axis: str = "y1",
    layer_id: str = "bars_stacked",
) -> Tuple[LayerSpec, Optional[List[str]]]:
    clean_prefix = bool(cfg_block.get("clean_sample_prefix", theme.get("clean_sample_prefix", True)))
    tbl = _lookup_loaded_table(loaded_tables, cfg_block.get("table_key"), cfg_block.get("input_file"), "main")

    raw_cats = cfg_block.get("categories")
    if raw_cats is None and isinstance(tbl, dict) and "categories" in tbl:
        raw_cats = tbl["categories"]
    elif raw_cats is None and tbl is not None and cfg_block.get("x_col") is not None:
        raw_cats = _extract_column_from_table(tbl, cfg_block.get("x_col"))
    categories = [ot.clean_semantic_sample_name(str(c), clean_prefix) for c in raw_cats] if raw_cats is not None else None

    raw_stacks = cfg_block.get("stacks", cfg_block.get("series", []))
    if not raw_stacks and isinstance(tbl, dict) and "stacks" in tbl:
        raw_stacks = tbl["stacks"]
    if not raw_stacks:
        raise ValueError("Stacked bar mode requires non-empty `stacks` (or `series`).")

    norm_100 = bool(force_100pct or cfg_block.get("normalize_100", False))
    scheme = cfg_block.get("color_scheme", "sandwich_stack")
    roles = [st.get("role") for st in raw_stacks]
    resolved_colors = ot.resolve_series_colors(len(raw_stacks), roles=roles, scheme=scheme)

    extracted_vals: List[Optional[List[float]]] = []
    for st in raw_stacks:
        v = st.get("values", st.get("y"))
        if v is None and tbl is not None and st.get("y_col") is not None:
            v = _extract_column_from_table(tbl, st["y_col"])
        extracted_vals.append(_as_float_list(v, f"stack[{st.get('name', '?')}]") if v is not None else None)

    if norm_100 and all(v is not None for v in extracted_vals):
        typed_vals = [v for v in extracted_vals if v is not None]
        normed_matrix = _normalize_stacks_to_100pct(typed_vals)
        extracted_vals = [row for row in normed_matrix]

    stack_style = theme.get("bar_style", {}).get("stacked_flat", {})
    ly_st_lbl = _extract_label_style_kwargs(cfg_block)
    show_st_default = bool(
        cfg_block.get("show_value_labels", ly_st_lbl["label_placement"] is not None)
    )
    default_st_vfmt = "{:.1f}%" if norm_100 else "{:.2f}"
    compiled_stacks: List[SeriesSpec] = []
    for idx, st in enumerate(raw_stacks):
        c_hex = ot.normalize_hex(st["color"]) if st.get("color") else resolved_colors[idx]
        vals = extracted_vals[idx]
        src_ref = None
        if cfg_block.get("input_file") or st.get("file") or st.get("y_col") is not None:
            src_ref = {
                "file": st.get("file") or cfg_block.get("input_file"),
                "sheet": st.get("sheet", cfg_block.get("sheet", 0)),
                "x_col": st.get("x_col", cfg_block.get("x_col", 0)),
                "y_col": st.get("y_col"),
            }
        st_lbl_kw = _extract_label_style_kwargs(st, cfg_block)
        st_meta = dict(st.get("meta") or {})
        if st_lbl_kw["_has_explicit_label_color"]:
            st_meta["_explicit_label_color"] = True
        eff_st_lcol = (
            st_lbl_kw["label_color"]
            if st_lbl_kw["_has_explicit_label_color"]
            else ot.compute_gradient_pair_and_label_color(c_hex).label_hex
        )
        eff_st_show = bool(st.get("show_value_labels", show_st_default or (st_lbl_kw["label_placement"] is not None)))
        eff_st_vfmt = st.get("value_format", cfg_block.get("value_format", default_st_vfmt))
        compiled_stacks.append(
            SeriesSpec(
                name=str(st.get("name", f"Component {idx + 1}")),
                x=categories if vals is not None and categories is not None else None,
                y=vals,
                role=st.get("role"),
                color=c_hex,
                gradient_top_color=None,
                gradient_bottom_color=None,
                label_color=eff_st_lcol,
                show_value_labels=eff_st_show,
                value_format=eff_st_vfmt,
                label_placement=st_lbl_kw["label_placement"],
                label_format=st_lbl_kw["label_format"],
                label_fontsize_pt=st_lbl_kw["label_fontsize_pt"],
                label_offset_y=st_lbl_kw["label_offset_y"],
                y_unit="%" if norm_100 else st.get("y_unit", cfg_block.get("y_unit")),
                source_ref=src_ref,
                meta=st_meta,
            )
        )

    mark_name = "bar_stacked_100pct" if norm_100 else "bar_stacked"
    layer = LayerSpec(
        layer_id=layer_id,
        mark=mark_name,
        y_axis=y_axis,
        series=compiled_stacks,
        categories=categories,
        color_scheme=scheme,
        palette_colors=[s.color for s in compiled_stacks if s.color],
        normalize_100=norm_100,
        divider_color=stack_style.get("divider_color", "#FFFFFF"),
        divider_linewidth_pt=float(stack_style.get("divider_linewidth_pt", 0.8)),
        edge_color="#FFFFFF",
        edge_linewidth_pt=0.8,
        show_value_labels=bool(show_st_default or any(s.show_value_labels for s in compiled_stacks)),
        value_label_size_pt=float(ly_st_lbl["label_fontsize_pt"] or cfg_block.get("value_label_size_pt", 18.0)),
        label_placement=ly_st_lbl["label_placement"],
        label_format=ly_st_lbl["label_format"],
        label_color=ly_st_lbl["label_color"],
        label_fontsize_pt=ly_st_lbl["label_fontsize_pt"],
        label_offset_y=ly_st_lbl["label_offset_y"],
        show_ribbon_links=bool(cfg_block.get("show_ribbon_links", cfg_block.get("ribbon_links", False))),
        origin_template="StackColP" if norm_100 else "STACKCOLUMN",
        origin_plot_type=213,
    )
    return layer, categories


def _compile_bar_stacked(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
    force_100pct: bool = False,
) -> FigureSpec:
    layer, categories = _compile_bar_stacked_layer(cfg, theme, loaded_tables, force_100pct=force_100pct)
    norm_100 = layer.normalize_100
    leg_style = cfg.get("legend_style", "corner_upper_left")
    if norm_100:
        default_ylim: Optional[Tuple[float, float]] = (
            (0.0, 130.0) if leg_style not in ("none", "above_frame", "outside_right") else (0.0, 100.0)
        )
    else:
        default_ylim = None
    ylim = tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else default_ylim

    x_ax = AxisSpec(
        which="x",
        label=cfg.get("x_label", ""),
        axis_kind="categorical",
        categories=categories,
    )
    y_ax = AxisSpec(
        which="y1",
        label=cfg.get("y_label", "Fraction (%)" if norm_100 else "Value"),
        unit="%" if norm_100 else cfg.get("y_unit"),
        axis_kind="quantitative",
        scale=cfg.get("y_scale", "linear"),
        limits=ylim,
        major_step=float(cfg["y_major_step"]) if cfg.get("y_major_step") is not None else (20.0 if norm_100 else None),
    )
    panel = PanelSpec(
        panel_id="panel_main",
        x_axis=x_ax,
        y1_axis=y_ax,
        layers=[layer],
        guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
        legend_style=leg_style,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
    )
    mode_name = "bar_stacked_100pct" if force_100pct else "bar_stacked"
    return FigureSpec(
        title=cfg.get("title", "Stacked_Column_100Pct" if norm_100 else "Stacked_Column"),
        mode=mode_name,
        style_preset=cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        template_override=cfg.get("template_override"),
        meta=dict(cfg.get("meta") or {}),
    )


def _compile_line_scatter_layer(
    block: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
    y_axis: str = "y1",
    layer_id: str = "curves_1",
    shared_x: Optional[List[Any]] = None,
    foreground_over_bars: bool = False,
    y2_axis_color: Optional[str] = None,
    mark_override: str = "line_scatter",
) -> LayerSpec:
    clean_prefix = bool(block.get("clean_sample_prefix", theme.get("clean_sample_prefix", True)))
    tbl = _lookup_loaded_table(loaded_tables, block.get("table_key"), block.get("input_file"), "main")
    raw_series = block.get("series", block.get("curves", []))
    if not raw_series:
        raise ValueError(f"Line/scatter layer '{layer_id}' requires non-empty `series` (or `curves`).")

    # Optional physical-relevance element filter (e.g. filter C 1s dual-Y lines to ['F', 'C'])
    relevant_elements = block.get("relevant_elements")
    if relevant_elements:
        rel_tokens = {str(el).strip().lower() for el in relevant_elements}
        filtered = [
            s for s in raw_series
            if any(
                str(s.get("element", "")).strip().lower() == tok
                or str(s.get("name", "")).strip().lower().startswith(tok)
                for tok in rel_tokens
            )
        ]
        if filtered:
            raw_series = filtered

    default_scheme = (
        "sequential_blue_red"
        if len(raw_series) > 5 and block.get("sequential", True)
        else block.get("color_scheme", "paired_semantic")
    )
    if foreground_over_bars and "color_scheme" not in block:
        # High-contrast dark foreground colors over stacked bars (#A02333 wine, #111111 ink, #3E86DE blue)
        fg_defaults = ["#A02333", "#111111", "#3E86DE", "#6579BE"]
        resolved_colors = [fg_defaults[i % len(fg_defaults)] for i in range(len(raw_series))]
    elif y_axis == "y2" and "color_scheme" not in block:
        if isinstance(theme.get("_custom_palette_override"), list) and theme["_custom_palette_override"]:
            cust = [ot.normalize_hex(c) for c in theme["_custom_palette_override"]]
            offset = 1 if len(cust) > 1 else 0
            resolved_colors = [cust[(i + offset) % len(cust)] for i in range(len(raw_series))]
        else:
            # Distinct dual-Y right-axis default palette led by canonical #A02333 wine red
            # (matching origin_renderer.py & origin_builder.py) so Y2 never collides with Y1 blue.
            y2_defaults = ["#A02333", "#D84B5C", "#E07A5F", "#6579BE", "#2E7D32"]
            if y2_axis_color:
                c0 = ot.normalize_hex(y2_axis_color)
                y2_defaults = [c0] + [c for c in y2_defaults if c != c0]
            resolved_colors = [y2_defaults[i % len(y2_defaults)] for i in range(len(raw_series))]
    elif isinstance(theme.get("_custom_palette_override"), list) and theme["_custom_palette_override"] and "color_scheme" not in block:
        cust = [ot.normalize_hex(c) for c in theme["_custom_palette_override"]]
        resolved_colors = [cust[i % len(cust)] for i in range(len(raw_series))]
    else:
        roles = [s.get("role") for s in raw_series]
        eff_scheme = theme.get("_color_scheme_override") or default_scheme
        resolved_colors = ot.resolve_series_colors(len(raw_series), roles=roles, scheme=eff_scheme)

    default_lw = float(theme.get("curve_linewidth", 3.0))
    eff_mark = str(mark_override or "line_scatter").strip().lower()
    block_marker_val = block.get("marker_style", block.get("marker"))
    line_only_blk = bool(block.get("line_only", False))
    if line_only_blk and block_marker_val is None and eff_mark != "scatter":
        block_marker_val = "none"
    default_marker = (
        "circle_solid"
        if (foreground_over_bars and block_marker_val is None)
        else (str(block_marker_val) if block_marker_val is not None else "circle_solid")
    )
    block_marker_every = _validate_marker_every(block.get("marker_every"), field_name=f"Layer '{layer_id}'.marker_every")

    compiled: List[SeriesSpec] = []
    for idx, s_item in enumerate(raw_series):
        s_tbl = _lookup_loaded_table(loaded_tables, s_item.get("table_key"), s_item.get("file")) or tbl
        xv = s_item.get("x", shared_x)
        if xv is None and s_tbl is not None and (s_item.get("x_col") is not None or block.get("x_col") is not None):
            xv = _extract_column_from_table(s_tbl, s_item.get("x_col", block.get("x_col")))
        yv = s_item.get("y", s_item.get("values"))
        if yv is None and s_tbl is not None and s_item.get("y_col") is not None:
            yv = _extract_column_from_table(s_tbl, s_item["y_col"])
        yerr = s_item.get("y_err", s_item.get("errors"))
        s_yerr_col = s_item.get("y_err_col", s_item.get("yerr_col"))
        if yerr is None and s_tbl is not None and s_yerr_col is not None:
            if s_item.get("y_col") is not None:
                yc_nm_l = _resolve_table_column_name(s_tbl, s_item["y_col"])
                ec_nm_l = _resolve_table_column_name(s_tbl, s_yerr_col)
                if yc_nm_l and ec_nm_l and not error_col_unit_compatible(ec_nm_l, yc_nm_l):
                    raise ValueError(
                        f"ERR_UNIT_MISMATCH: error column '{ec_nm_l}' physical unit conflicts with value column '{yc_nm_l}'."
                    )
            yerr = _extract_column_from_table(s_tbl, s_yerr_col)

        c_hex = ot.normalize_hex(s_item["color"]) if s_item.get("color") else resolved_colors[idx]
        fill_base_flag = bool(
            s_item.get(
                "fill_to_baseline",
                block.get("fill_to_baseline", eff_mark == "line_band" and s_item.get("y_low") is None and s_item.get("y_high") is None),
            )
        )
        role_tok_ls = str(s_item.get("role") or "").strip().lower()
        is_smooth_spectral_role = fill_base_flag or role_tok_ls in ("baseline", "component", "fit", "envelope")
        s_marker_val = s_item.get("marker_style", s_item.get("marker"))
        if s_marker_val is not None:
            m_style = str(s_marker_val)
        elif block_marker_val is not None:
            m_style = str(block_marker_val)
        elif is_smooth_spectral_role:
            m_style = "none"
        else:
            m_style = default_marker
        l_style = s_item.get("line_style", "none" if eff_mark == "scatter" else "solid")
        s_marker_every = _validate_marker_every(
            s_item.get("marker_every", block_marker_every),
            field_name=f"Series '{s_item.get('name', idx + 1)}'.marker_every",
        )

        src_ref = None
        if block.get("input_file") or s_item.get("file") or s_item.get("y_col") is not None:
            src_ref = {
                "file": s_item.get("file") or block.get("input_file"),
                "sheet": s_item.get("sheet", block.get("sheet", 0)),
                "x_col": s_item.get("x_col", block.get("x_col", 0)),
                "y_col": s_item.get("y_col"),
                "y_err_col": s_yerr_col,
            }

        s_lbl_kw = _extract_label_style_kwargs(s_item, block)
        s_meta_ls = dict(s_item.get("meta", {}))
        if "skip_legend" in s_item:
            s_meta_ls["skip_legend"] = bool(s_item["skip_legend"])
        if s_lbl_kw["_has_explicit_label_color"]:
            s_meta_ls["_explicit_label_color"] = True
        eff_ls_lcol = (
            s_lbl_kw["label_color"]
            if s_lbl_kw["_has_explicit_label_color"]
            else ot.compute_gradient_pair_and_label_color(c_hex).label_hex
        )
        eff_ls_show = bool(
            s_item.get(
                "show_value_labels",
                block.get("show_value_labels", s_lbl_kw["label_placement"] is not None),
            )
        )
        eff_ls_vfmt = s_item.get("value_format", block.get("value_format", "{:.2f}"))
        if s_lbl_kw["label_format"] is not None and "value_format" not in s_item and "value_format" not in block:
            raw_lf_ls = str(s_lbl_kw["label_format"]).strip()
            eff_ls_vfmt = raw_lf_ls if raw_lf_ls.startswith("{") else ("{:" + raw_lf_ls.lstrip(":") + "}")
        eff_fill_alpha = s_item.get("fill_alpha")
        if fill_base_flag and eff_fill_alpha is None:
            eff_fill_alpha = float(block.get("fill_alpha", 0.28))

        eff_fill_axis = str(s_item.get("fill_axis", block.get("fill_axis", "y")) or "y").strip().lower()
        raw_fill_base = s_item.get("fill_baseline", block.get("fill_baseline"))
        eff_fill_base = float(raw_fill_base) if raw_fill_base is not None else None
        raw_bbr_s = s_item.get("break_before_rows", block.get("break_before_rows"))
        eff_bbr_s: Optional[List[int]] = None
        if raw_bbr_s is not None:
            if not isinstance(raw_bbr_s, (list, tuple)):
                raise ValueError(f"Line/scatter series '{idx}' break_before_rows must be a list of non-negative integers.")
            eff_bbr_s = []
            for r_b in raw_bbr_s:
                if isinstance(r_b, bool) or not isinstance(r_b, numbers.Integral) or int(r_b) < 0:
                    raise ValueError(
                        f"Line/scatter series '{idx}' break_before_rows requires non-negative integer indices (no bool/float), got {r_b!r}."
                    )
                eff_bbr_s.append(int(r_b))

        compiled.append(
            SeriesSpec(
                name=ot.clean_semantic_sample_name(s_item.get("name", f"Curve {idx + 1}"), clean_prefix),
                x=xv,
                y=yv,
                y_err=yerr,
                y_low=s_item.get("y_low"),
                y_high=s_item.get("y_high"),
                role=s_item.get("role"),
                color=c_hex,
                label_color=eff_ls_lcol,
                line_style=l_style,
                line_width_pt=float(s_item.get("line_width_pt", default_lw)),
                marker_style=m_style,
                marker_size_pt=float(s_item.get("marker_size_pt", 7.5)),
                marker_every=s_marker_every,
                fill_alpha=eff_fill_alpha,
                fill_to_baseline=fill_base_flag,
                fill_axis=eff_fill_axis,
                fill_baseline=eff_fill_base,
                break_before_rows=eff_bbr_s,
                baseline_ref=(str(s_item["baseline_ref"]).strip() if s_item.get("baseline_ref") is not None else None),
                stack_group=(
                    str(s_item.get("stack_group", block.get("stack_group"))).strip()
                    if s_item.get("stack_group", block.get("stack_group")) is not None
                    else None
                ),
                show_value_labels=eff_ls_show,
                value_format=eff_ls_vfmt,
                label_placement=s_lbl_kw["label_placement"],
                label_format=s_lbl_kw["label_format"],
                label_fontsize_pt=s_lbl_kw["label_fontsize_pt"],
                label_offset_y=s_lbl_kw["label_offset_y"],
                x_unit=s_item.get("x_unit", block.get("x_unit")),
                y_unit=s_item.get("y_unit", block.get("y_unit")),
                source_ref=src_ref,
                meta=s_meta_ls,
            )
        )

    has_markers = any(s.marker_style != "none" for s in compiled)
    has_lines = any(s.line_style != "none" for s in compiled)
    plot_id = 202 if (has_markers and has_lines) else (201 if has_markers else 200)
    ly_ls_lbl = _extract_label_style_kwargs(block)

    return LayerSpec(
        layer_id=layer_id,
        mark=eff_mark,
        y_axis=y_axis,
        series=compiled,
        color_scheme=default_scheme,
        palette_colors=[s.color for s in compiled if s.color],
        show_value_labels=bool(block.get("show_value_labels", any(s.show_value_labels for s in compiled))),
        value_label_size_pt=float(ly_ls_lbl["label_fontsize_pt"] or block.get("value_label_size_pt", 19.0)),
        label_placement=ly_ls_lbl["label_placement"],
        label_format=ly_ls_lbl["label_format"],
        label_color=ly_ls_lbl["label_color"],
        label_fontsize_pt=ly_ls_lbl["label_fontsize_pt"],
        label_offset_y=ly_ls_lbl["label_offset_y"],
        origin_plot_type=plot_id,
        marker_every=block_marker_every,
    )


def _compute_auto_zero_aligned_limits(layer: LayerSpec, default_top_pad: float = 1.12) -> Optional[Tuple[float, float]]:
    if layer.mark == "bar_stacked_100pct":
        return (0.0, 100.0)
    if layer.mark == "bar_stacked":
        if all(s.y is not None for s in layer.series):
            n_pts = len(layer.series[0].y or [])
            totals = [sum((s.y or [0.0])[i] for s in layer.series) for i in range(n_pts)]
            if totals:
                return (0.0, max(totals) * default_top_pad)
        return None
    all_vals: List[float] = []
    for s in layer.series:
        if s.y:
            all_vals.extend(s.y)
    if not all_vals:
        return None
    min_v, max_v = min(all_vals), max(all_vals)
    if min_v >= 0.0:
        hi = max_v * default_top_pad if max_v > 0 else 1.0
        return (0.0, float(hi))
    return None


def _validate_limits_pair(lims_raw: Any, *, field_name: str) -> Tuple[float, float]:
    """Validate an axis `limits` 2-tuple strictly, rejecting bad lengths, bools, None, and non-finite values."""
    if not isinstance(lims_raw, (list, tuple)) or len(lims_raw) != 2:
        raise ValueError(f"{field_name} must have 2 elements, got {lims_raw!r}")
    if (
        isinstance(lims_raw[0], bool)
        or isinstance(lims_raw[1], bool)
        or lims_raw[0] is None
        or lims_raw[1] is None
    ):
        raise ValueError(f"{field_name} elements must be numeric, not bool/None: {lims_raw!r}")
    try:
        v0, v1 = float(lims_raw[0]), float(lims_raw[1])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} elements must be numeric: {lims_raw!r}") from exc
    if not (math.isfinite(v0) and math.isfinite(v1)):
        raise ValueError(f"{field_name} must be finite, got {lims_raw!r}")
    return v0, v1


def _compile_dual_y_combo(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    clean_prefix = bool(cfg.get("clean_sample_prefix", theme.get("clean_sample_prefix", True)))
    align_zero = bool(cfg.get("align_zero", True))
    shared_x = cfg.get("x", cfg.get("categories"))
    if shared_x is not None and all(isinstance(v, str) for v in shared_x):
        shared_x = [ot.clean_semantic_sample_name(v, clean_prefix) for v in shared_x]

    left_cfg = dict(cfg.get("left_y", {}))
    right_cfg = dict(cfg.get("right_y", {}))
    if not left_cfg or not right_cfg:
        raise ValueError("Mode 'dual_y_combo' requires both `left_y` and `right_y` blocks.")

    for side_cfg in (left_cfg, right_cfg):
        if "input_file" not in side_cfg and "input_file" in cfg:
            side_cfg["input_file"] = cfg["input_file"]
        if "sheet" not in side_cfg and "sheet" in cfg:
            side_cfg["sheet"] = cfg["sheet"]
        if "x_col" not in side_cfg and "x_col" in cfg:
            side_cfg["x_col"] = cfg["x_col"]
        if shared_x is not None and "categories" not in side_cfg and all(isinstance(v, str) for v in shared_x):
            side_cfg["categories"] = shared_x

    left_geom = str(left_cfg.get("geom", left_cfg.get("mark", "line_scatter"))).lower()
    right_geom = str(right_cfg.get("geom", right_cfg.get("mark", "line_scatter"))).lower()
    has_bar_bg = any("bar" in g for g in (left_geom, right_geom))

    def _build_side_layer(side_block: Dict[str, Any], y_target: str, lid: str) -> Tuple[LayerSpec, Optional[List[str]]]:
        geom = str(side_block.get("geom", side_block.get("mark", "line_scatter"))).lower()
        if geom in ("bar_stacked", "bar_stacked_100pct"):
            return _compile_bar_stacked_layer(
                side_block,
                theme,
                loaded_tables,
                force_100pct=(geom == "bar_stacked_100pct"),
                y_axis=y_target,
                layer_id=lid,
            )
        if geom == "bar_grouped_gradient":
            sub_fig = _compile_bar_grouped_gradient(
                {**side_block, "output_dir": cfg.get("output_dir")}, theme, loaded_tables
            )
            ly = sub_fig.panels[0].layers[0]
            ly.y_axis = y_target
            ly.layer_id = lid
            return ly, ly.categories
        ly_line = _compile_line_scatter_layer(
            side_block,
            theme,
            loaded_tables,
            y_axis=y_target,
            layer_id=lid,
            shared_x=shared_x,
            foreground_over_bars=has_bar_bg,
        )
        cats = [str(v) for v in shared_x] if shared_x and all(isinstance(v, str) for v in shared_x) else None
        return ly_line, cats

    left_layer, left_cats = _build_side_layer(left_cfg, "y1", "left_y1_layer")
    right_layer, right_cats = _build_side_layer(right_cfg, "y2", "right_y2_layer")

    # Render stacked/bar layers behind foreground line_scatter layers!
    # Identify which side is the stacked-bar background.
    _right_is_bar_bg = "bar" in right_layer.mark and left_layer.mark == "line_scatter"
    _left_is_bar_bg  = "bar" in left_layer.mark  and right_layer.mark == "line_scatter"
    ordered_layers = (
        [right_layer, left_layer]
        if _right_is_bar_bg
        else [left_layer, right_layer]
    )

    # Soften stacked/bar background palette lightly (8% white) so segments remain crisp and distinct
    # while foreground lines (#A02333, #111111) stand out clearly.
    _WHITE_SOFTEN = 0.08
    if _right_is_bar_bg or _left_is_bar_bg:
        _bar_layer = right_layer if _right_is_bar_bg else left_layer
        for _s in _bar_layer.series:
            if _s.color:
                _s.color = ot.mix_hex(_s.color, "#FFFFFF", _WHITE_SOFTEN)
            if _s.gradient_top_color:
                _s.gradient_top_color = ot.mix_hex(_s.gradient_top_color, "#FFFFFF", _WHITE_SOFTEN)
            if _s.gradient_bottom_color:
                _s.gradient_bottom_color = ot.mix_hex(_s.gradient_bottom_color, "#FFFFFF", _WHITE_SOFTEN)

    cats = right_cats or left_cats
    is_categorical_x = cats is not None or has_bar_bg
    x_ax = AxisSpec(
        which="x",
        label=cfg.get("x_label", ""),
        unit=cfg.get("x_unit"),
        axis_kind="categorical" if is_categorical_x else "quantitative",
        scale=cfg.get("x_scale", "linear"),
        limits=tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else None,
        categories=cats,
    )

    left_color = ot.normalize_hex(left_cfg.get("axis_color", "#111111"))
    # Bind right Y axis color to explicit right_y.axis_color, or primary semantic color of right layer
    if right_cfg.get("axis_color"):
        right_color = ot.normalize_hex(right_cfg["axis_color"])
    elif right_layer.mark in ("bar_stacked", "bar_stacked_100pct"):
        right_color = "#3E86DE"
    else:
        right_color = right_layer.series[0].color or "#D84B5C"

    def _side_cfg_is_inverted(side_c: Dict[str, Any], *, side_name: str) -> bool:
        lims_c = side_c.get("limits")
        if lims_c is not None:
            v0, v1 = _validate_limits_pair(lims_c, field_name=f"{side_name}.limits")
            if v0 > v1:
                return True
        return bool(side_c.get("invert", False))

    left_invert = _side_cfg_is_inverted(left_cfg, side_name="left_y")
    right_invert = _side_cfg_is_inverted(right_cfg, side_name="right_y")
    if left_invert != right_invert:
        if "align_zero" in cfg and bool(cfg.get("align_zero")):
            raise ValueError(
                "align_zero=True is incompatible with inverting only one Y axis in 'dual_y_combo'; "
                "set align_zero=False or invert both Y axes."
            )
        align_zero = False

    left_hr = left_cfg.get("y_headroom_pct", cfg.get("y_headroom_pct"))
    right_hr = right_cfg.get("y_headroom_pct", cfg.get("y_headroom_pct"))
    # Never pre-bake (0, 100) / positive top-pad limits when inverted or when explicit y_headroom_pct is active,
    # otherwise visual-top headroom & inverted legend padding would be skipped.
    y1_lims = (
        _validate_limits_pair(left_cfg["limits"], field_name="left_y.limits")
        if left_cfg.get("limits") is not None
        else (
            _compute_auto_zero_aligned_limits(left_layer)
            if (align_zero and not left_invert and left_hr is None)
            else None
        )
    )
    y2_lims = (
        _validate_limits_pair(right_cfg["limits"], field_name="right_y.limits")
        if right_cfg.get("limits") is not None
        else (
            _compute_auto_zero_aligned_limits(right_layer)
            if (align_zero and not right_invert and right_hr is None)
            else None
        )
    )
    if align_zero:
        def _include_zero_preserve_order(
            lims_in: Optional[Tuple[Any, ...]], *, field_name: str
        ) -> Optional[Tuple[float, float]]:
            if lims_in is None:
                return None
            v0, v1 = _validate_limits_pair(lims_in, field_name=field_name)
            lo_v, hi_v = min(v0, v1), max(v0, v1)
            if lo_v > 0.0:
                lo_v = 0.0
            elif hi_v < 0.0:
                hi_v = 0.0
            return (hi_v, lo_v) if v0 > v1 else (lo_v, hi_v)

        y1_lims = _include_zero_preserve_order(y1_lims, field_name="left_y.limits")
        y2_lims = _include_zero_preserve_order(y2_lims, field_name="right_y.limits")

    y1_ax = AxisSpec(
        which="y1",
        label=left_cfg.get("label", "Left Y"),
        unit=left_cfg.get("unit"),
        axis_kind="dual_y_left",
        scale=left_cfg.get("scale", "linear"),
        limits=y1_lims,
        invert=left_invert,
        color=left_color,
        align_zero=align_zero,
        y_headroom_pct=left_hr,
        tick_policy=ot.resolve_axis_tick_policy(
            "dual_y_left",
            left_cfg.get("scale", "linear"),
            left_axis_color=left_color,
            right_axis_color=right_color,
        ),
    )
    y2_ax = AxisSpec(
        which="y2",
        label=right_cfg.get("label", "Right Y"),
        unit=right_cfg.get("unit"),
        axis_kind="dual_y_right",
        scale=right_cfg.get("scale", "linear"),
        limits=y2_lims,
        invert=right_invert,
        color=right_color,
        align_zero=align_zero,
        y_headroom_pct=right_hr,
        tick_policy=ot.resolve_axis_tick_policy(
            "dual_y_right",
            right_cfg.get("scale", "linear"),
            right_axis_color=right_color,
            left_axis_color=left_color,
        ),
    )

    panel = PanelSpec(
        panel_id="panel_dual_y",
        x_axis=x_ax,
        y1_axis=y1_ax,
        y2_axis=y2_ax,
        layers=ordered_layers,
        guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
        align_zero=align_zero,
        legend_style=cfg.get("legend_style", "interior_top_dual"),
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
    )

    return FigureSpec(
        title=cfg.get("title", "Dual_Y_Combo"),
        mode="dual_y_combo",
        style_preset=cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        template_override=cfg.get("template_override"),
        meta=dict(cfg.get("meta") or {}),
    )


def _compile_curve_with_inset(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    main_block = cfg.get("main", cfg)
    main_layer = _compile_line_scatter_layer(
        main_block,
        theme,
        loaded_tables,
        y_axis="y1",
        layer_id="main_curves",
    )
    eq_aspect = bool(main_block.get("equal_aspect", cfg.get("equal_aspect", False)))

    x_lims = tuple(main_block["x_limits"]) if main_block.get("x_limits") is not None else None
    y_lims = tuple(main_block["y_limits"]) if main_block.get("y_limits") is not None else None
    eq_step: Optional[float] = None
    if eq_aspect and x_lims is None and y_lims is None:
        xs = [float(v) for s in main_layer.series for v in (s.x or []) if isinstance(v, (int, float))]
        ys = [float(v) for s in main_layer.series for v in (s.y or [])]
        if xs and ys:
            x_lims, y_lims, eq_step = compute_isometric_4_3_bounds(xs, ys)

    y_kind = main_block.get("y_axis_kind", "quantitative")
    x_ax = AxisSpec(
        which="x",
        label=main_block.get("x_label", cfg.get("x_label", "X")),
        unit=main_block.get("x_unit"),
        axis_kind="quantitative",
        scale=main_block.get("x_scale", "linear"),
        limits=x_lims,
        major_step=main_block.get("x_step", eq_step),
        invert=bool(main_block.get("invert_x", False)),
    )
    y_ax = AxisSpec(
        which="y1",
        label=main_block.get("y_label", cfg.get("y_label", "Y")),
        unit=main_block.get("y_unit"),
        axis_kind=y_kind,
        scale=main_block.get("y_scale", "linear"),
        limits=y_lims,
        major_step=main_block.get("y_step", eq_step),
    )

    raw_insets = cfg.get("insets")
    if raw_insets is None and cfg.get("inset") is not None:
        raw_insets = [cfg["inset"]]
    if not raw_insets:
        raise ValueError("Mode 'curve_with_inset' requires `insets` (or `inset`).")

    compiled_insets: List[InsetSpec] = []
    for idx, ins_cfg in enumerate(raw_insets):
        ins_mode = str(ins_cfg.get("mode", "zoom")).lower()
        bbox = tuple(ins_cfg.get("bbox_pct", [46.0, 8.0, 46.0, 44.0]))
        ins_eq = bool(ins_cfg.get("equal_aspect", eq_aspect if ins_mode == "zoom" else False))
        ins_xlim = tuple(ins_cfg["xlim"]) if ins_cfg.get("xlim") is not None else None
        ins_ylim = tuple(ins_cfg["ylim"]) if ins_cfg.get("ylim") is not None else None

        if ins_mode in ("subchart", "subpanel", "custom"):
            sub_block = ins_cfg.get("sub_spec", ins_cfg)
            sub_mark = str(sub_block.get("mark") or sub_block.get("mode") or "line_scatter").strip().lower()
            if sub_mark == "bar_grouped_gradient":
                sub_fig_in = _compile_bar_grouped_gradient(sub_block, theme, loaded_tables)
                sub_layer = sub_fig_in.panels[0].layers[0]
                sub_layer.layer_id = f"inset_{idx + 1}_sub"
            elif sub_mark in ("bar_stacked", "bar_stacked_100pct"):
                sub_layer, _ = _compile_bar_stacked_layer(
                    sub_block,
                    theme,
                    loaded_tables,
                    force_100pct=(sub_mark == "bar_stacked_100pct"),
                    y_axis="y1",
                    layer_id=f"inset_{idx + 1}_sub",
                )
            else:
                sub_layer = _compile_line_scatter_layer(
                    sub_block, theme, loaded_tables, y_axis="y1", layer_id=f"inset_{idx + 1}_sub"
                )
            ins_layers = [sub_layer]
            ins_x_label = sub_block.get("x_label", ins_cfg.get("x_label", ""))
            ins_y_label = sub_block.get("y_label", ins_cfg.get("y_label", ""))
        else:
            # Zoom mode clones main curves (with slightly smaller markers); include compact axis titles on large >=40% insets
            zoom_series = [copy.deepcopy(s) for s in main_layer.series]
            for zs in zoom_series:
                zs.marker_size_pt = max(3.5, zs.marker_size_pt * 0.72)
            ins_layers = [
                LayerSpec(
                    layer_id=f"inset_{idx + 1}_zoom",
                    mark="line_scatter",
                    y_axis="y1",
                    series=zoom_series,
                    color_scheme=main_layer.color_scheme,
                    palette_colors=list(main_layer.palette_colors),
                    origin_plot_type=main_layer.origin_plot_type,
                )
            ]
            default_ins_xl = x_ax.label if bbox[2] >= 40.0 else ""
            default_ins_yl = y_ax.label if bbox[3] >= 40.0 else ""
            ins_x_label = ins_cfg.get("x_label", default_ins_xl)
            ins_y_label = ins_cfg.get("y_label", default_ins_yl)

        compiled_insets.append(
            InsetSpec(
                inset_id=ins_cfg.get("inset_id", f"inset_{idx + 1}"),
                mode=ins_mode,
                bbox_pct=bbox,
                xlim=ins_xlim,
                ylim=ins_ylim,
                equal_aspect=ins_eq,
                show_zoom_box=bool(ins_cfg.get("show_zoom_box", ins_mode == "zoom")),
                zoom_box_color=ins_cfg.get("zoom_box_color", "#6579BE"),
                background_color="#FFFFFF",
                box_linewidth_pt=float(ins_cfg.get("box_linewidth_pt", 1.6)),
                x_axis=AxisSpec(
                    which="x",
                    label=ins_x_label,
                    axis_kind="inset",
                    scale=ins_cfg.get("x_scale", x_ax.scale if ins_mode == "zoom" else "linear"),
                    limits=ins_xlim,
                ),
                y_axis=AxisSpec(
                    which="y1",
                    label=ins_y_label,
                    axis_kind="inset",
                    scale=ins_cfg.get("y_scale", y_ax.scale if ins_mode == "zoom" else "linear"),
                    limits=ins_ylim,
                ),
                layers=ins_layers,
                guides=_build_guides_from_cfg(ins_cfg.get("guides", []), theme),
            )
        )

    panel = PanelSpec(
        panel_id="panel_main",
        x_axis=x_ax,
        y1_axis=y_ax,
        layers=[main_layer],
        insets=compiled_insets,
        guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
        equal_aspect=eq_aspect,
        legend_style=cfg.get("legend_style", "corner_upper_left"),
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
    )

    return FigureSpec(
        title=cfg.get("title", "Curve_With_Inset"),
        mode="curve_with_inset",
        style_preset=cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET),
        theme=theme,
        width_mm=140.0,
        height_mm=108.0,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        template_override=cfg.get("template_override"),
        meta=dict(cfg.get("meta") or {}),
    )


def _compile_electrochem_kinetics(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    subtype = str(cfg.get("subtype", "pulse_align")).strip().lower()
    if subtype not in SUPPORTED_KINETICS_SUBTYPES:
        raise ValueError(
            f"Unsupported electrochem_kinetics subtype {subtype!r}; expected one of {SUPPORTED_KINETICS_SUBTYPES}"
        )

    if subtype == "pulse_align":
        pulse_block = copy.deepcopy(cfg)
        raw_curves = pulse_block.get("series", pulse_block.get("curves", []))
        # Apply inline zero-time shift if t_pulse_start is specified on raw curves
        t0_global = cfg.get("t_pulse_start")
        for c_item in raw_curves:
            t0 = c_item.get("t_pulse_start", t0_global)
            if t0 is not None and c_item.get("x") is not None and not c_item.get("already_aligned", False):
                c_item["x"] = [round(float(tv) - float(t0), 6) for tv in c_item["x"]]
        pulse_block["series"] = raw_curves
        if "marker_style" not in pulse_block:
            pulse_block["marker_style"] = "none"

        layer = _compile_line_scatter_layer(
            pulse_block, theme, loaded_tables, y_axis="y1", layer_id="pulse_curves"
        )
        guides = _build_guides_from_cfg(cfg.get("guides", []), theme)
        for sp in cfg.get("span_annotations", []):
            guides.append(
                GuideSpec(
                    kind=sp.get("kind", "span_v"),
                    axis="y1",
                    start=sp["start"],
                    end=sp["end"],
                    anchor_pos=sp.get("anchor_pos", sp.get("x", 0.0)),
                    label=str(sp.get("label", "")),
                    color=sp.get("color", "#D84B5C"),
                    line_style="solid",
                    line_width_pt=1.8,
                )
            )
        # Merge precomputed pulse decomposition guides from loaded_tables if available
        pulse_tbl = _lookup_loaded_table(loaded_tables, "pulse_decomposition", "main")
        summary_metrics: Dict[str, Any] = {}
        if isinstance(pulse_tbl, dict):
            for m_key in ("v_before", "v_instant", "v_pulse_end", "v_final", "delta_v0_app", "delta_v_slow_app"):
                if m_key in pulse_tbl:
                    summary_metrics[m_key] = pulse_tbl[m_key]
            if not guides and "guides" in pulse_tbl:
                guides.extend(_build_guides_from_cfg(pulse_tbl["guides"], theme))

        panel = PanelSpec(
            panel_id="panel_pulse",
            x_axis=AxisSpec(
                which="x",
                label=cfg.get("x_label", "Time (s)"),
                unit="s",
                axis_kind="quantitative",
                scale="linear",
                limits=tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else None,
            ),
            y1_axis=AxisSpec(
                which="y1",
                label=cfg.get("y_label", "Voltage (V)"),
                unit="V",
                axis_kind="quantitative",
                scale="linear",
                limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else None,
            ),
            layers=[layer],
            guides=guides,
            legend_style=cfg.get("legend_style", "corner_upper_left"),
            box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        )
        return FigureSpec(
            title=cfg.get("title", "Short_Pulse_Voltage_Alignment"),
            mode="electrochem_kinetics",
            subtype="pulse_align",
            style_preset=cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET),
            theme=theme,
            panels=[panel],
            output_dir=cfg.get("output_dir"),
            build_opju=bool(cfg.get("build_opju", True)),
            summary_metrics=summary_metrics,
        )

    if subtype == "galvanostatic_dqdv":
        qv_block = copy.deepcopy(cfg)
        if "marker_style" not in qv_block:
            qv_block["marker_style"] = "none"
        qv_layer = _compile_line_scatter_layer(
            qv_block, theme, loaded_tables, y_axis="y1", layer_id="galvanostatic_qv"
        )

        # Build dQ/dV series from explicit dqdv_series, loaded_tables, or inline Q-V arrays
        dqdv_raw = cfg.get("dqdv_series", [])
        dqdv_tbl = _lookup_loaded_table(loaded_tables, "dq_dv", "dqdv")
        peak_guides: List[GuideSpec] = _build_guides_from_cfg(cfg.get("dqdv_guides", []), theme)
        summary_peaks: Dict[str, List[float]] = {}

        if not dqdv_raw and isinstance(dqdv_tbl, dict) and "voltage_v" in dqdv_tbl and "dq_dv" in dqdv_tbl:
            dqdv_raw = [
                {
                    "name": qv_layer.series[0].name,
                    "x": dqdv_tbl["voltage_v"],
                    "y": dqdv_tbl["dq_dv"],
                    "color": qv_layer.series[0].color,
                }
            ]
            if dqdv_tbl.get("peak_positions"):
                summary_peaks[qv_layer.series[0].name] = list(dqdv_tbl["peak_positions"])

        if not dqdv_raw:
            derived_list: List[Dict[str, Any]] = []
            for s_qv in qv_layer.series:
                if s_qv.x is not None and s_qv.y is not None and len(s_qv.x) >= 4:
                    v_mid, dqdv_vals, pks = _compute_inline_dq_dv(
                        [float(v) for v in s_qv.x], s_qv.y
                    )
                    derived_list.append(
                        {"name": s_qv.name, "x": v_mid, "y": dqdv_vals, "color": s_qv.color}
                    )
                    summary_peaks[s_qv.name] = pks
                    if pks and not peak_guides:
                        peak_guides.append(
                            GuideSpec(
                                kind="vline",
                                value=pks[0],
                                label=f"{pks[0]:.2f} V",
                                color=s_qv.color or "#D84B5C",
                                line_style="dashed",
                            )
                        )
                else:
                    derived_list.append(
                        {
                            "name": s_qv.name,
                            "color": s_qv.color,
                            "file": (s_qv.source_ref or {}).get("file"),
                            "meta": {"derive": "compute_dq_dv"},
                        }
                    )
            dqdv_raw = derived_list

        dqdv_layer = _compile_line_scatter_layer(
            {"series": dqdv_raw, "marker_style": "none"},
            theme,
            loaded_tables,
            y_axis="y1",
            layer_id="differential_dqdv",
        )

        comp_profile = theme.get("composite_print_profile", {})
        box_lw = float(comp_profile.get("box_linewidth_pt", 2.2))
        panel_qv = PanelSpec(
            panel_id="panel_a_qv",
            tag="a",
            row=0,
            col=0,
            x_axis=AxisSpec(
                which="x",
                label=cfg.get("x_label", "Specific Capacity (mAh g^-1)"),
                unit="mAh g^-1",
                axis_kind="quantitative",
            ),
            y1_axis=AxisSpec(
                which="y1",
                label=cfg.get("y_label", "Voltage (V)"),
                unit="V",
                axis_kind="quantitative",
            ),
            layers=[qv_layer],
            guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
            box_linewidth_pt=box_lw,
        )
        panel_dqdv = PanelSpec(
            panel_id="panel_b_dqdv",
            tag="b",
            row=0,
            col=1,
            x_axis=AxisSpec(
                which="x",
                label=cfg.get("dqdv_x_label", "Voltage (V)"),
                unit="V",
                axis_kind="quantitative",
            ),
            y1_axis=AxisSpec(
                which="y1",
                label=cfg.get("dqdv_y_label", "dQ/dV (mAh g^-1 V^-1)"),
                unit="mAh g^-1 V^-1",
                axis_kind="quantitative",
            ),
            layers=[dqdv_layer],
            guides=peak_guides,
            box_linewidth_pt=box_lw,
        )
        return FigureSpec(
            title=cfg.get("title", "Galvanostatic_and_dQdV"),
            mode="electrochem_kinetics",
            subtype="galvanostatic_dqdv",
            style_preset=cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET),
            theme=theme,
            nrows=1,
            ncols=2,
            width_ratios=[1.0, 1.0],
            height_ratios=[1.0],
            width_mm=180.0,
            height_mm=86.0,
            panels=[panel_qv, panel_dqdv],
            output_dir=cfg.get("output_dir"),
            build_opju=bool(cfg.get("build_opju", True)),
            summary_metrics={"dq_dv_peaks_V": summary_peaks} if summary_peaks else {},
        )

    # subtype == "ragone" (Linear Power by default for high-power extension, or log10 when specified)
    ragone_block = copy.deepcopy(cfg)
    if "marker_style" not in ragone_block:
        ragone_block["marker_style"] = "sphere_3d"
    layer_ragone = _compile_line_scatter_layer(
        ragone_block, theme, loaded_tables, y_axis="y1", layer_id="ragone_curves"
    )
    rag_x_scale = str(cfg.get("x_scale", "log10" if cfg.get("log_axes") else "linear"))
    rag_y_scale = str(cfg.get("y_scale", "log10" if cfg.get("log_axes") else "linear"))
    panel_ragone = PanelSpec(
        panel_id="panel_ragone",
        x_axis=AxisSpec(
            which="x",
            label=cfg.get("x_label", "Power Density (W kg^-1)"),
            unit="W kg^-1",
            axis_kind="quantitative",
            scale=rag_x_scale,
            limits=tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else None,
        ),
        y1_axis=AxisSpec(
            which="y1",
            label=cfg.get("y_label", "Energy Density (Wh kg^-1)"),
            unit="Wh kg^-1",
            axis_kind="quantitative",
            scale=rag_y_scale,
            limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else None,
        ),
        layers=[layer_ragone],
        guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
        legend_style=cfg.get("legend_style", "corner_upper_left"),
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
    )
    return FigureSpec(
        title=cfg.get("title", "Ragone_Energy_Power"),
        mode="electrochem_kinetics",
        subtype="ragone",
        style_preset=cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET),
        theme=theme,
        panels=[panel_ragone],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
    )


def _resolve_2d_continuous_colormap(
    cfg: Mapping[str, Any],
    *,
    default_scheme: str,
) -> Tuple[str, List[str], bool]:
    """
    Canonical SSOT 2D continuous colormap & diverging zero-centering resolver shared across
    `_compile_contour_pseudocolor_2d` and `_compile_matrix_heatmap_new`.
    """
    raw_cs = str(cfg.get("color_scheme") or cfg.get("colormap") or default_scheme).strip().lower()
    if (
        raw_cs in ("blue_white_red", "bwr", "diverging", "coolwarm", "diverging_blue_white_red")
        or "diverging" in raw_cs
        or "blue_white_red" in raw_cs
    ):
        color_scheme = "diverging_blue_white_red"
    elif raw_cs in ("pseudocolor_zero_white", "zero_white", "pseudocolor"):
        color_scheme = "pseudocolor_zero_white"
    elif raw_cs in ot.VALID_COLOR_SCHEMES:
        color_scheme = raw_cs
    else:
        color_scheme = default_scheme if default_scheme in ot.VALID_COLOR_SCHEMES else "pseudocolor_zero_white"

    implied_diverging = (
        color_scheme == "diverging_blue_white_red"
        or "diverging" in raw_cs
        or "blue_white_red" in raw_cs
    )
    if cfg.get("center_zero") is not None:
        center_zero = bool(cfg.get("center_zero"))
    elif cfg.get("diverging") is not None:
        center_zero = bool(cfg.get("diverging"))
    else:
        center_zero = bool(implied_diverging)

    raw_custom_stops = cfg.get("palette_colors") or cfg.get("color_stops")
    custom_stops = (
        [ot.normalize_hex(str(c)) for c in raw_custom_stops if str(c or "").strip()]
        if isinstance(raw_custom_stops, (list, tuple)) and len(raw_custom_stops) >= 2
        else []
    )
    if len(custom_stops) >= 2:
        palette_colors = custom_stops
    elif color_scheme == "diverging_blue_white_red":
        palette_colors = list(ot.DIVERGING_BLUE_WHITE_RED_STOPS)
    elif color_scheme == "pseudocolor_zero_white":
        palette_colors = list(ot.PSEUDOCOLOR_ZERO_WHITE_STOPS)
    else:
        palette_colors = ot.resolve_series_colors(6, scheme=color_scheme)

    return color_scheme, palette_colors, center_zero


def _compile_contour_pseudocolor_2d(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    mat_tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "matrix", "main")
    raw_series_c2d = cfg.get("series")
    s0_c2d = raw_series_c2d[0] if (isinstance(raw_series_c2d, list) and raw_series_c2d and isinstance(raw_series_c2d[0], dict)) else {}
    data_c2d = cfg.get("data") if isinstance(cfg.get("data"), dict) else {}

    mx = cfg.get("matrix_x", cfg.get("x_grid", s0_c2d.get("matrix_x", s0_c2d.get("x_grid", data_c2d.get("matrix_x", data_c2d.get("x_grid"))))))
    my = cfg.get("matrix_y", cfg.get("y_grid", s0_c2d.get("matrix_y", s0_c2d.get("y_grid", data_c2d.get("matrix_y", data_c2d.get("y_grid"))))))
    mz = cfg.get(
        "matrix_z",
        cfg.get(
            "z_matrix",
            cfg.get(
                "z_grid",
                s0_c2d.get(
                    "matrix_z",
                    s0_c2d.get("z_matrix", s0_c2d.get("z_grid", data_c2d.get("matrix_z", data_c2d.get("z_matrix", data_c2d.get("z_grid"))))),
                ),
            ),
        ),
    )

    if isinstance(mat_tbl, dict):
        if mx is None:
            mx = mat_tbl.get("matrix_x", mat_tbl.get("x_grid", mat_tbl.get("x")))
        if my is None:
            my = mat_tbl.get("matrix_y", mat_tbl.get("y_grid", mat_tbl.get("y")))
        if mz is None:
            mz = mat_tbl.get("matrix_z", mat_tbl.get("z_matrix", mat_tbl.get("z_grid")))

    if (cfg.get("input_file") or cfg.get("matrix_file")) and mz is None:
        try:
            _et = _lazy_import_sibling("electrochem_transforms")
            _load_cfg = dict(cfg)
            if not _load_cfg.get("input_file") and _load_cfg.get("matrix_file"):
                _load_cfg["input_file"] = _load_cfg["matrix_file"]
            _m_res = _et.load_2d_field_matrix(_load_cfg)
            if mz is None and _m_res.get("matrix_z") is not None:
                _mz = _m_res["matrix_z"]
                mz = _mz.tolist() if hasattr(_mz, "tolist") else _mz
            if mx is None and _m_res.get("matrix_x") is not None:
                _mx = _m_res["matrix_x"]
                mx = _mx.tolist() if hasattr(_mx, "tolist") else list(_mx)
            if my is None and _m_res.get("matrix_y") is not None:
                _my = _m_res["matrix_y"]
                my = _my.tolist() if hasattr(_my, "tolist") else list(_my)
        except Exception:
            pass

    src_ref = None
    if cfg.get("input_file") or cfg.get("matrix_file"):
        src_ref = {
            "file": cfg.get("matrix_file") or cfg.get("input_file"),
            "sheet": cfg.get("sheet", 0),
            "transpose": bool(cfg.get("transpose", False)),
        }

    default_c2d_scheme = (
        "diverging_blue_white_red"
        if bool(cfg.get("center_zero", cfg.get("diverging", False)))
        else "pseudocolor_zero_white"
    )
    cmap_scheme, cmap_stops, is_diverging = _resolve_2d_continuous_colormap(
        cfg,
        default_scheme=default_c2d_scheme,
    )

    mat_series = SeriesSpec(
        name=cfg.get("field_name", s0_c2d.get("name", "2D_Field")),
        matrix_x=mx,
        matrix_y=my,
        matrix_z=mz,
        color=cmap_stops[-1],
        x_unit=cfg.get("x_unit"),
        y_unit=cfg.get("y_unit"),
        z_unit=cfg.get("z_unit"),
        source_ref=src_ref,
        meta={
            "state_labels": cfg.get("state_labels") or (mat_tbl.get("state_labels") if isinstance(mat_tbl, dict) else None),
            "color_scheme": cmap_scheme,
            "center_zero": is_diverging,
        },
    )
    contour_layer = LayerSpec(
        layer_id="contour_2d",
        mark="contour_pseudocolor",
        y_axis="y1",
        series=[mat_series],
        color_scheme=cmap_scheme,
        palette_colors=cmap_stops,
        z_levels_count=int(cfg.get("z_levels_count", 32)),
        hide_contour_lines=bool(cfg.get("hide_contour_lines", True)),
        origin_template="CONTOUR",
        origin_plot_type=226,
        style_overrides={"center_zero": is_diverging},
    )

    x_scale = "log10" if cfg.get("log_x", False) else cfg.get("x_scale", "linear")
    y_scale = "log10" if cfg.get("log_y", False) else cfg.get("y_scale", "linear")
    z_lims_c2d: Optional[Tuple[float, float]] = None
    if cfg.get("z_limits") is not None:
        z_lims_c2d = (float(cfg["z_limits"][0]), float(cfg["z_limits"][1]))
    elif cfg.get("z_min") is not None or cfg.get("z_max") is not None:
        flat_z_c2d = [float(v) for row in (mat_series.matrix_z or []) for v in row]
        min_z_c2d = min(flat_z_c2d) if flat_z_c2d else -1.0
        max_z_c2d = max(flat_z_c2d) if flat_z_c2d else 1.0
        z_abs_c2d = max(abs(min_z_c2d), abs(max_z_c2d), 1e-6)
        z_lims_c2d = (
            float(cfg.get("z_min", -z_abs_c2d if is_diverging else min_z_c2d)),
            float(cfg.get("z_max", z_abs_c2d if is_diverging else max_z_c2d)),
        )
    elif is_diverging and mat_series.matrix_z:
        flat_z_c2d = [float(v) for row in mat_series.matrix_z for v in row]
        z_abs_c2d = max((abs(v) for v in flat_z_c2d), default=0.0)
        z_lims_c2d = (-z_abs_c2d, z_abs_c2d) if z_abs_c2d > 0.0 else (-1.0, 1.0)

    z_ax = AxisSpec(
        which="z",
        label=cfg.get("z_label", "Intensity (a.u.)"),
        unit=cfg.get("z_unit"),
        axis_kind="quantitative",
        limits=z_lims_c2d,
    )

    side_cfg = cfg.get("side_panel")
    if not side_cfg:
        panel_2d = PanelSpec(
            panel_id="panel_contour",
            x_axis=AxisSpec(
                which="x",
                label=cfg.get("x_label", "X"),
                unit=cfg.get("x_unit"),
                axis_kind="quantitative",
                scale=x_scale,
                invert=bool(cfg.get("invert_x", False)),
                limits=tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else None,
            ),
            y1_axis=AxisSpec(
                which="y1",
                label=cfg.get("y_label", "State / Time"),
                unit=cfg.get("y_unit"),
                axis_kind="quantitative",
                scale=y_scale,
                categories=cfg.get("state_labels"),
                limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else None,
            ),
            z_axis=z_ax,
            layers=[contour_layer],
            guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
            legend_style="none",
            box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        )
        return FigureSpec(
            title=cfg.get("title", "Contour_Pseudocolor_2D"),
            mode="contour_pseudocolor_2d",
            style_preset=cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET),
            theme=theme,
            panels=[panel_2d],
            output_dir=cfg.get("output_dir"),
            build_opju=bool(cfg.get("build_opju", True)),
            template_override=cfg.get("template_override"),
        )

    # Coupled 1D side_panel + 2D contour_pseudocolor panel
    pos = str(side_cfg.get("position", side_cfg.get("pos", "left"))).lower()
    if pos not in ("left", "right"):
        raise ValueError(f"side_panel.position must be 'left' or 'right', got {pos!r}")

    side_series_cfg = side_cfg.get("series")
    if not side_series_cfg:
        side_series_cfg = [
            {
                "name": side_cfg.get("name", "Coupled Profile"),
                "x": side_cfg.get("x"),
                "y": side_cfg.get("y"),
                "file": side_cfg.get("file"),
                "x_col": side_cfg.get("x_col", 0),
                "y_col": side_cfg.get("y_col", 1),
                "color": side_cfg.get("color", "#3E86DE"),
            }
        ]
    side_layer = _compile_line_scatter_layer(
        {"series": side_series_cfg, "marker_style": side_cfg.get("marker_style", "none")},
        theme,
        loaded_tables,
        y_axis="y1",
        layer_id="side_1d_curve",
    )

    comp_lw = float(theme.get("composite_print_profile", {}).get("box_linewidth_pt", 2.2))
    side_col = 0 if pos == "left" else 1
    contour_col = 1 if pos == "left" else 0
    w_ratios = [0.32, 0.68] if pos == "left" else [0.68, 0.32]

    panel_side = PanelSpec(
        panel_id="panel_side_1d",
        tag="a" if side_col == 0 else "b",
        row=0,
        col=side_col,
        x_axis=AxisSpec(
            which="x",
            label=side_cfg.get("x_label", side_cfg.get("label", "Voltage (V)")),
            axis_kind="quantitative",
            invert=bool(side_cfg.get("invert_x", False)),
        ),
        y1_axis=AxisSpec(
            which="y1",
            label=side_cfg.get("y_label", cfg.get("y_label", "State / Time")),
            axis_kind="quantitative",
            scale=y_scale,
        ),
        layers=[side_layer],
        share_y_with="panel_contour" if side_col == 1 else None,
        legend_style="none",
        box_linewidth_pt=comp_lw,
    )
    panel_contour = PanelSpec(
        panel_id="panel_contour",
        tag="b" if contour_col == 1 else "a",
        row=0,
        col=contour_col,
        x_axis=AxisSpec(
            which="x",
            label=cfg.get("x_label", "X"),
            unit=cfg.get("x_unit"),
            axis_kind="quantitative",
            scale=x_scale,
            invert=bool(cfg.get("invert_x", False)),
        ),
        y1_axis=AxisSpec(
            which="y1",
            label=cfg.get("y_label", "State / Time"),
            unit=cfg.get("y_unit"),
            axis_kind="quantitative",
            scale=y_scale,
        ),
        z_axis=z_ax,
        layers=[contour_layer],
        guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
        share_y_with="panel_side_1d" if contour_col == 1 else None,
        legend_style="none",
        box_linewidth_pt=comp_lw,
    )
    ordered_panels = [panel_side, panel_contour] if pos == "left" else [panel_contour, panel_side]
    return FigureSpec(
        title=cfg.get("title", "InSitu_Contour_With_SidePanel"),
        mode="contour_pseudocolor_2d",
        style_preset=cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET),
        theme=theme,
        nrows=1,
        ncols=2,
        width_ratios=w_ratios,
        height_ratios=[1.0],
        width_mm=180.0,
        height_mm=96.0,
        panels=ordered_panels,
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        template_override=cfg.get("template_override"),
        meta=dict(cfg.get("meta") or {}),
    )


def _normalize_layout_cfg_dict(raw_lay: Any) -> Any:
    if not isinstance(raw_lay, dict):
        return raw_lay
    d = copy.deepcopy(raw_lay)
    if "rows" in d:
        r_v = d.pop("rows")
        if d.get("nrows") is None:
            d["nrows"] = r_v
    if "cols" in d:
        c_v = d.pop("cols")
        if d.get("ncols") is None:
            d["ncols"] = c_v
    if isinstance(d.get("panel_tags"), bool):
        d["panel_tags"] = "top_left" if d["panel_tags"] else "none"
    return d


def _compile_pie_layer(
    l_cfg: Dict[str, Any],
    p_cfg: Dict[str, Any],
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
    *,
    layer_id: str,
) -> Tuple[LayerSpec, List[str], Dict[str, Any]]:
    mark_raw = str(l_cfg.get("mark", "pie")).strip().lower()
    is_3d = bool(
        l_cfg.get(
            "pie_3d",
            p_cfg.get("pie_3d", cfg.get("pie_3d", mark_raw == "pie_3d")),
        )
    )
    if mark_raw == "pie_3d":
        is_3d = True
    elif mark_raw == "pie_2d" and "pie_3d" not in l_cfg and "pie_3d" not in p_cfg and "pie_3d" not in cfg:
        is_3d = False

    clean_prefix = bool(l_cfg.get("clean_sample_prefix", p_cfg.get("clean_sample_prefix", theme.get("clean_sample_prefix", False))))
    tbl = _lookup_loaded_table(loaded_tables, l_cfg.get("table_key", p_cfg.get("table_key")), l_cfg.get("input_file", p_cfg.get("input_file")), "main")

    cats: List[str] = []
    vals: List[float] = []
    explicit_slice_cols: List[Optional[str]] = []

    raw_slices = l_cfg.get("slices", p_cfg.get("slices", cfg.get("slices")))
    raw_series = l_cfg.get("series", [])
    if isinstance(raw_slices, list) and raw_slices:
        for idx_s, sl in enumerate(raw_slices):
            if not isinstance(sl, dict):
                raise TypeError(f"Pie layer '{layer_id}' slices[{idx_s}] must be a dict.")
            cats.append(str(sl.get("name", sl.get("label", f"Slice {idx_s + 1}"))))
            vals.append(float(sl.get("value", sl.get("y", 0.0))))
            explicit_slice_cols.append(ot.normalize_hex(sl["color"]) if sl.get("color") else None)
    elif len(raw_series) > 1 and all(isinstance(s, dict) and len(s.get("y", s.get("values", [])) or []) == 1 for s in raw_series):
        for idx_s, s_it in enumerate(raw_series):
            cats.append(str(s_it.get("name", f"Slice {idx_s + 1}")))
            yv_1 = s_it.get("y", s_it.get("values", [0.0]))
            vals.append(float(yv_1[0]))
            explicit_slice_cols.append(ot.normalize_hex(s_it["color"]) if s_it.get("color") else None)
    else:
        s0 = raw_series[0] if (raw_series and isinstance(raw_series[0], dict)) else {}
        raw_cats = (
            l_cfg.get("categories")
            or l_cfg.get("labels")
            or s0.get("x")
            or s0.get("categories")
            or p_cfg.get("categories")
            or cfg.get("categories")
        )
        if raw_cats is None and tbl is not None and (l_cfg.get("x_col") is not None or s0.get("x_col") is not None):
            raw_cats = _extract_column_from_table(tbl, s0.get("x_col", l_cfg.get("x_col")))
        raw_vals = (
            s0.get("y")
            or s0.get("values")
            or l_cfg.get("values")
            or l_cfg.get("y")
            or p_cfg.get("values")
            or cfg.get("values")
        )
        if raw_vals is None and tbl is not None and (l_cfg.get("y_col") is not None or s0.get("y_col") is not None):
            raw_vals = _extract_column_from_table(tbl, s0.get("y_col", l_cfg.get("y_col")))
        if not raw_vals:
            raise ValueError(f"Pie layer '{layer_id}' requires non-empty slice values (`series[0].y`, `values`, or `slices`).")
        vals = [float(v) for v in raw_vals]
        if raw_cats is not None:
            cats = [ot.clean_semantic_sample_name(str(c), clean_prefix) if clean_prefix else str(c) for c in raw_cats]
        else:
            cats = [f"Slice {i + 1}" for i in range(len(vals))]
        s_cols = s0.get("slice_colors") or s0.get("bar_colors") or l_cfg.get("slice_colors")
        if isinstance(s_cols, list) and s_cols:
            explicit_slice_cols = [ot.normalize_hex(c) for c in s_cols]

    if len(cats) != len(vals):
        raise ValueError(f"Pie layer '{layer_id}': len(categories)={len(cats)} != len(values)={len(vals)}.")
    if any(v < 0.0 or not math.isfinite(v) for v in vals) or sum(vals) <= 0.0:
        raise ValueError(f"Pie layer '{layer_id}' requires finite non-negative slice values with positive sum.")

    scheme = str(l_cfg.get("color_scheme", p_cfg.get("color_scheme", cfg.get("color_scheme", "paired_semantic"))))
    raw_pal = l_cfg.get("palette_colors") or p_cfg.get("palette_colors") or cfg.get("palette_colors")
    auto_colors = ot.resolve_series_colors(len(vals), scheme=scheme)
    has_explicit_pal = bool(raw_pal) or any(c is not None for c in explicit_slice_cols)
    if isinstance(raw_pal, list) and raw_pal:
        norm_pal = [ot.normalize_hex(c) for c in raw_pal]
        slice_colors = [
            explicit_slice_cols[i] if (i < len(explicit_slice_cols) and explicit_slice_cols[i]) else norm_pal[i % len(norm_pal)]
            for i in range(len(vals))
        ]
    else:
        slice_colors = [
            explicit_slice_cols[i] if (i < len(explicit_slice_cols) and explicit_slice_cols[i]) else auto_colors[i % len(auto_colors)]
            for i in range(len(vals))
        ]

    s0_in = raw_series[0] if (raw_series and isinstance(raw_series[0], dict)) else {}
    unit_str = str(s0_in.get("y_unit") or s0_in.get("unit") or l_cfg.get("y_unit") or p_cfg.get("y_unit") or "%")
    lbl_kw = _extract_label_style_kwargs(s0_in, l_cfg)
    s_pie = SeriesSpec(
        name=str(s0_in.get("name") or l_cfg.get("name") or "Composition (%)"),
        x=list(cats),
        y=list(vals),
        color=slice_colors[0],
        show_value_labels=bool(s0_in.get("show_value_labels", l_cfg.get("show_value_labels", True))),
        value_format=str(s0_in.get("value_format", l_cfg.get("value_format", "{:.1f}%"))),
        label_placement=lbl_kw["label_placement"],
        label_format=lbl_kw["label_format"],
        label_color=lbl_kw["label_color"],
        label_fontsize_pt=lbl_kw["label_fontsize_pt"],
        label_offset_y=lbl_kw["label_offset_y"],
        y_unit=unit_str,
        meta={
            "slice_colors": list(slice_colors),
            "_auto_slice_colors": not has_explicit_pal,
            "pie_3d": is_3d,
        },
    )
    ly = LayerSpec(
        layer_id=layer_id,
        mark=mark_raw if mark_raw in ("pie", "pie_2d", "pie_3d") else ("pie_3d" if is_3d else "pie_2d"),
        y_axis="y1",
        series=[s_pie],
        categories=list(cats),
        color_scheme=scheme,
        palette_colors=list(slice_colors),
        show_value_labels=s_pie.show_value_labels,
        value_label_size_pt=float(lbl_kw["label_fontsize_pt"] or l_cfg.get("value_label_size_pt", 19.0)),
        label_placement=lbl_kw["label_placement"],
        label_format=lbl_kw["label_format"],
        label_color=lbl_kw["label_color"],
        label_fontsize_pt=lbl_kw["label_fontsize_pt"],
        label_offset_y=lbl_kw["label_offset_y"],
        origin_template="PIE",
        origin_plot_type=225 if is_3d else 196,
        style_overrides={
            **dict(l_cfg.get("style_overrides") or {}),
            "pie_3d": is_3d,
        },
    )
    extra_meta: Dict[str, Any] = {"pie_3d": is_3d}
    c_note = l_cfg.get("corner_note", p_cfg.get("corner_note", cfg.get("corner_note")))
    if c_note is not None and str(c_note).strip():
        extra_meta["corner_note"] = str(c_note)
    p_tit = p_cfg.get("title", l_cfg.get("title", cfg.get("pie_title")))
    if p_tit is not None and str(p_tit).strip():
        extra_meta["pie_title"] = str(p_tit).strip()
    if isinstance(l_cfg.get("callouts") or p_cfg.get("callouts"), list):
        extra_meta["pie_callouts"] = list(l_cfg.get("callouts") or p_cfg.get("callouts"))
    return ly, cats, extra_meta


def _compile_deconv_envelope_layer(
    l_cfg: Dict[str, Any],
    p_cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
    *,
    y_axis: str = "y1",
    layer_id: str = "deconv_1",
) -> Tuple[LayerSpec, List[GuideSpec]]:
    """Compile pre-fitted XPS / spectral peak deconvolution components directly without re-fitting."""
    raw_comps = l_cfg.get("pre_fitted_components", l_cfg.get("components", p_cfg.get("pre_fitted_components")))
    work_block = copy.deepcopy(l_cfg)
    auto_guides: List[GuideSpec] = []
    comp_pal = (theme.get("deconv_colors") or {}).get(
        "components", ["#3E86DE", "#D84B5C", "#52A868", "#6579BE", "#E88B9C", "#2B6CB0"]
    )
    fit_col_def = ot.normalize_hex((theme.get("deconv_colors") or {}).get("envelope_fit", "#A02333"))

    if isinstance(raw_comps, list) and raw_comps and not work_block.get("series"):
        x_shared = work_block.get("x", p_cfg.get("x"))
        base_y = work_block.get("baseline", work_block.get("y_baseline", p_cfg.get("baseline")))
        raw_y = work_block.get("y_raw", work_block.get("raw", p_cfg.get("y_raw")))
        fit_y = work_block.get("y_fit", work_block.get("fit", p_cfg.get("y_fit")))
        synth_series: List[Dict[str, Any]] = []
        if base_y is not None:
            synth_series.append(
                {
                    "name": "Baseline",
                    "x": x_shared,
                    "y": base_y,
                    "role": "baseline",
                    "color": "#222222",
                    "marker_style": "none",
                    "line_width_pt": 1.6,
                    "meta": {"skip_legend": True},
                }
            )
        comp_arrays: List[List[float]] = []
        for c_i, comp in enumerate(raw_comps):
            if not isinstance(comp, dict):
                continue
            cx = comp.get("x", x_shared)
            cy = [float(v) for v in (comp.get("y", comp.get("values")) or [])]
            if base_y is not None and bool(comp.get("above_baseline_only", False)) and len(base_y) == len(cy):
                cy = [float(b) + float(v) for b, v in zip(base_y, cy)]
            comp_arrays.append(cy)
            c_col = ot.normalize_hex(comp.get("color") or comp_pal[c_i % len(comp_pal)])
            c_nm = str(comp.get("label") or comp.get("name") or f"Peak {c_i + 1}")
            synth_series.append(
                {
                    "name": c_nm,
                    "x": cx,
                    "y": cy,
                    "role": "component",
                    "color": c_col,
                    "marker_style": "none",
                    "fill_to_baseline": bool(comp.get("fill_to_baseline", True)),
                    "fill_alpha": float(comp.get("fill_alpha", work_block.get("fill_alpha", 0.28))),
                }
            )
            if bool(work_block.get("show_peak_arrows", p_cfg.get("show_peak_arrows", True))) and cx and cy:
                if comp.get("center") is not None or comp.get("peak_x") is not None:
                    pk_x = float(comp.get("center", comp.get("peak_x")))
                    best_k = min(range(len(cx)), key=lambda k: abs(float(cx[k]) - pk_x))
                    pk_y = float(comp.get("peak_y", cy[best_k]))
                else:
                    best_k = max(range(len(cy)), key=lambda k: cy[k])
                    pk_x = float(cx[best_k])
                    pk_y = float(cy[best_k])
                pk_lbl = str(comp.get("callout_label") or f"{c_nm} ({pk_x:.1f} eV)" if p_cfg.get("x_unit") == "eV" else c_nm)
                auto_guides.append(
                    GuideSpec(
                        kind="peak_callout",
                        x=pk_x,
                        y=pk_y,
                        label=pk_lbl,
                        color=c_col,
                        meta={"component": c_nm},
                    )
                )
        if raw_y is not None:
            synth_series.append(
                {
                    "name": "Experimental",
                    "x": x_shared,
                    "y": raw_y,
                    "role": "raw",
                    "color": "#111111",
                    "line_style": "none",
                    "marker_style": "circle_open",
                    "marker_size_pt": 6.0,
                }
            )
        if fit_y is None and comp_arrays and all(len(a) == len(comp_arrays[0]) for a in comp_arrays):
            n_pt = len(comp_arrays[0])
            if base_y is not None and len(base_y) == n_pt:
                fit_y = [
                    float(base_y[j]) + sum(float(ca[j]) - float(base_y[j]) for ca in comp_arrays)
                    for j in range(n_pt)
                ]
            else:
                fit_y = [sum(float(ca[j]) for ca in comp_arrays) for j in range(n_pt)]
        if fit_y is not None:
            synth_series.append(
                {
                    "name": "Fitted",
                    "x": x_shared,
                    "y": fit_y,
                    "role": "fit",
                    "color": fit_col_def,
                    "marker_style": "none",
                    "line_width_pt": float(theme.get("curve_linewidth", 2.8)),
                }
            )
        work_block["series"] = synth_series
    else:
        if "marker_style" not in work_block:
            work_block["marker_style"] = "none"
        for s_it in work_block.get("series", []):
            if not isinstance(s_it, dict):
                continue
            r_tok = str(s_it.get("role") or "").strip().lower()
            if r_tok == "component" or (not r_tok and len(work_block.get("series", [])) >= 3):
                s_it.setdefault("role", "component")
                s_it.setdefault("fill_to_baseline", True)
                s_it.setdefault("fill_alpha", float(work_block.get("fill_alpha", 0.28)))
            elif r_tok == "baseline":
                meta_b = dict(s_it.get("meta") or {})
                meta_b.setdefault("skip_legend", True)
                s_it["meta"] = meta_b

    ly = _compile_line_scatter_layer(work_block, theme, loaded_tables, y_axis=y_axis, layer_id=layer_id)
    ly.mark = "deconv_envelope"
    ly.origin_plot_type = 200
    return ly, auto_guides


def _compile_universal_chart_grammar(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile general multi-panel / multi-layer `mode == 'chart_grammar'` configurations."""
    raw_panels = cfg.get("panels", [])
    if not raw_panels:
        if (
            cfg.get("layers")
            or cfg.get("slices")
            or cfg.get("pre_fitted_components")
            or cfg.get("pie_3d") is not None
            or str(cfg.get("coord", "")).strip().lower() == "pie"
        ):
            synth_p = {
                k: copy.deepcopy(v)
                for k, v in cfg.items()
                if k
                not in (
                    "mode",
                    "panels",
                    "layout",
                    "output_dir",
                    "build_opju",
                    "style_preset",
                    "journal_spec",
                    "paper_style",
                    "style_overrides",
                    "export",
                )
            }
            raw_panels = [synth_p]
        else:
            raise ValueError("Mode 'chart_grammar' requires non-empty `panels` list.")

    norm_lay_cfg = _normalize_layout_cfg_dict(cfg["layout"]) if cfg.get("layout") is not None else None
    layout_spec: Optional[LayoutSpec] = (
        LayoutSpec.from_dict(norm_lay_cfg) if norm_lay_cfg is not None else None
    )
    n_panels = len(raw_panels)

    if layout_spec is not None and layout_spec.type == "stack":
        direction = layout_spec.direction or "vertical"
        if direction == "vertical":
            nrows = n_panels
            ncols = 1
            w_ratios = [1.0]
            if layout_spec.ratios is not None:
                if len(layout_spec.ratios) != n_panels:
                    raise ValueError(
                        f"ERR_LAYOUT_CONFLICT: len(layout.ratios)={len(layout_spec.ratios)} != len(panels)={n_panels}."
                    )
                h_ratios = [float(r) for r in layout_spec.ratios]
            else:
                h_ratios = [1.0] * nrows
        else:
            nrows = 1
            ncols = n_panels
            h_ratios = [1.0]
            if layout_spec.ratios is not None:
                if len(layout_spec.ratios) != n_panels:
                    raise ValueError(
                        f"ERR_LAYOUT_CONFLICT: len(layout.ratios)={len(layout_spec.ratios)} != len(panels)={n_panels}."
                    )
                w_ratios = [float(r) for r in layout_spec.ratios]
            else:
                w_ratios = [1.0] * ncols
    elif layout_spec is not None and layout_spec.type == "grid":
        if layout_spec.nrows is not None and cfg.get("nrows") is not None and int(cfg["nrows"]) != layout_spec.nrows:
            raise ValueError(
                f"ERR_LAYOUT_CONFLICT: Contradictory layout.nrows={layout_spec.nrows} vs nrows={cfg['nrows']}."
            )
        if layout_spec.ncols is not None and cfg.get("ncols") is not None and int(cfg["ncols"]) != layout_spec.ncols:
            raise ValueError(
                f"ERR_LAYOUT_CONFLICT: Contradictory layout.ncols={layout_spec.ncols} vs ncols={cfg['ncols']}."
            )
        eff_nr: Optional[int] = (
            layout_spec.nrows
            if layout_spec.nrows is not None
            else (int(cfg["nrows"]) if cfg.get("nrows") is not None else None)
        )
        eff_nc: Optional[int] = (
            layout_spec.ncols
            if layout_spec.ncols is not None
            else (int(cfg["ncols"]) if cfg.get("ncols") is not None else None)
        )
        has_any_explicit_pos = any(isinstance(p, dict) and ("row" in p or "col" in p) for p in raw_panels)
        if eff_nr is None and eff_nc is None:
            if has_any_explicit_pos:
                eff_nr = max(int(p.get("row", 0)) + int(p.get("row_span", 1)) for p in raw_panels)
                eff_nc = max(int(p.get("col", 0)) + int(p.get("col_span", 1)) for p in raw_panels)
            else:
                eff_nc = int(math.ceil(math.sqrt(n_panels)))
                eff_nr = int(math.ceil(n_panels / eff_nc))
        elif eff_nr is None and eff_nc is not None:
            eff_nr = max(
                int(math.ceil(n_panels / eff_nc)),
                max((int(p.get("row", 0)) + int(p.get("row_span", 1)) for p in raw_panels if "row" in p), default=1),
            )
        elif eff_nc is None and eff_nr is not None:
            eff_nc = max(
                int(math.ceil(n_panels / eff_nr)),
                max((int(p.get("col", 0)) + int(p.get("col_span", 1)) for p in raw_panels if "col" in p), default=1),
            )
        nrows = int(eff_nr or 1)
        ncols = int(eff_nc or 1)
        if layout_spec.width_ratios is not None:
            if len(layout_spec.width_ratios) != ncols:
                raise ValueError(
                    f"ERR_LAYOUT_CONFLICT: len(layout.width_ratios)={len(layout_spec.width_ratios)} != ncols={ncols}."
                )
            w_ratios = [float(r) for r in layout_spec.width_ratios]
        else:
            w_ratios = [float(r) for r in cfg.get("width_ratios", [1.0] * ncols)]
        if layout_spec.height_ratios is not None:
            if len(layout_spec.height_ratios) != nrows:
                raise ValueError(
                    f"ERR_LAYOUT_CONFLICT: len(layout.height_ratios)={len(layout_spec.height_ratios)} != nrows={nrows}."
                )
            h_ratios = [float(r) for r in layout_spec.height_ratios]
        else:
            h_ratios = [float(r) for r in cfg.get("height_ratios", [1.0] * nrows)]
    else:
        nrows = int(cfg.get("nrows", 1))
        ncols = int(cfg.get("ncols", n_panels if nrows == 1 else 1))
        w_ratios = [float(r) for r in cfg.get("width_ratios", [1.0] * ncols)]
        h_ratios = [float(r) for r in cfg.get("height_ratios", [1.0] * nrows)]

    is_multi = n_panels > 1
    comp_lw = float(theme.get("composite_print_profile", {}).get("box_linewidth_pt", 1.8))
    default_lw = comp_lw if is_multi else float(theme.get("figure_box_linewidth", 3.0))

    compiled_panels: List[PanelSpec] = []
    fig_meta: Dict[str, Any] = dict(cfg.get("meta") or {})
    fig_meta["_explicit_width_mm"] = "width_mm" in cfg and cfg["width_mm"] is not None
    fig_meta["_explicit_height_mm"] = "height_mm" in cfg and cfg["height_mm"] is not None
    if "locale" in cfg:
        fig_meta["locale"] = str(cfg["locale"])
    for p_idx, p_cfg in enumerate(raw_panels):
        pid = p_cfg.get("panel_id", f"panel_{chr(ord('a') + p_idx)}")
        tag = p_cfg.get("tag", chr(ord("a") + p_idx) if is_multi else None)

        if layout_spec is not None and layout_spec.type == "stack":
            exp_r = p_idx if (layout_spec.direction or "vertical") == "vertical" else 0
            exp_c = 0 if (layout_spec.direction or "vertical") == "vertical" else p_idx
            if int(p_cfg.get("row_span", 1)) != 1 or int(p_cfg.get("col_span", 1)) != 1:
                raise ValueError(
                    f"ERR_LAYOUT_CONFLICT: Panel '{pid}' specifies span != 1x1 inside a stack layout."
                )
            if "row" in p_cfg and int(p_cfg["row"]) != exp_r:
                raise ValueError(
                    f"ERR_LAYOUT_CONFLICT: Panel '{pid}' explicit row={p_cfg['row']} conflicts with stack index {exp_r}."
                )
            if "col" in p_cfg and int(p_cfg["col"]) != exp_c:
                raise ValueError(
                    f"ERR_LAYOUT_CONFLICT: Panel '{pid}' explicit col={p_cfg['col']} conflicts with stack index {exp_c}."
                )
            default_r, default_c = exp_r, exp_c
        else:
            default_r, default_c = p_idx // ncols, p_idx % ncols

        # Allow panel shorthand `panel_mode` to reuse any specialized compiler inside a multi-panel grid!
        if p_cfg.get("panel_mode") and not p_cfg.get("layers"):
            sub_cfg = copy.deepcopy(p_cfg)
            sub_cfg["mode"] = sub_cfg.pop("panel_mode")
            has_panel_style_override = any(
                k in p_cfg for k in ("paper_style", "style_preset", "journal_spec", "style_overrides")
            )
            for inherited_k in (
                "paper_style",
                "style_preset",
                "journal_spec",
                "style_overrides",
                "_config_dir",
                "_mcp_staged_sha256s",
                "_mcp_verified_json_cache",
            ):
                if inherited_k in cfg and inherited_k not in sub_cfg:
                    sub_cfg[inherited_k] = copy.deepcopy(cfg[inherited_k])
            sub_fig = compile_config_to_figure_spec(
                sub_cfg,
                loaded_tables=loaded_tables,
                resolved_theme=(None if has_panel_style_override else theme),
            )
            if len(sub_fig.panels) != 1:
                raise ValueError(
                    f"ERR_PANEL_MODE_MULTIPANEL: panel '{pid}' with panel_mode={p_cfg.get('panel_mode')!r} compiles to "
                    f"{len(sub_fig.panels)} panels and cannot be silently truncated into a single panel slot; "
                    "render it as a top-level mode or compose separate panels."
                )
            p_built = sub_fig.panels[0]
            p_built.panel_id = pid
            p_built.tag = tag
            p_built.row = int(p_cfg.get("row", default_r))
            p_built.col = int(p_cfg.get("col", default_c))
            p_built.row_span = int(p_cfg.get("row_span", 1))
            p_built.col_span = int(p_cfg.get("col_span", 1))
            p_built.box_linewidth_pt = float(p_cfg.get("box_linewidth_pt", default_lw))
            p_built.share_x_with = p_cfg.get("share_x_with")
            p_built.share_y_with = p_cfg.get("share_y_with")
            if sub_fig.meta:
                for mk, mv in sub_fig.meta.items():
                    fig_meta.setdefault(mk, mv)
            p_built.validate()
            compiled_panels.append(p_built)
            continue

        raw_layers = list(p_cfg.get("layers") or [])
        if not raw_layers:
            if p_cfg.get("pre_fitted_components") or p_cfg.get("components"):
                raw_layers = [
                    {
                        "mark": "deconv_envelope",
                        "pre_fitted_components": p_cfg.get("pre_fitted_components", p_cfg.get("components")),
                        "x": p_cfg.get("x"),
                        "baseline": p_cfg.get("baseline"),
                        "y_raw": p_cfg.get("y_raw"),
                        "y_fit": p_cfg.get("y_fit"),
                    }
                ]
            elif (
                p_cfg.get("slices")
                or p_cfg.get("pie_3d") is not None
                or str(p_cfg.get("coord", "")).strip().lower() == "pie"
            ):
                raw_layers = [
                    {
                        "mark": "pie_3d" if bool(p_cfg.get("pie_3d", cfg.get("pie_3d", False))) else "pie_2d",
                        "slices": p_cfg.get("slices"),
                        "categories": p_cfg.get("categories"),
                        "values": p_cfg.get("values"),
                        "series": p_cfg.get("series", []),
                        "palette_colors": p_cfg.get("palette_colors"),
                    }
                ]
            else:
                raise ValueError(f"Panel '{pid}' in 'chart_grammar' must specify `layers` or `panel_mode`.")

        p_layers: List[LayerSpec] = []
        p_auto_guides: List[GuideSpec] = []
        p_extra_meta: Dict[str, Any] = {}
        is_pie_panel = str(p_cfg.get("coord", "")).strip().lower() == "pie"
        sub_z_ax: Optional[AxisSpec] = None
        cats_found: Optional[List[str]] = None
        has_bar_bg = any(
            "bar" in normalize_layer_mark(l_item.get("mark", "line_scatter"))[0]
            for l_item in raw_layers
        )
        y2_cfg = p_cfg.get("y2_axis")
        explicit_y2_col = (
            ot.normalize_hex(y2_cfg["color"])
            if isinstance(y2_cfg, dict) and y2_cfg.get("color")
            else None
        )

        for l_idx, l_cfg in enumerate(raw_layers):
            raw_series_chk = l_cfg.get("series", l_cfg.get("curves", [])) or []
            has_yerr_cfg = any(
                isinstance(s_c, dict) and any(s_c.get(k) is not None for k in ("y_err", "errors", "y_err_col", "yerr_col"))
                for s_c in raw_series_chk
            )
            mark, implied_mk = normalize_layer_mark(l_cfg.get("mark", "line_scatter"), has_yerr=has_yerr_cfg)
            eff_l_base = dict(l_cfg)
            if implied_mk.get("marker_style") and eff_l_base.get("marker_style") is None and eff_l_base.get("marker") is None:
                eff_l_base["marker_style"] = implied_mk["marker_style"]
            if bool(p_cfg.get("line_only", cfg.get("line_only", False))) and "line_only" not in eff_l_base:
                eff_l_base["line_only"] = True
            if eff_l_base.get("marker_every") is None:
                inh_me = p_cfg.get("marker_every", cfg.get("marker_every"))
                if inh_me is not None:
                    eff_l_base["marker_every"] = inh_me
            ya = eff_l_base.get("y_axis", "y1")
            lid = eff_l_base.get("layer_id", f"{pid}_layer_{l_idx + 1}")
            if mark in ("pie", "pie_2d", "pie_3d"):
                ly, pie_cats, pie_meta = _compile_pie_layer(
                    eff_l_base, p_cfg, cfg, theme, loaded_tables, layer_id=lid
                )
                cats_found = cats_found or pie_cats
                p_extra_meta.update(pie_meta)
                is_pie_panel = True
                p_layers.append(ly)
            elif mark == "deconv_envelope" or eff_l_base.get("pre_fitted_components") is not None:
                ly, dec_guides = _compile_deconv_envelope_layer(
                    eff_l_base, p_cfg, theme, loaded_tables, y_axis=ya, layer_id=lid
                )
                p_auto_guides.extend(dec_guides)
                p_layers.append(ly)
            elif mark in ("bar_stacked", "bar_stacked_100pct"):
                ly, l_cats = _compile_bar_stacked_layer(
                    eff_l_base, theme, loaded_tables, force_100pct=(mark == "bar_stacked_100pct"), y_axis=ya, layer_id=lid
                )
                cats_found = cats_found or l_cats
                p_layers.append(ly)
            elif mark == "bar_grouped_gradient":
                sub_f = _compile_bar_grouped_gradient(eff_l_base, theme, loaded_tables)
                ly = sub_f.panels[0].layers[0]
                ly.y_axis = ya
                ly.layer_id = lid
                cats_found = cats_found or ly.categories
                p_layers.append(ly)
            elif mark in ("contour_pseudocolor", "matrix_heatmap"):
                eff_l_cfg = dict(eff_l_base)
                s0_l = (
                    eff_l_cfg["series"][0]
                    if (isinstance(eff_l_cfg.get("series"), list) and eff_l_cfg["series"] and isinstance(eff_l_cfg["series"][0], dict))
                    else {}
                )
                for inh_k in (
                    "color_scheme",
                    "colormap",
                    "palette_colors",
                    "color_stops",
                    "center_zero",
                    "diverging",
                    "z_limits",
                    "z_min",
                    "z_max",
                    "z_label",
                    "z_unit",
                    "matrix_x",
                    "matrix_y",
                    "matrix_z",
                    "x_grid",
                    "y_grid",
                    "z_matrix",
                    "z_grid",
                    "state_labels",
                    "show_value_labels",
                    "label_placement",
                    "label_format",
                    "label_color",
                    "label_fontsize_pt",
                    "label_offset_y",
                ):
                    if eff_l_cfg.get(inh_k) is None:
                        if s0_l.get(inh_k) is not None:
                            eff_l_cfg[inh_k] = s0_l[inh_k]
                        elif p_cfg.get(inh_k) is not None:
                            eff_l_cfg[inh_k] = p_cfg[inh_k]
                        elif (
                            inh_k in ("color_scheme", "colormap", "palette_colors", "color_stops", "center_zero", "diverging")
                            and cfg.get(inh_k) is not None
                        ):
                            eff_l_cfg[inh_k] = cfg[inh_k]
                if mark == "matrix_heatmap":
                    sub_c = _compile_matrix_heatmap_new(eff_l_cfg, theme, loaded_tables)
                else:
                    sub_c = _compile_contour_pseudocolor_2d(eff_l_cfg, theme, loaded_tables)
                sub_pnl_c = next((pn for pn in sub_c.panels if pn.z_axis is not None), sub_c.panels[0])
                ly = sub_pnl_c.layers[0]
                ly.y_axis = ya
                ly.layer_id = lid
                if sub_z_ax is None and sub_pnl_c.z_axis is not None:
                    sub_z_ax = sub_pnl_c.z_axis
                p_layers.append(ly)
            elif mark in ("line_scatter", "scatter", "line_band"):
                ly = _compile_line_scatter_layer(
                    eff_l_base,
                    theme,
                    loaded_tables,
                    y_axis=ya,
                    layer_id=lid,
                    foreground_over_bars=has_bar_bg,
                    y2_axis_color=(explicit_y2_col if ya == "y2" else None),
                    mark_override=mark,
                )
                p_layers.append(ly)
            else:
                eff_l_base["mark"] = mark
                eff_l_base.setdefault("layer_id", lid)
                eff_l_base.setdefault("y_axis", ya)
                p_layers.append(LayerSpec.from_dict(eff_l_base))

        has_y2 = any(ly.y_axis == "y2" for ly in p_layers)
        x_cfg = p_cfg.get("x_axis") if isinstance(p_cfg.get("x_axis"), dict) else (cfg.get("x_axis") if isinstance(cfg.get("x_axis"), dict) else {})
        y1_cfg = (
            p_cfg.get("y1_axis")
            if isinstance(p_cfg.get("y1_axis"), dict)
            else (
                p_cfg.get("y_axis")
                if isinstance(p_cfg.get("y_axis"), dict)
                else (
                    cfg.get("y1_axis")
                    if isinstance(cfg.get("y1_axis"), dict)
                    else (cfg.get("y_axis") if isinstance(cfg.get("y_axis"), dict) else {})
                )
            )
        )

        x_tp_cfg: Dict[str, Any] = dict(x_cfg.get("tick_policy") or {}) if isinstance(x_cfg.get("tick_policy"), dict) else {}
        if x_cfg.get("rotation") is not None and "rotation" not in x_tp_cfg:
            x_tp_cfg["rotation"] = float(x_cfg["rotation"])
        x_show_ticks: Optional[bool] = None
        if "show_ticks" in x_cfg and x_cfg["show_ticks"] is not None:
            x_show_ticks = bool(x_cfg["show_ticks"])
        elif x_cfg.get("hide_ticks") is True:
            x_show_ticks = False
        x_ax = AxisSpec(
            which="x",
            label=x_cfg.get("label", p_cfg.get("x_label", "")),
            unit=x_cfg.get("unit") or p_cfg.get("x_unit"),
            axis_kind=x_cfg.get("axis_kind", "categorical" if cats_found or has_bar_bg else "quantitative"),
            scale=x_cfg.get("scale", "linear"),
            limits=tuple(x_cfg["limits"]) if x_cfg.get("limits") is not None else None,
            invert=bool(x_cfg.get("invert", False)),
            categories=x_cfg.get("categories", cats_found),
            tick_positions=x_cfg.get("tick_positions"),
            tick_labels=x_cfg.get("tick_labels"),
            major_step=float(x_cfg["major_step"]) if x_cfg.get("major_step") is not None else None,
            tick_policy=x_tp_cfg,
            breaks=x_cfg.get("breaks", p_cfg.get("x_breaks", [])),
            linked_top=x_cfg.get("linked_top", p_cfg.get("linked_top_x")),
            show_ticks=x_show_ticks,
        )
        y2_first_col = next(
            (ly.series[0].color for ly in p_layers if ly.y_axis == "y2" and ly.series and ly.series[0].color),
            None,
        )
        right_col = (
            explicit_y2_col
            if explicit_y2_col
            else (ot.normalize_hex(y2_first_col) if y2_first_col else "#A02333")
        )
        y1_cats = y1_cfg.get("categories")
        has_hm_y1 = any(ly.mark == "matrix_heatmap" and ly.y_axis == "y1" for ly in p_layers)
        y1_lims_val: Optional[Tuple[float, float]] = (
            _validate_limits_pair(y1_cfg["limits"], field_name="y1_axis.limits")
            if y1_cfg.get("limits") is not None
            else None
        )
        y1_desc_limits = bool(y1_lims_val is not None and y1_lims_val[0] > y1_lims_val[1])
        if "invert" in y1_cfg and y1_cfg["invert"] is not None:
            y1_inv_val = bool(y1_cfg["invert"]) or y1_desc_limits
        elif "y_invert" in p_cfg and p_cfg["y_invert"] is not None:
            y1_inv_val = bool(p_cfg["y_invert"]) or y1_desc_limits
        else:
            y1_inv_val = bool(has_hm_y1) or y1_desc_limits
        y1_tp_cfg: Dict[str, Any] = dict(y1_cfg.get("tick_policy") or {}) if isinstance(y1_cfg.get("tick_policy"), dict) else {}
        y1_headroom = y1_cfg.get("y_headroom_pct", p_cfg.get("y_headroom_pct", cfg.get("y_headroom_pct")))
        y1_show_ticks: Optional[bool] = None
        if "show_ticks" in y1_cfg and y1_cfg["show_ticks"] is not None:
            y1_show_ticks = bool(y1_cfg["show_ticks"])
        elif y1_cfg.get("hide_ticks") is True or p_cfg.get("hide_y_ticks") is True:
            y1_show_ticks = False
        y1_ax = AxisSpec(
            which="y1",
            label=y1_cfg.get("label", p_cfg.get("y_label", "Y")),
            unit=y1_cfg.get("unit") or p_cfg.get("y_unit", p_cfg.get("y1_unit")),
            axis_kind=y1_cfg.get(
                "axis_kind",
                "dual_y_left" if has_y2 else ("categorical" if y1_cats else "quantitative"),
            ),
            scale=y1_cfg.get("scale", "linear"),
            limits=y1_lims_val,
            invert=y1_inv_val,
            categories=y1_cats,
            tick_positions=y1_cfg.get("tick_positions"),
            tick_labels=y1_cfg.get("tick_labels"),
            color=y1_cfg.get("color", "#111111"),
            major_step=float(y1_cfg["major_step"]) if y1_cfg.get("major_step") is not None else None,
            tick_policy=y1_tp_cfg,
            breaks=y1_cfg.get("breaks", p_cfg.get("y_breaks", [])),
            y_headroom_pct=y1_headroom,
            show_ticks=y1_show_ticks,
        )
        z_cfg = p_cfg.get("z_axis")
        if isinstance(z_cfg, dict):
            merged_z_cfg = sub_z_ax.to_dict() if sub_z_ax is not None else {}
            for zk, zv in z_cfg.items():
                if zv is not None:
                    merged_z_cfg[zk] = zv
            if merged_z_cfg.get("limits") is None and p_cfg.get("z_limits") is not None:
                merged_z_cfg["limits"] = tuple(p_cfg["z_limits"])
            merged_z_cfg["which"] = "z"
            z_ax = AxisSpec.from_dict(merged_z_cfg)
        elif sub_z_ax is not None:
            z_ax = sub_z_ax
        elif p_cfg.get("z_limits") is not None or p_cfg.get("z_label") is not None:
            z_ax = AxisSpec(
                which="z",
                label=str(p_cfg.get("z_label", "")),
                unit=p_cfg.get("z_unit"),
                limits=tuple(p_cfg["z_limits"]) if p_cfg.get("z_limits") is not None else None,
            )
        else:
            z_ax = None
        y2_ax = None
        if has_y2 or y2_cfg is not None:
            y2_d = y2_cfg or {}
            y2_lims_val: Optional[Tuple[float, float]] = (
                _validate_limits_pair(y2_d["limits"], field_name="y2_axis.limits")
                if y2_d.get("limits") is not None
                else None
            )
            y2_desc_limits = bool(y2_lims_val is not None and y2_lims_val[0] > y2_lims_val[1])
            y2_tp_cfg: Dict[str, Any] = dict(y2_d.get("tick_policy") or {}) if isinstance(y2_d.get("tick_policy"), dict) else {}
            y2_ax = AxisSpec(
                which="y2",
                label=y2_d.get("label", "Right Y"),
                unit=y2_d.get("unit"),
                axis_kind="dual_y_right",
                scale=y2_d.get("scale", "linear"),
                limits=y2_lims_val,
                invert=bool(y2_d.get("invert", False)) or y2_desc_limits,
                tick_positions=y2_d.get("tick_positions"),
                tick_labels=y2_d.get("tick_labels"),
                color=right_col,
                major_step=float(y2_d["major_step"]) if y2_d.get("major_step") is not None else None,
                tick_policy=y2_tp_cfg,
                breaks=y2_d.get("breaks", []),
                y_headroom_pct=y2_d.get("y_headroom_pct", p_cfg.get("y_headroom_pct", cfg.get("y_headroom_pct"))),
            )

        insets: List[InsetSpec] = []
        for ins_i, ins_raw in enumerate(p_cfg.get("insets", [])):
            if isinstance(ins_raw, InsetSpec):
                insets.append(ins_raw)
                continue
            ins_d = copy.deepcopy(ins_raw)
            if isinstance(ins_d.get("layers"), list):
                built_ins_layers: List[Any] = []
                for sub_i, sub_l in enumerate(ins_d["layers"]):
                    if isinstance(sub_l, LayerSpec):
                        built_ins_layers.append(sub_l)
                        continue
                    sub_mk, sub_imp = normalize_layer_mark(sub_l.get("mark", "line_scatter"))
                    sub_eff = dict(sub_l)
                    if sub_imp.get("marker_style") and sub_eff.get("marker_style") is None and sub_eff.get("marker") is None:
                        sub_eff["marker_style"] = sub_imp["marker_style"]
                    sub_lid = sub_eff.get("layer_id", f"{pid}_ins{ins_i + 1}_L{sub_i + 1}")
                    if sub_mk == "bar_grouped_gradient":
                        sf_in = _compile_bar_grouped_gradient(sub_eff, theme, loaded_tables)
                        ly_in = sf_in.panels[0].layers[0]
                        ly_in.layer_id = sub_lid
                        built_ins_layers.append(ly_in)
                    elif sub_mk in ("bar_stacked", "bar_stacked_100pct"):
                        ly_in, _ = _compile_bar_stacked_layer(
                            sub_eff, theme, loaded_tables, force_100pct=(sub_mk == "bar_stacked_100pct"), layer_id=sub_lid
                        )
                        built_ins_layers.append(ly_in)
                    elif sub_mk in ("line_scatter", "scatter", "line_band") and any(k in sub_eff for k in ("curves", "input_file", "table_key", "series")):
                        built_ins_layers.append(_compile_line_scatter_layer(sub_eff, theme, loaded_tables, layer_id=sub_lid, mark_override=sub_mk))
                    else:
                        sub_eff["mark"] = sub_mk
                        built_ins_layers.append(LayerSpec.from_dict(sub_eff))
                ins_d["layers"] = built_ins_layers
            if isinstance(ins_d.get("guides"), list):
                ins_d["guides"] = [
                    gd if isinstance(gd, GuideSpec) else _build_guides_from_cfg([gd], theme)[0]
                    for gd in ins_d["guides"]
                ]
            insets.append(InsetSpec.from_dict(ins_d))

        guides = list(p_auto_guides) + _build_guides_from_cfg(p_cfg.get("guides", []), theme)
        p_meta_merged = dict(p_cfg.get("meta") or {})
        p_meta_merged.update(p_extra_meta)
        show_leg_val = p_cfg.get("show_legend") if ("show_legend" in p_cfg and p_cfg.get("show_legend") is not None) else cfg.get("show_legend")
        explicit_panel_leg = p_cfg.get("legend_style") if ("legend_style" in p_cfg and p_cfg.get("legend_style") is not None) else None
        if show_leg_val is False and explicit_panel_leg is None:
            eff_leg_st = "none"
            p_meta_merged["explicit_legend_style"] = True
        else:
            if explicit_panel_leg is not None or ("legend_style" in cfg and cfg["legend_style"] is not None):
                p_meta_merged["explicit_legend_style"] = True
            eff_leg_st = p_cfg.get("legend_style", cfg.get("legend_style", "none" if is_pie_panel else ("interior_top_dual" if has_y2 else "corner_upper_left")))
        eff_coord = "pie" if is_pie_panel else str(p_cfg.get("coord", "cartesian"))

        eff_align_zero = bool(p_cfg.get("align_zero", has_y2))
        if y2_ax is not None and bool(y1_ax.invert) != bool(y2_ax.invert):
            if "align_zero" in p_cfg and bool(p_cfg.get("align_zero")):
                raise ValueError(
                    "align_zero=True is incompatible with inverting only one Y axis; "
                    "set align_zero=False or invert both Y axes."
                )
            eff_align_zero = False

        compiled_panels.append(
            PanelSpec(
                panel_id=pid,
                tag=tag,
                row=int(p_cfg.get("row", default_r)),
                col=int(p_cfg.get("col", default_c)),
                row_span=int(p_cfg.get("row_span", 1)),
                col_span=int(p_cfg.get("col_span", 1)),
                coord=eff_coord,
                x_axis=x_ax,
                y1_axis=y1_ax,
                y2_axis=y2_ax,
                z_axis=z_ax,
                layers=p_layers,
                insets=insets,
                guides=guides,
                equal_aspect=bool(p_cfg.get("equal_aspect", False)),
                align_zero=eff_align_zero,
                legend_style=eff_leg_st,
                box_linewidth_pt=float(p_cfg.get("box_linewidth_pt", default_lw)),
                share_x_with=p_cfg.get("share_x_with"),
                share_y_with=p_cfg.get("share_y_with"),
                meta=p_meta_merged,
            )
        )

    return FigureSpec(
        title=cfg.get("title", "Declarative_Chart_Grammar"),
        mode="chart_grammar",
        style_preset=cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        nrows=nrows,
        ncols=ncols,
        width_ratios=w_ratios,
        height_ratios=h_ratios,
        width_mm=float(cfg.get("width_mm", 180.0 if ncols > 1 else 140.0)),
        height_mm=float(cfg.get("height_mm", 90.0 * nrows if is_multi else 108.0)),
        panels=compiled_panels,
        layout=layout_spec,
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        template_override=cfg.get("template_override"),
        meta=fig_meta,
    )


# ---------------------------------------------------------------------------
# Public Entry Points
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# New mode compilers: xy_fit_and_band, bode_dual_panel,
#                     stat_distribution (new subtype), matrix_heatmap
# ---------------------------------------------------------------------------

def _compile_xy_fit_and_band(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> "FigureSpec":
    """
    Scatter + scientific curve fit + 95% CI shaded band (`xy_fit_and_band` / `dose_response_4pl`).
    Supports all `curve_models.SUPPORTED_CURVE_MODELS` ('linear', 'poly2', 'poly3', 'power',
    'exp_decay', 'arrhenius', 'michaelis_menten', 'dose_response_4pl', 'langmuir') across
    `>= 1` experimental series, plus subtype='band_only' for pre-computed CI bands.
    """
    _cm = _lazy_import_sibling("curve_models")
    fit_curve_with_ci95 = _cm.fit_curve_with_ci95

    raw_mode = str(cfg.get("mode") or "xy_fit_and_band").strip()
    is_4pl_mode = raw_mode == "dose_response_4pl"
    model = str(
        cfg.get("model")
        or cfg.get("fit_model")
        or ("dose_response_4pl" if is_4pl_mode else "linear")
    ).strip().lower()
    if model == "4pl":
        model = "dose_response_4pl"

    title = str(cfg.get("title", "Dose_Response_4PL" if model == "dose_response_4pl" else "xy_fit"))
    style_name = str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET))
    default_xlab = "Concentration (nM)" if model == "dose_response_4pl" else "x"
    default_ylab = "Cell Viability (%)" if model == "dose_response_4pl" else "y"
    x_label = str(cfg.get("x_label", default_xlab))
    y_label = str(cfg.get("y_label", default_ylab))
    default_xscale = "log10" if model == "dose_response_4pl" else "linear"
    x_scale = str(cfg.get("x_scale", default_xscale)).strip().lower()
    if x_scale == "log":
        x_scale = "log10"
    y_scale = str(cfg.get("y_scale", "linear")).strip().lower()

    n_grid = int(cfg.get("n_grid", 200))
    ci_level = float(cfg.get("ci_level", 0.95))
    subtype = str(cfg.get("subtype", "scatter_fit"))
    output_dir = cfg.get("output_dir")
    build_opju = bool(cfg.get("build_opju", True))
    locale = str(cfg.get("locale", "en"))

    series_specs: List[SeriesSpec] = []
    panel_meta: Dict[str, Any] = {"locale": locale}
    fig_meta: Dict[str, Any] = dict(cfg.get("meta") or {})
    if "locale" in cfg or is_4pl_mode or model not in ("linear", "poly2", "power"):
        fig_meta["locale"] = locale

    guides: List[GuideSpec] = []
    color_scheme = str(cfg.get("color_scheme", "paired_semantic"))

    if subtype == "band_only":
        raw_series = cfg.get("series", [])
        n_s = len(raw_series) or 1
        b_scheme = str(cfg.get("color_scheme", "sequential_blue_red"))
        palette = ot.resolve_series_colors(n_s, scheme=b_scheme)
        color_scheme = b_scheme
        for i, s in enumerate(raw_series):
            sc = str(s.get("color", palette[i % len(palette)]))
            x_vals = _as_float_list(s.get("x"), "x")
            y_vals = _as_float_list(s.get("y_mean") or s.get("y"), "y")
            y_err = _as_float_list(s.get("y_err"), "y_err")
            y_low = _as_float_list(s.get("y_low"), "y_low")
            y_high = _as_float_list(s.get("y_high"), "y_high")
            if (y_low is None or y_high is None) and y_vals is not None and y_err is not None and len(y_err) == len(y_vals):
                y_low = [yv - ev for yv, ev in zip(y_vals, y_err)]
                y_high = [yv + ev for yv, ev in zip(y_vals, y_err)]
            series_specs.append(SeriesSpec(
                name=str(s.get("name", f"series_{i}")),
                x=x_vals,
                y=y_vals,
                y_low=y_low,
                y_high=y_high,
                color=sc,
                line_style="solid",
                line_width_pt=float(s.get("line_width_pt", theme.get("curve_linewidth", 3.0))),
                marker_style=str(s.get("marker_style", "none")),
                meta={"mark_override": "line_band"},
            ))
    else:
        raw_series_list = list(cfg.get("series") or [])
        groups_to_fit: List[Dict[str, Any]] = []
        if raw_series_list and isinstance(raw_series_list[0], dict):
            for idx, s_dict in enumerate(raw_series_list):
                sx = _as_float_list(s_dict.get("x", cfg.get("x")), f"series[{idx}].x")
                sy_raw = s_dict.get("y") if s_dict.get("y") is not None else s_dict.get("values")
                s_err = _as_float_list(s_dict.get("y_err", s_dict.get("errors")), f"series[{idx}].y_err")
                # Support replicate matrix (n_conc x n_rep or list of replicate vectors) if supplied
                if sy_raw is None and isinstance(s_dict.get("replicates"), (list, tuple)) and sx is not None:
                    reps = s_dict["replicates"]
                    if reps and isinstance(reps[0], (list, tuple)):
                        # Detect shape: len(reps) == len(sx) -> per-x replicates; else replicate curves
                        if len(reps) == len(sx):
                            per_x = [[float(v) for v in row] for row in reps]
                        else:
                            per_x = [[float(reps[r][c]) for r in range(len(reps))] for c in range(len(sx))]
                        sy = [sum(r) / len(r) for r in per_x]
                        s_err = [
                            math.sqrt(sum((v - m) ** 2 for v in r) / max(len(r) - 1, 1)) if len(r) > 1 else 0.0
                            for r, m in zip(per_x, sy)
                        ]
                        fit_x = [ xv_i for xv_i, r in zip(sx, per_x) for _ in r ]
                        fit_y = [ v for r in per_x for v in r ]
                    else:
                        sy = _as_float_list(reps, f"series[{idx}].replicates")
                        fit_x, fit_y = sx, sy
                else:
                    sy = _as_float_list(sy_raw, f"series[{idx}].y")
                    fit_x, fit_y = sx, sy
                if sx is None or sy is None:
                    raise ValueError(f"xy_fit_and_band series[{idx}] requires numeric 'x' and 'y' arrays.")
                groups_to_fit.append(
                    {
                        "name": s_dict.get("name"),
                        "scatter_name": s_dict.get("scatter_name"),
                        "fit_name": s_dict.get("fit_name"),
                        "x": sx,
                        "y": sy,
                        "fit_x": fit_x,
                        "fit_y": fit_y,
                        "y_err": s_err,
                        "color": s_dict.get("color"),
                        "role": s_dict.get("role"),
                        "marker_style": s_dict.get("marker_style"),
                        "marker_size_pt": s_dict.get("marker_size_pt"),
                        "line_width_pt": s_dict.get("line_width_pt"),
                    }
                )
        else:
            x_raw = _as_float_list(cfg.get("x"), "x")
            y_raw = _as_float_list(cfg.get("y"), "y")
            if (x_raw is None or y_raw is None) and loaded_tables:
                tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "main")
                if tbl is not None and cfg.get("x_col") is not None and cfg.get("y_col") is not None:
                    x_raw = _as_float_list(_extract_column_from_table(tbl, cfg.get("x_col")), "x")
                    y_raw = _as_float_list(_extract_column_from_table(tbl, cfg.get("y_col")), "y")
            if x_raw is None or y_raw is None:
                raise ValueError(f"{raw_mode} requires 'x' and 'y' arrays in config (or in 'series').")
            groups_to_fit.append(
                {
                    "name": cfg.get("name"),
                    "scatter_name": cfg.get("scatter_name"),
                    "fit_name": cfg.get("fit_name"),
                    "x": x_raw,
                    "y": y_raw,
                    "fit_x": x_raw,
                    "fit_y": y_raw,
                    "y_err": _as_float_list(cfg.get("y_err"), "y_err"),
                    "color": cfg.get("color", ot.SEMANTIC_PALETTE["blue"]),
                    "role": cfg.get("role"),
                    "marker_style": cfg.get("marker_style"),
                    "marker_size_pt": cfg.get("marker_size_pt"),
                    "line_width_pt": cfg.get("line_width_pt"),
                }
            )

        n_groups = len(groups_to_fit)
        roles = [g.get("role") for g in groups_to_fit]
        has_roles = any(r is not None for r in roles)
        resolved_cols = ot.resolve_series_colors(
            n_groups,
            roles=(roles if has_roles else None),
            scheme=color_scheme,
        )

        curve_fits_list: List[Dict[str, Any]] = []
        for idx, g_item in enumerate(groups_to_fit):
            color_supplied = bool((raw_series_list and g_item.get("color")) or
                                  (n_groups == 1 and cfg.get("color")))
            if g_item.get("color"):
                g_color = ot.normalize_hex(str(g_item["color"]))
            elif n_groups == 1 and cfg.get("color"):
                g_color = ot.normalize_hex(str(cfg["color"]))
            else:
                g_color = resolved_cols[idx % len(resolved_cols)]

            raw_nm = g_item.get("name")
            grp_name = (
                ot.clean_semantic_sample_name(str(raw_nm), bool(cfg.get("clean_sample_prefix", False)))
                if raw_nm
                else ("Experimental" if n_groups == 1 else f"Group {idx + 1}")
            )
            if n_groups == 1 and not is_4pl_mode and not raw_nm:
                scatter_name = str(g_item.get("scatter_name") or cfg.get("scatter_name") or "Experimental")
                fit_name = str(g_item.get("fit_name") or cfg.get("fit_name") or f"{model.capitalize()} Fit (95% CI)")
            else:
                scatter_name = str(g_item.get("scatter_name") or grp_name)
                default_fn = f"{scatter_name} (4PL Fit)" if model == "dose_response_4pl" else f"{scatter_name} Fit (95% CI)"
                fit_name = str(g_item.get("fit_name") or default_fn)

            fit = fit_curve_with_ci95(
                g_item["fit_x"],
                g_item["fit_y"],
                model=model,
                n_grid=n_grid,
                ci_level=ci_level,
                x_scale=x_scale,
                T_in_kelvin=cfg.get("T_in_kelvin"),
            )
            x_fit = fit["x_grid"]
            y_fit_list = fit["y_fit"]
            y_low = fit["y_low"]
            y_high = fit["y_high"]
            eq_str = fit["equation_text"]
            km = dict(fit.get("key_metrics") or {})

            if model == "dose_response_4pl" and "IC50" in km:
                ann_str = f"{grp_name}: IC50 = {km['IC50']:.3g}, R²={fit['r2']:.4f}" if n_groups > 1 else f"IC50 = {km['IC50']:.3g}  R²={fit['r2']:.4f}"
            else:
                ann_str = f"{eq_str}  R²={fit['r2']:.4f}"

            fit_record = {
                "name": grp_name,
                "color": g_color,
                "model": fit["model"],
                "params": fit["params"],
                "param_se": fit["param_se"],
                "r2": fit["r2"],
                "adj_r2": fit["adj_r2"],
                "aic": fit["aic"],
                "bic": fit["bic"],
                "rmse": fit["rmse"],
                "equation_text": eq_str,
                "origin_rich_eq": fit.get("origin_rich_eq", ""),
                "key_metrics": km,
            }
            curve_fits_list.append(fit_record)

            series_specs.append(
                SeriesSpec(
                    name=scatter_name,
                    x=g_item["x"],
                    y=g_item["y"],
                    y_err=g_item.get("y_err"),
                    role="raw",
                    color=g_color,
                    marker_style=str(g_item.get("marker_style") or cfg.get("marker_style") or "circle_solid"),
                    marker_size_pt=float(g_item.get("marker_size_pt") or cfg.get("marker_size_pt") or 7.5),
                    line_style="none",
                    meta={
                        "series_group": grp_name,
                        "group_index": idx,
                        "_keep_source_color": color_supplied,
                        "error_type": str(cfg.get("error_bar", "SD")) if g_item.get("y_err") else None,
                    },
                )
            )
            series_specs.append(
                SeriesSpec(
                    name=fit_name,
                    x=x_fit,
                    y=y_fit_list,
                    y_low=y_low,
                    y_high=y_high,
                    role="fit",
                    color=g_color,
                    line_style="solid",
                    line_width_pt=float(g_item.get("line_width_pt") or cfg.get("line_width_pt") or theme.get("curve_linewidth", 3.0)),
                    marker_style="none",
                    meta={
                        "mark_override": "line_band",
                        "series_group": grp_name,
                        "group_index": idx,
                        "annotation": ann_str,
                        "r2": fit["r2"],
                        "equation_str": eq_str,
                        "origin_rich_eq": fit.get("origin_rich_eq", ""),
                        "key_metrics": km,
                    },
                )
            )

        panel_meta["curve_fits"] = curve_fits_list
        fig_meta["curve_fits"] = curve_fits_list
        if len(curve_fits_list) == 1:
            cf0 = curve_fits_list[0]
            if model == "dose_response_4pl" and "IC50" in cf0["key_metrics"]:
                panel_meta["regression_equation"] = cf0["origin_rich_eq"] or f"IC50 = {cf0['key_metrics']['IC50']:.4g}"
            else:
                panel_meta["regression_equation"] = cf0["equation_text"]
            panel_meta["r_squared"] = f"{cf0['r2']:.4f}"
        else:
            if model == "dose_response_4pl":
                ic50_parts = [
                    f"{cf['name']}: IC\\-(50) = {cf['key_metrics']['IC50']:.3g}"
                    for cf in curve_fits_list
                    if "IC50" in cf.get("key_metrics", {})
                ]
                panel_meta["regression_equation"] = ";  ".join(ic50_parts)
                panel_meta["r_squared"] = f"{curve_fits_list[0]['r2']:.4f}"
            else:
                panel_meta["regression_equation"] = curve_fits_list[0]["equation_text"]
                panel_meta["r_squared"] = f"{curve_fits_list[0]['r2']:.4f}"

        # Auto-attach IC50 horizontal & vertical dashed drop-line guides for 4PL
        if model == "dose_response_4pl" and bool(cfg.get("show_ic50_guides", True)):
            valid_4pl = [cf for cf in curve_fits_list if cf.get("key_metrics", {}).get("IC50") is not None]
            if valid_4pl:
                if cfg.get("ic50_ref_y") is not None:
                    ref_y = float(cfg["ic50_ref_y"])
                else:
                    spans_50 = all(
                        min(cf["key_metrics"].get("bottom", 0.0), cf["key_metrics"].get("top", 100.0)) - 5.0
                        <= 50.0
                        <= max(cf["key_metrics"].get("bottom", 0.0), cf["key_metrics"].get("top", 100.0)) + 5.0
                        for cf in valid_4pl
                    )
                    ref_y = 50.0 if spans_50 else float(valid_4pl[0]["key_metrics"].get("mid_y", 50.0))
                guides.append(
                    GuideSpec(
                        kind="hline",
                        value=ref_y,
                        color="#666666",
                        line_style="dashed",
                        line_width_pt=1.5,
                        label=str(cfg.get("ic50_hline_label", "")),
                        meta={"guide_role": "ic50_mid_response"},
                    )
                )
                for cf in valid_4pl:
                    ic50_val = float(cf["key_metrics"]["IC50"])
                    if ic50_val > 0.0 or x_scale != "log10":
                        guides.append(
                            GuideSpec(
                                kind="vline",
                                value=ic50_val,
                                color=cf["color"],
                                line_style="dashed",
                                line_width_pt=1.6,
                                label=f"IC50 = {ic50_val:.3g}",
                                meta={
                                    "guide_role": "ic50_drop",
                                    "series": cf["name"],
                                    "ic50": ic50_val,
                                    "mid_y": float(cf["key_metrics"].get("mid_y", ref_y)),
                                    "ref_y": ref_y,
                                },
                            )
                        )

    if cfg.get("guides"):
        guides.extend(_build_guides_from_cfg(cfg["guides"], theme))

    layer = LayerSpec(
        layer_id="xy_fit_main",
        mark="line_band",
        series=series_specs,
        color_scheme=color_scheme,
    )
    x_axis = AxisSpec(
        which="x",
        label=x_label,
        scale=x_scale,
        limits=tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else None,
    )
    y1_axis = AxisSpec(
        which="y1",
        label=y_label,
        scale=y_scale,
        limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else None,
    )
    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        layers=[layer],
        guides=guides,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "corner_upper_right" if model == "dose_response_4pl" else "corner_upper_left")),
        meta=panel_meta,
    )
    return FigureSpec(
        title=title,
        mode="dose_response_4pl" if is_4pl_mode else "xy_fit_and_band",
        subtype=subtype,
        style_preset=style_name,
        theme=theme,
        nrows=1,
        ncols=1,
        panels=[panel],
        output_dir=output_dir,
        build_opju=build_opju,
        meta=fig_meta,
    )


def _compile_dose_response_4pl(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> "FigureSpec":
    """Dedicated compiler entry point for `mode == 'dose_response_4pl'`."""
    sub_cfg = copy.deepcopy(cfg)
    sub_cfg["mode"] = "dose_response_4pl"
    sub_cfg.setdefault("model", "dose_response_4pl")
    sub_cfg.setdefault("x_scale", "log10")
    sub_cfg.setdefault("locale", "en")
    return _compile_xy_fit_and_band(sub_cfg, theme, loaded_tables)


def _compile_bode_dual_panel(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> "FigureSpec":
    """
    Bode plot: 2-row, 1-col panel layout.
    Top panel:    |Z| (Ohm) vs Frequency (Hz), log-log axes, X labels hidden.
    Bottom panel: -Phase (deg.) vs Frequency (Hz), log-linear axes, X labels shown.
    """
    title = str(cfg.get("title", "bode_plot"))
    style_name = str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET))
    output_dir = cfg.get("output_dir")
    build_opju = bool(cfg.get("build_opju", True))
    raw_series = cfg.get("series", [])
    n = max(len(raw_series), 1)
    roles = [s.get("role") if isinstance(s, dict) else None for s in raw_series]
    has_roles = any(r is not None for r in roles)
    default_cs = "paired_semantic" if has_roles else "sequential_blue_red"
    color_scheme = str(cfg.get("color_scheme", default_cs))
    colors = ot.resolve_series_colors(
        n,
        roles=(roles if (has_roles and len(roles) == n) else None),
        scheme=color_scheme,
    )

    top_series: List[SeriesSpec] = []
    bot_series: List[SeriesSpec] = []

    for i, s in enumerate(raw_series):
        if not isinstance(s, dict):
            continue
        col = str(s.get("color", colors[i % len(colors)]))
        name = ot.clean_semantic_sample_name(str(s.get("name", f"EIS_{i}")))
        freq = _as_float_list(
            s.get("freq") or s.get("frequency") or s.get("freq_Hz"), "freq"
        )
        z_mag = _as_float_list(
            s.get("z_mag") or s.get("Z_mag") or s.get("z_mod") or s.get("Z_mod"), "z_mag"
        )
        phase_lbl_cfg = str(cfg.get("phase_label", "-Phase (deg.)"))
        has_neg_phase_explicit = s.get("neg_phase") is not None
        phase = _as_float_list(
            s.get("neg_phase") if has_neg_phase_explicit else (s.get("phase") or s.get("phase_deg")), "phase"
        )
        if not freq and (s.get("file") or cfg.get("input_file")):
            try:
                _parsers = _lazy_import_sibling("parsers")
                _pr = _parsers.parse_eis(Path(s.get("file") or cfg["input_file"]))
                freq = _as_float_list(_pr["freq_Hz"].tolist(), "freq")
                z_mag = _as_float_list(_pr["z_mod"].tolist(), "z_mag")
                phase = _as_float_list(_pr["phase_deg"].tolist(), "phase")
            except Exception:
                pass
        if phase and not has_neg_phase_explicit and phase_lbl_cfg.strip().startswith("-"):
            sorted_ph = sorted(float(pv) for pv in phase)
            med_ph = sorted_ph[len(sorted_ph) // 2]
            if med_ph < 0.0:
                phase = [-float(pv) for pv in phase]
        mk_style = str(s.get("marker_style", "circle_solid"))
        mk_sz = float(s.get("marker_size_pt", 6.2))
        lw_pt = float(s.get("line_width_pt", theme.get("curve_linewidth", 3.0)))
        if freq and z_mag:
            top_series.append(SeriesSpec(
                name=name, x=freq, y=z_mag, color=col,
                line_style="solid", line_width_pt=lw_pt,
                marker_style=mk_style, marker_size_pt=mk_sz,
            ))
        if freq and phase:
            bot_series.append(SeriesSpec(
                name=name, x=freq, y=phase, color=col,
                line_style="solid", line_width_pt=lw_pt,
                marker_style=mk_style, marker_size_pt=mk_sz,
            ))

    if not top_series:
        top_series = [SeriesSpec(name="Z_placeholder", x=[1.0], y=[1.0],
                                  color=ot.SEMANTIC_PALETTE["blue"], line_style="solid")]
    if not bot_series:
        bot_series = [SeriesSpec(name="Phase_placeholder", x=[1.0], y=[0.0],
                                  color=ot.SEMANTIC_PALETTE["blue"], line_style="solid")]

    top_layer = LayerSpec(layer_id="zmag", mark="line_scatter", series=top_series,
                           color_scheme=color_scheme)
    bot_layer = LayerSpec(layer_id="phase", mark="line_scatter", series=bot_series,
                           color_scheme=color_scheme)

    bode_bt = float(theme.get("figure_box_linewidth", 3.0))
    panel_top = PanelSpec(
        panel_id="panel_top",
        tag="a",
        row=0,
        col=0,
        x_axis=AxisSpec(which="x", label="", scale="log10",
                         tick_policy={"show_labels": False, "tick_in": True, "minor_ticks": True}),
        y1_axis=AxisSpec(which="y1", label=str(cfg.get("z_label", "|Z| (Ω)")), scale="log10",
                          tick_policy={"tick_in": True, "minor_ticks": True}),
        layers=[top_layer],
        box_linewidth_pt=bode_bt,
        meta={"bode_panel": "top"},
    )
    panel_bot = PanelSpec(
        panel_id="panel_bot",
        tag="b",
        row=1,
        col=0,
        x_axis=AxisSpec(which="x", label=str(cfg.get("x_label", "Frequency (Hz)")), scale="log10",
                         tick_policy={"tick_in": True, "minor_ticks": True}),
        y1_axis=AxisSpec(which="y1", label=str(cfg.get("phase_label", "-Phase (deg.)")), scale="linear",
                          tick_policy={"tick_in": True}),
        layers=[bot_layer],
        box_linewidth_pt=bode_bt,
        share_x_with="panel_top",
        meta={"bode_panel": "bottom"},
    )

    return FigureSpec(
        title=title,
        mode="bode_dual_panel",
        style_preset=style_name,
        theme=theme,
        nrows=2,
        ncols=1,
        height_ratios=[1.0, 1.0],
        panels=[panel_top, panel_bot],
        output_dir=output_dir,
        build_opju=build_opju,
    )


def _compile_stat_distribution_new(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> "FigureSpec":
    """
    Statistical distribution chart for the 'stat_distribution' grammar mode.
    Subtypes: box_jitter (default), violin_box, half_violin.
    Each series carries raw parallel-sample y array.
    """
    title = str(cfg.get("title", "stat_dist"))
    style_name = str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET))
    x_label = str(cfg.get("x_label", ""))
    y_label = str(cfg.get("y_label", ""))
    subtype = str(cfg.get("subtype", "box_jitter"))
    output_dir = cfg.get("output_dir")
    build_opju = bool(cfg.get("build_opju", True))
    group_col = cfg.get("group_col")
    value_col = cfg.get("value_col")
    sample_filter = cfg.get("sample_filter")
    label_map = cfg.get("label_map") or {}
    raw_series = list(cfg.get("series", []))

    def _extract_groups_from_df(df_obj: Any, fallback_name: str) -> None:
        import pandas as _pd
        work_df = df_obj.copy()
        if isinstance(sample_filter, dict):
            for fk, fv in sample_filter.items():
                if fk in work_df.columns:
                    allowed = {str(x).strip() for x in (fv if isinstance(fv, (list, tuple, set)) else [fv])}
                    work_df = work_df.loc[work_df[fk].astype(str).str.strip().isin(allowed)].copy()
        if group_col and value_col and group_col in work_df.columns and value_col in work_df.columns:
            if isinstance(sample_filter, (list, tuple)):
                allowed_g = [str(x).strip() for x in sample_filter]
                work_df = work_df.loc[work_df[group_col].astype(str).str.strip().isin(set(allowed_g))].copy()
            for g_name, g_df in work_df.groupby(group_col, sort=False):
                vals = _pd.to_numeric(g_df[value_col], errors="coerce").dropna().tolist()
                if vals:
                    g_str = str(g_name).strip()
                    mapped_nm = str(label_map.get(g_str, label_map.get(ot.clean_semantic_sample_name(g_str), g_str)))
                    raw_series.append({"name": mapped_nm, "y": vals})
        elif len(work_df.columns) == 1:
            vals = _pd.to_numeric(work_df.iloc[:, 0], errors="coerce").dropna().tolist()
            if vals:
                raw_series.append({"name": str(fallback_name), "y": vals})
        else:
            for col_nm in work_df.columns:
                vals = _pd.to_numeric(work_df[col_nm], errors="coerce").dropna().tolist()
                if vals:
                    c_str = str(col_nm).strip()
                    raw_series.append({"name": str(label_map.get(c_str, c_str)), "y": vals})

    if not raw_series and loaded_tables:
        for grp_name, grp_data in loaded_tables.items():
            if isinstance(grp_data, list):
                raw_series.append({"name": str(grp_name), "y": grp_data})
            elif hasattr(grp_data, "columns") and hasattr(grp_data, "iloc"):
                _extract_groups_from_df(grp_data, str(grp_name))
            elif hasattr(grp_data, "tolist"):
                raw_series.append({"name": str(grp_name), "y": grp_data.tolist()})

    if not raw_series and cfg.get("input_file"):
        try:
            _et = _lazy_import_sibling("electrochem_transforms")
            _df = _et.load_tabular_sheet(
                cfg["input_file"],
                sheet=cfg.get("sheet", 0),
                header_row=cfg.get("header_row", 0),
            )
            _extract_groups_from_df(_df, "group_0")
        except Exception:
            pass

    n = max(len(raw_series), 1)
    default_cs = "paired_semantic" if n <= 6 else "sequential_blue_red"
    cs = str(cfg.get("color_scheme", default_cs))
    roles = [s.get("role") if isinstance(s, dict) else None for s in raw_series]
    has_roles = any(r is not None for r in roles)
    colors = ot.resolve_series_colors(
        n,
        roles=(roles if (has_roles and len(roles) == n) else None),
        scheme=cs,
    )

    series_specs: List[SeriesSpec] = []
    for i, s in enumerate(raw_series):
        col = str(s.get("color", colors[i % len(colors)]))
        y_vals = _as_float_list(s.get("y") if s.get("y") is not None else s.get("values"), "y")
        clean_nm = ot.clean_semantic_sample_name(str(s.get("name", f"group_{i}")))
        series_specs.append(SeriesSpec(
            name=clean_nm,
            y=y_vals,
            color=col,
            meta={
                "subtype": subtype,
                "label": str(s.get("label", clean_nm)),
            },
        ))

    if not series_specs:
        series_specs = [SeriesSpec(name="placeholder", y=[0.0],
                                    color=ot.SEMANTIC_PALETTE["blue"])]

    cats = [s.name for s in series_specs]
    layer = LayerSpec(
        layer_id="stat_main",
        mark="stat_distribution",   # renderer checks mark=="stat_distribution"
        series=series_specs,
        categories=cats,
        color_scheme=cs,
        style_overrides={"subtype": subtype},
    )
    x_axis = AxisSpec(which="x", label=x_label, axis_kind="categorical", categories=cats)
    y1_axis = AxisSpec(which="y1", label=y_label)
    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        layers=[layer],
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "none")),
    )
    return FigureSpec(
        title=title,
        mode="stat_distribution",
        subtype=subtype,
        style_preset=style_name,
        theme=theme,
        nrows=1,
        ncols=1,
        panels=[panel],
        output_dir=output_dir,
        build_opju=build_opju,
    )


def _compile_matrix_heatmap_new(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> "FigureSpec":
    """
    2D matrix heatmap with optional value labels.
    series[0] (or top-level cfg) carries matrix_x, matrix_y, matrix_z, x_labels, y_labels.
    """
    title = str(cfg.get("title", "matrix_heatmap"))
    style_name = str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET))
    x_label = str(cfg.get("x_label", ""))
    y_label = str(cfg.get("y_label", ""))
    output_dir = cfg.get("output_dir")
    build_opju = bool(cfg.get("build_opju", True))

    color_scheme, palette_colors, center_zero = _resolve_2d_continuous_colormap(
        cfg,
        default_scheme="diverging_blue_white_red",
    )
    show_value_labels = bool(cfg.get("show_value_labels", cfg.get("show_values", True)))
    value_format = str(cfg.get("value_format", ".2f")).lstrip(":").strip("{}")

    raw_series = cfg.get("series", [{}])
    s0 = raw_series[0] if raw_series and isinstance(raw_series[0], dict) else {}

    def _safe_matrix_z(val: Any) -> Optional[List[List[float]]]:
        if val is None:
            return None
        if hasattr(val, "tolist"):
            val = val.tolist()
        return _as_2d_float_matrix(val)

    matrix_x_raw = _as_any_list(s0.get("matrix_x")) or _as_any_list(cfg.get("matrix_x")) or []
    matrix_y_raw = _as_any_list(s0.get("matrix_y")) or _as_any_list(cfg.get("matrix_y")) or []
    matrix_z_raw = (
        _safe_matrix_z(s0.get("matrix_z"))
        or _safe_matrix_z(s0.get("z_matrix"))
        or _safe_matrix_z(cfg.get("matrix_z"))
        or _safe_matrix_z(cfg.get("z_matrix"))
    )
    x_lbls_cfg = (
        _as_any_list(s0.get("x_labels"))
        or _as_any_list(s0.get("x_categories"))
        or _as_any_list((s0.get("meta") or {}).get("x_labels") if isinstance(s0.get("meta"), dict) else None)
        or _as_any_list(cfg.get("x_labels"))
        or _as_any_list(cfg.get("x_categories"))
    )
    y_lbls_cfg = (
        _as_any_list(s0.get("y_labels"))
        or _as_any_list(s0.get("y_categories"))
        or _as_any_list((s0.get("meta") or {}).get("state_labels") if isinstance(s0.get("meta"), dict) else None)
        or _as_any_list(cfg.get("y_labels"))
        or _as_any_list(cfg.get("y_categories"))
    )

    if cfg.get("input_file") and (matrix_z_raw is None or (x_lbls_cfg is None and y_lbls_cfg is None)):
        try:
            _et = _lazy_import_sibling("electrochem_transforms")
            _m_res = _et.load_2d_field_matrix(cfg)
            if matrix_z_raw is None:
                matrix_z_raw = _safe_matrix_z(_m_res.get("matrix_z"))
            if not matrix_x_raw and _m_res.get("matrix_x") is not None:
                _mx = _m_res["matrix_x"]
                matrix_x_raw = _mx.tolist() if hasattr(_mx, "tolist") else list(_mx)
            if not matrix_y_raw and _m_res.get("matrix_y") is not None:
                _my = _m_res["matrix_y"]
                matrix_y_raw = _my.tolist() if hasattr(_my, "tolist") else list(_my)
            if x_lbls_cfg is None and _m_res.get("x_labels"):
                x_lbls_cfg = list(_m_res["x_labels"])
            if y_lbls_cfg is None and _m_res.get("y_labels"):
                y_lbls_cfg = list(_m_res["y_labels"])
        except Exception:
            pass

    if matrix_z_raw is None:
        matrix_z_raw = [[0.0]]

    ny = len(matrix_z_raw)
    nx = len(matrix_z_raw[0]) if ny > 0 else 1

    def _is_num_seq(seq: List[Any]) -> bool:
        if not seq:
            return False
        try:
            for v in seq:
                if isinstance(v, bool):
                    return False
                float(v)
            return True
        except (TypeError, ValueError):
            return False

    num_mx = (
        [float(v) for v in matrix_x_raw]
        if (len(matrix_x_raw) == nx and _is_num_seq(matrix_x_raw))
        else [float(i + 1) for i in range(nx)]
    )
    num_my = (
        [float(v) for v in matrix_y_raw]
        if (len(matrix_y_raw) == ny and _is_num_seq(matrix_y_raw))
        else [float(i + 1) for i in range(ny)]
    )

    x_lbls = [
        str(v)
        for v in (
            x_lbls_cfg
            or (matrix_x_raw if (matrix_x_raw and not _is_num_seq(matrix_x_raw)) else [])
            or [str(v) for v in matrix_x_raw]
        )
    ]
    y_lbls = [
        str(v)
        for v in (
            y_lbls_cfg
            or (matrix_y_raw if (matrix_y_raw and not _is_num_seq(matrix_y_raw)) else [])
            or [str(v) for v in matrix_y_raw]
        )
    ]

    flat_z = [v for row in matrix_z_raw for v in row]
    min_z = min(flat_z) if flat_z else -1.0
    max_z = max(flat_z) if flat_z else 1.0
    if cfg.get("z_limits") is not None:
        z_lims: Optional[Tuple[float, float]] = (float(cfg["z_limits"][0]), float(cfg["z_limits"][1]))
    elif cfg.get("z_min") is not None or cfg.get("z_max") is not None:
        z_lims = (
            float(cfg.get("z_min", -1.0 if center_zero else min_z)),
            float(cfg.get("z_max", 1.0 if center_zero else max_z)),
        )
    elif center_zero:
        abs_m = max(abs(min_z), abs(max_z), 1e-6)
        z_lims = (-1.0, 1.0) if abs_m <= 1.0001 else (-abs_m, abs_m)
    else:
        z_lims = (min_z, max_z)

    hm_lbl_kw = _extract_label_style_kwargs(s0, cfg)
    eff_hm_lcol = hm_lbl_kw["label_color"] if hm_lbl_kw["label_color"] is not None else "auto_contrast"
    eff_hm_lfs = float(hm_lbl_kw["label_fontsize_pt"] or cfg.get("value_fontsize_pt", 20.5))
    if hm_lbl_kw["label_format"] is not None and "value_format" not in cfg:
        value_format = str(hm_lbl_kw["label_format"]).lstrip(":").strip("{}")

    series_spec = SeriesSpec(
        name=str(s0.get("name", "heatmap")),
        matrix_x=num_mx,
        matrix_y=num_my,
        matrix_z=matrix_z_raw,
        label_color=eff_hm_lcol,
        show_value_labels=show_value_labels,
        value_format="{:" + value_format + "}",
        label_placement=hm_lbl_kw["label_placement"] or "inside",
        label_format=hm_lbl_kw["label_format"],
        label_fontsize_pt=hm_lbl_kw["label_fontsize_pt"],
        label_offset_y=hm_lbl_kw["label_offset_y"],
        meta={
            "matrix_x_labels": x_lbls,
            "matrix_y_labels": y_lbls,
            "x_labels": x_lbls,
            "state_labels": y_lbls,
            "color_scheme": color_scheme,
            "center_zero": center_zero,
            "_explicit_label_color": True,
        },
    )

    layer = LayerSpec(
        layer_id="heatmap_main",
        mark="matrix_heatmap",
        series=[series_spec],
        categories=x_lbls or None,
        color_scheme=color_scheme,
        palette_colors=palette_colors,
        show_value_labels=show_value_labels,
        value_label_size_pt=eff_hm_lfs,
        label_placement=hm_lbl_kw["label_placement"] or "inside",
        label_format=hm_lbl_kw["label_format"],
        label_color=eff_hm_lcol,
        label_fontsize_pt=hm_lbl_kw["label_fontsize_pt"],
        label_offset_y=hm_lbl_kw["label_offset_y"],
        style_overrides={"center_zero": center_zero, "value_format": value_format},
    )
    x_axis = AxisSpec(
        which="x",
        label=x_label,
        axis_kind="categorical" if x_lbls else "quantitative",
        categories=x_lbls or None,
    )
    y1_axis = AxisSpec(
        which="y1",
        label=y_label,
        categories=y_lbls or None,
    )
    z_axis = AxisSpec(
        which="z",
        label=str(cfg.get("z_label", cfg.get("c_label", "Value" if center_zero else ""))),
        limits=z_lims,
    )
    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        z_axis=z_axis,
        layers=[layer],
        equal_aspect=bool(cfg.get("equal_aspect", True)),
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style="none",
    )
    return FigureSpec(
        title=title,
        mode="matrix_heatmap",
        style_preset=style_name,
        theme=theme,
        nrows=1,
        ncols=1,
        panels=[panel],
        output_dir=output_dir,
        build_opju=build_opju,
    )


def _extract_multi_group_replicates(
    cfg: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
    stat_engine_mod: Any,
) -> List[Dict[str, Any]]:
    """
    Normalize multi-group replicate inputs from `cfg['groups']` (dict or list of dicts),
    `cfg['series']`, `cfg['rows']`, `loaded_tables`, or `cfg['input_file']` into an ordered
    list of `{'name': str, 'values': List[float], 'role': Optional[str], 'color': Optional[str]}`.
    """
    clean_prefix = bool(cfg.get("clean_sample_prefix", False))
    label_map = cfg.get("label_map") or {}
    out: List[Dict[str, Any]] = []

    raw_groups = cfg.get("groups")
    if isinstance(raw_groups, dict):
        for g_key, g_vals in raw_groups.items():
            nm = str(label_map.get(g_key, ot.clean_semantic_sample_name(str(g_key), clean_prefix)))
            if isinstance(g_vals, dict):
                vals = _as_float_list(
                    g_vals.get("values") if g_vals.get("values") is not None else (g_vals.get("y") if g_vals.get("y") is not None else g_vals.get("raw_points")),
                    f"groups[{g_key!r}]",
                ) or []
                out.append({"name": nm, "values": vals, "role": g_vals.get("role"), "color": g_vals.get("color")})
            else:
                vals = _as_float_list(g_vals, f"groups[{g_key!r}]") or []
                out.append({"name": nm, "values": vals, "role": None, "color": None})
    elif isinstance(raw_groups, (list, tuple)) and raw_groups:
        for idx, item in enumerate(raw_groups):
            if isinstance(item, dict):
                raw_nm = str(item.get("name", item.get("group", f"Group {idx + 1}")))
                nm = str(label_map.get(raw_nm, ot.clean_semantic_sample_name(raw_nm, clean_prefix)))
                v_seq = (
                    item.get("values")
                    if item.get("values") is not None
                    else (item.get("y") if item.get("y") is not None else item.get("raw_points"))
                )
                vals = _as_float_list(v_seq, f"groups[{idx}]") or []
                out.append({"name": nm, "values": vals, "role": item.get("role"), "color": item.get("color")})

    if not out and isinstance(cfg.get("series"), (list, tuple)):
        for idx, s_item in enumerate(cfg["series"]):
            if isinstance(s_item, dict):
                raw_nm = str(s_item.get("name", s_item.get("group", f"Group {idx + 1}")))
                nm = str(label_map.get(raw_nm, ot.clean_semantic_sample_name(raw_nm, clean_prefix)))
                v_seq = (
                    s_item.get("values")
                    if s_item.get("values") is not None
                    else (s_item.get("y") if s_item.get("y") is not None else s_item.get("raw_points"))
                )
                vals = _as_float_list(v_seq, f"series[{idx}]") or []
                out.append({"name": nm, "values": vals, "role": s_item.get("role"), "color": s_item.get("color")})

    group_col = cfg.get("group_col")
    value_col = cfg.get("value_col")
    bio_unit_col = cfg.get("bio_unit_col")

    if not out and cfg.get("rows") is not None and group_col and value_col:
        agg = stat_engine_mod.aggregate_replicates(cfg["rows"], group_col, value_col, bio_unit_col=bio_unit_col)
        for g_key, vals in agg.items():
            nm = str(label_map.get(g_key, ot.clean_semantic_sample_name(str(g_key), clean_prefix)))
            out.append({"name": nm, "values": [float(v) for v in vals], "role": None, "color": None})

    if not out:
        tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "main")
        if tbl is None and cfg.get("input_file"):
            _et = _lazy_import_sibling("electrochem_transforms")
            tbl = _et.load_tabular_sheet(
                cfg["input_file"],
                sheet=cfg.get("sheet", 0),
                header_row=cfg.get("header_row", 0),
            )
        if tbl is not None:
            if group_col and value_col:
                agg = stat_engine_mod.aggregate_replicates(tbl, group_col, value_col, bio_unit_col=bio_unit_col)
                for g_key, vals in agg.items():
                    nm = str(label_map.get(g_key, ot.clean_semantic_sample_name(str(g_key), clean_prefix)))
                    out.append({"name": nm, "values": [float(v) for v in vals], "role": None, "color": None})
            elif hasattr(tbl, "columns"):
                import pandas as _pd

                for col_nm in tbl.columns:
                    vals = _pd.to_numeric(tbl[col_nm], errors="coerce").dropna().tolist()
                    if vals:
                        nm = str(label_map.get(str(col_nm), ot.clean_semantic_sample_name(str(col_nm), clean_prefix)))
                        out.append({"name": nm, "values": [float(v) for v in vals], "role": None, "color": None})

    out = [g for g in out if len(g["values"]) > 0]
    if not out:
        raise ValueError(f"Mode {cfg.get('mode')!r} requires non-empty multi-group replicate data in 'groups' or 'series'.")
    return out


def _build_sig_bracket_guides(
    brackets: Sequence[Dict[str, Any]],
    *,
    color: str = "#111111",
    line_width_pt: float = 1.6,
    font_size_pt: float = 20.0,
) -> List[GuideSpec]:
    """Convert `stat_engine.compute_sig_bracket_tiers` output dicts into `GuideSpec(kind='sig_bracket')`."""
    guides: List[GuideSpec] = []
    for br in brackets:
        guides.append(
            GuideSpec(
                kind="sig_bracket",
                axis="y1",
                value=float(br["y_bar"]),
                x=float(br["x1"]),
                x2=float(br["x2"]),
                tip_drop=float(br["tip_drop"]),
                label=str(br.get("label") or br.get("stars") or ""),
                color=color,
                line_style="solid",
                line_width_pt=line_width_pt,
                font_size_pt=font_size_pt,
                meta=dict(br),
            )
        )
    return guides


def _compile_stat_bar_dot_sig(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> "FigureSpec":
    """
    Compile `stat_bar_dot_sig`: mean±SD/SEM/CI95 column bars overlaid with individual replicate
    dots (`LayerSpec(mark='bar_dot_error')`) and auto-computed significance brackets (`sig_bracket`).
    """
    _se = _lazy_import_sibling("stat_engine")

    group_items = _extract_multi_group_replicates(cfg, loaded_tables, _se)
    group_names = [g["name"] for g in group_items]
    groups_map = {g["name"]: g["values"] for g in group_items}
    n_groups = len(group_items)

    err_type = str(cfg.get("error_bar") or cfg.get("error_type") or "SD").strip().upper()
    if err_type not in ("SD", "SEM", "CI95", "95% CI"):
        raise ValueError(f"Unsupported error_bar={err_type!r} in 'stat_bar_dot_sig'; expected 'SD', 'SEM', or 'CI95'.")

    paired = bool(cfg.get("paired", False))
    control_group = cfg.get("control_group")
    p_adjust = str(cfg.get("p_adjust", "fdr_bh"))
    alpha = float(cfg.get("alpha", 0.05))
    raw_pairs = cfg.get("pairs")
    pairs = [tuple(p) for p in raw_pairs] if raw_pairs is not None else None
    hide_ns = bool(cfg.get("hide_ns", True))
    max_brackets = int(cfg.get("max_brackets", 6))
    show_stats = bool(cfg.get("show_stats", True))
    locale = str(cfg.get("locale", "en"))

    if n_groups >= 2:
        stat_report = _se.run_group_comparisons(
            groups_map,
            paired=paired,
            control_group=control_group,
            p_adjust=p_adjust,
            alpha=alpha,
            pairs=pairs,
        )
    else:
        stat_report = {
            "omnibus_test": "none",
            "omnibus_stat": 0.0,
            "omnibus_p": 1.0,
            "parametric": True,
            "homoscedastic": True,
            "levene_p": 1.0,
            "p_adjust_method": p_adjust,
            "summary": _se.summarize_groups(groups_map),
            "comparisons": [],
        }

    summary_by_name = {row["group"]: row for row in stat_report["summary"]}
    scheme = str(cfg.get("color_scheme", "paired_semantic"))
    roles = [g.get("role") for g in group_items]
    has_roles = any(r is not None for r in roles)
    resolved_cols = ot.resolve_series_colors(
        n_groups,
        roles=(roles if has_roles else None),
        scheme=scheme,
    )

    series_specs: List[SeriesSpec] = []
    group_tops: List[float] = []
    all_raw_min = min(min(g["values"]) for g in group_items)

    for idx, g_item in enumerate(group_items):
        g_name = g_item["name"]
        vals = [float(v) for v in g_item["values"]]
        s_row = summary_by_name[g_name]
        mean_v = float(s_row["mean"])
        if err_type == "SEM":
            err_v = float(s_row["sem"])
        elif err_type in ("CI95", "95% CI"):
            err_v = float(s_row["ci95_half"])
        else:
            err_v = float(s_row["sd"])

        c_hex = ot.normalize_hex(str(g_item["color"])) if g_item.get("color") else resolved_cols[idx % len(resolved_cols)]
        grad = ot.compute_gradient_pair_and_label_color(c_hex)
        top_v = max(max(vals), mean_v + err_v)
        group_tops.append(top_v)

        series_specs.append(
            SeriesSpec(
                name=g_name,
                x=[g_name],
                y=[mean_v],
                y_err=[err_v],
                role=g_item.get("role"),
                color=c_hex,
                gradient_top_color=grad.top_hex,
                gradient_bottom_color=grad.bottom_hex,
                label_color=grad.label_hex,
                show_value_labels=bool(cfg.get("show_value_labels", False)),
                value_format=str(cfg.get("value_format", "{:.2f}")),
                y_unit=cfg.get("y_unit"),
                meta={
                    "raw_points": vals,
                    "n": int(s_row["n"]),
                    "error_type": "CI95" if err_type == "95% CI" else err_type,
                    "group_index": idx,
                    "x_pos": float(idx + 1),
                    "mean": mean_v,
                    "sd": float(s_row["sd"]),
                    "sem": float(s_row["sem"]),
                    "ci95_half": float(s_row["ci95_half"]),
                    "median": float(s_row["median"]),
                },
            )
        )

    guides: List[GuideSpec] = []
    if show_stats and stat_report.get("comparisons"):
        bracket_tiers = _se.compute_sig_bracket_tiers(
            stat_report["comparisons"],
            group_names,
            group_tops,
            hide_ns=hide_ns,
            max_brackets=max_brackets,
            data_min=min(0.0, all_raw_min),
        )
        stat_report["brackets"] = bracket_tiers
        guides.extend(
            _build_sig_bracket_guides(
                bracket_tiers,
                color=str(cfg.get("bracket_color", "#111111")),
                line_width_pt=float(cfg.get("bracket_linewidth_pt", theme.get("guide_linewidth", 1.6))),
                font_size_pt=float(cfg.get("bracket_fontsize_pt", theme.get("callout_font_size", 20.0))),
            )
        )
    if cfg.get("guides"):
        guides.extend(_build_guides_from_cfg(cfg["guides"], theme))

    norm_err_type = "CI95" if err_type == "95% CI" else err_type
    layer = LayerSpec(
        layer_id="bar_dot_sig_main",
        mark="bar_dot_error",
        y_axis="y1",
        series=series_specs,
        categories=group_names,
        color_scheme=scheme,
        palette_colors=[s.color for s in series_specs if s.color],
        show_value_labels=bool(cfg.get("show_value_labels", False)),
        style_overrides={
            "error_type": norm_err_type,
            "jitter_width": float(cfg.get("jitter_width", 0.13)),
        },
    )
    x_axis = AxisSpec(
        which="x",
        label=str(cfg.get("x_label", "")),
        axis_kind="categorical",
        categories=group_names,
    )
    y1_axis = AxisSpec(
        which="y1",
        label=str(cfg.get("y_label", "Response")),
        unit=cfg.get("y_unit"),
        axis_kind="quantitative",
        limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else None,
    )
    panel_meta: Dict[str, Any] = {
        "stat_report": stat_report,
        "error_bar_type": norm_err_type,
        "locale": locale,
    }
    fig_meta: Dict[str, Any] = dict(cfg.get("meta") or {})
    fig_meta["stat_report"] = stat_report
    fig_meta["error_bar_type"] = norm_err_type
    fig_meta["locale"] = locale

    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        layers=[layer],
        guides=guides,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "none")),
        meta=panel_meta,
    )
    return FigureSpec(
        title=str(cfg.get("title", "Stat_Bar_Dot_Significance")),
        mode="stat_bar_dot_sig",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        theme=theme,
        nrows=1,
        ncols=1,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={
            "omnibus_test": stat_report["omnibus_test"],
            "omnibus_p": stat_report["omnibus_p"],
            "error_bar_type": norm_err_type,
            "n_groups": n_groups,
        },
        meta=fig_meta,
    )


def _compile_stat_violin_raincloud(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> "FigureSpec":
    """
    Compile `stat_violin_raincloud`: multi-group raw distributions into `LayerSpec(mark='violin_box')`
    (default `color_scheme='okabe_ito'`) + optional `sig_bracket` guides (`show_stats=True` default).
    """
    _se = _lazy_import_sibling("stat_engine")

    group_items = _extract_multi_group_replicates(cfg, loaded_tables, _se)
    group_names = [g["name"] for g in group_items]
    groups_map = {g["name"]: g["values"] for g in group_items}
    n_groups = len(group_items)

    subtype = str(cfg.get("subtype", "violin_box")).strip().lower()
    scheme = str(cfg.get("color_scheme", "okabe_ito"))
    show_stats = bool(cfg.get("show_stats", True))
    paired = bool(cfg.get("paired", False))
    control_group = cfg.get("control_group")
    p_adjust = str(cfg.get("p_adjust", "fdr_bh"))
    alpha = float(cfg.get("alpha", 0.05))
    raw_pairs = cfg.get("pairs")
    pairs = [tuple(p) for p in raw_pairs] if raw_pairs is not None else None
    hide_ns = bool(cfg.get("hide_ns", True))
    max_brackets = int(cfg.get("max_brackets", 6))
    locale = str(cfg.get("locale", "en"))

    if n_groups >= 2:
        stat_report = _se.run_group_comparisons(
            groups_map,
            paired=paired,
            control_group=control_group,
            p_adjust=p_adjust,
            alpha=alpha,
            pairs=pairs,
        )
    else:
        stat_report = {
            "omnibus_test": "none",
            "omnibus_stat": 0.0,
            "omnibus_p": 1.0,
            "parametric": True,
            "homoscedastic": True,
            "levene_p": 1.0,
            "p_adjust_method": p_adjust,
            "summary": _se.summarize_groups(groups_map),
            "comparisons": [],
        }

    summary_by_name = {row["group"]: row for row in stat_report["summary"]}
    roles = [g.get("role") for g in group_items]
    has_roles = any(r is not None for r in roles)
    resolved_cols = ot.resolve_series_colors(
        n_groups,
        roles=(roles if has_roles else None),
        scheme=scheme,
    )

    series_specs: List[SeriesSpec] = []
    group_tops: List[float] = []
    all_raw_min = min(min(g["values"]) for g in group_items)

    for idx, g_item in enumerate(group_items):
        g_name = g_item["name"]
        vals = [float(v) for v in g_item["values"]]
        s_row = summary_by_name[g_name]
        c_hex = ot.normalize_hex(str(g_item["color"])) if g_item.get("color") else resolved_cols[idx % len(resolved_cols)]
        # Origin's smoothed violin extends beyond the largest observation.
        # Reserve a full sample SD before adding bracket caps and tier spacing.
        kde_top = max(vals) + float(s_row["sd"])
        group_tops.append(kde_top)

        series_specs.append(
            SeriesSpec(
                name=g_name,
                y=vals,
                role=g_item.get("role"),
                color=c_hex,
                y_unit=cfg.get("y_unit"),
                meta={
                    "raw_points": vals,
                    "n": int(s_row["n"]),
                    "subtype": subtype,
                    "group_index": idx,
                    "label": g_name,
                    "median": float(s_row["median"]),
                    "iqr": float(s_row["iqr"]),
                },
            )
        )

    guides: List[GuideSpec] = []
    if show_stats and stat_report.get("comparisons"):
        bracket_tiers = _se.compute_sig_bracket_tiers(
            stat_report["comparisons"],
            group_names,
            group_tops,
            hide_ns=hide_ns,
            max_brackets=max_brackets,
            data_min=all_raw_min,
            tier_step_frac=0.13,
        )
        stat_report["brackets"] = bracket_tiers
        guides.extend(
            _build_sig_bracket_guides(
                bracket_tiers,
                color=str(cfg.get("bracket_color", "#111111")),
                line_width_pt=float(cfg.get("bracket_linewidth_pt", theme.get("guide_linewidth", 1.6))),
                font_size_pt=float(cfg.get("bracket_fontsize_pt", theme.get("callout_font_size", 20.0))),
            )
        )
    if cfg.get("guides"):
        guides.extend(_build_guides_from_cfg(cfg["guides"], theme))

    layer = LayerSpec(
        layer_id="violin_main",
        mark="violin_box",
        y_axis="y1",
        series=series_specs,
        categories=group_names,
        color_scheme=scheme,
        palette_colors=[s.color for s in series_specs if s.color],
        style_overrides={"subtype": subtype},
    )
    x_axis = AxisSpec(
        which="x",
        label=str(cfg.get("x_label", "")),
        axis_kind="categorical",
        categories=group_names,
    )
    y1_axis = AxisSpec(
        which="y1",
        label=str(cfg.get("y_label", "Distribution")),
        unit=cfg.get("y_unit"),
        axis_kind="quantitative",
        limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else None,
    )
    panel_meta: Dict[str, Any] = {
        "stat_report": stat_report,
        "locale": locale,
    }
    fig_meta: Dict[str, Any] = dict(cfg.get("meta") or {})
    fig_meta["stat_report"] = stat_report
    fig_meta["locale"] = locale

    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        layers=[layer],
        guides=guides,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "none")),
        meta=panel_meta,
    )
    return FigureSpec(
        title=str(cfg.get("title", "Stat_Violin_Distribution")),
        mode="stat_violin_raincloud",
        subtype=subtype,
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        theme=theme,
        nrows=1,
        ncols=1,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={
            "omnibus_test": stat_report["omnibus_test"],
            "omnibus_p": stat_report["omnibus_p"],
            "n_groups": n_groups,
        },
        meta=fig_meta,
    )


def _compile_volcano_plot(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> "FigureSpec":
    """
    Compile `volcano_plot`: partitions (`log2fc`, `pval` / `neg_log10_p`) into 3 `SeriesSpec`
    (`Down` #2B6CB0, `NS` #B8C2CC, `Up` #D84B5C) on `LayerSpec(mark='scatter')`, adds dashed
    threshold guides, and stores top hits in `panel.meta['point_callouts']`.
    """
    fc_raw = cfg.get("log2fc", cfg.get("x"))
    p_raw = cfg.get("pval", cfg.get("p_adj", cfg.get("fdr")))
    nlp_raw = cfg.get("neg_log10_p", cfg.get("y"))
    lbl_raw = cfg.get("genes", cfg.get("labels"))

    if fc_raw is None and isinstance(cfg.get("points"), (list, tuple)):
        pts = cfg["points"]
        fc_raw = [pt.get("log2fc", pt.get("x")) for pt in pts]
        if any(pt.get("neg_log10_p") is not None or pt.get("y") is not None for pt in pts):
            nlp_raw = [pt.get("neg_log10_p", pt.get("y")) for pt in pts]
        else:
            p_raw = [pt.get("pval", pt.get("p_adj", pt.get("fdr"))) for pt in pts]
        lbl_raw = [pt.get("gene", pt.get("label", pt.get("name", f"Gene_{i+1}"))) for i, pt in enumerate(pts)]

    if fc_raw is None:
        tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "main")
        if tbl is None and cfg.get("input_file"):
            _et = _lazy_import_sibling("electrochem_transforms")
            tbl = _et.load_tabular_sheet(
                cfg["input_file"],
                sheet=cfg.get("sheet", 0),
                header_row=cfg.get("header_row", 0),
            )
        if tbl is not None:
            fc_col = cfg.get("fc_col", cfg.get("x_col", "log2FC"))
            fc_raw = _extract_column_from_table(tbl, fc_col)
            if cfg.get("neg_log10_p_col") is not None:
                nlp_raw = _extract_column_from_table(tbl, cfg["neg_log10_p_col"])
            else:
                p_col = cfg.get("p_col", cfg.get("y_col", "pval"))
                p_raw = _extract_column_from_table(tbl, p_col)
            g_col = cfg.get("gene_col", cfg.get("label_col"))
            if g_col is not None:
                lbl_raw = _extract_column_from_table(tbl, g_col)

    fc_list = _as_float_list(fc_raw, "log2fc")
    if not fc_list:
        raise ValueError("Mode 'volcano_plot' requires non-empty 'log2fc' array.")
    n_pts = len(fc_list)

    if nlp_raw is not None:
        nlp_list = _as_float_list(nlp_raw, "neg_log10_p") or []
    elif p_raw is not None:
        p_vals = _as_float_list(p_raw, "pval") or []
        if len(p_vals) != n_pts:
            raise ValueError(f"volcano_plot: len(pval)={len(p_vals)} != len(log2fc)={n_pts}")
        nlp_list = [-math.log10(max(float(pv), 1e-300)) for pv in p_vals]
    else:
        raise ValueError("Mode 'volcano_plot' requires either 'pval' or 'neg_log10_p'.")

    if len(nlp_list) != n_pts:
        raise ValueError(f"volcano_plot: len(neg_log10_p)={len(nlp_list)} != len(log2fc)={n_pts}")

    if lbl_raw is not None:
        labels_list = [str(v) for v in (lbl_raw.tolist() if hasattr(lbl_raw, "tolist") else lbl_raw)]
        if len(labels_list) != n_pts:
            raise ValueError(f"volcano_plot: len(genes/labels)={len(labels_list)} != len(log2fc)={n_pts}")
    else:
        labels_list = [f"Gene_{i + 1}" for i in range(n_pts)]

    fc_cutoff = abs(float(cfg.get("fc_cutoff", 1.0)))
    p_cutoff = float(cfg.get("p_cutoff", 0.05))
    if p_cutoff <= 0.0 or p_cutoff >= 1.0:
        raise ValueError(f"volcano_plot: p_cutoff must be in (0, 1), got {p_cutoff}")
    y_thresh = -math.log10(max(p_cutoff, 1e-300))
    top_n_labels = max(0, int(cfg.get("top_n_labels", 6)))
    locale = str(cfg.get("locale", "en"))

    down_color = str(cfg.get("down_color", "#2B6CB0"))
    ns_color = str(cfg.get("ns_color", "#B8C2CC"))
    up_color = str(cfg.get("up_color", "#D84B5C"))

    buckets: Dict[str, Dict[str, List[Any]]] = {
        "Down": {"x": [], "y": [], "labels": []},
        "NS": {"x": [], "y": [], "labels": []},
        "Up": {"x": [], "y": [], "labels": []},
    }
    sig_candidates: List[Dict[str, Any]] = []

    for x_v, y_v, g_lbl in zip(fc_list, nlp_list, labels_list):
        if x_v <= -fc_cutoff and y_v >= y_thresh:
            buckets["Down"]["x"].append(x_v)
            buckets["Down"]["y"].append(y_v)
            buckets["Down"]["labels"].append(g_lbl)
            sig_candidates.append({"x": x_v, "y": y_v, "label": g_lbl, "color": ot.normalize_hex(down_color), "regulation": "Down"})
        elif x_v >= fc_cutoff and y_v >= y_thresh:
            buckets["Up"]["x"].append(x_v)
            buckets["Up"]["y"].append(y_v)
            buckets["Up"]["labels"].append(g_lbl)
            sig_candidates.append({"x": x_v, "y": y_v, "label": g_lbl, "color": ot.normalize_hex(up_color), "regulation": "Up"})
        else:
            buckets["NS"]["x"].append(x_v)
            buckets["NS"]["y"].append(y_v)
            buckets["NS"]["labels"].append(g_lbl)

    color_by_bucket = {"Down": down_color, "NS": ns_color, "Up": up_color}
    size_by_bucket = {
        "Down": float(cfg.get("sig_marker_size_pt", 6.5)),
        "NS": float(cfg.get("ns_marker_size_pt", 4.8)),
        "Up": float(cfg.get("sig_marker_size_pt", 6.5)),
    }

    series_specs: List[SeriesSpec] = []
    for b_name in ("Down", "NS", "Up"):
        bx = buckets[b_name]["x"]
        by = buckets[b_name]["y"]
        bl = buckets[b_name]["labels"]
        if not bx:
            continue
        series_specs.append(
            SeriesSpec(
                name=b_name,
                x=bx,
                y=by,
                color=color_by_bucket[b_name],
                line_style="none",
                marker_style="circle_solid",
                marker_size_pt=size_by_bucket[b_name],
                meta={
                    "point_labels": bl,
                    "regulation": b_name,
                    "count": len(bx),
                    "alpha_pct": int(cfg.get("point_alpha_pct", 35)),
                },
            )
        )

    # Select top_n_labels callouts (prioritizing explicit highlight_genes if supplied, else highest y * (1 + 0.15*|x|))
    highlight_req = [str(g) for g in (cfg.get("highlight_genes") or cfg.get("callout_labels") or [])]
    point_callouts: List[Dict[str, Any]] = []
    if top_n_labels > 0 and sig_candidates:
        used_lbls: set[str] = set()
        if highlight_req:
            cand_by_lbl = {c["label"]: c for c in sig_candidates}
            for hl in highlight_req:
                if hl in cand_by_lbl and hl not in used_lbls and len(point_callouts) < top_n_labels:
                    c_hit = cand_by_lbl[hl]
                    point_callouts.append({"x": c_hit["x"], "y": c_hit["y"], "label": c_hit["label"], "color": c_hit["color"]})
                    used_lbls.add(hl)
        ranked = sorted(
            sig_candidates,
            key=lambda c: (float(c["y"]) * (1.0 + 0.15 * abs(float(c["x"]))), abs(float(c["x"]))),
            reverse=True,
        )
        for c_hit in ranked:
            if len(point_callouts) >= top_n_labels:
                break
            if c_hit["label"] not in used_lbls:
                point_callouts.append({"x": c_hit["x"], "y": c_hit["y"], "label": c_hit["label"], "color": c_hit["color"]})
                used_lbls.add(c_hit["label"])

    guides: List[GuideSpec] = [
        GuideSpec(kind="vline", value=-fc_cutoff, color="#666666", line_style="dashed", line_width_pt=1.5, label=""),
        GuideSpec(kind="vline", value=fc_cutoff, color="#666666", line_style="dashed", line_width_pt=1.5, label=""),
        GuideSpec(kind="hline", value=y_thresh, color="#666666", line_style="dashed", line_width_pt=1.5, label=""),
    ]
    if cfg.get("guides"):
        guides.extend(_build_guides_from_cfg(cfg["guides"], theme))

    layer = LayerSpec(
        layer_id="volcano_main",
        mark="scatter",
        y_axis="y1",
        series=series_specs,
        color_scheme="paired_semantic",
        palette_colors=[s.color for s in series_specs if s.color],
    )
    x_axis = AxisSpec(
        which="x",
        label=str(cfg.get("x_label", "log_2 Fold Change")),
        axis_kind="quantitative",
        limits=tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else None,
    )
    y1_axis = AxisSpec(
        which="y1",
        label=str(cfg.get("y_label", "-log_10(FDR)" if "fdr" in cfg else "-log_10(p-value)")),
        axis_kind="quantitative",
        limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else None,
    )
    volcano_summary = {
        "n_total": n_pts,
        "n_down": len(buckets["Down"]["x"]),
        "n_ns": len(buckets["NS"]["x"]),
        "n_up": len(buckets["Up"]["x"]),
        "fc_cutoff": fc_cutoff,
        "p_cutoff": p_cutoff,
    }
    panel_meta: Dict[str, Any] = {
        "point_callouts": point_callouts,
        "volcano_summary": volcano_summary,
        "locale": locale,
    }
    fig_meta: Dict[str, Any] = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    fig_meta["volcano_summary"] = volcano_summary

    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        layers=[layer],
        guides=guides,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "corner_upper_right")),
        meta=panel_meta,
    )
    return FigureSpec(
        title=str(cfg.get("title", "Volcano_Differential_Expression")),
        mode="volcano_plot",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        theme=theme,
        nrows=1,
        ncols=1,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics=volcano_summary,
        meta=fig_meta,
    )


def _compile_forest_ablation_plot(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> "FigureSpec":
    """
    Compile `forest_ablation_plot`: horizontal effect size + 95% CI plot (`LayerSpec(mark='forest_ci')`)
    with inverted categorical `y1_axis` (item 1 at top) and dashed `vline` at `null_value`.
    """
    raw_items = cfg.get("items") or cfg.get("series") or cfg.get("rows")
    if not raw_items and (loaded_tables or cfg.get("input_file")):
        tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "main")
        if tbl is None and cfg.get("input_file"):
            _et = _lazy_import_sibling("electrochem_transforms")
            tbl = _et.load_tabular_sheet(
                cfg["input_file"],
                sheet=cfg.get("sheet", 0),
                header_row=cfg.get("header_row", 0),
            )
        if tbl is not None and hasattr(tbl, "to_dict"):
            raw_items = tbl.to_dict(orient="records")

    if not isinstance(raw_items, (list, tuple)) or not raw_items:
        raise ValueError("Mode 'forest_ablation_plot' requires non-empty 'items' list.")

    clean_prefix = bool(cfg.get("clean_sample_prefix", False))
    null_value = float(cfg.get("null_value", 0.0))
    val_fmt = str(cfg.get("value_format", "{:.2f}"))
    if "{" not in val_fmt:
        val_fmt = "{:" + val_fmt.lstrip(":") + "}"
    locale = str(cfg.get("locale", "en"))

    K = len(raw_items)
    default_cs = "okabe_ito" if K > 6 else "paired_semantic"
    scheme = str(cfg.get("color_scheme", default_cs))
    roles = [it.get("role") if isinstance(it, dict) else None for it in raw_items]
    has_roles = any(r is not None for r in roles)
    resolved_cols = ot.resolve_series_colors(K, roles=(roles if has_roles else None), scheme=scheme)

    names: List[str] = []
    estimates: List[float] = []
    ci_lows: List[float] = []
    ci_highs: List[float] = []
    formatted_cis: List[str] = []
    item_colors: List[str] = []
    normalized_items: List[Dict[str, Any]] = []

    for idx, it in enumerate(raw_items):
        if not isinstance(it, dict):
            raise TypeError(f"forest_ablation_plot items[{idx}] must be a dict, got {type(it).__name__}")
        raw_nm = str(it.get("name", it.get("label", f"Item {idx + 1}")))
        nm = ot.clean_semantic_sample_name(raw_nm, clean_prefix)
        est_raw = it.get("estimate", it.get("mean", it.get("effect", it.get("x"))))
        if est_raw is None:
            raise ValueError(f"forest_ablation_plot items[{idx}] ({nm!r}) is missing 'estimate'.")
        est = float(est_raw)

        lo_raw = it.get("ci_low", it.get("low", it.get("lower")))
        hi_raw = it.get("ci_high", it.get("high", it.get("upper")))
        if lo_raw is None or hi_raw is None:
            half_w = float(it.get("ci95_half", it.get("ci", it.get("err", 0.0))))
            lo = est - abs(half_w)
            hi = est + abs(half_w)
        else:
            lo = float(lo_raw)
            hi = float(hi_raw)
        if lo > hi:
            lo, hi = hi, lo

        c_hex = ot.normalize_hex(str(it["color"])) if it.get("color") else resolved_cols[idx % len(resolved_cols)]
        fmt_str = f"{val_fmt.format(est)} [{val_fmt.format(lo)}, {val_fmt.format(hi)}]"

        names.append(nm)
        estimates.append(est)
        ci_lows.append(lo)
        ci_highs.append(hi)
        formatted_cis.append(fmt_str)
        item_colors.append(c_hex)
        normalized_items.append(
            {
                "name": nm,
                "y_pos": float(idx + 1),
                "estimate": est,
                "ci_low": lo,
                "ci_high": hi,
                "formatted_ci": fmt_str,
                "color": c_hex,
                "p_value": float(it["p_value"]) if it.get("p_value") is not None else None,
            }
        )

    y_positions = [float(i + 1) for i in range(K)]
    s_main = SeriesSpec(
        name=str(cfg.get("series_name", "Estimate (95% CI)")),
        x=estimates,
        y=y_positions,
        color=item_colors[0],
        line_style="none",
        marker_style="circle_solid",
        marker_size_pt=float(cfg.get("marker_size_pt", 8.5)),
        show_value_labels=bool(cfg.get("show_ci_text", True)),
        value_format=val_fmt,
        x_unit=cfg.get("x_unit"),
        meta={
            "ci_low": ci_lows,
            "ci_high": ci_highs,
            "formatted_ci": formatted_cis,
            "item_names": names,
            "item_colors": item_colors,
            "null_value": null_value,
            "error_type": "95% CI",
            "items": normalized_items,
        },
    )

    guides: List[GuideSpec] = [
        GuideSpec(
            kind="vline",
            value=null_value,
            color=str(cfg.get("null_color", "#555555")),
            line_style="dashed",
            line_width_pt=1.6,
            label=str(cfg.get("null_label", "")),
        )
    ]
    if cfg.get("guides"):
        guides.extend(_build_guides_from_cfg(cfg["guides"], theme))

    layer = LayerSpec(
        layer_id="forest_main",
        mark="forest_ci",
        y_axis="y1",
        series=[s_main],
        categories=names,
        color_scheme=scheme,
        palette_colors=item_colors,
        show_value_labels=bool(cfg.get("show_ci_text", True)),
        style_overrides={"error_type": "95% CI", "null_value": null_value},
    )
    x_scale = str(cfg.get("x_scale", "linear")).strip().lower()
    if x_scale == "log":
        x_scale = "log10"
    x_axis = AxisSpec(
        which="x",
        label=str(cfg.get("x_label", "Effect Size (95% CI)")),
        unit=cfg.get("x_unit"),
        axis_kind="quantitative",
        scale=x_scale,
        limits=tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else None,
    )
    y1_axis = AxisSpec(
        which="y1",
        label=str(cfg.get("y_label", "")),
        axis_kind="categorical",
        categories=names,
        invert=True,
        limits=(0.4, float(K) + 0.6),
    )
    panel_meta: Dict[str, Any] = {
        "forest_items": normalized_items,
        "null_value": null_value,
        "error_bar_type": "95% CI",
        "locale": locale,
    }
    fig_meta: Dict[str, Any] = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    fig_meta["error_bar_type"] = "95% CI"

    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        layers=[layer],
        guides=guides,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "none")),
        meta=panel_meta,
    )
    return FigureSpec(
        title=str(cfg.get("title", "Forest_Ablation_CI")),
        mode="forest_ablation_plot",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        theme=theme,
        nrows=1,
        ncols=1,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={"n_items": K, "null_value": null_value},
        meta=fig_meta,
    )


def _compile_free_energy_diagram(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> "FigureSpec":
    """
    Compile `free_energy_diagram`: multi-pathway reaction free-energy step profile
    (`LayerSpec(mark='energy_step')`) with horizontal plateaus `[i - 0.28, i + 0.28]`,
    dashed connectors `[i + 0.28, i + 1 - 0.28]`, categorical X `step_labels`,
    and Y label `Free Energy \\g(D)\\i(G) (eV)`.
    """
    raw_pathways = cfg.get("pathways") or cfg.get("series")
    if not isinstance(raw_pathways, (list, tuple)) or not raw_pathways:
        raise ValueError("Mode 'free_energy_diagram' requires non-empty 'pathways' list.")

    clean_prefix = bool(cfg.get("clean_sample_prefix", False))
    hw = float(cfg.get("plateau_half_width", 0.28))
    if not (0.05 <= hw <= 0.45):
        raise ValueError(f"plateau_half_width must be in [0.05, 0.45], got {hw}")
    locale = str(cfg.get("locale", "en"))

    n_pw = len(raw_pathways)
    scheme = str(cfg.get("color_scheme", "paired_semantic" if n_pw <= 6 else "okabe_ito"))
    roles = [pw.get("role") if isinstance(pw, dict) else None for pw in raw_pathways]
    has_roles = any(r is not None for r in roles)
    resolved_cols = ot.resolve_series_colors(n_pw, roles=(roles if has_roles else None), scheme=scheme)

    first_steps = raw_pathways[0].get("steps", raw_pathways[0].get("energies", raw_pathways[0].get("y", raw_pathways[0].get("values"))))
    first_floats = _as_float_list(first_steps, "pathways[0].steps")
    if not first_floats or len(first_floats) < 2:
        raise ValueError("free_energy_diagram requires at least 2 energy steps per pathway.")
    M = len(first_floats)

    raw_step_labels = cfg.get("step_labels") or cfg.get("categories") or cfg.get("reaction_steps")
    if raw_step_labels is not None:
        step_labels = [str(s) for s in raw_step_labels]
        if len(step_labels) != M:
            raise ValueError(f"len(step_labels)={len(step_labels)} must match pathway step count ({M}).")
    else:
        step_labels = [f"Step {i + 1}" for i in range(M)]

    base_lw = float(theme.get("curve_linewidth", 3.0))
    pw_series: List[SeriesSpec] = []
    ts_spline_series: List[SeriesSpec] = []
    rds_records: List[Dict[str, Any]] = []
    ts_records: List[Dict[str, Any]] = []
    guides: List[GuideSpec] = []

    all_g_vals: List[float] = []
    for pw_tmp in raw_pathways:
        if isinstance(pw_tmp, dict):
            st_tmp = pw_tmp.get("steps", pw_tmp.get("energies", pw_tmp.get("y", pw_tmp.get("values"))))
            if st_tmp is not None:
                all_g_vals.extend(_as_float_list(st_tmp, "steps") or [])
            for ts_tmp in (pw_tmp.get("ts") or pw_tmp.get("ts_barriers") or []):
                if isinstance(ts_tmp, dict) and ts_tmp.get("g_ts") is not None:
                    all_g_vals.append(float(ts_tmp["g_ts"]))
    g_span_est = max((max(all_g_vals) - min(all_g_vals)) if all_g_vals else 1.0, 0.5)

    for idx, pw in enumerate(raw_pathways):
        if not isinstance(pw, dict):
            raise TypeError(f"free_energy_diagram pathways[{idx}] must be a dict.")
        raw_nm = str(pw.get("name", f"Pathway {idx + 1}"))
        nm = ot.clean_semantic_sample_name(raw_nm, clean_prefix)
        st_seq = pw.get("steps", pw.get("energies", pw.get("y", pw.get("values"))))
        steps_v = _as_float_list(st_seq, f"pathways[{idx}].steps") or []
        if len(steps_v) != M:
            raise ValueError(
                f"free_energy_diagram pathway {nm!r} has {len(steps_v)} steps, expected {M}."
            )
        c_hex = ot.normalize_hex(str(pw["color"])) if pw.get("color") else resolved_cols[idx % len(resolved_cols)]

        # Resolve optional transition-state saddle points (`ts` / `ts_barriers`)
        raw_ts_list = pw.get("ts") if pw.get("ts") is not None else pw.get("ts_barriers")
        ts_by_step: Dict[int, Dict[str, Any]] = {}
        norm_ts_list: List[Dict[str, Any]] = []
        if isinstance(raw_ts_list, (list, tuple)) and raw_ts_list:
            zero_based = any(
                isinstance(t_it, dict)
                and isinstance(t_it.get("step_from"), int)
                and int(t_it["step_from"]) == 0
                for t_it in raw_ts_list
            )
            for t_i, t_it in enumerate(raw_ts_list):
                if not isinstance(t_it, dict):
                    raise TypeError(f"pathways[{idx}].ts[{t_i}] must be a dict.")
                sf_raw = t_it.get("step_from")
                st_raw = t_it.get("step_to")
                if isinstance(sf_raw, str) and sf_raw in step_labels:
                    s_from_idx = step_labels.index(sf_raw)
                elif sf_raw is not None:
                    s_from_idx = int(sf_raw) if zero_based else int(sf_raw) - 1
                else:
                    raise ValueError(f"pathways[{idx}].ts[{t_i}] requires 'step_from'.")
                if isinstance(st_raw, str) and st_raw in step_labels:
                    s_to_idx = step_labels.index(st_raw)
                elif st_raw is not None:
                    s_to_idx = int(st_raw) if zero_based else int(st_raw) - 1
                else:
                    s_to_idx = s_from_idx + 1
                if not (0 <= s_from_idx < M - 1 and s_to_idx == s_from_idx + 1):
                    raise ValueError(
                        f"pathways[{idx}].ts[{t_i}] must connect adjacent steps in 1..{M}, got ({sf_raw} -> {st_raw})."
                    )
                g_ts_val = float(t_it["g_ts"])
                ts_lbl = str(t_it.get("label", "")).strip()
                x_r = float(s_from_idx + 1) + hw
                x_l = float(s_to_idx + 1) - hw
                x_m = 0.5 * (x_r + x_l)
                g_a = float(steps_v[s_from_idx])
                g_b = float(steps_v[s_to_idx])
                spline_x = [
                    round(x_r, 6),
                    round(x_r + 0.25 * (x_l - x_r), 6),
                    round(x_m, 6),
                    round(x_r + 0.75 * (x_l - x_r), 6),
                    round(x_l, 6),
                ]
                spline_y = [
                    round(g_a, 6),
                    round(0.5 * (g_a + g_ts_val), 6),
                    round(g_ts_val, 6),
                    round(0.5 * (g_ts_val + g_b), 6),
                    round(g_b, 6),
                ]
                ts_rec = {
                    "pathway": nm,
                    "step_from": s_from_idx + 1,
                    "step_to": s_to_idx + 1,
                    "step_from_label": step_labels[s_from_idx],
                    "step_to_label": step_labels[s_to_idx],
                    "g_ts": g_ts_val,
                    "ea_forward": round(g_ts_val - g_a, 6),
                    "label": ts_lbl,
                    "spline_x": spline_x,
                    "spline_y": spline_y,
                }
                ts_by_step[s_from_idx] = ts_rec
                norm_ts_list.append(ts_rec)
                ts_records.append(ts_rec)
                ts_spline_series.append(
                    SeriesSpec(
                        name=f"{nm}_{ts_lbl or f'TS{s_from_idx + 1}'}",
                        x=spline_x,
                        y=spline_y,
                        color=c_hex,
                        line_style=str(t_it.get("line_style", "solid")),
                        line_width_pt=float(t_it.get("line_width_pt", max(1.1, round(base_lw * 0.85, 2)))),
                        marker_style="none",
                        y_unit=str(cfg.get("y_unit", "eV")),
                        meta={
                            "line_connect": "spline",
                            "skip_legend": True,
                            "is_ts_barrier": True,
                            "ts_label": ts_lbl,
                            "g_ts": g_ts_val,
                            "ea_forward": round(g_ts_val - g_a, 6),
                        },
                    )
                )
                if ts_lbl and bool(t_it.get("show_label", True)):
                    guides.append(
                        GuideSpec(
                            kind="peak_tag",
                            x=x_m,
                            y=g_ts_val + 0.045 * g_span_est,
                            value=x_m,
                            label=ts_lbl,
                            color=c_hex,
                        )
                    )

        # 1-based Origin categorical X coordinates: step k sits at x = k + 1.0
        x_centers = [float(k + 1) for k in range(M)]
        plateau_segments = [
            ([float(k + 1) - hw, float(k + 1) + hw], [float(g_val), float(g_val)])
            for k, g_val in enumerate(steps_v)
        ]
        connector_segments = [
            ([float(k + 1) + hw, float(k + 2) - hw], [float(steps_v[k]), float(steps_v[k + 1])])
            for k in range(M - 1)
            if k not in ts_by_step
        ]

        deltas = [float(steps_v[k + 1] - steps_v[k]) for k in range(M - 1)]
        rds_step_idx = max(range(len(deltas)), key=lambda k: deltas[k])
        rds_info = {
            "pathway": nm,
            "step_from_idx": rds_step_idx,
            "step_to_idx": rds_step_idx + 1,
            "step_from": step_labels[rds_step_idx],
            "step_to": step_labels[rds_step_idx + 1],
            "g_from": float(steps_v[rds_step_idx]),
            "g_to": float(steps_v[rds_step_idx + 1]),
            "delta_g_max": float(deltas[rds_step_idx]),
            "color": c_hex,
        }
        rds_records.append(rds_info)

        pw_series.append(
            SeriesSpec(
                name=nm,
                x=x_centers,
                y=steps_v,
                role=pw.get("role"),
                color=c_hex,
                line_style="solid",
                line_width_pt=float(pw.get("line_width_pt", round(base_lw * 1.35, 2))),
                marker_style="none",
                y_unit=str(cfg.get("y_unit", "eV")),
                meta={
                    "steps": steps_v,
                    "step_labels": step_labels,
                    "plateau_half_width": hw,
                    "plateau_segments": plateau_segments,
                    "connector_segments": connector_segments,
                    "step_deltas": deltas,
                    "rds": rds_info,
                    "ts_barriers": norm_ts_list,
                },
            )
        )

    rds_cfg = cfg.get("rds_highlight")
    if rds_cfg:
        # Optional span_v annotation on the primary or specified pathway if requested
        if isinstance(rds_cfg, dict) and rds_cfg.get("draw_span", False):
            target_pw = str(rds_cfg.get("pathway", rds_records[0]["pathway"]))
            rec = next((r for r in rds_records if r["pathway"] == target_pw), rds_records[0])
            guides.append(
                GuideSpec(
                    kind="span_v",
                    start=rec["g_from"],
                    end=rec["g_to"],
                    anchor_pos=float(rec["step_to_idx"] + 1),
                    label=f"\\g(D)\\i(G)\\-(RDS) = {rec['delta_g_max']:.2f} eV",
                    color=rec["color"],
                    line_width_pt=1.6,
                )
            )

    if bool(cfg.get("show_zero_line", False)):
        guides.append(GuideSpec(kind="hline", value=0.0, color="#888888", line_style="dashed", line_width_pt=1.4, label=""))
    if cfg.get("guides"):
        guides.extend(_build_guides_from_cfg(cfg["guides"], theme))

    layer = LayerSpec(
        layer_id="energy_step_main",
        mark="energy_step",
        y_axis="y1",
        series=pw_series,
        categories=step_labels,
        color_scheme=scheme,
        palette_colors=[s.color for s in pw_series if s.color],
        style_overrides={"plateau_half_width": hw, "rds_highlight": bool(rds_cfg)},
    )
    panel_layers: List[LayerSpec] = []
    if ts_spline_series:
        panel_layers.append(
            LayerSpec(
                layer_id="energy_ts_splines",
                mark="line_scatter",
                y_axis="y1",
                series=ts_spline_series,
                color_scheme=scheme,
                palette_colors=[s.color for s in ts_spline_series if s.color],
                origin_plot_type=200,
            )
        )
    panel_layers.append(layer)

    x_axis = AxisSpec(
        which="x",
        label=str(cfg.get("x_label", "Reaction Coordinate")),
        axis_kind="categorical",
        categories=step_labels,
        limits=(1.0 - hw - 0.25, float(M) + hw + 0.25),
    )
    y1_axis = AxisSpec(
        which="y1",
        label=str(cfg.get("y_label", "Free Energy \\g(D)\\i(G) (eV)")),
        unit=str(cfg.get("y_unit", "eV")),
        axis_kind="quantitative",
        limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else None,
    )
    panel_meta: Dict[str, Any] = {
        "step_labels": step_labels,
        "plateau_half_width": hw,
        "rds_highlights": rds_records if rds_cfg else [],
        "rds_summary": rds_records,
        "ts_summary": ts_records,
        "locale": locale,
    }
    fig_meta: Dict[str, Any] = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    fig_meta["rds_summary"] = rds_records
    if ts_records:
        fig_meta["ts_summary"] = ts_records

    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        layers=panel_layers,
        guides=guides,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "corner_upper_left" if n_pw >= 2 else "none")),
        meta=panel_meta,
    )
    return FigureSpec(
        title=str(cfg.get("title", "Reaction_Free_Energy_Diagram")),
        mode="free_energy_diagram",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        nrows=1,
        ncols=1,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={
            "n_pathways": n_pw,
            "n_steps": M,
            "rds_by_pathway": {r["pathway"]: round(r["delta_g_max"], 4) for r in rds_records},
            "n_ts_barriers": len(ts_records),
        },
        meta=fig_meta,
    )


# ---------------------------------------------------------------------------
# Phase 2/3 Cross-Science Compilers (Survival, ROC/PR, NMR, Broken-Axis,
# Dual-X Optical, Ternary, Polar/Radar, Multi-Track Depth, Vector Quiver)
# ---------------------------------------------------------------------------


def _compile_kaplan_meier_plot(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile `kaplan_meier_plot`: clinical/reliability Kaplan-Meier step curves + Greenwood CI + censor ticks + Number-at-risk."""
    se = _lazy_import_sibling("stat_engine")

    tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "main")
    raw_groups = cfg.get("groups") or cfg.get("arms") or cfg.get("series")
    if not raw_groups and tbl is not None:
        t_col = cfg.get("time_col", "time")
        e_col = cfg.get("event_col", cfg.get("status_col", "event"))
        g_col = cfg.get("group_col", cfg.get("arm_col"))
        t_all = _extract_column_from_table(tbl, t_col) or []
        e_all = _extract_column_from_table(tbl, e_col) or []
        if g_col is not None:
            g_all = [str(v) for v in (_extract_column_from_table(tbl, g_col) or [])]
            seen_g: List[str] = []
            for gv in g_all:
                if gv not in seen_g:
                    seen_g.append(gv)
            raw_groups = [
                {
                    "name": gn,
                    "time": [t_all[i] for i in range(len(t_all)) if g_all[i] == gn],
                    "event": [e_all[i] for i in range(len(e_all)) if g_all[i] == gn],
                }
                for gn in seen_g
            ]
        else:
            raw_groups = [{"name": str(cfg.get("arm_name", "Cohort")), "time": t_all, "event": e_all}]

    if not isinstance(raw_groups, (list, tuple)) or not raw_groups:
        raise ValueError("Mode 'kaplan_meier_plot' requires non-empty 'groups' / 'arms' list.")

    clean_prefix = bool(cfg.get("clean_sample_prefix", False))
    locale = str(cfg.get("locale", "en"))
    show_ci = bool(cfg.get("show_ci", True))
    show_censor = bool(cfg.get("show_censor", True))
    show_risk_table = bool(cfg.get("show_risk_table", True))
    y_scale_pct = bool(cfg.get("y_scale_pct", False))
    conf_level = float(cfg.get("conf_level", cfg.get("ci_level", 0.95)))

    n_arms = len(raw_groups)
    scheme = str(cfg.get("color_scheme", "paired_semantic" if n_arms <= 6 else "okabe_ito"))
    roles = [g.get("role") if isinstance(g, dict) else None for g in raw_groups]
    resolved_cols = ot.resolve_series_colors(n_arms, roles=(roles if any(roles) else None), scheme=scheme)

    norm_groups: List[Dict[str, Any]] = []
    for idx, g_item in enumerate(raw_groups):
        if not isinstance(g_item, dict):
            raise TypeError(f"kaplan_meier_plot groups[{idx}] must be a dict.")
        nm = ot.clean_semantic_sample_name(str(g_item.get("name", f"Arm {idx + 1}")), clean_prefix)
        c_hex = ot.normalize_hex(str(g_item["color"])) if g_item.get("color") else resolved_cols[idx % len(resolved_cols)]
        norm_groups.append(
            {
                "name": nm,
                "time": g_item.get("time", g_item.get("x")),
                "event": g_item.get("event", g_item.get("status", g_item.get("censor_event"))),
                "role": g_item.get("role"),
                "color": c_hex,
            }
        )

    km_res = se.kaplan_meier_survival(norm_groups, risk_times=cfg.get("risk_times"), conf_level=conf_level)
    y_mult = 100.0 if y_scale_pct else 1.0
    base_lw = float(theme.get("curve_linewidth", 3.0))

    km_series: List[SeriesSpec] = []
    max_time_obs = 0.0
    for idx, arm_res in enumerate(km_res["arms"]):
        arm_nm = str(arm_res.get("name", norm_groups[idx]["name"]))
        c_hex = ot.normalize_hex(str(arm_res.get("color") or norm_groups[idx]["color"]))
        step_t = [float(v) for v in arm_res["time"]]
        step_s = [float(v) * y_mult for v in arm_res["survival"]]
        if step_t:
            max_time_obs = max(max_time_obs, max(step_t))
        ci_lo = [float(v) * y_mult for v in arm_res["ci_low"]] if (show_ci and arm_res.get("ci_low") is not None) else None
        ci_hi = [float(v) * y_mult for v in arm_res["ci_high"]] if (show_ci and arm_res.get("ci_high") is not None) else None
        cens_t = [float(v) for v in (arm_res.get("censored_time") or [])] if show_censor else []
        cens_s = [float(v) * y_mult for v in (arm_res.get("censored_surv") or [])] if show_censor else []
        med_t = float(arm_res["median_survival"]) if arm_res.get("median_survival") is not None else None

        km_series.append(
            SeriesSpec(
                name=arm_nm,
                x=step_t,
                y=step_s,
                y_low=ci_lo,
                y_high=ci_hi,
                role=arm_res.get("role"),
                color=c_hex,
                line_style="solid",
                line_width_pt=base_lw,
                marker_style="none",
                fill_alpha=float(cfg.get("ci_alpha", 0.22)) if show_ci else None,
                x_unit=cfg.get("x_unit"),
                y_unit="%" if y_scale_pct else None,
                meta={
                    "line_connect": "step_horz",
                    "censored_x": cens_t,
                    "censored_y": cens_s,
                    "median_survival": med_t,
                    "n_total": arm_res.get("n_total", arm_res.get("n")),
                    "n_events": arm_res.get("n_events"),
                    "n_censored": arm_res.get("n_censored"),
                },
            )
        )

    risk_tbl = copy.deepcopy(km_res.get("at_risk_table")) if km_res.get("at_risk_table") else None
    rt_step: Optional[float] = None
    x_hi_default = max(1.0, max_time_obs)
    if risk_tbl and isinstance(risk_tbl.get("times"), list) and len(risk_tbl["times"]) >= 2:
        rt_times = [float(v) for v in risk_tbl["times"]]
        if rt_times[1] > rt_times[0]:
            rt_step = round(rt_times[1] - rt_times[0], 8)
        x_hi_default = max(x_hi_default, max(rt_times))
        for r_idx, r_row in enumerate(risk_tbl.get("rows") or []):
            if isinstance(r_row, dict) and r_idx < len(km_series):
                r_row.setdefault("color", km_series[r_idx].color)

    summary_lines: List[str] = []
    lr = km_res.get("logrank")
    if isinstance(lr, dict) and lr.get("p_value") is not None:
        pv = float(lr["p_value"])
        p_txt = "< 0.0001" if pv < 1e-4 else f"= {pv:.4f}" if pv < 0.01 else f"= {pv:.3f}"
        summary_lines.append(f"Log-rank p {p_txt}")
    hr = km_res.get("hazard_ratio")
    if isinstance(hr, dict) and hr.get("hr") is not None:
        hr_v = float(hr["hr"])
        hr_lo = hr.get("hr_ci_low", hr.get("ci_low"))
        hr_hi = hr.get("hr_ci_high", hr.get("ci_high"))
        if hr_lo is not None and hr_hi is not None:
            summary_lines.append(f"HR = {hr_v:.2f} (95% CI: {float(hr_lo):.2f}-{float(hr_hi):.2f})")
        else:
            summary_lines.append(f"HR = {hr_v:.2f}")

    guides = _build_guides_from_cfg(cfg.get("guides", []), theme)
    if bool(cfg.get("show_median_guides", False)):
        guides.append(
            GuideSpec(
                kind="hline",
                value=50.0 if y_scale_pct else 0.5,
                color="#888888",
                line_style="dashed",
                line_width_pt=max(0.8, round(base_lw * 0.48, 2)),
            )
        )

    layer = LayerSpec(
        layer_id="km_main",
        mark="km_step",
        y_axis="y1",
        series=km_series,
        color_scheme=scheme,
        palette_colors=[s.color for s in km_series if s.color],
        origin_plot_type=200,
    )
    x_axis = AxisSpec(
        which="x",
        label=str(cfg.get("x_label", "Time (months)")),
        unit=cfg.get("x_unit"),
        axis_kind="quantitative",
        limits=tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else (0.0, x_hi_default),
        major_step=float(cfg["x_major_step"]) if cfg.get("x_major_step") is not None else rt_step,
    )
    y1_axis = AxisSpec(
        which="y1",
        label=str(cfg.get("y_label", "Survival (%)" if y_scale_pct else "Survival Probability")),
        unit="%" if y_scale_pct else None,
        axis_kind="quantitative",
        limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else (0.0, 122.0 if y_scale_pct else 1.22),
        major_step=20.0 if y_scale_pct else 0.2,
    )

    panel_meta: Dict[str, Any] = {
        "km_summary_lines": summary_lines,
        "logrank": lr,
        "hazard_ratio": hr,
        "y_scale_pct": y_scale_pct,
        "locale": locale,
    }
    if show_risk_table and risk_tbl:
        panel_meta["at_risk_table"] = risk_tbl

    fig_meta: Dict[str, Any] = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    fig_meta["statistical_tests"] = list(km_res.get("stat_rows") or [])
    if show_risk_table and risk_tbl:
        fig_meta["at_risk_table"] = risk_tbl

    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        layers=[layer],
        guides=guides,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "corner_upper_right")),
        meta=panel_meta,
    )
    return FigureSpec(
        title=str(cfg.get("title", "Kaplan_Meier_Survival")),
        mode="kaplan_meier_plot",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={
            "n_arms": n_arms,
            "logrank_p": lr.get("p_value") if isinstance(lr, dict) else None,
            "hr": hr.get("hr") if isinstance(hr, dict) else None,
            "median_survival": {s.name: s.meta.get("median_survival") for s in km_series},
        },
        meta=fig_meta,
    )


def _compile_roc_pr_curve(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile `roc_pr_curve`: multi-model ROC (AUROC ± Hanley-McNeil CI + Youden point) or Precision-Recall curves."""
    se = _lazy_import_sibling("stat_engine")

    tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "main")
    raw_models = cfg.get("models") or cfg.get("series")
    if not raw_models and tbl is not None:
        yt_col = cfg.get("y_true_col", "y_true")
        ys_cols = cfg.get("y_score_cols") or ([cfg["y_score_col"]] if cfg.get("y_score_col") else ["y_score"])
        yt_vals = _extract_column_from_table(tbl, yt_col)
        raw_models = [
            {"name": str(sc), "y_true": yt_vals, "y_score": _extract_column_from_table(tbl, sc)}
            for sc in ys_cols
        ]
    if not isinstance(raw_models, (list, tuple)) or not raw_models:
        raise ValueError("Mode 'roc_pr_curve' requires non-empty 'models' / 'series' list.")

    curve_kind = str(cfg.get("curve_kind") or cfg.get("subtype") or "roc").strip().lower()
    if curve_kind not in ("roc", "pr"):
        raise ValueError(f"roc_pr_curve curve_kind must be 'roc' or 'pr', got {curve_kind!r}")
    show_opt = bool(cfg.get("show_optimal_point", True))
    conf_level = float(cfg.get("conf_level", cfg.get("ci_level", 0.95)))
    locale = str(cfg.get("locale", "en"))
    clean_prefix = bool(cfg.get("clean_sample_prefix", False))

    n_models = len(raw_models)
    scheme = str(cfg.get("color_scheme", "paired_semantic" if n_models <= 6 else "okabe_ito"))
    roles = [m.get("role") if isinstance(m, dict) else None for m in raw_models]
    resolved_cols = ot.resolve_series_colors(n_models, roles=(roles if any(roles) else None), scheme=scheme)

    norm_models: List[Dict[str, Any]] = []
    for idx, m_item in enumerate(raw_models):
        if not isinstance(m_item, dict):
            raise TypeError(f"roc_pr_curve models[{idx}] must be a dict.")
        m_copy = dict(m_item)
        m_copy["name"] = ot.clean_semantic_sample_name(str(m_item.get("name", f"Model {idx + 1}")), clean_prefix)
        m_copy["color"] = ot.normalize_hex(str(m_item["color"])) if m_item.get("color") else resolved_cols[idx % len(resolved_cols)]
        norm_models.append(m_copy)

    roc_res = se.compute_roc_pr_curves(norm_models, conf_level=conf_level)
    curves_list = roc_res.get("curves") or []
    base_lw = float(theme.get("curve_linewidth", 3.0))

    series_specs: List[SeriesSpec] = []
    best_opt: Optional[Tuple[float, float, str, str]] = None
    best_auc = -1.0

    def _has_valid_pr_record(rec_m: Dict[str, Any]) -> bool:
        rec_seq = rec_m.get("recall")
        prec_seq = rec_m.get("precision")
        auprc_m = rec_m.get("auprc")
        return bool(
            auprc_m is not None
            and math.isfinite(float(auprc_m))
            and isinstance(rec_seq, (list, tuple))
            and isinstance(prec_seq, (list, tuple))
            and len(rec_seq) >= 2
            and len(rec_seq) == len(prec_seq)
        )

    def _curve_pos_rate(rec_m: Dict[str, Any]) -> Optional[float]:
        raw_pr = rec_m.get("pos_rate")
        if raw_pr is None or isinstance(raw_pr, bool):
            return None
        val_pr = float(raw_pr)
        return val_pr if math.isfinite(val_pr) else None

    known_pr_items = [
        (i_b, rec_b, pr_b)
        for i_b, rec_b in enumerate(curves_list)
        for pr_b in (_curve_pos_rate(rec_b),)
        if pr_b is not None
    ]
    known_pr_rates = [pr_b for _, _, pr_b in known_pr_items]
    has_heterogeneous_pr_rates = bool(
        curve_kind == "pr"
        and known_pr_items
        and (
            len(known_pr_items) < len(curves_list)
            or (len(known_pr_rates) >= 2 and (max(known_pr_rates) - min(known_pr_rates)) > 1e-12)
        )
    )

    # Select highest-performing model by AUROC (for ROC) or genuine AUPRC (for PR; never mix ROC-only fallback AUROC into PR ranking).
    best_fill_idx: Optional[int] = None
    if bool(cfg.get("fill_top_model", False)) and curves_list:
        if curve_kind == "pr":
            pr_candidates = [i_m for i_m, rec_m in enumerate(curves_list) if _has_valid_pr_record(rec_m)]
            if pr_candidates:
                best_fill_idx = max(pr_candidates, key=lambda i_m: (float(curves_list[i_m]["auprc"]), -i_m))
        else:
            roc_candidates = [
                i_m
                for i_m, rec_m in enumerate(curves_list)
                if rec_m.get("auroc") is not None and math.isfinite(float(rec_m["auroc"]))
            ]
            if roc_candidates:
                best_fill_idx = max(roc_candidates, key=lambda i_m: (float(curves_list[i_m]["auroc"]), -i_m))

    for idx, c_rec in enumerate(curves_list):
        m_nm = str(c_rec.get("name", norm_models[idx]["name"]))
        c_hex = ot.normalize_hex(str(c_rec.get("color") or norm_models[idx]["color"]))
        auroc = float(c_rec.get("auroc", 0.0))
        ci_lo = c_rec.get("ci_low")
        ci_hi = c_rec.get("ci_high")
        auprc = c_rec.get("auprc")
        has_real_pr = _has_valid_pr_record(c_rec)

        if curve_kind == "pr":
            if not has_real_pr:
                raise ValueError(
                    f"roc_pr_curve(curve_kind='pr'): model {m_nm!r} has no valid precision-recall curve data "
                    "(provide y_true+y_score or equal-length finite recall+precision arrays of length >= 2); "
                    "refusing to plot ROC fpr/tpr as a PR curve."
                )
            xv = _as_float_list(c_rec.get("recall"), f"models[{idx}].recall") or [0.0, 1.0]
            yv = _as_float_list(c_rec.get("precision"), f"models[{idx}].precision") or [1.0, 0.5]
            metric_val = float(auprc)
            disp_nm = f"{m_nm} (AUPRC = {metric_val:.3f})"
        else:
            xv = _as_float_list(c_rec.get("fpr"), f"models[{idx}].fpr") or [0.0, 1.0]
            yv = _as_float_list(c_rec.get("tpr"), f"models[{idx}].tpr") or [0.0, 1.0]
            disp_nm = f"{m_nm} (AUC = {auroc:.3f})"
            opt_d = c_rec.get("optimal_point") or c_rec.get("youden")
            if isinstance(opt_d, dict) and opt_d.get("fpr") is not None and opt_d.get("tpr") is not None:
                if auroc > best_auc:
                    best_auc = auroc
                    best_opt = (float(opt_d["fpr"]), float(opt_d["tpr"]), c_hex, m_nm)

        manual_fill_req = bool(norm_models[idx].get("fill_to_baseline"))
        raw_model_fa = norm_models[idx].get("fill_alpha")
        fill_flag = bool(
            manual_fill_req
            or (best_fill_idx is not None and idx == best_fill_idx)
        )
        raw_fa = raw_model_fa if fill_flag else None
        if raw_fa is None and fill_flag:
            raw_fa = cfg.get("fill_alpha")
        eff_fa = float(raw_fa) if (fill_flag and raw_fa is not None) else (0.14 if fill_flag else None)
        shade_lo: Optional[List[float]] = None
        shade_hi: Optional[List[float]] = None
        if fill_flag and len(xv) == len(yv) and len(xv) >= 2:
            def _insert_baseline_crossings(
                xs_in: List[float], ys_in: List[float], base_fn: Any
            ) -> Tuple[List[float], List[float], List[float], List[float]]:
                x_o: List[float] = []
                y_o: List[float] = []
                lo_o: List[float] = []
                hi_o: List[float] = []
                n_pts = len(xs_in)
                for i_pt in range(n_pts):
                    xi_v = float(xs_in[i_pt])
                    yi_v = float(ys_in[i_pt])
                    bi_v = float(base_fn(xi_v))
                    x_o.append(xi_v)
                    y_o.append(yi_v)
                    lo_o.append(bi_v)
                    hi_o.append(yi_v if yi_v > bi_v else bi_v)
                    if i_pt + 1 < n_pts:
                        xj_v = float(xs_in[i_pt + 1])
                        yj_v = float(ys_in[i_pt + 1])
                        bj_v = float(base_fn(xj_v))
                        di_v = yi_v - bi_v
                        dj_v = yj_v - bj_v
                        if (di_v > 0.0 and dj_v < 0.0) or (di_v < 0.0 and dj_v > 0.0):
                            t_c = di_v / (di_v - dj_v)
                            xc_v = xi_v + t_c * (xj_v - xi_v)
                            bc_v = float(base_fn(xc_v))
                            x_o.append(xc_v)
                            y_o.append(bc_v)
                            lo_o.append(bc_v)
                            hi_o.append(bc_v)
                return x_o, y_o, lo_o, hi_o

            if curve_kind == "roc":
                xv, yv, shade_lo, shade_hi = _insert_baseline_crossings(xv, yv, lambda x_v: x_v)
            else:
                pos_r_b = _curve_pos_rate(c_rec)
                if pos_r_b is None:
                    raise ValueError(
                        f"roc_pr_curve(curve_kind='pr'): precomputed PR model {m_nm!r} requires explicit "
                        "'pos_rate' or both 'n_pos' and 'n_neg' (or raw 'y_true'+'y_score') to compute gain shading "
                        "above prevalence baseline; refusing to fabricate 0.5."
                    )
                xv, yv, shade_lo, shade_hi = _insert_baseline_crossings(xv, yv, lambda _x_v, _pr=pos_r_b: _pr)
        series_specs.append(
            SeriesSpec(
                name=disp_nm,
                x=xv,
                y=yv,
                y_low=shade_lo,
                y_high=shade_hi,
                color=c_hex,
                role=norm_models[idx].get("role"),
                line_style=str(norm_models[idx].get("line_style") or "solid"),
                line_width_pt=base_lw,
                marker_style="none",
                fill_to_baseline=False,
                fill_alpha=eff_fa,
                meta={
                    "model_name": m_nm,
                    "curve_kind": curve_kind,
                    "auroc": auroc,
                    "ci_low": ci_lo,
                    "ci_high": ci_hi,
                    "auprc": auprc,
                    "optimal_point": c_rec.get("optimal_point") or c_rec.get("youden"),
                },
            )
        )

    # Diagonal chance line (ROC) or prevalence baseline (PR)
    if curve_kind == "roc":
        series_specs.append(
            SeriesSpec(
                name="Chance",
                x=[0.0, 1.0],
                y=[0.0, 1.0],
                color="#888888",
                line_style="dashed",
                line_width_pt=max(0.8, round(base_lw * 0.52, 2)),
                marker_style="none",
                meta={"skip_legend": True, "is_chance_line": True},
            )
        )
        if show_opt and best_opt is not None:
            opt_fpr, opt_tpr, opt_col, opt_nm = best_opt
            series_specs.append(
                SeriesSpec(
                    name=f"{opt_nm} Cutoff",
                    x=[opt_fpr],
                    y=[opt_tpr],
                    color=opt_col,
                    line_style="none",
                    marker_style="circle_open",
                    marker_size_pt=float(theme.get("origin_native", {}).get("marker_size_pt", 7.5)) * 1.15,
                    meta={"skip_legend": True, "is_optimal_point": True},
                )
            )
    else:
        if has_heterogeneous_pr_rates:
            for idx_b, c_rec_b, m_pr in known_pr_items:
                m_nm_b = str(c_rec_b.get("name", norm_models[idx_b]["name"]))
                m_col_b = ot.normalize_hex(str(c_rec_b.get("color") or norm_models[idx_b]["color"]))
                series_specs.append(
                    SeriesSpec(
                        name=f"{m_nm_b} Baseline",
                        x=[0.0, 1.0],
                        y=[m_pr, m_pr],
                        color=m_col_b,
                        line_style="dashed",
                        line_width_pt=max(0.8, round(base_lw * 0.52, 2)),
                        marker_style="none",
                        meta={"skip_legend": True, "is_chance_line": True, "baseline_for": m_nm_b, "pos_rate": m_pr},
                    )
                )
        elif known_pr_rates:
            pos_rate = known_pr_rates[0]
            series_specs.append(
                SeriesSpec(
                    name="Baseline",
                    x=[0.0, 1.0],
                    y=[pos_rate, pos_rate],
                    color="#888888",
                    line_style="dashed",
                    line_width_pt=max(0.8, round(base_lw * 0.52, 2)),
                    marker_style="none",
                    meta={"skip_legend": True, "is_chance_line": True, "pos_rate": pos_rate},
                )
            )

    layer = LayerSpec(
        layer_id="roc_pr_main",
        mark="line_scatter",
        y_axis="y1",
        series=series_specs,
        color_scheme=scheme,
        palette_colors=[s.color for s in series_specs if s.color],
        origin_plot_type=202 if (show_opt and best_opt is not None) else 200,
    )
    default_xlab = "Recall (Sensitivity)" if curve_kind == "pr" else "False Positive Rate (1 - Specificity)"
    default_ylab = "Precision (PPV)" if curve_kind == "pr" else "True Positive Rate (Sensitivity)"
    x_axis = AxisSpec(
        which="x",
        label=str(cfg.get("x_label", default_xlab)),
        axis_kind="quantitative",
        limits=tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else (0.0, 1.0),
        major_step=0.2,
    )
    y1_axis = AxisSpec(
        which="y1",
        label=str(cfg.get("y_label", default_ylab)),
        axis_kind="quantitative",
        limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else (0.0, 1.05),
        major_step=0.2,
    )

    fig_meta: Dict[str, Any] = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    fig_meta["statistical_tests"] = list(roc_res.get("stat_rows") or [])
    fig_meta["roc_curves"] = curves_list

    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        layers=[layer],
        guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
        equal_aspect=bool(cfg.get("equal_aspect", False)),
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "corner_lower_right" if curve_kind == "roc" else "corner_lower_left")),
        meta={"curve_kind": curve_kind, "roc_curves": curves_list, "locale": locale},
    )
    return FigureSpec(
        title=str(cfg.get("title", "Precision_Recall_Curve" if curve_kind == "pr" else "ROC_Curve_Comparison")),
        mode="roc_pr_curve",
        subtype=curve_kind,
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={
            "n_models": n_models,
            "curve_kind": curve_kind,
            "auroc_by_model": {str(c.get("name")): round(float(c.get("auroc", 0.0)), 4) for c in curves_list},
        },
        meta=fig_meta,
    )


def _compile_nmr_spectrum(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile `nmr_spectrum`: inverted chemical-shift δ (ppm) spectrum + elevated step-integral curves + multiplet peak callouts."""
    import numpy as _np

    tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "main")
    raw_series = cfg.get("series") or cfg.get("spectra")
    if not raw_series and tbl is not None:
        raw_series = [
            {
                "name": str(cfg.get("name", "1H NMR")),
                "x": _extract_column_from_table(tbl, cfg.get("x_col", 0)),
                "y": _extract_column_from_table(tbl, cfg.get("y_col", 1)),
                "integrals": cfg.get("integrals", []),
            }
        ]
    if not isinstance(raw_series, (list, tuple)) or not raw_series:
        raise ValueError("Mode 'nmr_spectrum' requires non-empty 'series' list.")

    locale = str(cfg.get("locale", "en"))
    clean_prefix = bool(cfg.get("clean_sample_prefix", False))
    n_spec = len(raw_series)
    scheme = str(cfg.get("color_scheme", "paired_semantic"))
    roles = [s.get("role") if isinstance(s, dict) else None for s in raw_series]
    resolved_cols = ot.resolve_series_colors(n_spec, roles=(roles if any(roles) else None), scheme=scheme)
    base_lw = float(theme.get("curve_linewidth", 3.0))

    compiled_series: List[SeriesSpec] = []
    integral_series: List[SeriesSpec] = []
    integral_records: List[Dict[str, Any]] = []
    guides: List[GuideSpec] = _build_guides_from_cfg(cfg.get("guides", []), theme)

    global_xmin = float("inf")
    global_xmax = float("-inf")
    global_ymin = float("inf")
    global_ymax = float("-inf")
    primary_x_arr: Optional[_np.ndarray] = None
    primary_y_arr: Optional[_np.ndarray] = None

    for idx, s_item in enumerate(raw_series):
        if not isinstance(s_item, dict):
            raise TypeError(f"nmr_spectrum series[{idx}] must be a dict.")
        nm = ot.clean_semantic_sample_name(str(s_item.get("name", f"Spectrum {idx + 1}")), clean_prefix)
        xv = _as_float_list(s_item.get("x"), f"series[{idx}].x")
        yv = _as_float_list(s_item.get("y", s_item.get("values")), f"series[{idx}].y")
        if not xv or not yv or len(xv) != len(yv):
            raise ValueError(f"nmr_spectrum series {nm!r} requires matching non-empty x and y arrays.")
        c_hex = ot.normalize_hex(str(s_item["color"])) if s_item.get("color") else (
            "#111111" if n_spec == 1 and not s_item.get("role") else resolved_cols[idx % len(resolved_cols)]
        )

        x_arr = _np.asarray(xv, dtype=float)
        y_arr = _np.asarray(yv, dtype=float)
        if primary_x_arr is None:
            primary_x_arr, primary_y_arr = x_arr, y_arr
        global_xmin = min(global_xmin, float(_np.min(x_arr)))
        global_xmax = max(global_xmax, float(_np.max(x_arr)))
        global_ymin = min(global_ymin, float(_np.min(y_arr)))
        global_ymax = max(global_ymax, float(_np.max(y_arr)))

        compiled_series.append(
            SeriesSpec(
                name=nm,
                x=xv,
                y=yv,
                color=c_hex,
                role=s_item.get("role"),
                line_style=str(s_item.get("line_style", "solid")),
                line_width_pt=float(s_item.get("line_width_pt", max(0.85, round(base_lw * 0.72, 2)))),
                marker_style="none",
                x_unit="ppm",
                y_unit="a.u.",
            )
        )

        # Step-integral windows (`integrals` on series or top-level `cfg["integrals"]` for series 0)
        int_windows = s_item.get("integrals") or (cfg.get("integrals") if idx == 0 else None) or []
        if int_windows:
            base_lvl = float(_np.percentile(y_arr, 10))
            max_pk = max(float(_np.max(y_arr)) - base_lvl, 1e-9)
            int_col = ot.normalize_hex(str(s_item.get("integral_color", "#D84B5C" if c_hex == "#111111" else "#A02333")))
            for w_idx, win in enumerate(int_windows):
                if not isinstance(win, dict) or not win.get("ppm_range"):
                    continue
                r0, r1 = float(win["ppm_range"][0]), float(win["ppm_range"][1])
                lo_p, hi_p = min(r0, r1), max(r0, r1)
                mask = (x_arr >= lo_p) & (x_arr <= hi_p)
                if int(_np.sum(mask)) < 2:
                    # Synthesize clean 12-point step across [hi_p -> lo_p] if sparse synthetic spectrum
                    xw = _np.linspace(hi_p, lo_p, 12)
                    yw = _np.interp(xw, _np.sort(x_arr), y_arr[_np.argsort(x_arr)])
                else:
                    xw_raw = x_arr[mask]
                    yw_raw = y_arr[mask]
                    desc_ord = _np.argsort(-xw_raw)  # downfield (hi_p) -> upfield (lo_p)
                    xw = xw_raw[desc_ord]
                    yw = yw_raw[desc_ord]
                y_net = _np.maximum(0.0, yw - base_lvl)
                dx_pos = _np.abs(_np.diff(xw))
                trap_steps = 0.5 * (y_net[:-1] + y_net[1:]) * dx_pos
                cum = _np.concatenate([[0.0], _np.cumsum(trap_steps)])
                raw_area = float(cum[-1])
                cum_norm = (cum / raw_area) if raw_area > 1e-12 else _np.linspace(0.0, 1.0, len(xw))
                y_elev = base_lvl + (0.42 + (0.78 - 0.42) * cum_norm) * max_pk
                int_lbl = str(win.get("label", f"Int {w_idx + 1}")).strip()
                integral_series.append(
                    SeriesSpec(
                        name=f"Integral {int_lbl}",
                        x=[round(float(v), 6) for v in xw],
                        y=[round(float(v), 6) for v in y_elev],
                        color=int_col,
                        line_style="solid",
                        line_width_pt=max(0.75, round(base_lw * 0.58, 2)),
                        marker_style="none",
                        meta={
                            "is_nmr_integral": True,
                            "skip_legend": True,
                            "ppm_range": [lo_p, hi_p],
                            "integral_label": int_lbl,
                            "raw_area": round(raw_area, 6),
                        },
                    )
                )
                integral_records.append(
                    {"spectrum": nm, "ppm_low": lo_p, "ppm_high": hi_p, "label": int_lbl, "raw_area": round(raw_area, 6)}
                )
                if int_lbl:
                    guides.append(
                        GuideSpec(
                            kind="text",
                            x=lo_p,
                            y=float(y_elev[-1]) + 0.045 * max_pk,
                            value=lo_p,
                            label=int_lbl,
                            color=int_col,
                        )
                    )

    y_span = max(global_ymax - global_ymin, 1e-6)
    for pk in (cfg.get("peaks") or []):
        if isinstance(pk, dict) and pk.get("ppm") is not None:
            ppm_v = float(pk["ppm"])
            pk_lbl = str(pk.get("label", f"{ppm_v:.2f}")).strip()
            if primary_x_arr is not None and primary_y_arr is not None:
                near_mask = _np.abs(primary_x_arr - ppm_v) <= max(0.08, 0.015 * max(global_xmax - global_xmin, 1.0))
                local_top = float(_np.max(primary_y_arr[near_mask])) if _np.any(near_mask) else global_ymax * 0.82
            else:
                local_top = global_ymax * 0.82
            guides.append(
                GuideSpec(
                    kind="peak_tag",
                    x=ppm_v,
                    y=min(global_ymax + 0.18 * y_span, local_top + 0.06 * y_span),
                    value=ppm_v,
                    label=pk_lbl,
                    color=str(pk.get("color", "#222222")),
                )
            )

    all_series = compiled_series + integral_series
    layer = LayerSpec(
        layer_id="nmr_main",
        mark="line_scatter",
        y_axis="y1",
        series=all_series,
        color_scheme=scheme,
        palette_colors=[s.color for s in all_series if s.color],
        origin_plot_type=200,
    )
    x_pad = 0.03 * max(global_xmax - global_xmin, 0.5)
    x_lims = tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else (global_xmin - x_pad, global_xmax + x_pad)
    y_lims = tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else (
        global_ymin - 0.05 * y_span,
        global_ymax + 0.24 * y_span,
    )
    x_axis = AxisSpec(
        which="x",
        label=str(cfg.get("x_label", "Chemical Shift \\g(d) (ppm)")),
        unit="ppm",
        axis_kind="quantitative",
        invert=bool(cfg.get("invert_x", True)),
        limits=x_lims,
    )
    y1_axis = AxisSpec(
        which="y1",
        label=str(cfg.get("y_label", "Intensity (a.u.)")),
        axis_kind="intensity_arbitrary",
        limits=y_lims,
    )

    fig_meta: Dict[str, Any] = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    if integral_records:
        fig_meta["nmr_integrals"] = integral_records

    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        layers=[layer],
        guides=guides,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "corner_upper_left" if n_spec >= 2 else "none")),
        meta={"nmr_integrals": integral_records, "locale": locale},
    )
    return FigureSpec(
        title=str(cfg.get("title", "NMR_Chemical_Shift_Spectrum")),
        mode="nmr_spectrum",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={"n_spectra": n_spec, "n_integrals": len(integral_records)},
        meta=fig_meta,
    )


def _compile_broken_axis_plot(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile `broken_axis_plot`: `line_scatter` or `bar_grouped_gradient` with native Origin `AxisSpec.breaks`."""
    x_breaks = cfg.get("x_breaks") or []
    y_breaks = cfg.get("y_breaks") or []
    if not x_breaks and not y_breaks:
        raise ValueError("Mode 'broken_axis_plot' requires non-empty 'x_breaks' and/or 'y_breaks'.")

    geom = str(cfg.get("geom") or cfg.get("subtype") or "").strip().lower()
    is_bar = geom in ("bar", "bar_grouped_gradient", "column") or (
        bool(cfg.get("categories"))
        and all(isinstance(s, dict) and s.get("x") is None for s in (cfg.get("series") or []))
    )

    if is_bar:
        fig = _compile_bar_grouped_gradient(cfg, theme, loaded_tables)
    else:
        ly = _compile_line_scatter_layer(cfg, theme, loaded_tables, y_axis="y1", layer_id="broken_curves")
        x_scale = "log10" if cfg.get("log_x", False) else str(cfg.get("x_scale", "linear"))
        y_scale = "log10" if cfg.get("log_y", False) else str(cfg.get("y_scale", "linear"))
        panel = PanelSpec(
            panel_id="panel_main",
            tag=str(cfg.get("tag", "a")),
            x_axis=AxisSpec(
                which="x",
                label=str(cfg.get("x_label", "X")),
                unit=cfg.get("x_unit"),
                axis_kind="quantitative",
                scale=x_scale,
                invert=bool(cfg.get("invert_x", False)),
                limits=tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else None,
                breaks=x_breaks,
            ),
            y1_axis=AxisSpec(
                which="y1",
                label=str(cfg.get("y_label", "Y")),
                unit=cfg.get("y_unit"),
                axis_kind=str(cfg.get("y_axis_kind", "quantitative")),
                scale=y_scale,
                invert=bool(cfg.get("invert_y", False)),
                limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else None,
                breaks=y_breaks,
            ),
            layers=[ly],
            guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
            box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
            legend_style=str(cfg.get("legend_style", "corner_upper_left" if len(ly.series) >= 2 else "none")),
            meta={"locale": str(cfg.get("locale", "en"))},
        )
        fig = FigureSpec(
            title=str(cfg.get("title", "Broken_Axis_Plot")),
            mode="broken_axis_plot",
            subtype="line_scatter",
            style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
            journal_spec=cfg.get("journal_spec"),
            theme=theme,
            panels=[panel],
            output_dir=cfg.get("output_dir"),
            build_opju=bool(cfg.get("build_opju", True)),
            meta=dict(cfg.get("meta") or {}),
        )

    fig.mode = "broken_axis_plot"
    fig.journal_spec = cfg.get("journal_spec") or fig.journal_spec
    p0 = fig.panels[0]
    if x_breaks:
        p0.x_axis.breaks = _normalize_axis_breaks(x_breaks)
    if y_breaks:
        p0.y1_axis.breaks = _normalize_axis_breaks(y_breaks)
    p0.validate()
    return fig


def _compile_dual_x_optical_spectrum(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile `dual_x_optical_spectrum`: optical/Arrhenius curves with nonlinear formula-linked top X axis (`1239.84193/x`)."""
    block = copy.deepcopy(cfg)
    block.setdefault("marker_style", "none")
    ly = _compile_line_scatter_layer(block, theme, loaded_tables, y_axis="y1", layer_id="optical_curves")

    linked_cfg = cfg.get("linked_top_x") or cfg.get("linked_top") or {
        "label": "Photon Energy (eV)",
        "formula": "1239.84193/x",
    }
    linked_norm = _normalize_linked_top(linked_cfg)

    all_x: List[float] = []
    for s in ly.series:
        for xv in (s.x or []):
            if isinstance(xv, (int, float)) and math.isfinite(float(xv)):
                all_x.append(float(xv))
    if cfg.get("x_limits") is not None:
        x_lims: Optional[Tuple[float, float]] = (float(cfg["x_limits"][0]), float(cfg["x_limits"][1]))
    elif all_x:
        x_lo, x_hi = min(all_x), max(all_x)
        # Keep reciprocal top-axis domain strictly away from zero
        if linked_norm and "/x" in linked_norm["formula"].lower() and x_lo <= 0.0:
            raise ValueError(
                f"dual_x_optical_spectrum with reciprocal formula {linked_norm['formula']!r} requires strictly positive X values, got min(x)={x_lo}."
            )
        x_lims = (x_lo, x_hi)
    else:
        x_lims = None

    x_axis = AxisSpec(
        which="x",
        label=str(cfg.get("x_label", "Wavelength \\g(l) (nm)")),
        unit=cfg.get("x_unit", "nm"),
        axis_kind="quantitative",
        scale=str(cfg.get("x_scale", "linear")),
        invert=bool(cfg.get("invert_x", False)),
        limits=x_lims,
        linked_top=linked_norm,
    )
    y1_axis = AxisSpec(
        which="y1",
        label=str(cfg.get("y_label", "Absorbance (a.u.)")),
        unit=cfg.get("y_unit"),
        axis_kind=str(cfg.get("y_axis_kind", "quantitative")),
        scale=str(cfg.get("y_scale", "linear")),
        limits=tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else None,
    )
    locale = str(cfg.get("locale", "en"))
    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=x_axis,
        y1_axis=y1_axis,
        layers=[ly],
        guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "corner_upper_right" if len(ly.series) >= 2 else "none")),
        meta={"linked_top_x": linked_norm, "locale": locale},
    )
    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    fig_meta["linked_top_x"] = linked_norm
    return FigureSpec(
        title=str(cfg.get("title", "Dual_X_Optical_Spectrum")),
        mode="dual_x_optical_spectrum",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={"n_series": len(ly.series), "top_x_formula": linked_norm["formula"] if linked_norm else ""},
        meta=fig_meta,
    )


def _compile_ternary_diagram(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile `ternary_diagram`: 3-component `(A + B + C = 100%)` phase/geochemical ternary diagram (`type=245`)."""
    tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "main")
    raw_series = cfg.get("series")
    if not raw_series and tbl is not None:
        raw_series = [
            {
                "name": str(cfg.get("name", "Compositions")),
                "a": _extract_column_from_table(tbl, cfg.get("a_col", 0)),
                "b": _extract_column_from_table(tbl, cfg.get("b_col", 1)),
                "c": _extract_column_from_table(tbl, cfg.get("c_col", 2)),
            }
        ]
    if not isinstance(raw_series, (list, tuple)) or not raw_series:
        raise ValueError("Mode 'ternary_diagram' requires non-empty 'series' list with (a, b, c) arrays.")

    raw_comp_lbls = cfg.get("component_labels") or cfg.get("axes_labels") or [
        "Component A (%)",
        "Component B (%)",
        "Component C (%)",
    ]
    if len(raw_comp_lbls) != 3:
        raise ValueError(f"ternary_diagram component_labels must have 3 labels, got {len(raw_comp_lbls)}.")
    comp_labels = [str(lbl) for lbl in raw_comp_lbls]

    locale = str(cfg.get("locale", "en"))
    clean_prefix = bool(cfg.get("clean_sample_prefix", False))
    n_ser = len(raw_series)
    scheme = str(cfg.get("color_scheme", "paired_semantic" if n_ser <= 6 else "okabe_ito"))
    roles = [s.get("role") if isinstance(s, dict) else None for s in raw_series]
    resolved_cols = ot.resolve_series_colors(n_ser, roles=(roles if any(roles) else None), scheme=scheme)
    base_lw = float(theme.get("curve_linewidth", 3.0))
    base_mk = float(theme.get("origin_native", {}).get("marker_size_pt", 7.5))

    t_series: List[SeriesSpec] = []
    for idx, s_item in enumerate(raw_series):
        if not isinstance(s_item, dict):
            raise TypeError(f"ternary_diagram series[{idx}] must be a dict.")
        nm = ot.clean_semantic_sample_name(str(s_item.get("name", f"Phase {idx + 1}")), clean_prefix)
        av = _as_float_list(s_item.get("a", s_item.get("x")), f"series[{idx}].a") or []
        bv = _as_float_list(s_item.get("b", s_item.get("y")), f"series[{idx}].b") or []
        cv = _as_float_list(s_item.get("c", s_item.get("z")), f"series[{idx}].c") or []
        if not (len(av) == len(bv) == len(cv) and len(av) >= 1):
            raise ValueError(f"ternary_diagram series {nm!r} requires non-empty equal-length (a, b, c) arrays.")

        a_norm: List[float] = []
        b_norm: List[float] = []
        c_norm: List[float] = []
        for p_i, (ai, bi, ci) in enumerate(zip(av, bv, cv)):
            if ai < -1e-9 or bi < -1e-9 or ci < -1e-9:
                raise ValueError(f"ternary_diagram series {nm!r} point {p_i} has negative composition ({ai}, {bi}, {ci}).")
            a_c, b_c, c_c = max(0.0, ai), max(0.0, bi), max(0.0, ci)
            tot = a_c + b_c + c_c
            if tot <= 1e-12:
                raise ValueError(f"ternary_diagram series {nm!r} point {p_i} sums to zero.")
            a_norm.append(round(100.0 * a_c / tot, 6))
            b_norm.append(round(100.0 * b_c / tot, 6))
            c_norm.append(round(100.0 * c_c / tot, 6))

        c_hex = ot.normalize_hex(str(s_item["color"])) if s_item.get("color") else resolved_cols[idx % len(resolved_cols)]
        mk_raw = str(s_item.get("marker_style", "circle_solid"))
        if mk_raw == "circle":
            mk_raw = "circle_solid"
        elif mk_raw == "open_circle":
            mk_raw = "circle_open"
        l_style = str(s_item.get("line_style", "none"))

        t_series.append(
            SeriesSpec(
                name=nm,
                x=a_norm,
                y=b_norm,
                role=s_item.get("role"),
                color=c_hex,
                line_style=l_style,
                line_width_pt=float(s_item.get("line_width_pt", base_lw)),
                marker_style=mk_raw,
                marker_size_pt=float(s_item.get("marker_size_pt", base_mk)),
                x_unit="%",
                y_unit="%",
                z_unit="%",
                meta={
                    "ternary_a": a_norm,
                    "ternary_b": b_norm,
                    "ternary_c": c_norm,
                    "component_labels": comp_labels,
                },
            )
        )

    layer = LayerSpec(
        layer_id="ternary_main",
        mark="ternary_scatter",
        y_axis="y1",
        series=t_series,
        color_scheme=scheme,
        palette_colors=[s.color for s in t_series if s.color],
        origin_template="Ternary",
        origin_plot_type=245,
    )
    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        coord="ternary",
        x_axis=AxisSpec(which="x", label=comp_labels[0], unit="%", limits=(0.0, 100.0)),
        y1_axis=AxisSpec(which="y1", label=comp_labels[1], unit="%", limits=(0.0, 100.0)),
        z_axis=AxisSpec(which="z", label=comp_labels[2], unit="%", limits=(0.0, 100.0)),
        layers=[layer],
        equal_aspect=True,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style=str(cfg.get("legend_style", "corner_upper_right")),
        meta={"component_labels": comp_labels, "locale": locale},
    )
    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    fig_meta["component_labels"] = comp_labels
    return FigureSpec(
        title=str(cfg.get("title", "Ternary_Phase_Diagram")),
        mode="ternary_diagram",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={"n_series": n_ser, "component_labels": comp_labels},
        meta=fig_meta,
    )


def _compile_polar_radar_plot(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile `polar_radar_plot`: radiation/anisotropy `'polar'` (`0..360°`) or multi-spoke ML/sensor `'radar'`."""
    raw_cats = cfg.get("categories") or cfg.get("spokes") or cfg.get("metrics")
    subtype = str(cfg.get("subtype") or ("radar" if raw_cats else "polar")).strip().lower()
    if subtype not in ("polar", "radar"):
        raise ValueError(f"polar_radar_plot subtype must be 'polar' or 'radar', got {subtype!r}")

    raw_series = cfg.get("series") or cfg.get("models")
    if not isinstance(raw_series, (list, tuple)) or not raw_series:
        raise ValueError("Mode 'polar_radar_plot' requires non-empty 'series' list.")

    locale = str(cfg.get("locale", "en"))
    clean_prefix = bool(cfg.get("clean_sample_prefix", False))
    n_ser = len(raw_series)
    scheme = str(cfg.get("color_scheme", "paired_semantic" if n_ser <= 6 else "okabe_ito"))
    roles = [s.get("role") if isinstance(s, dict) else None for s in raw_series]
    resolved_cols = ot.resolve_series_colors(n_ser, roles=(roles if any(roles) else None), scheme=scheme)
    base_lw = float(theme.get("curve_linewidth", 3.0))
    base_mk = float(theme.get("origin_native", {}).get("marker_size_pt", 7.5))

    compiled: List[SeriesSpec] = []
    max_r = 0.0
    min_r = 0.0

    if subtype == "radar":
        if not raw_cats or len(raw_cats) < 3:
            raise ValueError("polar_radar_plot with subtype='radar' requires >= 3 'categories' (spoke names).")
        cats = [str(c) for c in raw_cats]
        for idx, s_item in enumerate(raw_series):
            if not isinstance(s_item, dict):
                raise TypeError(f"polar_radar_plot series[{idx}] must be a dict.")
            nm = ot.clean_semantic_sample_name(str(s_item.get("name", f"Model {idx + 1}")), clean_prefix)
            yv = _as_float_list(s_item.get("y", s_item.get("values", s_item.get("r"))), f"series[{idx}].y") or []
            if len(yv) != len(cats):
                raise ValueError(f"Radar series {nm!r} length ({len(yv)}) must match categories ({len(cats)}).")
            max_r = max(max_r, max(yv))
            min_r = min(min_r, min(yv))
            c_hex = ot.normalize_hex(str(s_item["color"])) if s_item.get("color") else resolved_cols[idx % len(resolved_cols)]
            compiled.append(
                SeriesSpec(
                    name=nm,
                    x=list(cats),
                    y=yv,
                    role=s_item.get("role"),
                    color=c_hex,
                    line_style="solid",
                    line_width_pt=float(s_item.get("line_width_pt", base_lw)),
                    marker_style=str(s_item.get("marker_style", "circle_solid")),
                    marker_size_pt=float(s_item.get("marker_size_pt", base_mk)),
                    fill_alpha=float(s_item.get("fill_alpha", cfg.get("fill_alpha", 0.18))),
                    meta={"coord": "radar", "categories": list(cats)},
                )
            )
        r_top = 1.0 if max_r <= 1.05 else (100.0 if 50.0 < max_r <= 105.0 else round(max_r * 1.12, 4))
        r_lims = tuple(cfg["r_limits"]) if cfg.get("r_limits") is not None else (min(0.0, min_r), r_top)
        layer = LayerSpec(
            layer_id="radar_main",
            mark="polar_line",
            y_axis="y1",
            series=compiled,
            categories=cats,
            color_scheme=scheme,
            palette_colors=[s.color for s in compiled if s.color],
            origin_template="Polar",
            origin_plot_type=192,
        )
        panel = PanelSpec(
            panel_id="panel_main",
            tag=str(cfg.get("tag", "a")),
            coord="radar",
            x_axis=AxisSpec(which="x", label="", axis_kind="categorical", categories=cats),
            y1_axis=AxisSpec(which="y1", label=str(cfg.get("y_label", "Score")), limits=r_lims),
            layers=[layer],
            equal_aspect=True,
            box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
            legend_style=str(cfg.get("legend_style", "corner_upper_right")),
            meta={"categories": cats, "radar_max": r_lims[1], "locale": locale},
        )
    else:
        is_rad = str(cfg.get("angle_unit", "deg")).strip().lower().startswith("rad")
        for idx, s_item in enumerate(raw_series):
            if not isinstance(s_item, dict):
                raise TypeError(f"polar_radar_plot series[{idx}] must be a dict.")
            nm = ot.clean_semantic_sample_name(str(s_item.get("name", f"Pattern {idx + 1}")), clean_prefix)
            th_raw = _as_float_list(s_item.get("theta", s_item.get("angle", s_item.get("x"))), f"series[{idx}].theta") or []
            rv = _as_float_list(s_item.get("r", s_item.get("y", s_item.get("values"))), f"series[{idx}].r") or []
            if not th_raw or len(th_raw) != len(rv):
                raise ValueError(f"Polar series {nm!r} requires matching non-empty theta and r arrays.")
            th_deg = [round(v * 180.0 / math.pi, 6) for v in th_raw] if is_rad else th_raw
            max_r = max(max_r, max(rv))
            min_r = min(min_r, min(rv))
            c_hex = ot.normalize_hex(str(s_item["color"])) if s_item.get("color") else resolved_cols[idx % len(resolved_cols)]
            compiled.append(
                SeriesSpec(
                    name=nm,
                    x=th_deg,
                    y=rv,
                    role=s_item.get("role"),
                    color=c_hex,
                    line_style=str(s_item.get("line_style", "solid")),
                    line_width_pt=float(s_item.get("line_width_pt", base_lw)),
                    marker_style=str(s_item.get("marker_style", "none")),
                    marker_size_pt=float(s_item.get("marker_size_pt", base_mk)),
                    x_unit="deg",
                    y_unit=cfg.get("r_unit", cfg.get("y_unit")),
                    meta={"coord": "polar", "theta_deg": th_deg},
                )
            )
        r_lims = tuple(cfg["r_limits"]) if cfg.get("r_limits") is not None else (
            min(0.0, min_r),
            max(1.0, round(max_r * 1.12, 4)),
        )
        layer = LayerSpec(
            layer_id="polar_main",
            mark="polar_line",
            y_axis="y1",
            series=compiled,
            color_scheme=scheme,
            palette_colors=[s.color for s in compiled if s.color],
            origin_template="Polar",
            origin_plot_type=192,
        )
        panel = PanelSpec(
            panel_id="panel_main",
            tag=str(cfg.get("tag", "a")),
            coord="polar",
            x_axis=AxisSpec(which="x", label=str(cfg.get("x_label", "Angle (deg)")), unit="deg", limits=(0.0, 360.0), major_step=45.0),
            y1_axis=AxisSpec(which="y1", label=str(cfg.get("y_label", cfg.get("r_label", "Amplitude"))), limits=r_lims),
            layers=[layer],
            equal_aspect=True,
            box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
            legend_style=str(cfg.get("legend_style", "corner_upper_right")),
            meta={"locale": locale},
        )

    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    return FigureSpec(
        title=str(cfg.get("title", "Radar_Comparison" if subtype == "radar" else "Polar_Angular_Plot")),
        mode="polar_radar_plot",
        subtype=subtype,
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={"n_series": n_ser, "coord": subtype},
        meta=fig_meta,
    )


def _compile_multi_track_profile(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile `multi_track_profile`: K side-by-side ocean/borehole/ice-core vertical tracks sharing Depth/Age Y axis."""
    tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "main")
    raw_tracks = cfg.get("tracks") or cfg.get("panels")
    if not raw_tracks and tbl is not None and cfg.get("track_cols"):
        d_vals = _extract_column_from_table(tbl, cfg.get("depth_col", 0))
        raw_tracks = [
            {"name": str(tc), "x_label": str(tc), "x": _extract_column_from_table(tbl, tc), "depth": d_vals}
            for tc in cfg["track_cols"]
        ]
    if not isinstance(raw_tracks, (list, tuple)) or not raw_tracks:
        raise ValueError("Mode 'multi_track_profile' requires non-empty 'tracks' list.")

    K = len(raw_tracks)
    depth_label = str(cfg.get("depth_label", cfg.get("y_label", "Depth (m)")))
    depth_unit = cfg.get("depth_unit", cfg.get("y_unit"))
    depth_invert = bool(cfg.get("depth_invert", cfg.get("invert_y", True)))
    locale = str(cfg.get("locale", "en"))

    norm_horizons: List[Dict[str, Any]] = []
    for h_idx, hz in enumerate(cfg.get("horizons") or []):
        if isinstance(hz, dict) and hz.get("depth_start") is not None and hz.get("depth_end") is not None:
            norm_horizons.append(
                {
                    "depth_start": float(hz["depth_start"]),
                    "depth_end": float(hz["depth_end"]),
                    "label": str(hz.get("label", f"Horizon {h_idx + 1}")),
                    "color": ot.normalize_hex(str(hz.get("color", "#DCE8F5"))),
                }
            )

    scheme = str(cfg.get("color_scheme", "okabe_ito" if K > 4 else "paired_semantic"))
    track_cols = ot.resolve_series_colors(K, scheme=scheme)
    base_lw = float(theme.get("curve_linewidth", 3.0))
    comp_lw = float(theme.get("composite_print_profile", {}).get("box_linewidth_pt", min(2.0, float(theme.get("figure_box_linewidth", 3.0)))))

    all_depths: List[float] = []
    parsed_tracks: List[Tuple[Dict[str, Any], List[SeriesSpec]]] = []

    for idx, tr in enumerate(raw_tracks):
        if not isinstance(tr, dict):
            raise TypeError(f"multi_track_profile tracks[{idx}] must be a dict.")
        tr_nm = str(tr.get("name", f"Track {idx + 1}"))
        tr_c = ot.normalize_hex(str(tr["color"])) if tr.get("color") else track_cols[idx % len(track_cols)]

        sub_series_raw = tr.get("series")
        if not sub_series_raw:
            sub_series_raw = [
                {
                    "name": tr_nm,
                    "x": tr.get("x", tr.get("values")),
                    "depth": tr.get("depth", tr.get("y", cfg.get("depth"))),
                    "color": tr_c,
                    "line_style": tr.get("line_style", "solid"),
                    "marker_style": tr.get("marker_style", "circle_solid"),
                }
            ]

        tr_specs: List[SeriesSpec] = []
        for s_i, s_it in enumerate(sub_series_raw):
            xv = _as_float_list(s_it.get("x", s_it.get("values")), f"tracks[{idx}].x") or []
            dv = _as_float_list(s_it.get("depth", s_it.get("y", tr.get("depth", cfg.get("depth")))), f"tracks[{idx}].depth") or []
            if not xv or len(xv) != len(dv):
                raise ValueError(f"Track {tr_nm!r} requires matching non-empty 'x' and 'depth' arrays.")
            all_depths.extend(dv)
            sc_hex = ot.normalize_hex(str(s_it["color"])) if s_it.get("color") else tr_c
            tr_specs.append(
                SeriesSpec(
                    name=str(s_it.get("name", tr_nm)),
                    x=xv,
                    y=dv,
                    y_err=_as_float_list(s_it.get("y_err"), f"tracks[{idx}].y_err"),
                    color=sc_hex,
                    line_style=str(s_it.get("line_style", "solid")),
                    line_width_pt=float(s_it.get("line_width_pt", max(0.85, round(base_lw * 0.85, 2)))),
                    marker_style=str(s_it.get("marker_style", "circle_solid" if len(xv) <= 18 else "none")),
                    marker_size_pt=float(s_it.get("marker_size_pt", float(theme.get("origin_native", {}).get("marker_size_pt", 6.5)) * 0.82)),
                    x_unit=tr.get("x_unit"),
                    y_unit=depth_unit,
                    meta={"track_index": idx, "track_name": tr_nm, "depth_label": depth_label,
                          "_keep_source_color": bool(tr.get("color") or (tr.get("series") and s_it.get("color")))},
                )
            )
        parsed_tracks.append((tr, tr_specs))

    raw_d_lims = cfg.get("depth_limits") or cfg.get("y_limits")
    if raw_d_lims is not None:
        d_min, d_max = float(raw_d_lims[0]), float(raw_d_lims[1])
    else:
        d_lo, d_hi = min(all_depths), max(all_depths)
        d_pad = 0.03 * max(d_hi - d_lo, 1.0)
        d_min = 0.0 if (d_lo >= 0.0 and d_lo <= 0.08 * max(d_hi, 1.0)) else (d_lo - d_pad)
        d_max = d_hi + d_pad

    panels: List[PanelSpec] = []
    for idx, (tr, tr_specs) in enumerate(parsed_tracks):
        tr_nm = str(tr.get("name", f"Track {idx + 1}"))
        has_mk = any(s.marker_style != "none" for s in tr_specs)
        has_ln = any(s.line_style != "none" for s in tr_specs)
        pid_plot = 202 if (has_mk and has_ln) else (201 if has_mk else 200)
        ly = LayerSpec(
            layer_id=f"track_layer_{idx + 1}",
            mark="line_scatter",
            y_axis="y1",
            series=tr_specs,
            color_scheme=scheme,
            palette_colors=[s.color for s in tr_specs if s.color],
            origin_plot_type=pid_plot,
        )
        tr_xlims = tuple(tr["x_limits"]) if tr.get("x_limits") is not None else None
        panels.append(
            PanelSpec(
                panel_id=f"track_{idx + 1}",
                tag=chr(ord("a") + idx),
                row=0,
                col=idx,
                x_axis=AxisSpec(
                    which="x",
                    label=str(tr.get("x_label", tr_nm)),
                    unit=tr.get("x_unit"),
                    axis_kind="quantitative",
                    scale=str(tr.get("x_scale", "linear")),
                    limits=tr_xlims,
                ),
                y1_axis=AxisSpec(
                    which="y1",
                    label=depth_label if idx == 0 else "",
                    unit=depth_unit,
                    axis_kind="quantitative",
                    invert=depth_invert,
                    limits=(d_min, d_max),
                ),
                layers=[ly],
                guides=_build_guides_from_cfg(tr.get("guides", []), theme),
                share_y_with="track_1" if idx > 0 else None,
                box_linewidth_pt=comp_lw,
                legend_style=str(tr.get("legend_style", "corner_upper_right" if len(tr_specs) > 1 else "none")),
                meta={
                    "multi_track": True,
                    "track_index": idx,
                    "n_tracks": K,
                    "track_name": tr_nm,
                    "depth_label": depth_label,
                    "horizons": norm_horizons,
                    "locale": locale,
                },
            )
        )

    w_ratios = [float(r) for r in cfg.get("width_ratios", [1.0] * K)]
    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    fig_meta["horizons"] = norm_horizons
    fig_meta["depth_limits"] = [d_min, d_max]
    fig_meta["depth_invert"] = depth_invert
    fig_meta["depth_label"] = depth_label

    return FigureSpec(
        title=str(cfg.get("title", "Multi_Track_Stratigraphic_Profile")),
        mode="multi_track_profile",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        nrows=1,
        ncols=K,
        width_ratios=w_ratios,
        height_ratios=[1.0],
        panels=panels,
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={"n_tracks": K, "depth_range": [round(d_min, 4), round(d_max, 4)], "n_horizons": len(norm_horizons)},
        meta=fig_meta,
    )


def _compile_vector_quiver_field(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile `vector_quiver_field`: 2D `(x, y, u, v)` quiver arrows (`type=218`) + optional background scalar contour."""
    import numpy as _np

    tbl = _lookup_loaded_table(loaded_tables, cfg.get("table_key"), cfg.get("input_file"), "main")
    v_src = cfg.get("vectors") if isinstance(cfg.get("vectors"), dict) else (
        cfg["series"][0] if isinstance(cfg.get("series"), list) and cfg["series"] and isinstance(cfg["series"][0], dict) else cfg
    )

    x_raw = v_src.get("x") if v_src.get("x") is not None else (_extract_column_from_table(tbl, cfg.get("x_col", "x")) if tbl is not None else None)
    y_raw = v_src.get("y") if v_src.get("y") is not None else (_extract_column_from_table(tbl, cfg.get("y_col", "y")) if tbl is not None else None)
    u_raw = v_src.get("u") if v_src.get("u") is not None else (_extract_column_from_table(tbl, cfg.get("u_col", "u")) if tbl is not None and cfg.get("u_col") else None)
    v_raw = v_src.get("v") if v_src.get("v") is not None else (_extract_column_from_table(tbl, cfg.get("v_col", "v")) if tbl is not None and cfg.get("v_col") else None)
    xe_raw = v_src.get("x_end", v_src.get("x2"))
    ye_raw = v_src.get("y_end", v_src.get("y2"))

    if x_raw is None or y_raw is None:
        raise ValueError("Mode 'vector_quiver_field' requires 'x' and 'y' vector coordinates.")

    x_arr = _np.asarray(x_raw, dtype=float).ravel()
    y_arr = _np.asarray(y_raw, dtype=float).ravel()
    if len(x_arr) == 0 or len(x_arr) != len(y_arr):
        raise ValueError("vector_quiver_field requires equal-length non-empty 'x' and 'y' arrays.")

    has_explicit_ends = xe_raw is not None and ye_raw is not None
    if has_explicit_ends:
        xe_arr = _np.asarray(xe_raw, dtype=float).ravel()
        ye_arr = _np.asarray(ye_raw, dtype=float).ravel()
        if len(xe_arr) != len(x_arr) or len(ye_arr) != len(y_arr):
            raise ValueError("vector_quiver_field 'x_end'/'y_end' must match length of 'x'/'y'.")
        u_arr = _np.asarray(u_raw, dtype=float).ravel() if u_raw is not None else (xe_arr - x_arr)
        v_arr = _np.asarray(v_raw, dtype=float).ravel() if v_raw is not None else (ye_arr - y_arr)
        arrow_scale = 1.0
    elif u_raw is not None and v_raw is not None:
        u_arr = _np.asarray(u_raw, dtype=float).ravel()
        v_arr = _np.asarray(v_raw, dtype=float).ravel()
        if len(u_arr) != len(x_arr) or len(v_arr) != len(y_arr):
            raise ValueError("vector_quiver_field 'u'/'v' must match length of 'x'/'y'.")
        mag_tmp = _np.hypot(u_arr, v_arr)
        p95_mag = float(_np.percentile(mag_tmp, 95)) if len(mag_tmp) > 0 else 1.0
        if cfg.get("arrow_scale") is not None:
            arrow_scale = float(cfg["arrow_scale"])
        elif bool(cfg.get("raw_displacement", False)):
            arrow_scale = 1.0
        else:
            ux = _np.unique(_np.round(x_arr, 8))
            uy = _np.unique(_np.round(y_arr, 8))
            dx_g = float(_np.median(_np.diff(ux))) if len(ux) >= 2 else max(1e-3, 0.1 * float(_np.ptp(x_arr) or 1.0))
            dy_g = float(_np.median(_np.diff(uy))) if len(uy) >= 2 else max(1e-3, 0.1 * float(_np.ptp(y_arr) or 1.0))
            arrow_scale = (0.78 * min(dx_g, dy_g) / p95_mag) if p95_mag > 1e-12 else 1.0
        xe_arr = x_arr + arrow_scale * u_arr
        ye_arr = y_arr + arrow_scale * v_arr
    else:
        raise ValueError("Mode 'vector_quiver_field' requires either ('u', 'v') or ('x_end', 'y_end').")

    mag_arr = _np.hypot(u_arr, v_arr)

    mx = cfg.get("matrix_x", cfg.get("x_grid"))
    my = cfg.get("matrix_y", cfg.get("y_grid"))
    mz = cfg.get("matrix_z", cfg.get("z_matrix"))
    compute_bg = bool(cfg.get("compute_magnitude_bg", False))

    if mz is None and compute_bg:
        ux = _np.unique(_np.round(x_arr, 8))
        uy = _np.unique(_np.round(y_arr, 8))
        if len(ux) >= 2 and len(uy) >= 2 and len(ux) * len(uy) == len(x_arr):
            z_grid = _np.zeros((len(uy), len(ux)), dtype=float)
            ix_map = {float(v): i for i, v in enumerate(ux)}
            iy_map = {float(v): j for j, v in enumerate(uy)}
            for xi, yi, mi in zip(_np.round(x_arr, 8), _np.round(y_arr, 8), mag_arr):
                z_grid[iy_map[float(yi)], ix_map[float(xi)]] = float(mi)
            mx = [float(v) for v in ux]
            my = [float(v) for v in uy]
            mz = z_grid.tolist()
        elif len(x_arr) >= 4:
            gx = _np.linspace(float(_np.min(x_arr)), float(_np.max(x_arr)), 24)
            gy = _np.linspace(float(_np.min(y_arr)), float(_np.max(y_arr)), 24)
            gxx, gyy = _np.meshgrid(gx, gy)
            # Smooth inverse-distance weighting onto 24x24 grid (zero NaN risk on convex hull corners)
            dx2 = (gxx[..., None] - x_arr[None, None, :]) ** 2 + (gyy[..., None] - y_arr[None, None, :]) ** 2
            wts = 1.0 / _np.maximum(dx2, 1e-12)
            z_grid = _np.sum(wts * mag_arr[None, None, :], axis=-1) / _np.sum(wts, axis=-1)
            mx = [round(float(v), 6) for v in gx]
            my = [round(float(v), 6) for v in gy]
            mz = [[round(float(v), 6) for v in row] for row in z_grid]

    layers: List[LayerSpec] = []
    z_axis: Optional[AxisSpec] = None
    has_bg = mz is not None
    if has_bg:
        bg_scheme = str(cfg.get("color_scheme", "viridis" if compute_bg else "pseudocolor_zero_white"))
        bg_stops = list(cfg["color_stops"]) if cfg.get("color_stops") else ot.get_scheme_color_stops(bg_scheme)
        mat_s = SeriesSpec(
            name=str(cfg.get("field_name", "Scalar_Background")),
            matrix_x=mx,
            matrix_y=my,
            matrix_z=mz,
            color=bg_stops[-1],
            x_unit=cfg.get("x_unit"),
            y_unit=cfg.get("y_unit"),
            z_unit=cfg.get("z_unit"),
        )
        layers.append(
            LayerSpec(
                layer_id="field_bg_contour",
                mark="contour_pseudocolor",
                y_axis="y1",
                series=[mat_s],
                color_scheme=bg_scheme,
                palette_colors=bg_stops,
                z_levels_count=int(cfg.get("z_levels_count", 32)),
                hide_contour_lines=bool(cfg.get("hide_contour_lines", True)),
                origin_template="CONTOUR",
                origin_plot_type=226,
            )
        )
        z_axis = AxisSpec(
            which="z",
            label=str(cfg.get("z_label", "Velocity Magnitude")),
            unit=cfg.get("z_unit"),
            axis_kind="quantitative",
            limits=tuple(cfg["z_limits"]) if cfg.get("z_limits") is not None else None,
        )

    default_vec_col = "#FFFFFF" if (has_bg and str(cfg.get("color_scheme", "")) in ("viridis", "magma", "cividis")) else "#111111"
    vec_col = ot.normalize_hex(str(v_src.get("color", cfg.get("vector_color", default_vec_col))))
    base_lw = float(theme.get("curve_linewidth", 3.0))

    quiver_s = SeriesSpec(
        name=str(v_src.get("name", cfg.get("vector_name", "Vector Field"))),
        x=[round(float(v), 6) for v in x_arr],
        y=[round(float(v), 6) for v in y_arr],
        color=vec_col,
        line_style="solid",
        line_width_pt=float(v_src.get("line_width_pt", cfg.get("vector_linewidth_pt", max(0.7, round(base_lw * 0.62, 2))))),
        marker_style="none",
        x_unit=cfg.get("x_unit"),
        y_unit=cfg.get("y_unit"),
        meta={
            "u": [round(float(v), 6) for v in u_arr],
            "v": [round(float(v), 6) for v in v_arr],
            "x_end": [round(float(v), 6) for v in xe_arr],
            "y_end": [round(float(v), 6) for v in ye_arr],
            "magnitude": [round(float(v), 6) for v in mag_arr],
            "arrow_scale": round(float(arrow_scale), 6),
        },
    )
    layers.append(
        LayerSpec(
            layer_id="quiver_main",
            mark="vector_quiver",
            y_axis="y1",
            series=[quiver_s],
            color_scheme="paired_semantic",
            palette_colors=[vec_col],
            origin_template="VECTXYXY",
            origin_plot_type=218,
        )
    )

    all_bx = _np.concatenate([x_arr, xe_arr])
    all_by = _np.concatenate([y_arr, ye_arr])
    x_pad = 0.06 * max(float(_np.ptp(all_bx)), 1e-3)
    y_pad = 0.06 * max(float(_np.ptp(all_by)), 1e-3)
    x_lims = tuple(cfg["x_limits"]) if cfg.get("x_limits") is not None else (
        float(_np.min(all_bx)) - x_pad,
        float(_np.max(all_bx)) + x_pad,
    )
    y_lims = tuple(cfg["y_limits"]) if cfg.get("y_limits") is not None else (
        float(_np.min(all_by)) - y_pad,
        float(_np.max(all_by)) + y_pad,
    )

    locale = str(cfg.get("locale", "en"))
    panel = PanelSpec(
        panel_id="panel_main",
        tag=str(cfg.get("tag", "a")),
        x_axis=AxisSpec(which="x", label=str(cfg.get("x_label", "X")), unit=cfg.get("x_unit"), limits=x_lims),
        y1_axis=AxisSpec(which="y1", label=str(cfg.get("y_label", "Y")), unit=cfg.get("y_unit"), limits=y_lims),
        z_axis=z_axis,
        layers=layers,
        guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
        equal_aspect=bool(cfg.get("equal_aspect", True)),
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 3.0)),
        legend_style="none",
        meta={"has_scalar_bg": has_bg, "locale": locale},
    )
    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    return FigureSpec(
        title=str(cfg.get("title", "Vector_Quiver_Field")),
        mode="vector_quiver_field",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={
            "n_vectors": int(len(x_arr)),
            "max_magnitude": round(float(_np.max(mag_arr)), 4),
            "has_scalar_bg": has_bg,
        },
        meta=fig_meta,
    )


def _compute_1d_kde_curve(
    vals: Sequence[float],
    grid: Sequence[float],
    *,
    bandwidth: Optional[float] = None,
) -> List[float]:
    """Evaluate a pure-numpy Gaussian KDE on `grid` using Silverman's rule of thumb."""
    import numpy as _np

    arr = _np.asarray([float(v) for v in vals if math.isfinite(float(v))], dtype=float)
    g = _np.asarray([float(v) for v in grid], dtype=float)
    if arr.size == 0 or g.size == 0:
        return [0.0] * len(grid)
    std_v = float(_np.std(arr, ddof=1)) if arr.size > 1 else 0.0
    q75, q25 = (_np.percentile(arr, [75.0, 25.0]) if arr.size > 1 else (arr[0], arr[0]))
    iqr_scale = float(q75 - q25) / 1.34
    sigma = min(std_v, iqr_scale) if (std_v > 0.0 and iqr_scale > 0.0) else max(std_v, iqr_scale)
    if bandwidth is not None and float(bandwidth) > 0.0:
        bw = float(bandwidth)
    else:
        g_span = max(float(g[-1] - g[0]), 1e-6)
        base_s = sigma if sigma > 1e-9 else 0.08 * g_span
        bw = max(0.02 * g_span, 1.06 * base_s * (arr.size ** (-0.2)))
    diff = (g[:, None] - arr[None, :]) / bw
    dens = _np.mean(_np.exp(-0.5 * diff * diff) / (math.sqrt(2.0 * math.pi) * bw), axis=1)
    peak = float(_np.max(dens)) if dens.size else 1.0
    if peak > 0.0:
        dens = dens / peak
    return [round(float(v), 6) for v in dens]


def _compute_confidence_ellipse(
    xs: Sequence[float],
    ys: Sequence[float],
    *,
    n_std: float = 1.96,
    n_pts: int = 72,
) -> Tuple[List[float], List[float]]:
    """Compute a 2D covariance ellipse contour `(ex, ey)` without scipy."""
    import numpy as _np

    xa = _np.asarray(xs, dtype=float)
    ya = _np.asarray(ys, dtype=float)
    if xa.size < 3 or ya.size != xa.size:
        return [], []
    cov = _np.cov(xa, ya)
    vals, vecs = _np.linalg.eigh(cov)
    vals = _np.maximum(vals, 1e-12)
    thetas = _np.linspace(0.0, 2.0 * math.pi, max(24, int(n_pts)))
    circle = _np.vstack([_np.cos(thetas), _np.sin(thetas)])
    radii = float(n_std) * _np.sqrt(vals)[:, None]
    pts = vecs @ (radii * circle)
    ex = pts[0, :] + float(_np.mean(xa))
    ey = pts[1, :] + float(_np.mean(ya))
    return [round(float(v), 6) for v in ex], [round(float(v), 6) for v in ey]


def _compile_surface_4d_colormap(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile 3D/4D surface, projection surface, or 3D waterfall (`glCMAPProject` / `glCMAP` / `glWater3D`)."""
    import numpy as _np

    locale = str(cfg.get("locale", "en"))
    sub_raw = str(cfg.get("sub_type") or cfg.get("surface_style") or cfg.get("subtype") or "surface_projection").strip().lower()
    if sub_raw in ("waterfall_3d", "waterfall", "glwater3d", "water3d"):
        sub_kind = "waterfall_3d"
        mark_use = "waterfall_3d"
        tpl_use = "glWater3D"
    elif sub_raw in ("surface", "glcmap", "surface_only"):
        sub_kind = "surface"
        mark_use = "surface_4d"
        tpl_use = "glCMAP"
    else:
        sub_kind = "surface_projection"
        mark_use = "surface_4d"
        tpl_use = "glCMAPProject"

    mx = cfg.get("matrix_x") if cfg.get("matrix_x") is not None else cfg.get("x_grid")
    my = cfg.get("matrix_y") if cfg.get("matrix_y") is not None else cfg.get("y_grid")
    mz = cfg.get("matrix_z") if cfg.get("matrix_z") is not None else cfg.get("z_grid")
    mc = cfg.get("matrix_c") if cfg.get("matrix_c") is not None else cfg.get("color_matrix")

    raw_series = cfg.get("series") if isinstance(cfg.get("series"), list) else []
    slice_labels: Optional[List[str]] = [str(v) for v in cfg["slice_labels"]] if cfg.get("slice_labels") else None
    if mz is None and raw_series:
        s0 = raw_series[0] if isinstance(raw_series[0], dict) else {}
        if mx is None and s0.get("x") is not None:
            mx = [float(v) for v in s0["x"]]
        rows_z = []
        y_auto = []
        lbls_auto = []
        for idx, sr in enumerate(raw_series):
            if not isinstance(sr, dict) or sr.get("y") is None:
                continue
            rows_z.append([float(v) for v in sr["y"]])
            y_val = sr.get("z_value", sr.get("y_value", float(idx + 1)))
            y_auto.append(float(y_val))
            lbls_auto.append(str(sr.get("name") or f"{y_val}"))
        if rows_z:
            mz = rows_z
            if my is None:
                my = y_auto
            if slice_labels is None:
                slice_labels = lbls_auto

    if mz is None:
        raise ValueError("surface_4d_colormap requires `matrix_z` (2D grid) or `series` list.")

    z_arr = _np.asarray(mz, dtype=float)
    if z_arr.ndim != 2 or z_arr.shape[0] < 2 or z_arr.shape[1] < 2:
        raise ValueError(f"surface_4d_colormap requires 2D `matrix_z` (>=2x2), got shape={z_arr.shape}")
    ny, nx = z_arr.shape
    x_arr = [float(v) for v in mx] if (mx is not None and len(mx) == nx) else [float(i + 1) for i in range(nx)]
    y_arr = [float(v) for v in my] if (my is not None and len(my) == ny) else [float(i + 1) for i in range(ny)]
    c_arr: Optional[List[List[float]]] = None
    if mc is not None:
        mc_np = _np.asarray(mc, dtype=float)
        if mc_np.shape != z_arr.shape:
            raise ValueError(f"surface_4d_colormap: `matrix_c` shape {mc_np.shape} != `matrix_z` shape {z_arr.shape}")
        c_arr = [[float(v) for v in row] for row in mc_np]

    cmap_scheme, cmap_stops, is_diverging = _resolve_2d_continuous_colormap(
        cfg, default_scheme="viridis"
    )
    c_label = str(cfg.get("c_label") or cfg.get("colorbar_label") or cfg.get("z_color_label") or cfg.get("z_label") or "Value")
    surf_series = SeriesSpec(
        name=str(cfg.get("field_name") or cfg.get("title") or "Surface_4D"),
        matrix_x=x_arr,
        matrix_y=y_arr,
        matrix_z=[[float(v) for v in row] for row in z_arr],
        color=cmap_stops[-1],
        x_unit=cfg.get("x_unit"),
        y_unit=cfg.get("y_unit"),
        z_unit=cfg.get("z_unit"),
        meta={
            "matrix_c": c_arr,
            "c_label": c_label,
            "c_unit": cfg.get("c_unit"),
            "c_limits": cfg.get("c_limits"),
            "surface_style": sub_kind,
            "rotx": cfg.get("rotx"),
            "roty": cfg.get("roty"),
            "rotz": cfg.get("rotz"),
            "show_mesh": cfg.get("show_mesh", True),
            "slice_labels": slice_labels or [f"{v:g}" for v in y_arr],
            "color_scheme": cmap_scheme,
            "center_zero": is_diverging,
        },
    )
    surf_layer = LayerSpec(
        layer_id="surface_4d_layer",
        mark=mark_use,
        y_axis="y1",
        series=[surf_series],
        color_scheme=cmap_scheme,
        palette_colors=cmap_stops,
        z_levels_count=int(cfg.get("z_levels_count", 32)),
        origin_template=tpl_use,
        origin_plot_type=(242 if mark_use == "waterfall_3d" else 103),
    )
    z_lims = (float(cfg["z_limits"][0]), float(cfg["z_limits"][1])) if cfg.get("z_limits") is not None else None
    x_lims = (float(cfg["x_limits"][0]), float(cfg["x_limits"][1])) if cfg.get("x_limits") is not None else None
    y_lims = (float(cfg["y_limits"][0]), float(cfg["y_limits"][1])) if cfg.get("y_limits") is not None else None
    panel = PanelSpec(
        panel_id="panel_3d",
        coord="3d_surface",
        x_axis=AxisSpec(which="x", label=str(cfg.get("x_label", "X")), unit=cfg.get("x_unit"), limits=x_lims),
        y1_axis=AxisSpec(which="y1", label=str(cfg.get("y_label", "Y")), unit=cfg.get("y_unit"), limits=y_lims),
        z_axis=AxisSpec(which="z", label=str(cfg.get("z_label", "Z")), unit=cfg.get("z_unit"), limits=z_lims),
        layers=[surf_layer],
        legend_style="none",
        meta={"locale": locale, "surface_style": sub_kind, "c_label": c_label},
    )
    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    return FigureSpec(
        title=str(cfg.get("title", "Surface_4D_Colormap")),
        mode="surface_4d_colormap",
        subtype=sub_kind,
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={
            "grid_shape": [int(ny), int(nx)],
            "has_4d_color": bool(c_arr is not None),
            "surface_style": sub_kind,
        },
        meta=fig_meta,
    )


def _compile_marginal_joint_lshape(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile L-shaped 3-panel joint distribution: main scatter/ellipses + top X KDE + right Y KDE."""
    import numpy as _np

    locale = str(cfg.get("locale", "en"))
    raw_series = list(cfg.get("series") or [])
    if not raw_series and cfg.get("x") is not None and cfg.get("y") is not None:
        raw_series = [{"name": str(cfg.get("series_name") or "Data"), "x": cfg["x"], "y": cfg["y"]}]
    if not raw_series:
        raise ValueError("marginal_joint_lshape requires `series` (or `x`, `y`).")

    colors = ot.resolve_series_colors(max(1, len(raw_series)), scheme=str(cfg.get("color_scheme", "okabe_ito")))
    all_x: List[float] = []
    all_y: List[float] = []
    parsed_groups: List[Dict[str, Any]] = []
    for i, raw_s in enumerate(raw_series):
        if not isinstance(raw_s, dict):
            continue
        xv = _as_float_list(raw_s.get("x"), "x") or []
        yv = _as_float_list(raw_s.get("y"), "y") or []
        if not xv or len(xv) != len(yv):
            continue
        all_x.extend(xv)
        all_y.extend(yv)
        parsed_groups.append({
            "name": str(raw_s.get("name") or f"Group {i+1}"),
            "x": xv,
            "y": yv,
            "color": ot.normalize_hex(raw_s.get("color") or colors[i % len(colors)]),
            "marker_style": str(raw_s.get("marker_style", "circle_solid")),
            "marker_size_pt": float(raw_s.get("marker_size_pt", 5.5 if len(xv) >= 60 else 6.8)),
            "show_ellipse": bool(raw_s.get("show_ellipse", cfg.get("show_ellipse", len(raw_series) > 1))),
        })
    if not parsed_groups:
        raise ValueError("marginal_joint_lshape has no valid non-empty x/y series.")

    if cfg.get("x_limits") is not None:
        x_lim = (float(cfg["x_limits"][0]), float(cfg["x_limits"][1]))
    else:
        x_min, x_max = min(all_x), max(all_x)
        x_sp = max(x_max - x_min, 1e-6)
        x_lim = (x_min - 0.12 * x_sp, x_max + 0.12 * x_sp)
    if cfg.get("y_limits") is not None:
        y_lim = (float(cfg["y_limits"][0]), float(cfg["y_limits"][1]))
    else:
        y_min, y_max = min(all_y), max(all_y)
        y_sp = max(y_max - y_min, 1e-6)
        y_lim = (y_min - 0.12 * y_sp, y_max + 0.12 * y_sp)

    if bool(cfg.get("parity_line", False)):
        lo_p = min(x_lim[0], y_lim[0])
        hi_p = max(x_lim[1], y_lim[1])
        x_lim = (lo_p, hi_p)
        y_lim = (lo_p, hi_p)

    main_series: List[SeriesSpec] = []
    top_series: List[SeriesSpec] = []
    right_series: List[SeriesSpec] = []
    gx = _np.linspace(x_lim[0], x_lim[1], 120).tolist()
    gy = _np.linspace(y_lim[0], y_lim[1], 120).tolist()
    bw_x = float(cfg["bandwidth_x"]) if cfg.get("bandwidth_x") else None
    bw_y = float(cfg["bandwidth_y"]) if cfg.get("bandwidth_y") else None

    for grp in parsed_groups:
        main_series.append(
            SeriesSpec(
                name=grp["name"],
                x=grp["x"],
                y=grp["y"],
                color=grp["color"],
                line_style="none",
                marker_style=grp["marker_style"],
                marker_size_pt=grp["marker_size_pt"],
                meta={"alpha_pct": int(cfg.get("alpha_pct", 28 if len(grp["x"]) >= 60 else 15))},
            )
        )
        if grp["show_ellipse"] and len(grp["x"]) >= 6:
            ex, ey = _compute_confidence_ellipse(grp["x"], grp["y"], n_std=float(cfg.get("ellipse_n_std", 1.96)))
            if ex:
                main_series.append(
                    SeriesSpec(
                        name=f"{grp['name']}_ellipse",
                        x=ex,
                        y=ey,
                        color=grp["color"],
                        line_style="dashed",
                        line_width_pt=1.8,
                        marker_style="none",
                        meta={"skip_legend": True},
                    )
                )
        dx = _compute_1d_kde_curve(grp["x"], gx, bandwidth=bw_x)
        dy = _compute_1d_kde_curve(grp["y"], gy, bandwidth=bw_y)
        top_series.append(
            SeriesSpec(
                name=grp["name"],
                x=gx,
                y=dx,
                color=grp["color"],
                line_style="solid",
                line_width_pt=2.0,
                marker_style="none",
                fill_to_baseline=True,
                fill_alpha=0.24,
                meta={"skip_legend": True},
            )
        )
        right_series.append(
            SeriesSpec(
                name=grp["name"],
                x=dy,
                y=gy,
                color=grp["color"],
                line_style="solid",
                line_width_pt=2.0,
                marker_style="none",
                meta={"skip_legend": True},
            )
        )

    if bool(cfg.get("parity_line", False)):
        main_series.insert(
            0,
            SeriesSpec(
                name="y = x",
                x=[x_lim[0], x_lim[1]],
                y=[x_lim[0], x_lim[1]],
                color="#475569",
                line_style="dashed",
                line_width_pt=1.8,
                marker_style="none",
                meta={"skip_legend": bool(cfg.get("hide_parity_legend", False))},
            ),
        )

    main_rect = tuple(float(v) for v in (cfg.get("main_rect_pct") or (18.5, 30.5, 52.0, 52.5)))
    top_rect = tuple(float(v) for v in (cfg.get("top_rect_pct") or (main_rect[0], 8.5, main_rect[2], 19.5)))
    right_rect = tuple(float(v) for v in (cfg.get("right_rect_pct") or (main_rect[0] + main_rect[2] + 2.5, main_rect[1], 19.5, main_rect[3])))

    main_guides = _build_guides_from_cfg(cfg.get("guides", []), theme)
    stats_note = str(cfg.get("stats_text") or "").strip()
    if stats_note:
        main_guides.append(
            GuideSpec(
                kind="text",
                label=stats_note,
                x=x_lim[0] + 0.05 * (x_lim[1] - x_lim[0]),
                y=y_lim[1] - 0.08 * (y_lim[1] - y_lim[0]),
                color="#111111",
                meta={"font_size_pt": float(cfg.get("stats_font_pt", 13.0))},
            )
        )

    bt = float(theme.get("figure_box_linewidth", 2.2))
    panel_main = PanelSpec(
        panel_id="panel_main",
        row=1,
        col=0,
        x_axis=AxisSpec(which="x", label=str(cfg.get("x_label", "X")), unit=cfg.get("x_unit"), limits=x_lim),
        y1_axis=AxisSpec(which="y1", label=str(cfg.get("y_label", "Y")), unit=cfg.get("y_unit"), limits=y_lim),
        layers=[LayerSpec(layer_id="joint_main", mark="line_scatter", series=main_series, color_scheme=str(cfg.get("color_scheme", "okabe_ito")))],
        guides=main_guides,
        legend_style=str(cfg.get("legend_style", "corner_upper_right")),
        box_linewidth_pt=bt,
        meta={"lshape_role": "main", "explicit_rect_pct": list(main_rect), "locale": locale},
    )
    panel_top = PanelSpec(
        panel_id="panel_top",
        row=0,
        col=0,
        x_axis=AxisSpec(which="x", label="", limits=x_lim, tick_policy={"show_labels": False, "tick_in": True, "minor_ticks": False}),
        y1_axis=AxisSpec(which="y1", label=str(cfg.get("top_y_label", "")), axis_kind="intensity_arbitrary", limits=(0.0, 1.15)),
        layers=[LayerSpec(layer_id="marginal_x", mark="line_scatter", series=top_series, color_scheme=str(cfg.get("color_scheme", "okabe_ito")))],
        legend_style="none",
        box_linewidth_pt=bt,
        meta={"lshape_role": "top", "explicit_rect_pct": list(top_rect), "locale": locale},
    )
    panel_right = PanelSpec(
        panel_id="panel_right",
        row=1,
        col=1,
        x_axis=AxisSpec(which="x", label=str(cfg.get("right_x_label", "")), axis_kind="intensity_arbitrary", limits=(0.0, 1.15), tick_policy={"show_labels": False, "tick_in": False, "minor_ticks": False}),
        y1_axis=AxisSpec(which="y1", label="", limits=y_lim, tick_policy={"show_labels": False, "tick_in": True, "minor_ticks": False}),
        layers=[LayerSpec(layer_id="marginal_y", mark="line_scatter", series=right_series, color_scheme=str(cfg.get("color_scheme", "okabe_ito")))],
        legend_style="none",
        box_linewidth_pt=bt,
        meta={"lshape_role": "right", "explicit_rect_pct": list(right_rect), "locale": locale},
    )
    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    fig_meta["lshape_kind"] = "marginal_joint"
    return FigureSpec(
        title=str(cfg.get("title", "Marginal_Joint_LShape")),
        mode="marginal_joint_lshape",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        nrows=2,
        ncols=2,
        width_ratios=[2.8, 1.0],
        height_ratios=[1.0, 2.8],
        panels=[panel_main, panel_top, panel_right],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={"n_groups": len(parsed_groups), "total_points": len(all_x)},
        meta=fig_meta,
    )


def _compile_lshape_operando_triple(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile L-shaped 3-panel operando/EEM triple figure: 2D contour main + top slices + right curve."""
    import numpy as _np

    locale = str(cfg.get("locale", "en"))
    mx = cfg.get("matrix_x") if cfg.get("matrix_x") is not None else cfg.get("x_grid")
    my = cfg.get("matrix_y") if cfg.get("matrix_y") is not None else cfg.get("y_grid")
    mz = cfg.get("matrix_z") if cfg.get("matrix_z") is not None else cfg.get("z_grid")
    if mz is None:
        raise ValueError("lshape_operando_triple requires `matrix_z` 2D grid.")
    z_np = _np.asarray(mz, dtype=float)
    ny, nx = z_np.shape
    x_arr = [float(v) for v in mx] if (mx is not None and len(mx) == nx) else [float(i + 1) for i in range(nx)]
    y_arr = [float(v) for v in my] if (my is not None and len(my) == ny) else [float(i + 1) for i in range(ny)]
    x_lim = (float(cfg["x_limits"][0]), float(cfg["x_limits"][1])) if cfg.get("x_limits") is not None else (min(x_arr), max(x_arr))
    y_lim = (float(cfg["y_limits"][0]), float(cfg["y_limits"][1])) if cfg.get("y_limits") is not None else (min(y_arr), max(y_arr))

    cmap_scheme, cmap_stops, is_diverging = _resolve_2d_continuous_colormap(
        cfg, default_scheme=("diverging_blue_white_red" if bool(cfg.get("center_zero", False)) else "viridis")
    )
    mat_series = SeriesSpec(
        name=str(cfg.get("field_name", "Operando_2D")),
        matrix_x=x_arr,
        matrix_y=y_arr,
        matrix_z=[[float(v) for v in row] for row in z_np],
        color=cmap_stops[-1],
        x_unit=cfg.get("x_unit"),
        y_unit=cfg.get("y_unit"),
        z_unit=cfg.get("z_unit"),
        meta={"color_scheme": cmap_scheme, "center_zero": is_diverging},
    )
    contour_layer = LayerSpec(
        layer_id="operando_main",
        mark="contour_pseudocolor",
        series=[mat_series],
        color_scheme=cmap_scheme,
        palette_colors=cmap_stops,
        z_levels_count=int(cfg.get("z_levels_count", 32)),
        hide_contour_lines=bool(cfg.get("hide_contour_lines", True)),
        origin_template="CONTOUR",
        origin_plot_type=226,
        style_overrides={"center_zero": is_diverging},
    )

    raw_top = list(cfg.get("top_series") or [])
    if not raw_top:
        # Auto-extract initial & final horizontal slices from matrix_z
        raw_top = [
            {"name": "Initial", "x": x_arr, "y": [float(v) for v in z_np[0]], "color": "#2B6CB0"},
            {"name": "Final", "x": x_arr, "y": [float(v) for v in z_np[-1]], "color": "#D84B5C"},
        ]
    top_cols = ot.resolve_series_colors(max(1, len(raw_top)), scheme="paired_semantic")
    top_series = []
    for i, ts in enumerate(raw_top):
        tx = [float(v) for v in (ts.get("x") or x_arr)]
        ty = [float(v) for v in ts["y"]]
        top_series.append(
            SeriesSpec(
                name=str(ts.get("name") or f"Slice {i+1}"),
                x=tx,
                y=ty,
                color=ot.normalize_hex(ts.get("color") or top_cols[i % len(top_cols)]),
                line_style=str(ts.get("line_style", "solid")),
                line_width_pt=float(ts.get("line_width_pt", 2.0)),
                marker_style="none",
            )
        )

    raw_right = list(cfg.get("right_series") or [])
    if not raw_right:
        # Auto-extract row-wise mean profile along Y
        mean_y = [float(v) for v in _np.mean(z_np, axis=1)]
        raw_right = [{"name": str(cfg.get("right_x_label") or "Profile"), "x": mean_y, "y": y_arr, "color": "#111111"}]
    right_cols = ot.resolve_series_colors(max(1, len(raw_right)), scheme="paired_semantic")
    right_series = []
    for i, rs in enumerate(raw_right):
        rx = [float(v) for v in rs["x"]]
        ry = [float(v) for v in (rs.get("y") or y_arr)]
        right_series.append(
            SeriesSpec(
                name=str(rs.get("name") or f"State {i+1}"),
                x=rx,
                y=ry,
                color=ot.normalize_hex(rs.get("color") or right_cols[i % len(right_cols)]),
                line_style=str(rs.get("line_style", "solid")),
                line_width_pt=float(rs.get("line_width_pt", 2.2)),
                marker_style="none",
                meta={"skip_legend": len(raw_right) <= 1},
            )
        )

    main_rect = tuple(float(v) for v in (cfg.get("main_rect_pct") or (17.5, 30.5, 47.0, 52.5)))
    top_rect = tuple(float(v) for v in (cfg.get("top_rect_pct") or (main_rect[0], 8.5, main_rect[2], 19.5)))
    right_rect = tuple(float(v) for v in (cfg.get("right_rect_pct") or (main_rect[0] + main_rect[2] + 3.6, main_rect[1], 16.0, main_rect[3])))

    bt = float(theme.get("figure_box_linewidth", 2.2))
    z_lims_op = (float(cfg["z_limits"][0]), float(cfg["z_limits"][1])) if cfg.get("z_limits") is not None else None
    panel_main = PanelSpec(
        panel_id="panel_main",
        row=1,
        col=0,
        x_axis=AxisSpec(which="x", label=str(cfg.get("x_label", "X")), unit=cfg.get("x_unit"), limits=x_lim),
        y1_axis=AxisSpec(which="y1", label=str(cfg.get("y_label", "Y")), unit=cfg.get("y_unit"), limits=y_lim),
        z_axis=AxisSpec(which="z", label=str(cfg.get("z_label", "Intensity (a.u.)")), unit=cfg.get("z_unit"), limits=z_lims_op),
        layers=[contour_layer],
        guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
        legend_style="none",
        box_linewidth_pt=bt,
        meta={"lshape_role": "main", "explicit_rect_pct": list(main_rect), "locale": locale},
    )
    panel_top = PanelSpec(
        panel_id="panel_top",
        row=0,
        col=0,
        x_axis=AxisSpec(which="x", label="", limits=x_lim, tick_policy={"show_labels": False, "tick_in": True, "minor_ticks": False}),
        y1_axis=AxisSpec(
            which="y1",
            label=str(cfg.get("top_y_label", "Slice")),
            axis_kind=("intensity_arbitrary" if not cfg.get("top_y_label") else "quantitative"),
            limits=(tuple(float(v) for v in cfg["top_y_limits"]) if cfg.get("top_y_limits") is not None else None),
        ),
        layers=[LayerSpec(layer_id="operando_top", mark="line_scatter", series=top_series)],
        legend_style="corner_upper_right",
        box_linewidth_pt=bt,
        meta={"lshape_role": "top", "explicit_rect_pct": list(top_rect), "locale": locale},
    )
    panel_right = PanelSpec(
        panel_id="panel_right",
        row=1,
        col=1,
        x_axis=AxisSpec(
            which="x",
            label=str(cfg.get("right_x_label", "Signal")),
            limits=(tuple(float(v) for v in cfg["right_x_limits"]) if cfg.get("right_x_limits") is not None else None),
        ),
        y1_axis=AxisSpec(which="y1", label="", limits=y_lim, tick_policy={"show_labels": False, "tick_in": True, "minor_ticks": False}),
        layers=[LayerSpec(layer_id="operando_right", mark="line_scatter", series=right_series)],
        legend_style="none",
        box_linewidth_pt=bt,
        meta={"lshape_role": "right", "explicit_rect_pct": list(right_rect), "locale": locale},
    )
    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    fig_meta["lshape_kind"] = "operando_triple"
    return FigureSpec(
        title=str(cfg.get("title", "Operando_LShape_Triple")),
        mode="lshape_operando_triple",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        nrows=2,
        ncols=2,
        width_ratios=[2.8, 1.0],
        height_ratios=[1.0, 2.8],
        panels=[panel_main, panel_top, panel_right],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={"grid_shape": [int(ny), int(nx)], "n_top_slices": len(top_series)},
        meta=fig_meta,
    )


def _compile_ridge_joyplot(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile stacked ridgeline / joyplot with translucent baseline occlusion and ordered gradient fills."""
    import numpy as _np

    locale = str(cfg.get("locale", "en"))
    raw_items = list(cfg.get("curves") or cfg.get("series") or cfg.get("groups") or [])
    if not raw_items:
        raise ValueError("ridge_joyplot requires `curves` or `series` list.")

    # Auto-convert raw sample value arrays into smooth KDE profiles if `x`/`y` absent
    has_samples_only = all(isinstance(it, dict) and it.get("values") is not None and it.get("y") is None for it in raw_items)
    profiles: List[Dict[str, Any]] = []
    if has_samples_only:
        all_samp = [float(v) for it in raw_items for v in (it.get("values") or [])]
        x_lo = float(cfg["x_limits"][0]) if cfg.get("x_limits") is not None else min(all_samp) - 0.12 * max(max(all_samp) - min(all_samp), 1e-6)
        x_hi = float(cfg["x_limits"][1]) if cfg.get("x_limits") is not None else max(all_samp) + 0.12 * max(max(all_samp) - min(all_samp), 1e-6)
        x_grid = _np.linspace(x_lo, x_hi, 120).tolist()
        for it in raw_items:
            vals_it = [float(v) for v in (it.get("values") or [])]
            dens = _compute_1d_kde_curve(vals_it, x_grid)
            profiles.append({"name": str(it.get("name") or "Group"), "x": x_grid, "y": dens, "color": it.get("color")})
    else:
        for idx, it in enumerate(raw_items):
            if not isinstance(it, dict) or it.get("x") is None or it.get("y") is None:
                continue
            profiles.append({
                "name": str(it.get("name") or f"Level {idx+1}"),
                "x": [float(v) for v in it["x"]],
                "y": [float(v) for v in it["y"]],
                "color": it.get("color"),
            })
    if not profiles:
        raise ValueError("ridge_joyplot has no valid ridge profiles.")

    n_r = len(profiles)
    scheme = str(cfg.get("color_scheme") or "viridis")
    pal = ot.resolve_series_colors(n_r, scheme=scheme)
    overlap = max(0.0, min(0.75, float(cfg.get("overlap", 0.42))))
    ridge_height = 1.0 + overlap
    fill_alpha = max(0.20, min(0.95, float(cfg.get("fill_alpha", 0.80))))

    series_out: List[SeriesSpec] = []
    # Ordered bottom-to-top for labels (`y=1..n_r`), emitted back-to-front (top-down) so front ridges cleanly occlude back ones!
    cats = [p["name"] for p in profiles]
    for rev_i in range(n_r - 1, -1, -1):
        pr = profiles[rev_i]
        y_arr = _np.asarray(pr["y"], dtype=float)
        y_min = float(_np.min(y_arr))
        y_max = float(_np.max(y_arr))
        y_span = max(y_max - y_min, 1e-9)
        norm_y = ((y_arr - y_min) / y_span) * ridge_height
        base_y = float(rev_i + 1)
        shifted_y = [round(base_y + float(v), 6) for v in norm_y]
        c_hex = ot.normalize_hex(pr.get("color") or pal[rev_i % len(pal)])
        series_out.append(
            SeriesSpec(
                name=pr["name"],
                x=pr["x"],
                y=shifted_y,
                color=c_hex,
                line_style="solid",
                line_width_pt=float(cfg.get("line_width_pt", 1.8)),
                marker_style="none",
                fill_to_baseline=True,
                fill_alpha=fill_alpha,
                meta={"baseline_y": base_y, "ridge_index": rev_i, "skip_legend": True},
            )
        )

    ridge_layer = LayerSpec(
        layer_id="ridge_joyplot_layer",
        mark="ridge_joyplot",
        series=series_out,
        categories=cats,
        color_scheme=scheme,
        palette_colors=[ot.normalize_hex(s.color or "#3E86DE") for s in series_out],
    )
    x_lims = (float(cfg["x_limits"][0]), float(cfg["x_limits"][1])) if cfg.get("x_limits") is not None else None
    y_lims = (0.4, float(n_r) + ridge_height + 0.35)
    panel = PanelSpec(
        panel_id="panel_a",
        x_axis=AxisSpec(which="x", label=str(cfg.get("x_label", "X")), unit=cfg.get("x_unit"), limits=x_lims),
        y1_axis=AxisSpec(which="y1", label=str(cfg.get("y_label", "")), axis_kind="categorical", categories=cats, limits=y_lims),
        layers=[ridge_layer],
        guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
        legend_style="none",
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 2.8)),
        meta={"locale": locale, "ridge_overlap": overlap},
    )
    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    return FigureSpec(
        title=str(cfg.get("title", "Ridgeline_Distribution")),
        mode="ridge_joyplot",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={"n_ridges": n_r},
        meta=fig_meta,
    )


def _compile_bubble_4d_scatter(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile 4D bubble plot (X, Y, Size 3rd-dim, Color 4th-dim colorbar) with optional Pareto frontier."""
    locale = str(cfg.get("locale", "en"))
    raw_series = list(cfg.get("series") or [])
    s0_in = raw_series[0] if (raw_series and isinstance(raw_series[0], dict)) else cfg

    raw_x = s0_in.get("x")
    raw_y = s0_in.get("y")
    raw_sz = s0_in.get("size") if s0_in.get("size") is not None else (s0_in.get("sizes") if s0_in.get("sizes") is not None else cfg.get("size"))
    raw_c = s0_in.get("color_value") if s0_in.get("color_value") is not None else (s0_in.get("c") if s0_in.get("c") is not None else cfg.get("color_value", cfg.get("c")))
    raw_lbls = s0_in.get("labels") if s0_in.get("labels") is not None else cfg.get("labels")
    raw_lbl_offs = s0_in.get("label_offsets") if s0_in.get("label_offsets") is not None else cfg.get("label_offsets")

    if raw_x is None or raw_y is None:
        raise ValueError("bubble_4d_scatter requires `x` and `y` arrays.")
    x_vals = _as_float_list(raw_x, "x") or []
    n_pts = len(x_vals)
    y_is_cat = any(isinstance(v, str) for v in raw_y) or bool(cfg.get("categories"))
    y_cats: Optional[List[str]] = [str(v) for v in (cfg.get("categories") or raw_y)] if y_is_cat else None
    y_vals = [float(i + 1) for i in range(n_pts)] if y_is_cat else (_as_float_list(raw_y, "y") or [])
    if len(y_vals) != n_pts:
        raise ValueError(f"bubble_4d_scatter: len(x)={n_pts} != len(y)={len(y_vals)}")

    sz_vals = _as_float_list(raw_sz, "size") if raw_sz is not None else [1.0] * n_pts
    c_vals = _as_float_list(raw_c, "color_value") if raw_c is not None else [float(i) for i in range(n_pts)]
    if len(sz_vals) != n_pts or len(c_vals) != n_pts:
        raise ValueError("bubble_4d_scatter: `size` and `color_value` must match len(x).")

    cmap_scheme, cmap_stops, _ = _resolve_2d_continuous_colormap(cfg, default_scheme="viridis")
    sz_range = cfg.get("size_range_pt") or [7.0, 25.0]
    sz_lo_pt, sz_hi_pt = float(sz_range[0]), float(sz_range[1])

    bub_series = SeriesSpec(
        name=str(s0_in.get("name") or cfg.get("c_label") or "Bubbles"),
        x=x_vals,
        y=y_vals,
        color=cmap_stops[-1],
        line_style="none",
        marker_style="circle_solid",
        meta={
            "sizes": sz_vals,
            "color_values": c_vals,
            "size_range_pt": [sz_lo_pt, sz_hi_pt],
            "size_label": str(cfg.get("size_label", "Size")),
            "c_label": str(cfg.get("c_label") or cfg.get("z_label") or "Color"),
            "c_limits": cfg.get("c_limits") or cfg.get("z_limits"),
            "point_labels": [str(v) for v in raw_lbls] if raw_lbls is not None else None,
            "label_offsets": list(raw_lbl_offs) if isinstance(raw_lbl_offs, (list, tuple)) else None,
            "alpha_pct": int(cfg.get("alpha_pct", 18)),
            "color_scheme": cmap_scheme,
        },
    )
    layers: List[LayerSpec] = [
        LayerSpec(
            layer_id="bubble_4d_layer",
            mark="bubble_4d",
            series=[bub_series],
            categories=y_cats,
            color_scheme=cmap_scheme,
            palette_colors=cmap_stops,
        )
    ]

    pareto = cfg.get("pareto_frontier") if isinstance(cfg.get("pareto_frontier"), dict) else None
    if pareto and pareto.get("x") is not None and pareto.get("y") is not None:
        layers.append(
            LayerSpec(
                layer_id="pareto_frontier",
                mark="line_scatter",
                series=[
                    SeriesSpec(
                        name=str(pareto.get("name") or "Pareto frontier"),
                        x=[float(v) for v in pareto["x"]],
                        y=[float(v) for v in pareto["y"]],
                        color=ot.normalize_hex(pareto.get("color") or "#1E293B"),
                        line_style=str(pareto.get("line_style", "dashed")),
                        line_width_pt=float(pareto.get("line_width_pt", 2.0)),
                        marker_style="none",
                        meta={"skip_legend": False},
                    )
                ],
            )
        )

    x_lims = (float(cfg["x_limits"][0]), float(cfg["x_limits"][1])) if cfg.get("x_limits") is not None else None
    y_lims = (float(cfg["y_limits"][0]), float(cfg["y_limits"][1])) if cfg.get("y_limits") is not None else (
        (0.4, float(len(y_cats)) + 0.6) if y_cats else None
    )
    z_label = str(cfg.get("c_label") or cfg.get("z_label") or "")
    panel = PanelSpec(
        panel_id="panel_a",
        x_axis=AxisSpec(
            which="x",
            label=str(cfg.get("x_label", "X")),
            unit=cfg.get("x_unit"),
            scale=("log10" if cfg.get("log_x") else str(cfg.get("x_scale", "linear"))),
            limits=x_lims,
        ),
        y1_axis=AxisSpec(
            which="y1",
            label=str(cfg.get("y_label", "Y")),
            unit=cfg.get("y_unit"),
            axis_kind=("categorical" if y_is_cat else "quantitative"),
            categories=y_cats,
            scale=("log10" if cfg.get("log_y") else str(cfg.get("y_scale", "linear"))),
            limits=y_lims,
        ),
        z_axis=AxisSpec(which="z", label=z_label, unit=cfg.get("c_unit") or cfg.get("z_unit")),
        layers=layers,
        guides=_build_guides_from_cfg(cfg.get("guides", []), theme),
        legend_style=str(cfg.get("legend_style") or ("corner_upper_right" if pareto else "none")),
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 2.8)),
        meta={"locale": locale, "has_bubble_colorbar": True},
    )
    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    return FigureSpec(
        title=str(cfg.get("title", "Bubble_4D_Scatter")),
        mode="bubble_4d_scatter",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={"n_bubbles": n_pts, "has_pareto": bool(pareto)},
        meta=fig_meta,
    )


def _compile_parity_residual_plot(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile stacked 2-panel main fit/parity + bottom shared-X residual panel with +/-2 sigma band."""
    import numpy as _np

    locale = str(cfg.get("locale", "en"))
    top_series_in = list(cfg.get("series") or [])
    x_main = _as_float_list(cfg.get("x"), "x")
    y_main = _as_float_list(cfg.get("y"), "y")
    y_fit = _as_float_list(cfg.get("y_fit"), "y_fit")
    y_low = _as_float_list(cfg.get("y_low"), "y_low")
    y_high = _as_float_list(cfg.get("y_high"), "y_high")

    def _arr_matches(a: Optional[List[float]], b: Optional[List[float]]) -> bool:
        if a is None or b is None or len(a) != len(b):
            return False
        if not a:
            return True
        aa = _np.asarray(a, dtype=float)
        bb = _np.asarray(b, dtype=float)
        sp = float(_np.max(aa) - _np.min(aa))
        tol = (1e-9 * sp) if sp > 0.0 else 0.0
        return bool(float(_np.max(_np.abs(aa - bb))) <= tol)

    top_series: List[SeriesSpec] = []
    if top_series_in:
        pal_t = ot.resolve_series_colors(max(1, len(top_series_in)), scheme=str(cfg.get("color_scheme", "paired_semantic")))
        for i, s in enumerate(top_series_in):
            if not isinstance(s, dict):
                continue
            sx_cur = _as_float_list(s.get("x"), "x")
            sy_cur = _as_float_list(s.get("y"), "y")
            if sx_cur is None and x_main is not None:
                if sy_cur is not None and len(x_main) != len(sy_cur):
                    raise ValueError(
                        f"parity_residual_plot top-level 'x' length ({len(x_main)}) does not match "
                        f"series[{i}] 'y' length ({len(sy_cur)})."
                    )
                sx_cur = list(x_main)
            elif sx_cur is not None and x_main is not None and not _arr_matches(x_main, sx_cur):
                raise ValueError(
                    f"parity_residual_plot specifies conflicting top-level 'x' alongside series[{i}] 'x'; "
                    "plotted curves and residuals must share one X grid."
                )
            top_series.append(
                SeriesSpec(
                    name=str(s.get("name") or f"Series {i+1}"),
                    x=sx_cur,
                    y=sy_cur,
                    y_err=_as_float_list(s.get("y_err"), "y_err"),
                    y_low=_as_float_list(s.get("y_low"), "y_low"),
                    y_high=_as_float_list(s.get("y_high"), "y_high"),
                    color=ot.normalize_hex(s.get("color") or pal_t[i % len(pal_t)]),
                    line_style=str(s.get("line_style", "solid")),
                    line_width_pt=float(s.get("line_width_pt", 2.2)),
                    marker_style=str(s.get("marker_style", "none")),
                    marker_size_pt=float(s.get("marker_size_pt", 5.8)),
                )
            )
    elif x_main is not None and y_main is not None:
        theme_mk_pt = float((theme.get("origin_native") or {}).get("marker_size_pt", 5.8))
        top_series.append(
            SeriesSpec(
                name=str(cfg.get("obs_name", "Measured")),
                x=x_main,
                y=y_main,
                color=ot.normalize_hex(cfg.get("obs_color", "#2B6CB0")),
                line_style=("solid" if cfg.get("connect_obs", False) else "none"),
                line_width_pt=1.8,
                marker_style=str(cfg.get("marker_style", "circle_solid")),
                marker_size_pt=float(cfg.get("marker_size_pt", theme_mk_pt)),
            )
        )
        if y_fit is not None:
            top_series.append(
                SeriesSpec(
                    name=str(cfg.get("fit_name", "Model Fit")),
                    x=x_main,
                    y=y_fit,
                    y_low=y_low,
                    y_high=y_high,
                    color=ot.normalize_hex(cfg.get("fit_color", "#D84B5C")),
                    line_style="solid",
                    line_width_pt=2.2,
                    marker_style="none",
                )
            )
    else:
        raise ValueError("parity_residual_plot requires `series` or `x` and `y`.")

    # Single source of truth between plotted top_series and residual/fit metrics:
    # When `series` is provided, reject conflicting top-level `y`/`y_fit` and derive metrics strictly from plotted series.
    top_series_x_mismatch = False
    used_implicit_row_x = False
    if top_series_in:
        s0_y = list(top_series[0].y) if (top_series and top_series[0].y is not None) else None
        s1_y = list(top_series[1].y) if (len(top_series) >= 2 and top_series[1].y is not None) else None
        s0_x = list(top_series[0].x) if (top_series and top_series[0].x is not None) else None
        s1_x = list(top_series[1].x) if (len(top_series) >= 2 and top_series[1].x is not None) else None

        if y_main is not None and not _arr_matches(y_main, s0_y):
            raise ValueError(
                "parity_residual_plot specifies conflicting top-level 'y' alongside 'series'; "
                "plotted curves and fit metrics must share one source of truth."
            )
        if y_fit is not None and not _arr_matches(y_fit, s1_y):
            raise ValueError(
                "parity_residual_plot specifies conflicting top-level 'y_fit' alongside 'series'; "
                "plotted curves and fit metrics must share one source of truth."
            )
        if x_main is not None and s0_x is not None and not _arr_matches(x_main, s0_x):
            raise ValueError(
                "parity_residual_plot specifies conflicting top-level 'x' alongside 'series'; "
                "plotted curves and residuals must share one X grid."
            )
        # Materialize implicit 1-based row indices when top curves omit X (matching origin_renderer & plotter!)
        implicit_x_indices: set[int] = set()
        for idx_top, s_top in enumerate(top_series):
            if s_top.x is None and s_top.y is not None and len(s_top.y) > 0:
                s_top.x = [float(i_r + 1) for i_r in range(len(s_top.y))]
                implicit_x_indices.add(idx_top)
        used_implicit_row_x = (0 in implicit_x_indices) or (1 in implicit_x_indices)
        s0_x = list(top_series[0].x) if (top_series and top_series[0].x is not None) else None
        s1_x = list(top_series[1].x) if (len(top_series) >= 2 and top_series[1].x is not None) else None
        if len(top_series) >= 2:
            if s0_y is not None and s1_y is not None and len(s0_y) == len(s1_y):
                if s0_x is not None and s1_x is not None and _arr_matches(s0_x, s1_x):
                    x_main_eff, y_main_eff, y_fit_eff = s0_x, s0_y, s1_y
                elif s0_x is None and s1_x is None:
                    x_main_eff, y_main_eff, y_fit_eff = None, s0_y, s1_y
                else:
                    top_series_x_mismatch = True
                    x_main_eff, y_main_eff, y_fit_eff = None, None, None
            else:
                top_series_x_mismatch = True
                x_main_eff, y_main_eff, y_fit_eff = None, None, None
        else:
            x_main_eff, y_main_eff, y_fit_eff = s0_x, s0_y, None
    else:
        x_main_eff, y_main_eff, y_fit_eff = x_main, y_main, y_fit

    res_x_in = _as_float_list(cfg.get("x_residual"), "x_residual")
    res_y_in = _as_float_list(cfg.get("y_residual"), "y_residual")
    if res_y_in is None:
        if top_series_x_mismatch:
            raise ValueError(
                "parity_residual_plot cannot auto-compute residuals when top series have mismatched x-coordinates or lengths."
            )
        if y_main_eff is not None and y_fit_eff is not None and len(y_main_eff) == len(y_fit_eff):
            if res_x_in is not None and x_main_eff is not None and not _arr_matches(res_x_in, x_main_eff):
                raise ValueError(
                    "parity_residual_plot explicit 'x_residual' does not match main 'x' coordinates "
                    "when auto-computing residuals from y - y_fit."
                )
            res_y = [float(a - b) for a, b in zip(y_main_eff, y_fit_eff)]
        else:
            raise ValueError("parity_residual_plot requires `y_residual` (or both `y` and `y_fit`).")
    else:
        res_y = res_y_in
    res_x = res_x_in if res_x_in is not None else (x_main_eff if x_main_eff is not None else (list(top_series[0].x) if top_series and top_series[0].x else []))
    if res_x and len(res_x) != len(res_y):
        raise ValueError(f"parity_residual_plot x_residual length ({len(res_x)}) != y_residual length ({len(res_y)}).")

    all_xs = [float(v) for s in top_series for v in (s.x or [])] + [float(v) for v in res_x]
    if cfg.get("x_limits") is not None:
        x_lim = (float(cfg["x_limits"][0]), float(cfg["x_limits"][1]))
    elif cfg.get("x_scale") == "log10":
        pos = [v for v in all_xs if v > 0]
        x_lim = (10.0 ** math.floor(math.log10(min(pos))), 10.0 ** math.ceil(math.log10(max(pos)))) if pos else (1.0, 100.0)
    else:
        x_lo, x_hi = min(all_xs), max(all_xs)
        x_sp = max(x_hi - x_lo, 1e-6)
        x_lim = (x_lo - 0.04 * x_sp, x_hi + 0.04 * x_sp)

    res_kind = str(cfg.get("residual_kind", "scatter")).strip().lower()
    res_col = ot.normalize_hex(cfg.get("residual_color", "#3E86DE"))
    theme_res_mk = float((theme.get("origin_native") or {}).get("marker_size_pt", 5.8)) * 0.86
    res_series = SeriesSpec(
        name=str(cfg.get("residual_label", "Residual")),
        x=res_x,
        y=res_y,
        color=res_col,
        line_style=("solid" if res_kind == "line" else "none"),
        line_width_pt=1.8,
        marker_style=("circle_solid" if res_kind == "scatter" else "none"),
        marker_size_pt=float(cfg.get("residual_marker_pt", max(4.5, round(theme_res_mk, 2)))),
        fill_to_baseline=(res_kind == "line" and bool(cfg.get("residual_fill", False))),
        meta={"skip_legend": True},
    )

    res_arr = _np.asarray(res_y, dtype=float)
    sigma_r = float(_np.std(res_arr, ddof=1)) if res_arr.size > 1 else 0.0
    max_abs_r = max(float(_np.max(_np.abs(res_arr))), 2.2 * sigma_r, 1e-6)
    res_lims = (
        (float(cfg["residual_limits"][0]), float(cfg["residual_limits"][1]))
        if cfg.get("residual_limits") is not None
        else (-1.22 * max_abs_r, 1.22 * max_abs_r)
    )
    bot_guides = [GuideSpec(kind="hline", value=0.0, color="#334155", line_style="dashed", line_width_pt=1.2)]
    band_half = (1.96 * sigma_r) if (bool(cfg.get("residual_bands", True)) and sigma_r > 0.0) else None

    bt = float(theme.get("figure_box_linewidth", 2.4))
    x_sc = "log10" if cfg.get("log_x") else str(cfg.get("x_scale", "linear"))
    y_sc = "log10" if cfg.get("log_y") else str(cfg.get("y_scale", "linear"))
    y_lims_top = (float(cfg["y_limits"][0]), float(cfg["y_limits"][1])) if cfg.get("y_limits") is not None else None
    top_guides = _build_guides_from_cfg(cfg.get("guides", []), theme)
    rmse_val: Optional[float] = float(_np.sqrt(_np.mean(res_arr * res_arr))) if res_arr.size > 0 else 0.0
    mae_val: Optional[float] = float(_np.mean(_np.abs(res_arr))) if res_arr.size > 0 else 0.0
    r2_val: Optional[float] = None
    ext_res_consistent = True
    raw_mref = str(cfg.get("metrics_reference", "auto") or "auto").strip().lower()
    if raw_mref not in ("auto", "y", "y_fit", "x"):
        raise ValueError(f"parity_residual_plot metrics_reference must be 'auto', 'y', 'y_fit', or 'x', got {raw_mref!r}.")
    if raw_mref == "x" and (used_implicit_row_x or y_fit_eff is None):
        raise ValueError(
            "parity_residual_plot metrics_reference='x' requires explicit X coordinates and an identity parity curve (y_fit == x) "
            "so summary metrics stay consistent with plotted y - y_fit residuals; use 'y' or 'y_fit' for non-identity fits."
        )
    if raw_mref == "y_fit" and y_fit_eff is None:
        raise ValueError(
            "parity_residual_plot metrics_reference='y_fit' requires 'y_fit' (or a second series) to verify residuals and R^2."
        )
    x_ref_for_res = x_main_eff if x_main_eff is not None else (list(top_series[0].x) if (top_series and top_series[0].x is not None) else None)
    res_x_aligned = (res_x_in is None) or (x_ref_for_res is None) or _arr_matches(res_x_in, x_ref_for_res)
    if top_series_x_mismatch or not res_x_aligned:
        # Mismatched top-series X grids or misaligned explicit x_residual cannot yield verified fit summary metrics.
        ext_res_consistent = False
        rmse_val = None
        mae_val = None
        r2_val = None
    elif y_main_eff is not None and y_fit_eff is not None and len(y_main_eff) == len(y_fit_eff) and len(y_main_eff) >= 1:
        y_m_a = _np.asarray(y_main_eff, dtype=float)
        y_f_a = _np.asarray(y_fit_eff, dtype=float)
        x_m_a = _np.asarray(x_main_eff, dtype=float) if (x_main_eff is not None and len(x_main_eff) == len(y_main_eff)) else None
        is_identity_parity = False
        if (not used_implicit_row_x) and x_m_a is not None and x_m_a.size > 0:
            x_span_p = float(_np.max(x_m_a) - _np.min(x_m_a))
            id_tol_p = 1e-9 * x_span_p if x_span_p > 0.0 else 0.0
            is_identity_parity = bool(float(_np.max(_np.abs(y_f_a - x_m_a))) <= id_tol_p)
        if raw_mref == "x":
            if used_implicit_row_x or x_m_a is None or not is_identity_parity:
                raise ValueError(
                    "parity_residual_plot metrics_reference='x' requires explicit X coordinates and an identity parity curve (y_fit == x) "
                    "so summary metrics stay consistent with plotted y - y_fit residuals; use 'y' or 'y_fit' for non-identity fits."
                )
            y_ref_a = x_m_a
        elif raw_mref == "y_fit" or (raw_mref == "auto" and is_identity_parity):
            # Parity plot (y = Prediction, y_fit = Reference ground truth): SS_tot MUST use Reference!
            y_ref_a = y_f_a
        else:
            # Curve-fit residual plot (y = Observed ground truth, y_fit = Model prediction): SS_tot uses Observed!
            y_ref_a = y_m_a
        pair_err_a = y_m_a - y_f_a
        err_scale_p = max(
            float(_np.max(_np.abs(pair_err_a))) if pair_err_a.size else 0.0,
            float(_np.max(_np.abs(res_arr))) if res_arr.size else 0.0,
        )
        # Scale residual consistency tolerance strictly to residual magnitude (never bloated by large 1e15 offsets)
        res_cmp_tol_p = (1e-6 * err_scale_p) if err_scale_p > 0.0 else 0.0
        ext_res_consistent = (
            cfg.get("y_residual") is None
            or (
                res_arr.shape == pair_err_a.shape
                and (
                    (res_arr.size == 0)
                    or float(_np.max(_np.abs(res_arr - pair_err_a))) <= res_cmp_tol_p
                    or float(_np.max(_np.abs(res_arr + pair_err_a))) <= res_cmp_tol_p
                )
            )
        )
        if ext_res_consistent:
            if y_ref_a.size > 1:
                # Two-pass shifted variance avoids catastrophic cancellation on large-offset data (e.g. 1e15 + 0.125)
                y_ref_shifted = y_ref_a - float(_np.min(y_ref_a))
                y_ref_span = float(_np.max(y_ref_shifted))
                if y_ref_span > 0.0:
                    y_ref_centered = y_ref_shifted - float(_np.mean(y_ref_shifted))
                    ss_tot = float(_np.sum(y_ref_centered * y_ref_centered))
                    ss_res = float(_np.sum(res_arr * res_arr))
                    if ss_tot > 0.0:
                        r2_val = 1.0 - (ss_res / ss_tot)
        else:
            # External y_residual contradicts plotted y - y_fit: suppress all contradicting fit metrics (R^2, RMSE, MAE).
            rmse_val = None
            mae_val = None
            r2_val = None
    if bool(cfg.get("show_metrics", False)) and len(all_xs) >= 2 and ext_res_consistent:
        all_ys_top = [float(v) for s in top_series for v in (s.y or []) if isinstance(v, (int, float))]
        if all_ys_top:
            def _fmt_parity_scalar(v_sc: float) -> str:
                av_sc = abs(v_sc)
                if av_sc == 0.0:
                    return "0.00"
                if 0.05 <= av_sc < 1e4:
                    return f"{v_sc:.2f}"
                return f"{v_sc:.3g}"

            ylo_m = float(y_lims_top[0]) if y_lims_top is not None else min(all_ys_top)
            yhi_m = float(y_lims_top[1]) if y_lims_top is not None else max(all_ys_top)
            x_txt = float(x_lim[0]) + 0.78 * (float(x_lim[1]) - float(x_lim[0]))
            y_txt = ylo_m + 0.16 * max(yhi_m - ylo_m, 1e-6)
            m_lines: List[str] = []
            if r2_val is not None:
                m_lines.append(f"R^2 = {r2_val:.3f}")
            if rmse_val is not None:
                m_lines.append(f"RMSE = {_fmt_parity_scalar(rmse_val)}")
            if mae_val is not None:
                m_lines.append(f"MAE = {_fmt_parity_scalar(mae_val)}")
            if m_lines:
                top_guides.append(
                    GuideSpec(
                        kind="text",
                        x=x_txt,
                        y=y_txt,
                        label="\n".join(m_lines),
                        color=str(theme.get("ink_color") or "#1E293B"),
                        font_size_pt=float(theme.get("callout_font_size", 16.0)),
                    )
                )

    panel_top = PanelSpec(
        panel_id="panel_top",
        row=0,
        col=0,
        x_axis=AxisSpec(which="x", label="", scale=x_sc, limits=x_lim, tick_policy={"show_labels": False, "tick_in": True, "minor_ticks": (x_sc == "log10")}),
        y1_axis=AxisSpec(which="y1", label=str(cfg.get("y_label", "Value")), unit=cfg.get("y_unit"), scale=y_sc, limits=y_lims_top),
        layers=[LayerSpec(layer_id="main_fit", mark=("line_band" if y_low and y_high else "line_scatter"), series=top_series)],
        guides=top_guides,
        legend_style=str(cfg.get("legend_style", "corner_upper_left")),
        box_linewidth_pt=bt,
        meta={"stacked_role": "top", "explicit_rect_pct": [19.5, 8.5, 72.5, 49.0], "locale": locale},
    )
    panel_bot = PanelSpec(
        panel_id="panel_bottom",
        row=1,
        col=0,
        x_axis=AxisSpec(which="x", label=str(cfg.get("x_label", "X")), unit=cfg.get("x_unit"), scale=x_sc, limits=x_lim),
        y1_axis=AxisSpec(which="y1", label=str(cfg.get("residual_label", "Residual")), limits=res_lims),
        layers=[LayerSpec(layer_id="residual_band", mark="line_scatter", series=[res_series])],
        guides=bot_guides,
        legend_style="none",
        box_linewidth_pt=bt,
        meta={"stacked_role": "bottom", "explicit_rect_pct": [19.5, 62.5, 72.5, 22.0], "band_half": band_half, "x_lim": list(x_lim), "locale": locale},
    )
    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    return FigureSpec(
        title=str(cfg.get("title", "Parity_Residual_Plot")),
        mode="parity_residual_plot",
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        nrows=2,
        ncols=1,
        height_ratios=[2.2, 1.0],
        panels=[panel_top, panel_bot],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={
            "n_points": len(res_y),
            **({"rmse": float(f"{rmse_val:.12g}")} if rmse_val is not None else {}),
            **({"mae": float(f"{mae_val:.12g}")} if mae_val is not None else {}),
            **({"r2": float(f"{r2_val:.12g}")} if r2_val is not None else {}),
        },
        meta=fig_meta,
    )


def _compile_dumbbell_slope_plot(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]],
) -> FigureSpec:
    """Compile paired dumbbell comparison or signed horizontal lollipop ranking plot."""
    locale = str(cfg.get("locale", "en"))
    variant = str(cfg.get("variant") or cfg.get("subtype") or "dumbbell").strip().lower()
    if variant not in ("dumbbell", "lollipop"):
        variant = "dumbbell"

    cats = [str(c) for c in (cfg.get("categories") or [])]
    if not cats and isinstance(cfg.get("items"), list):
        cats = [str(it.get("label") or it.get("name") or f"Item {i+1}") for i, it in enumerate(cfg["items"]) if isinstance(it, dict)]

    if variant == "lollipop":
        raw_vals = cfg.get("values") if cfg.get("values") is not None else cfg.get("x")
        if raw_vals is None and isinstance(cfg.get("items"), list):
            raw_vals = [float(it.get("value", it.get("x", 0.0))) for it in cfg["items"] if isinstance(it, dict)]
        vals = _as_float_list(raw_vals, "values") or []
        if not vals:
            raise ValueError("dumbbell_slope_plot (lollipop) requires `values` or `items`.")
        if not cats:
            cats = [f"Feature {i+1}" for i in range(len(vals))]
        baseline = float(cfg.get("baseline", 0.0))
        pos_col = ot.normalize_hex(cfg.get("positive_color", "#D84B5C"))
        neg_col = ot.normalize_hex(cfg.get("negative_color", "#2B6CB0"))
        y_pos = [float(i + 1) for i in range(len(vals))]
        s_main = SeriesSpec(
            name=str(cfg.get("series_name", "Contribution")),
            x=vals,
            y=y_pos,
            color=pos_col,
            line_style="none",
            marker_style="circle_solid",
            marker_size_pt=float(cfg.get("marker_size_pt", 8.5)),
            show_value_labels=bool(cfg.get("show_value_labels", True)),
            label_format=str(cfg.get("value_format", "{:+.2f}")),
            meta={
                "variant": "lollipop",
                "baseline": baseline,
                "positive_color": pos_col,
                "negative_color": neg_col,
                "delta_labels": [str(cfg.get("value_format", "{:+.2f}")).format(v) for v in vals] if bool(cfg.get("show_value_labels", True)) else [],
                "skip_legend": True,
            },
        )
        series_list = [s_main]
        all_xs = list(vals) + [baseline]
        guides = _build_guides_from_cfg(cfg.get("guides", []), theme)
        guides.append(GuideSpec(kind="vline", value=baseline, color="#334155", line_style="dashed", line_width_pt=1.3))
        leg_st = "none"
    else:
        raw_series = list(cfg.get("series") or [])
        x_bef = _as_float_list(cfg.get("x_before") if cfg.get("x_before") is not None else cfg.get("before"), "x_before")
        x_aft = _as_float_list(cfg.get("x_after") if cfg.get("x_after") is not None else cfg.get("after"), "x_after")
        lbl_bef = str(cfg.get("before_label", "Before"))
        lbl_aft = str(cfg.get("after_label", "After"))
        col_bef = ot.normalize_hex(cfg.get("before_color", "#2B6CB0"))
        col_aft = ot.normalize_hex(cfg.get("after_color", "#D84B5C"))
        if (x_bef is None or x_aft is None) and len(raw_series) >= 2:
            s0, s1 = raw_series[0], raw_series[1]
            x_bef = _as_float_list(s0.get("values") or s0.get("x"), "before")
            x_aft = _as_float_list(s1.get("values") or s1.get("x"), "after")
            lbl_bef = str(s0.get("name") or lbl_bef)
            lbl_aft = str(s1.get("name") or lbl_aft)
            if s0.get("color"):
                col_bef = ot.normalize_hex(s0["color"])
            if s1.get("color"):
                col_aft = ot.normalize_hex(s1["color"])
        elif (x_bef is None or x_aft is None) and isinstance(cfg.get("items"), list):
            x_bef = [float(it["before"]) for it in cfg["items"] if isinstance(it, dict)]
            x_aft = [float(it["after"]) for it in cfg["items"] if isinstance(it, dict)]
        if not x_bef or not x_aft or len(x_bef) != len(x_aft):
            raise ValueError("dumbbell_slope_plot requires equal-length `x_before` and `x_after` (or 2 `series`).")
        if not cats:
            cats = [f"Metric {i+1}" for i in range(len(x_bef))]
        y_pos = [float(i + 1) for i in range(len(x_bef))]
        fmt_d = str(cfg.get("delta_format", "{:+.1f}"))
        show_delta = bool(cfg.get("show_delta", True))
        delta_lbls = [fmt_d.format(a - b) for b, a in zip(x_bef, x_aft)] if show_delta else []
        mk_sz = float(cfg.get("marker_size_pt", 8.5))
        series_list = [
            SeriesSpec(
                name=lbl_bef,
                x=x_bef,
                y=y_pos,
                color=col_bef,
                line_style="none",
                marker_style="circle_solid",
                marker_size_pt=mk_sz,
                meta={
                    "variant": "dumbbell",
                    "role_end": "before",
                    "x_after": x_aft,
                    "delta_labels": delta_lbls,
                },
            ),
            SeriesSpec(
                name=lbl_aft,
                x=x_aft,
                y=y_pos,
                color=col_aft,
                line_style="none",
                marker_style="circle_solid",
                marker_size_pt=mk_sz,
                meta={"variant": "dumbbell", "role_end": "after"},
            ),
        ]
        all_xs = list(x_bef) + list(x_aft)
        guides = _build_guides_from_cfg(cfg.get("guides", []), theme)
        leg_st = str(cfg.get("legend_style", "interior_top"))

    x_lo, x_hi = min(all_xs), max(all_xs)
    x_sp = max(x_hi - x_lo, 1e-6)
    has_lbls = bool(series_list[0].meta.get("delta_labels"))
    has_neg_lol = variant == "lollipop" and any(v < float(cfg.get("baseline", 0.0)) for v in all_xs)
    left_pad = 0.30 if (has_lbls and has_neg_lol) else 0.08
    right_pad = 0.28 if has_lbls else 0.10
    x_lims = (
        (float(cfg["x_limits"][0]), float(cfg["x_limits"][1]))
        if cfg.get("x_limits") is not None
        else (x_lo - left_pad * x_sp, x_hi + right_pad * x_sp)
    )
    y_lims = (0.4, float(len(cats)) + (0.95 if leg_st == "interior_top" else 0.6))
    layer = LayerSpec(
        layer_id="dumbbell_slope_layer",
        mark="dumbbell_slope",
        series=series_list,
        categories=cats,
        show_value_labels=has_lbls,
    )
    panel = PanelSpec(
        panel_id="panel_a",
        x_axis=AxisSpec(which="x", label=str(cfg.get("x_label", "Value")), unit=cfg.get("x_unit"), limits=x_lims),
        y1_axis=AxisSpec(which="y1", label=str(cfg.get("y_label", "")), axis_kind="categorical", categories=cats, limits=y_lims),
        layers=[layer],
        guides=guides,
        legend_style=leg_st,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 2.8)),
        meta={"locale": locale, "variant": variant},
    )
    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    return FigureSpec(
        title=str(cfg.get("title", "Dumbbell_Slope_Plot")),
        mode="dumbbell_slope_plot",
        subtype=variant,
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        panels=[panel],
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={"n_items": len(cats), "variant": variant},
        meta=fig_meta,
    )


_NON_ENERGY_DISPERSION_UNITS = frozenset({"THz", "GHz", "MHz", "kHz", "Hz", "mHz", "cm^-1", "cm-1", "cm⁻¹"})


def validate_monotonic_k_coords(k_vals: Sequence[float]) -> Tuple[float, float]:
    """Single source of truth for band-structure monotonic k-path validation (shared by `propose` and compiler)."""
    vals = [float(v) for v in k_vals]
    if len(vals) < 2 or not all(math.isfinite(v) for v in vals):
        raise ValueError("band_structure requires a finite numeric 'k' (or 'x') array of length >= 2.")
    k_min, k_max = float(min(vals)), float(max(vals))
    k_span = k_max - k_min
    if k_span <= 0.0:
        raise ValueError(f"band_structure 'k' span must be positive, got [{k_min}, {k_max}].")
    k_mono_tol = 1e-12 * k_span
    for idx_k in range(len(vals) - 1):
        if vals[idx_k + 1] < vals[idx_k] - k_mono_tol:
            raise ValueError(
                f"band_structure 'k' coordinates must be monotonic non-decreasing "
                f"(k[{idx_k}]={vals[idx_k]} > k[{idx_k+1}]={vals[idx_k+1]})."
            )
    return k_min, k_max


_HEADER_UNIT_RE = re.compile(
    r"^(.*?)\s*(?:\(([^()]{1,36})\)|\[([^\[\]]{1,36})\]|（([^（）]{1,36})）|【([^【】]{1,36})】|［([^［］]{1,36})］)\s*$"
)
_NON_UNIT_QUALIFIER_RE = re.compile(
    r"^(?:n\s*=\s*\d+|rep(?:licate)?\s*\d*|trial\s*\d*|run\s*\d*|control|ctrl|sample|group|ref|avg|mean|sd|se|std|err)$",
    re.IGNORECASE,
)
_ENERGY_PHYSICAL_UNITS: Tuple[str, ...] = (
    "Hartree",
    "kcal/mol",
    "kJ/mol",
    "kcal",
    "meV",
    "keV",
    "MeV",
    "GeV",
    "ueV",
    "µeV",
    "μeV",
    "eV",
    "Ry",
    "Ha",
    "uJ",
    "µJ",
    "μJ",
    "mJ",
    "kJ",
    "MJ",
    "GJ",
    "J",
)
_DISPERSION_PHYSICAL_UNITS: Tuple[str, ...] = (
    "cm^-1",
    "cm-1",
    "cm⁻¹",
    "THz",
    "GHz",
    "MHz",
    "kHz",
    "Hz",
    "mHz",
)
# General multi-char SI physical unit suffixes (case-sensitive to preserve `mV != MV`, `mA != MA`, `mHz != MHz`, etc.).
_GENERAL_SI_SUFFIX_UNITS: Tuple[str, ...] = (
    "mAh/g", "Wh/kg", "W/kg", "mA/cm^2", "mA/cm2", "mS/cm", "uS/cm", "µS/cm", "μS/cm", "S/cm", "S/m",
    "MOhm", "kOhm", "mOhm", "Ohm", "MΩ", "kΩ", "mΩ", "Ω",
    "GPa", "MPa", "kPa", "hPa", "Pa", "mbar", "atm", "Torr",
    "kV", "mV", "uV", "µV", "μV", "MV",
    "kA", "mA", "uA", "µA", "μA", "nA", "pA", "MA",
    "GW", "MW", "kW", "mW", "uW", "µW", "μW",
    "kg", "mg", "ug", "µg", "μg", "ng",
    "km", "mm", "um", "µm", "μm", "nm", "pm", "cm",
    "ms", "us", "µs", "μs", "ns", "ps", "fs",
    "mF", "uF", "µF", "μF", "nF", "pF",
    "mH", "uH", "µH", "μH", "nH",
    "mT", "uT", "µT", "μT",
    "degC", "°C",
    "mmol", "umol", "µmol", "μmol", "mol",
    "mM", "uM", "µM", "μM", "nM", "pM",
    "ppm", "ppb", "rpm", "mAh",
)
# Domain-qualified single-letter SI unit suffixes (prevents false positives on `Sample_A`, `Band_K`, `State_A`).
_DOMAIN_SINGLE_LETTER_UNIT_STEMS: Dict[str, re.Pattern[str]] = {
    "V": re.compile(r"(?:^|[\s_\-])(?:volt(?:age)?|pot(?:ential)?|bias|emf|ocv|vgs|vds|vth|vce|vbe|gate|drain|cell)(?:$|[\s_\-\d])", re.I),
    "A": re.compile(r"(?:^|[\s_\-])(?:curr(?:ent)?|amp(?:ere)?|ids|drain|leakage)(?:$|[\s_\-\d])", re.I),
    "W": re.compile(r"(?:^|[\s_\-])(?:pow(?:er)?|watt(?:age)?|output|input)(?:$|[\s_\-\d])", re.I),
    "K": re.compile(r"(?:^|[\s_\-])(?:temp(?:erature)?|kelvin)(?:$|[\s_\-\d])", re.I),
    "s": re.compile(r"(?:^|[\s_\-])(?:time|dur(?:ation)?|delay|latency|period|elapsed|age)(?:$|[\s_\-\d])", re.I),
    "m": re.compile(r"(?:^|[\s_\-])(?:len(?:gth)?|dist(?:ance)?|height|width|thick(?:ness)?|depth|rad(?:ius)?|diam(?:eter)?|pos(?:ition)?)(?:$|[\s_\-\d])", re.I),
    "g": re.compile(r"(?:^|[\s_\-])(?:mass|weight|load(?:ing)?)(?:$|[\s_\-\d])", re.I),
    "N": re.compile(r"(?:^|[\s_\-])(?:force|load|stress|thrust)(?:$|[\s_\-\d])", re.I),
    "C": re.compile(r"(?:^|[\s_\-])(?:charge|coulomb)(?:$|[\s_\-\d])", re.I),
    "F": re.compile(r"(?:^|[\s_\-])(?:cap(?:acitance)?|farad)(?:$|[\s_\-\d])", re.I),
    "H": re.compile(r"(?:^|[\s_\-])(?:induct(?:ance)?|henry)(?:$|[\s_\-\d])", re.I),
    "T": re.compile(r"(?:^|[\s_\-])(?:field|mag(?:netic)?|flux|tesla)(?:$|[\s_\-\d])", re.I),
    "L": re.compile(r"(?:^|[\s_\-])(?:vol(?:ume)?|liter|litre)(?:$|[\s_\-\d])", re.I),
}
_DOMAIN_SINGLE_LETTER_SUFFIX_RE = re.compile(
    rf"^(?P<base>.+?)[_\-\s]+(?P<unit>{'|'.join(re.escape(k) for k in _DOMAIN_SINGLE_LETTER_UNIT_STEMS)})$"
)
_ALL_PHYSICAL_SUFFIX_UNITS: Tuple[str, ...] = _ENERGY_PHYSICAL_UNITS + _DISPERSION_PHYSICAL_UNITS + _GENERAL_SI_SUFFIX_UNITS
# Multi-character lowercase aliases safe for suffix parsing (excludes single-letter `j` so `band_j` stays an index label).
_LOWERCASE_SUFFIX_UNIT_NORM: Dict[str, str] = {
    "hartree": "Hartree",
    "kcal/mol": "kcal/mol",
    "kj/mol": "kJ/mol",
    "ev": "eV",
    "mev": "meV",
    "kev": "keV",
    "gev": "GeV",
    "uev": "µeV",
    "ry": "Ry",
    "ha": "Ha",
    "thz": "THz",
    "ghz": "GHz",
    "mhz": "MHz",
    "khz": "kHz",
    "hz": "Hz",
}
_BAND_DOS_SUFFIX_ALT_EXACT = "|".join(
    re.escape(u)
    for u in sorted(
        set(_ENERGY_PHYSICAL_UNITS) | set(_DISPERSION_PHYSICAL_UNITS) | set(_LOWERCASE_SUFFIX_UNIT_NORM.keys()),
        key=len,
        reverse=True,
    )
)
_SUFFIX_UNIT_ALT_EXACT = "|".join(
    re.escape(u) for u in sorted(set(_ALL_PHYSICAL_SUFFIX_UNITS) | set(_LOWERCASE_SUFFIX_UNIT_NORM.keys()), key=len, reverse=True)
)
_PHYSICAL_UNIT_SUFFIX_RE = re.compile(
    rf"^(?P<base>.+?)[_\-\s]+(?P<unit>states/(?:{_SUFFIX_UNIT_ALT_EXACT})|(?:{_SUFFIX_UNIT_ALT_EXACT}))$"
)
# Unicode dash/minus normalization table (ensures U+2212 `−`, en/em/fullwidth dashes match ASCII `-` uniformly).
_HEADER_DASH_TRANS = str.maketrans({
    "\u2212": "-",  # MINUS SIGN (−)
    "\u2010": "-",  # HYPHEN
    "\u2011": "-",  # NON-BREAKING HYPHEN
    "\u2012": "-",  # FIGURE DASH
    "\u2013": "-",  # EN DASH (–)
    "\u2014": "-",  # EM DASH (—)
    "\uff0d": "-",  # FULLWIDTH HYPHEN-MINUS (－)
})


def normalize_header_dashes(text: str) -> str:
    """Normalize Unicode minus/dash glyphs (e.g. `E−E_F`) to ASCII `-` for consistent header parsing."""
    return str(text or "").translate(_HEADER_DASH_TRANS)


# Case-insensitive energy/dispersion label prefix + optional ef/rel qualifier, paired with the EXACT
# case-sensitive `_BAND_DOS_SUFFIX_ALT_EXACT` suffix so DOS column selection and unit parsing NEVER diverge.
_DOS_ENERGY_COL_HDR_RE = re.compile(
    rf"^(?:(?i:e(?:nergy)?\s*-\s*e[_]?f|e(?:nergy)?|freq(?:uency)?|omega|wavenumber|ν|ω)(?:[_\-\s]+(?i:ef|rel))?(?:[_\-\s]+(?:{_BAND_DOS_SUFFIX_ALT_EXACT}))?)(?:\s*[\(\[（【［][^\)\]）】］]*[\)\]）】］])*$"
)
# Broader energy-like detector used strictly to catch unrecognized/wrong-case suffixes (e.g. `Energy_KJ`) instead of silently swapping axes.
_DOS_ENERGY_LIKE_HDR_RE = re.compile(
    r"^(?:e(?:nergy)?\s*-\s*e[_]?f|e(?:nergy)?|freq(?:uency)?|omega|wavenumber|ν|ω)(?:[_\-\s]+[^\(\[（【［]+)?(?:\s*[\(\[（【［][^\)\]）】］]*[\)\]）】］])*$",
    re.I,
)
# Explicit Fermi-relative energy headers (already shifted to E - E_F; must never be shifted again by -fermi_energy).
_FERMI_REL_HDR_RE = re.compile(
    r"^(?:e(?:nergy)?\s*-\s*e[_]?f|e(?:nergy)?[_\-\s]+ef)(?:$|[_\-\s\(\[（【［])",
    re.I,
)
# Common DOS intensity headers that must never be silently adopted as the energy coordinate via column-0 fallback.
_DOS_VAL_COL_HDR_RE = re.compile(
    r"^(?:total|t?dos|p?dos|l?dos|dos[_\-\s].+|total[_\-\s].+|spin[_\-\s]?(?:up|dn|down).*|[spdf](?:[_\-\s]?(?:orb|orbital|states?|dos))?)(?:\s*[\(\[（【［][^\)\]）】］]*[\)\]）】］])*$",
    re.I,
)


def canonicalize_unit_key(raw_unit: Optional[str]) -> str:
    """Single source of truth for unit canonicalization while strictly preserving SI prefix case (`meV` != `MeV`)."""
    if not raw_unit:
        return ""
    u = normalize_header_dashes(str(raw_unit).strip())
    u = u.replace("·", " ").replace("⋅", " ").replace("µ", "u").replace("μ", "u")
    u = u.replace("⁻¹", "^-1").replace("⁻²", "^-2").replace("²", "^2").replace("³", "^3")
    u = re.sub(r"\bcm-1\b", "cm^-1", u)
    u = re.sub(r"\s+([A-Za-z0-9_]+)\s*\^\s*-1\b", r"/\1", u)
    u = re.sub(r"\s+([A-Za-z0-9_]+)-1\b", r"/\1", u)
    u = re.sub(r"\s*/\s*", "/", u)
    u = re.sub(r"\s+", " ", u).strip()
    if u.lower() in ("a.u.", "au", "arb. unit", "arb. units", "percent", "pct", "wt%", "at%", "vol%"):
        return u.lower()
    return u


def _match_physical_unit_suffix(text: str) -> Optional[Tuple[str, str, str]]:
    norm_t = normalize_header_dashes(text)
    ms = _PHYSICAL_UNIT_SUFFIX_RE.match(norm_t)
    if ms:
        base_s = (ms.group("base") or "").strip()
        u_raw = (ms.group("unit") or "").strip()
        if base_s and u_raw:
            if u_raw.startswith("states/"):
                den = u_raw[7:]
                u_norm = f"states/{_LOWERCASE_SUFFIX_UNIT_NORM.get(den, den)}"
            else:
                u_norm = _LOWERCASE_SUFFIX_UNIT_NORM.get(u_raw, u_raw)
            return base_s, u_norm, canonicalize_unit_key(u_norm)
    md = _DOMAIN_SINGLE_LETTER_SUFFIX_RE.match(norm_t)
    if md:
        base_d = (md.group("base") or "").strip()
        u_d = (md.group("unit") or "").strip()
        pat_d = _DOMAIN_SINGLE_LETTER_UNIT_STEMS.get(u_d)
        if base_d and u_d and pat_d is not None and pat_d.search(base_d):
            return base_d, u_d, canonicalize_unit_key(u_d)
    return None


def strip_trailing_qualifier_brackets(text: str) -> str:
    """Strip trailing non-unit qualifier brackets (`(mean)`, `(rep1)`, `(n=3)`) for canonical key matching."""
    stem = str(text or "").strip()
    for _ in range(4):
        mq = _HEADER_UNIT_RE.match(stem)
        if not mq:
            break
        base_q = (mq.group(1) or "").strip()
        qual_cand = next((g for g in mq.groups()[1:] if g is not None), "").strip()
        if not (base_q and qual_cand and _NON_UNIT_QUALIFIER_RE.fullmatch(qual_cand)):
            break
        stem = base_q
    return stem


def parse_header_label_unit(col_name: str, *, allow_physical_suffix: bool = False) -> Tuple[str, Optional[str], str]:
    """Unified label/header unit parser covering ASCII/fullwidth brackets (`() [] （） 【】 ［］`),
    trailing non-unit qualifiers (`(mean)`, `(rep1)` — preserved on the returned label), Unicode minus signs,
    and optional physical suffixes (`E_meV`)."""
    raw = str(col_name or "").strip()
    stem = raw
    preserved_quals: List[str] = []
    # Strip trailing non-unit qualifier brackets (e.g. `(mean)`, `(rep1)`, `(n=3)`) while retaining them for legends.
    for _ in range(4):
        mq = _HEADER_UNIT_RE.match(stem)
        if not mq:
            break
        base_q = (mq.group(1) or "").strip()
        qual_cand = next((g for g in mq.groups()[1:] if g is not None), "").strip()
        if not (base_q and qual_cand and _NON_UNIT_QUALIFIER_RE.fullmatch(qual_cand)):
            break
        bracket_txt = stem[len(base_q) :].strip()
        preserved_quals.insert(0, bracket_txt)
        stem = base_q

    def _reattach(lbl_core: str) -> str:
        return f"{lbl_core} {' '.join(preserved_quals)}".strip() if preserved_quals else lbl_core

    m = _HEADER_UNIT_RE.match(stem)
    if m:
        base = (m.group(1) or "").strip()
        unit_cand = next((g for g in m.groups()[1:] if g is not None), "").strip()
        if base and unit_cand and not _NON_UNIT_QUALIFIER_RE.fullmatch(unit_cand):
            uk_brk = canonicalize_unit_key(unit_cand)
            if allow_physical_suffix:
                suf_chk = _match_physical_unit_suffix(base)
                if suf_chk is not None and suf_chk[2] and suf_chk[2] != uk_brk:
                    raise ValueError(
                        f"Column header {raw!r} declares conflicting physical units ({suf_chk[1]!r} vs {unit_cand!r})."
                    )
            return _reattach(base), unit_cand, uk_brk
    if allow_physical_suffix:
        suf = _match_physical_unit_suffix(stem)
        if suf is not None:
            return _reattach(suf[0]), suf[1], suf[2]
    return raw, None, ""


_ERR_STANDALONE_RE = re.compile(
    r"^(?:sd|se|sem|std|stdev|err|error|errbar|ci|ci95|uncertainty|±|\+/-|误差|标准差|标准误)$",
    re.IGNORECASE,
)
_ERR_SUFFIX_RE = re.compile(
    r"^(?P<base>.+?)(?:(?:[\s_\-\.]+(?P<kind_sep>sd|se|sem|std|stdev|err|error|errbar|ci95|uncertainty|\+/-|误差|标准差|标准误))|(?:\s*(?P<kind_sym>±|误差|标准差|标准误)))$",
    re.IGNORECASE,
)
_ERR_PREFIX_RE = re.compile(
    r"^(?P<kind>sd|se|sem|std|stdev|err|error|±|\+/-|误差|标准差|标准误)[\s_\-\.]+(?P<base>.+)$",
    re.IGNORECASE,
)
_ERR_WRAP_RE = re.compile(
    r"^(?P<kind>sd|se|sem|std|stdev|err|error|误差|标准差|标准误)\s*[\(（](?P<base>[^\)）]+)[\)）]$",
    re.IGNORECASE,
)


def parse_error_col_stem_and_unit(col_name: str) -> Tuple[bool, Optional[str], str, str, bool]:
    """Single source of truth returning `(is_error_col, clean_base_stem, err_kind, effective_unit_key, unit_conflict)`.
    Extracts units placed EITHER after (`Energy_SD (eV)`, `Energy_SD_meV`) OR before (`Energy_eV_SD`) the error token."""
    try:
        base_no_unit, _, outer_uk = parse_header_label_unit(str(col_name), allow_physical_suffix=True)
    except ValueError:
        return True, None, "SD", "", True
    cand = strip_trailing_qualifier_brackets(base_no_unit).strip()
    if not cand:
        return False, None, "", outer_uk, False
    raw_stem: Optional[str] = None
    kind = ""
    if _ERR_STANDALONE_RE.fullmatch(cand):
        return True, None, cand.upper(), outer_uk, False
    m_wrap = _ERR_WRAP_RE.match(cand)
    if m_wrap:
        raw_stem, kind = m_wrap.group("base").strip(), m_wrap.group("kind").upper()
    else:
        m_suf = _ERR_SUFFIX_RE.match(cand)
        if m_suf:
            kind_tok = (m_suf.group("kind_sep") or m_suf.group("kind_sym") or "SD").strip()
            raw_stem, kind = m_suf.group("base").strip(), kind_tok.upper()
        else:
            m_pre = _ERR_PREFIX_RE.match(cand)
            if m_pre:
                raw_stem, kind = m_pre.group("base").strip(), m_pre.group("kind").upper()
            else:
                return False, None, "", outer_uk, False
    if raw_stem:
        try:
            stem_clean, _, inner_uk = parse_header_label_unit(raw_stem, allow_physical_suffix=True)
        except ValueError:
            return True, raw_stem, kind, "", True
        if outer_uk and inner_uk and outer_uk != inner_uk:
            return True, stem_clean, kind, "", True
        return True, strip_trailing_qualifier_brackets(stem_clean), kind, (outer_uk or inner_uk), False
    return True, raw_stem, kind, outer_uk, False


def error_col_unit_compatible(err_col_name: str, val_col_name: str) -> bool:
    """Reject error-bar pairing when physical units conflict or error column has an explicit unit absent on the value column."""
    _, _, _, e_uk, e_conflict = parse_error_col_stem_and_unit(str(err_col_name))
    if e_conflict:
        return False
    try:
        _, _, v_uk = parse_header_label_unit(str(val_col_name), allow_physical_suffix=True)
    except ValueError:
        return False
    if e_uk and v_uk:
        return e_uk == v_uk
    if e_uk and not v_uk:
        return False
    return True


_NON_ENERGY_DISPERSION_UNIT_KEYS: FrozenSet[str] = frozenset(
    canonicalize_unit_key(u) for u in _DISPERSION_PHYSICAL_UNITS
)
_ENERGY_PHYSICAL_UNIT_KEYS: FrozenSet[str] = frozenset(canonicalize_unit_key(u) for u in _ENERGY_PHYSICAL_UNITS)


def _compile_band_structure(
    cfg: Dict[str, Any],
    theme: Dict[str, Any],
    loaded_tables: Dict[str, Any],
) -> FigureSpec:
    """
    Compile electronic/phonon band structure (optional spin-polarized groups, discontinuous X|U
    path breaks, explicit VBM/CBM bandgap highlight, and optional coupled right-hand DOS/PDOS panel)
    into a native 1-panel or 1x2 shared-Y FigureSpec.
    """
    _ = loaded_tables
    locale = str(cfg.get("locale") or "en")
    palette = list(theme.get("series_palette") or ot.DEFAULT_PALETTE)

    def _norm_band_unit_key(u_txt: str) -> str:
        return canonicalize_unit_key(u_txt)

    # 0. Reject multiple simultaneous band containers & inspect inline band names for physical units
    _has_bg = isinstance(cfg.get("band_groups"), list) and len(cfg["band_groups"]) > 0
    _has_bd = cfg.get("bands") is not None
    _has_sr = isinstance(cfg.get("series"), list) and len(cfg["series"]) > 0
    if sum(1 for _fl in (_has_bg, _has_bd, _has_sr) if _fl) > 1:
        raise ValueError(
            "band_structure cannot specify multiple band containers simultaneously; "
            "choose exactly one of 'band_groups', 'bands', or 'series'."
        )

    _inline_band_names: List[str] = []
    if _has_bg:
        for _g_it_u in cfg["band_groups"]:
            if isinstance(_g_it_u, dict):
                _gb_u = _g_it_u.get("bands")
                if isinstance(_gb_u, dict):
                    _inline_band_names.extend(str(k_n) for k_n in _gb_u.keys())
                elif isinstance(_gb_u, list):
                    for _bi_u, _be_u in enumerate(_gb_u):
                        _inline_band_names.append(str(_be_u.get("name") or f"b_{_bi_u}") if isinstance(_be_u, dict) else f"b_{_bi_u}")
    elif _has_bd:
        _bd_u = cfg["bands"]
        if isinstance(_bd_u, dict):
            _inline_band_names.extend(str(k_n) for k_n in _bd_u.keys())
        elif isinstance(_bd_u, list):
            for _bi_u, _be_u in enumerate(_bd_u):
                _inline_band_names.append(str(_be_u.get("name") or f"b_{_bi_u}") if isinstance(_be_u, dict) else f"b_{_bi_u}")
    elif _has_sr:
        for _bi_u, _be_u in enumerate(cfg["series"]):
            _inline_band_names.append(str(_be_u.get("name") or f"s_{_bi_u}") if isinstance(_be_u, dict) else f"s_{_bi_u}")

    _band_inferred_unit: Optional[str] = None
    _band_inferred_uk = ""
    if _inline_band_names:
        _parsed_ib = [parse_header_label_unit(nm, allow_physical_suffix=True) for nm in _inline_band_names]
        _raw_ib_u = [p[1] for p in _parsed_ib if p[1]]
        _keys_ib = [p[2] for p in _parsed_ib]
        _nonempty_ib = {uk for uk in _keys_ib if uk}
        if len(_nonempty_ib) >= 2 or (bool(_nonempty_ib) and ("" in _keys_ib)):
            raise ValueError(
                f"band_structure band names have mixed or incompatible physical units: {_inline_band_names}."
            )
        if len(_raw_ib_u) == len(_inline_band_names) and len(_nonempty_ib) == 1:
            _band_inferred_unit = _raw_ib_u[0]
            _band_inferred_uk = next(iter(_nonempty_ib))

    # 1. Resolve physical unit BEFORE energy_reference so phonon/dispersion units (THz, cm^-1) never default to E - E_F
    raw_energy_unit = cfg.get("energy_unit")
    raw_y_unit = cfg.get("y_unit")
    raw_ref_in = cfg.get("energy_reference")
    raw_y_lbl = cfg.get("y_label")
    y_lbl_stripped = str(raw_y_lbl).strip() if (raw_y_lbl is not None and str(raw_y_lbl).strip()) else ""
    _, _lbl_u_raw, _lbl_uk_raw = parse_header_label_unit(y_lbl_stripped, allow_physical_suffix=True) if y_lbl_stripped else ("", None, "")
    _lbl_u_tok = str(_lbl_u_raw or "").strip()
    eu_explicit = str(raw_energy_unit).strip() if (raw_energy_unit is not None and str(raw_energy_unit).strip()) else ""
    y_unit_explicit = str(raw_y_unit).strip() if (raw_y_unit is not None and str(raw_y_unit).strip()) else ""
    if eu_explicit and y_unit_explicit and _norm_band_unit_key(eu_explicit) != _norm_band_unit_key(y_unit_explicit):
        raise ValueError(
            f"band_structure conflicting y_unit ({y_unit_explicit!r}) and energy_unit ({eu_explicit!r}); units must match exactly."
        )
    if _band_inferred_unit:
        if eu_explicit and _norm_band_unit_key(eu_explicit) != _band_inferred_uk:
            raise ValueError(
                f"band_structure config energy_unit ({eu_explicit!r}) conflicts with band unit ({_band_inferred_unit!r})."
            )
        if y_unit_explicit and _norm_band_unit_key(y_unit_explicit) != _band_inferred_uk:
            raise ValueError(
                f"band_structure config y_unit ({y_unit_explicit!r}) conflicts with band unit ({_band_inferred_unit!r})."
            )
        if _lbl_uk_raw and _lbl_uk_raw != _band_inferred_uk:
            raise ValueError(
                f"band_structure y_label {y_lbl_stripped!r} embeds unit {_lbl_u_tok!r} "
                f"which conflicts with band unit ({_band_inferred_unit!r})."
            )
        if raw_energy_unit is not None and not eu_explicit:
            raise ValueError(
                f"band_structure blank energy_unit ('') conflicts with band unit ({_band_inferred_unit!r})."
            )
    if eu_explicit:
        energy_unit = eu_explicit
    elif y_unit_explicit:
        energy_unit = y_unit_explicit
    elif _band_inferred_unit:
        energy_unit = _band_inferred_unit
    elif raw_energy_unit is not None:
        energy_unit = ""
    elif raw_ref_in is not None and str(raw_ref_in).strip().lower() == "as_provided":
        # Preserve unitless data when energy_reference='as_provided' without explicit unit (do not fabricate 'eV');
        # if y_label embeds an explicit unit (ASCII/fullwidth brackets or suffix), adopt it so bandgap_ev stays dimensionally sound.
        energy_unit = _lbl_u_tok if _lbl_u_tok else ""
    else:
        energy_unit = "eV"
    energy_unit_key = canonicalize_unit_key(energy_unit)
    is_non_energy_disp = energy_unit_key in _NON_ENERGY_DISPERSION_UNIT_KEYS

    # Strict energy reference & Fermi-shift contract (zero silent double-subtraction)
    if raw_ref_in is None:
        raw_ref = "as_provided" if is_non_energy_disp else "fermi_relative"
    else:
        raw_ref = str(raw_ref_in).strip().lower()
    if raw_ref not in ("fermi_relative", "absolute", "as_provided"):
        raise ValueError(
            f"band_structure energy_reference must be 'fermi_relative', 'absolute', or 'as_provided', got {raw_ref!r}."
        )
    if is_non_energy_disp and raw_ref in ("fermi_relative", "absolute"):
        raise ValueError(
            f"band_structure non-energy dispersion unit {energy_unit!r} cannot use energy_reference={raw_ref!r}; use 'as_provided'."
        )
    raw_ef = cfg.get("fermi_energy")
    fermi_shift = 0.0
    if raw_ref == "absolute":
        if raw_ef is None or isinstance(raw_ef, bool):
            raise ValueError("band_structure with energy_reference='absolute' requires numeric 'fermi_energy'.")
        fermi_shift = float(raw_ef)
        if not math.isfinite(fermi_shift):
            raise ValueError(f"band_structure fermi_energy must be finite, got {raw_ef!r}.")
        # Never double-shift primary bands whose y_label or inline band/series names (dict OR list[dict]) already declare Fermi-relative energy!
        _fermi_rel_chk_names: List[str] = list(_inline_band_names)
        if y_lbl_stripped:
            _fermi_rel_chk_names.append(y_lbl_stripped)
        for _chk_nm in _fermi_rel_chk_names:
            if _FERMI_REL_HDR_RE.match(normalize_header_dashes(str(_chk_nm).strip())):
                raise ValueError(
                    f"Ambiguous band energy reference: primary band header/label {_chk_nm!r} is explicitly Fermi-relative "
                    f"and cannot be combined with energy_reference='absolute' (would double-shift by -fermi_energy={raw_ef!r})."
                )
    elif raw_ref == "fermi_relative":
        if raw_ef is not None and not isinstance(raw_ef, bool):
            ef_chk = float(raw_ef)
            if not math.isfinite(ef_chk) or abs(ef_chk) > 1e-12:
                raise ValueError(
                    f"Ambiguous energy reference: energy_reference='fermi_relative' cannot be combined with "
                    f"non-zero fermi_energy={raw_ef!r}. Use energy_reference='absolute' to subtract E_F once, or omit fermi_energy."
                )

    if y_lbl_stripped:
        y_label_str = y_lbl_stripped
        # Reject conflicting embedded unit inside y_label (ASCII/fullwidth brackets or physical suffix)
        _lbl_has_unit = bool(_lbl_u_tok)
        if _lbl_u_tok and energy_unit:
            if _norm_band_unit_key(_lbl_u_tok) != _norm_band_unit_key(energy_unit):
                raise ValueError(
                    f"band_structure y_label {y_label_str!r} embeds unit {_lbl_u_tok!r} "
                    f"which conflicts with energy_unit ({energy_unit!r})."
                )
        y_unit_str = (y_unit_explicit or (None if _lbl_has_unit else (energy_unit or None)))
    else:
        if raw_ref in ("fermi_relative", "absolute"):
            y_label_str = "E - E_F"
        elif energy_unit_key in ("THz", "GHz", "MHz", "kHz", "Hz", "mHz"):
            y_label_str = "Frequency"
        elif energy_unit_key == "cm^-1":
            y_label_str = "Wavenumber"
        elif (not energy_unit_key) or (energy_unit_key in _ENERGY_PHYSICAL_UNIT_KEYS):
            y_label_str = "Energy"
        else:
            y_label_str = "Value"
        y_unit_str = energy_unit or None

    # 2. Extract shared k-path coordinates & band groups
    if cfg.get("k") is not None and cfg.get("x") is not None:
        k_chk_a = [float(v) for v in cfg["k"]]
        x_chk_a = [float(v) for v in cfg["x"]]
        k_lo_chk, k_hi_chk = validate_monotonic_k_coords(k_chk_a)
        k_tol_chk = 1e-9 * abs(k_hi_chk - k_lo_chk)
        if len(k_chk_a) != len(x_chk_a) or any((not math.isfinite(b)) or abs(a - b) > k_tol_chk for a, b in zip(k_chk_a, x_chk_a)):
            raise ValueError("band_structure specifies conflicting inline 'k' and 'x' coordinates.")
    raw_k = cfg.get("k") if cfg.get("k") is not None else cfg.get("x")
    k_vals: List[float] = []
    if raw_k is not None:
        k_vals = [float(v) for v in raw_k]
    elif isinstance(cfg.get("series"), list) and cfg["series"] and isinstance(cfg["series"][0], dict):
        s0_k_src = cfg["series"][0].get("x") if cfg["series"][0].get("x") is not None else cfg["series"][0].get("k")
        if s0_k_src is not None:
            k_vals = [float(v) for v in s0_k_src]
    k_min, k_max = validate_monotonic_k_coords(k_vals)

    k_span_s = abs(k_max - k_min)
    k_cmp_tol_s = (1e-9 * k_span_s) if k_span_s > 0.0 else 0.0

    def _normalize_band_matrix(raw_bands: Any, grp_label: str) -> List[Tuple[str, List[float]]]:
        out_b: List[Tuple[str, List[float]]] = []
        if isinstance(raw_bands, dict):
            for b_name, b_vals in raw_bands.items():
                arr = [float(v) - fermi_shift for v in b_vals]
                if len(arr) != len(k_vals):
                    raise ValueError(
                        f"band_structure band '{b_name}' in '{grp_label}' length ({len(arr)}) != len(k) ({len(k_vals)})."
                    )
                if not all(math.isfinite(v) for v in arr):
                    raise ValueError(f"band_structure band '{b_name}' in '{grp_label}' contains non-finite values.")
                out_b.append((str(b_name), arr))
        elif isinstance(raw_bands, list) and raw_bands:
            if isinstance(raw_bands[0], dict):
                for b_i, b_it in enumerate(raw_bands):
                    if not isinstance(b_it, dict):
                        raise TypeError(f"band_structure band[{b_i}] in '{grp_label}' must be a dict.")
                    for bx_lbl, bx_raw in (("x", b_it.get("x")), ("k", b_it.get("k"))):
                        if bx_raw is not None:
                            bx_chk = [float(v) for v in bx_raw]
                            if len(bx_chk) != len(k_vals) or any(
                                (not math.isfinite(a)) or abs(a - b) > k_cmp_tol_s for a, b in zip(bx_chk, k_vals)
                            ):
                                raise ValueError(
                                    f"band_structure band[{b_i}] in '{grp_label}' {bx_lbl}-coordinates do not match shared k-path; "
                                    "all bands must share identical finite k-coordinates."
                                )
                    arr = [float(v) - fermi_shift for v in (b_it.get("y") or b_it.get("energies") or [])]
                    if len(arr) != len(k_vals):
                        raise ValueError(
                            f"band_structure band[{b_i}] in '{grp_label}' length ({len(arr)}) != len(k) ({len(k_vals)})."
                        )
                    if not all(math.isfinite(v) for v in arr):
                        raise ValueError(f"band_structure band[{b_i}] in '{grp_label}' contains non-finite values.")
                    out_b.append((str(b_it.get("name") or f"{grp_label}_{b_i+1}"), arr))
            else:
                for b_i, b_seq in enumerate(raw_bands):
                    arr = [float(v) - fermi_shift for v in b_seq]
                    if len(arr) != len(k_vals):
                        raise ValueError(
                            f"band_structure band[{b_i}] in '{grp_label}' length ({len(arr)}) != len(k) ({len(k_vals)})."
                        )
                    if not all(math.isfinite(v) for v in arr):
                        raise ValueError(f"band_structure band[{b_i}] in '{grp_label}' contains non-finite values.")
                    out_b.append((f"{grp_label}_{b_i+1}", arr))
        return out_b

    raw_groups = cfg.get("band_groups")
    norm_groups: List[Dict[str, Any]] = []
    if isinstance(raw_groups, list) and raw_groups:
        default_group_styles = [
            ("#1D4ED8", "solid", 1.30),
            ("#DC2626", "dashed", 1.15),
            ("#0F766E", "solid", 1.20),
            ("#7C3AED", "dotted", 1.15),
        ]
        for g_i, g_it in enumerate(raw_groups):
            if not isinstance(g_it, dict):
                raise TypeError(f"band_structure band_groups[{g_i}] must be a dict.")
            g_name = str(g_it.get("name") or f"Group {g_i + 1}").strip()
            g_bands = _normalize_band_matrix(g_it.get("bands"), g_name)
            if not g_bands:
                raise ValueError(f"band_structure band_groups[{g_i}] ('{g_name}') has no band curves.")
            def_c, def_ls, def_lw = (
                default_group_styles[g_i]
                if g_i < len(default_group_styles)
                else (palette[g_i % len(palette)], "solid", 1.20)
            )
            norm_groups.append(
                {
                    "name": g_name,
                    "bands": g_bands,
                    "color": ot.normalize_hex(str(g_it.get("color") or def_c)),
                    "line_style": str(g_it.get("line_style") or def_ls),
                    "line_width_pt": float(g_it.get("line_width_pt") or cfg.get("line_width_pt") or def_lw),
                }
            )
    elif cfg.get("bands") is not None:
        g_name = str(cfg.get("band_group_name") or "Bands").strip()
        g_bands = _normalize_band_matrix(cfg.get("bands"), g_name)
        if not g_bands:
            raise ValueError("band_structure 'bands' must contain at least one band curve.")
        norm_groups.append(
            {
                "name": g_name,
                "bands": g_bands,
                "color": ot.normalize_hex(str(cfg.get("color") or "#1D4ED8")),
                "line_style": str(cfg.get("line_style") or "solid"),
                "line_width_pt": float(cfg.get("line_width_pt") or 1.25),
            }
        )
    elif isinstance(cfg.get("series"), list) and cfg["series"]:
        g_bands = _normalize_band_matrix(cfg["series"], "Bands")
        if not g_bands:
            raise ValueError("band_structure 'series' must contain at least one band curve.")
        norm_groups.append(
            {
                "name": str(cfg.get("band_group_name") or "Bands"),
                "bands": g_bands,
                "color": ot.normalize_hex(str(cfg.get("color") or "#1D4ED8")),
                "line_style": str(cfg.get("line_style") or "solid"),
                "line_width_pt": float(cfg.get("line_width_pt") or 1.25),
            }
        )
    else:
        raise ValueError("band_structure requires 'bands', 'band_groups', or 'input_file'.")

    # 3. K-path high-symmetry ticks & discontinuous path breaks (e.g. X|U)
    kp_cfg = cfg.get("k_path") if isinstance(cfg.get("k_path"), dict) else {}
    raw_tpos = kp_cfg.get("tick_positions", cfg.get("tick_positions"))
    raw_tlbl = kp_cfg.get("tick_labels", cfg.get("tick_labels"))
    tick_positions: Optional[List[float]] = [float(v) for v in raw_tpos] if raw_tpos is not None else None
    tick_labels: Optional[List[str]] = [str(v) for v in raw_tlbl] if raw_tlbl is not None else None
    raw_breaks = kp_cfg.get("break_before_rows", cfg.get("break_before_rows"))
    break_rows: Optional[List[int]] = None
    if raw_breaks is not None:
        if not isinstance(raw_breaks, (list, tuple)):
            raise ValueError("band_structure k_path.break_before_rows must be a list of integer row indices.")
        parsed_breaks: List[int] = []
        for raw_br in raw_breaks:
            if isinstance(raw_br, bool) or not isinstance(raw_br, numbers.Integral):
                raise ValueError(
                    f"band_structure k_path.break_before_rows requires integer indices (no bool/float), got {raw_br!r}."
                )
            br = int(raw_br)
            if br <= 0 or br >= len(k_vals):
                raise ValueError(
                    f"band_structure k_path.break_before_rows entry {br} out of valid range (0, {len(k_vals)})."
                )
            parsed_breaks.append(br)
        break_rows = sorted(set(parsed_breaks))

    raw_x_lim = cfg.get("x_limits")
    if raw_x_lim is not None and len(raw_x_lim) == 2:
        x_limits = (float(raw_x_lim[0]), float(raw_x_lim[1]))
    else:
        x_limits = (k_min, k_max)

    # Energy Y limits (no fixed-decimal rounding so sub-meV / µeV scales never collapse)
    all_e_vals = [ev for g in norm_groups for _bn, b_arr in g["bands"] for ev in b_arr]
    raw_y_lim = cfg.get("y_limits") if cfg.get("y_limits") is not None else cfg.get("energy_limits")
    if raw_y_lim is not None and len(raw_y_lim) == 2:
        y_limits = (float(raw_y_lim[0]), float(raw_y_lim[1]))
    else:
        e_lo, e_hi = min(all_e_vals), max(all_e_vals)
        e_span = (e_hi - e_lo) if e_hi > e_lo else max(0.5, 0.1 * max(abs(e_lo), abs(e_hi)))
        y_limits = (float(e_lo - 0.05 * e_span), float(e_hi + 0.05 * e_span))

    # 4. Build band SeriesSpecs (single group -> no legend; multi-group -> 1 legend entry per group)
    multi_group = len(norm_groups) >= 2
    band_series: List[SeriesSpec] = []
    for g in norm_groups:
        for b_i, (b_nm, b_arr) in enumerate(g["bands"]):
            show_in_leg = multi_group and (b_i == 0)
            s_name = g["name"] if show_in_leg else b_nm
            band_series.append(
                SeriesSpec(
                    name=s_name,
                    x=list(k_vals),
                    y=b_arr,
                    color=g["color"],
                    line_style=g["line_style"],
                    line_width_pt=g["line_width_pt"],
                    marker_style="none",
                    break_before_rows=break_rows,
                    meta={
                        "skip_legend": not show_in_leg,
                        "x_col_name": "k_path",
                        "band_group": g["name"],
                        "_keep_source_color": True,
                    },
                )
            )

    band_layers: List[LayerSpec] = [
        LayerSpec(
            layer_id="band_layer",
            mark="line_scatter",
            series=band_series,
        )
    ]

    # 5. Fermi level guide & optional explicit VBM/CBM bandgap highlight
    band_guides: List[GuideSpec] = []
    band_point_callouts: List[Dict[str, Any]] = []
    fermi_default = raw_ref in ("fermi_relative", "absolute")
    show_fermi = bool(cfg.get("fermi_line", fermi_default))
    if show_fermi and min(y_limits) <= 0.0 <= max(y_limits):
        band_guides.append(
            GuideSpec(
                kind="hline",
                axis="y1",
                value=0.0,
                color=ot.normalize_hex(str(cfg.get("fermi_line_color") or "#475569")),
                line_style=str(cfg.get("fermi_line_style") or "dashed"),
                line_width_pt=float(cfg.get("fermi_line_width_pt") or 1.0),
                label=str(cfg.get("fermi_label") or ""),
                font_size_pt=14.0,
            )
        )

    gap_summary: Dict[str, Any] = {}
    gap_cfg = cfg.get("gap")
    if isinstance(gap_cfg, dict):
        gap_mode = str(gap_cfg.get("mode", "off")).strip().lower()
        if gap_mode not in ("off", "none", "explicit"):
            raise ValueError(
                f"band_structure gap.mode must be 'off' or 'explicit' (never unverified auto-guessing), got {gap_mode!r}."
            )
        if gap_mode == "explicit":
            def _strict_gap_int(raw_v: Any, field_lbl: str) -> int:
                if isinstance(raw_v, bool) or not isinstance(raw_v, numbers.Integral):
                    raise ValueError(f"band_structure {field_lbl} must be an integer (no bool/float), got {raw_v!r}.")
                return int(raw_v)

            def _resolve_band_extremum(ref_obj: Any, tag: str) -> Tuple[float, float, int]:
                if not isinstance(ref_obj, dict):
                    raise ValueError(f"band_structure gap.{tag} must be a dict with 'band' and 'row' (optional 'group').")
                if "band" not in ref_obj or "row" not in ref_obj:
                    raise ValueError(f"band_structure gap.{tag} requires both 'band' and 'row' integer indices.")
                g_idx = _strict_gap_int(ref_obj.get("group", 0), f"gap.{tag}.group")
                if g_idx < 0 or g_idx >= len(norm_groups):
                    raise ValueError(f"band_structure gap.{tag}.group={g_idx} out of range (0..{len(norm_groups)-1}).")
                b_idx = _strict_gap_int(ref_obj["band"], f"gap.{tag}.band")
                grp_bands = norm_groups[g_idx]["bands"]
                if b_idx < 0 or b_idx >= len(grp_bands):
                    raise ValueError(f"band_structure gap.{tag}.band={b_idx} out of range (0..{len(grp_bands)-1}).")
                r_idx = _strict_gap_int(ref_obj["row"], f"gap.{tag}.row")
                if r_idx < 0 or r_idx >= len(k_vals):
                    raise ValueError(f"band_structure gap.{tag}.row={r_idx} out of range (0..{len(k_vals)-1}).")
                return float(k_vals[r_idx]), float(grp_bands[b_idx][1][r_idx]), r_idx

            kv, ev, rv = _resolve_band_extremum(gap_cfg.get("vbm"), "vbm")
            kc, ec, rc = _resolve_band_extremum(gap_cfg.get("cbm"), "cbm")
            if ec <= ev:
                raise ValueError(
                    f"band_structure explicit gap requires CBM energy ({ec:.6g}) > VBM energy ({ev:.6g})."
                )
            eg_val = ec - ev
            r_lo, r_hi = min(rv, rc), max(rv, rc)
            crossed_break = bool(break_rows and any(r_lo < br <= r_hi for br in break_rows))
            k_span_g = abs(k_max - k_min)
            k_span_tol = (1e-7 * k_span_g) if k_span_g > 0.0 else 0.0
            tick_match_tol = k_span_tol
            if tick_positions and len(tick_positions) >= 2:
                sorted_tps = sorted(float(v) for v in tick_positions)
                pos_gaps = [sorted_tps[i + 1] - sorted_tps[i] for i in range(len(sorted_tps) - 1) if sorted_tps[i + 1] > sorted_tps[i]]
                if pos_gaps:
                    tick_match_tol = min(k_span_tol, 0.25 * min(pos_gaps))
            same_k_visual = abs(kv - kc) <= tick_match_tol

            def _match_non_split_sym_label(k_pos: float) -> Optional[str]:
                if not tick_positions or not tick_labels or len(tick_positions) != len(tick_labels):
                    return None
                best_lbl: Optional[str] = None
                best_dist: Optional[float] = None
                for tp_v, tl_v in zip(tick_positions, tick_labels):
                    d_v = abs(float(tp_v) - k_pos)
                    if d_v <= tick_match_tol and (best_dist is None or d_v < best_dist):
                        best_dist = d_v
                        lbl_s = str(tl_v).strip()
                        best_lbl = lbl_s if (lbl_s and "|" not in lbl_s) else None
                return best_lbl

            raw_gap_type = str(gap_cfg.get("gap_type") or "").strip().lower()
            lbl_vbm = _match_non_split_sym_label(kv)
            lbl_cbm = _match_non_split_sym_label(kc)
            if raw_gap_type:
                if raw_gap_type not in ("direct", "indirect"):
                    raise ValueError(f"band_structure gap.gap_type must be 'direct' or 'indirect', got {raw_gap_type!r}.")
                is_direct: Optional[bool] = (raw_gap_type == "direct")
            elif rv == rc:
                is_direct = True
            elif lbl_vbm is not None and lbl_cbm is not None:
                is_direct = (lbl_vbm == lbl_cbm)
            elif same_k_visual and not crossed_break:
                is_direct = True
            elif not crossed_break:
                is_direct = False
            else:
                # Separated across a discontinuous path break without verified k-point identity: stay honestly unknown.
                is_direct = None

            _unit_key_exact = _norm_band_unit_key(energy_unit)
            eg_ev_conv: Optional[float] = None
            if _unit_key_exact == "eV":
                eg_ev_conv = eg_val
            elif _unit_key_exact == "meV":
                eg_ev_conv = eg_val * 1e-3
            elif _unit_key_exact == "keV":
                eg_ev_conv = eg_val * 1e3
            elif _unit_key_exact == "MeV":
                eg_ev_conv = eg_val * 1e6
            elif _unit_key_exact == "GeV":
                eg_ev_conv = eg_val * 1e9
            elif _unit_key_exact == "ueV":
                eg_ev_conv = eg_val * 1e-6

            def _fmt_gap_num(v_num: float) -> str:
                av = abs(v_num)
                if av == 0.0:
                    return "0"
                if 0.1 <= av < 1e4:
                    return f"{v_num:.2f}"
                return f"{v_num:.4g}"

            gap_col = ot.normalize_hex(str(gap_cfg.get("color") or "#0F766E"))
            gap_lbl = str(gap_cfg.get("label") or f"E_g = {_fmt_gap_num(eg_val)} {energy_unit}".strip())
            gap_summary = {
                "eg": float(f"{eg_val:.12g}"),
                "unit": energy_unit,
                **({"eg_ev": float(f"{eg_ev_conv:.12g}")} if eg_ev_conv is not None else {}),
                "is_direct": is_direct,
                "gap_type": ("direct" if is_direct is True else ("indirect" if is_direct is False else "unknown")),
                "vbm": {"k": kv, "energy": float(f"{ev:.12g}"), "row": rv},
                "cbm": {"k": kc, "energy": float(f"{ec:.12g}"), "row": rc},
            }

            if bool(gap_cfg.get("show_markers", True)):
                band_layers.append(
                    LayerSpec(
                        layer_id="band_gap_extrema",
                        mark="scatter",
                        series=[
                            SeriesSpec(
                                name="VBM",
                                x=[kv],
                                y=[ev],
                                color=ot.normalize_hex(str(gap_cfg.get("vbm_color") or "#1D4ED8")),
                                line_style="none",
                                marker_style="circle",
                                marker_size_pt=float(gap_cfg.get("marker_size_pt") or 6.5),
                                meta={"skip_legend": True, "_keep_source_color": True},
                            ),
                            SeriesSpec(
                                name="CBM",
                                x=[kc],
                                y=[ec],
                                color=ot.normalize_hex(str(gap_cfg.get("cbm_color") or "#DC2626")),
                                line_style="none",
                                marker_style="circle",
                                marker_size_pt=float(gap_cfg.get("marker_size_pt") or 6.5),
                                meta={"skip_legend": True, "_keep_source_color": True},
                            ),
                        ],
                    )
                )
            if bool(gap_cfg.get("show_arrow", True)):
                if same_k_visual and is_direct is True:
                    band_guides.append(
                        GuideSpec(
                            kind="span_v",
                            axis="y1",
                            anchor_pos=kv,
                            start=ev,
                            end=ec,
                            color=gap_col,
                            line_width_pt=1.35,
                            label=gap_lbl,
                            font_size_pt=float(gap_cfg.get("font_size_pt") or 14.0),
                        )
                    )
                else:
                    band_layers.append(
                        LayerSpec(
                            layer_id="band_gap_connector",
                            mark="line_scatter",
                            series=[
                                SeriesSpec(
                                    name="BandgapConnector",
                                    x=[kv, kc],
                                    y=[ev, ec],
                                    color=gap_col,
                                    line_style="dashed",
                                    line_width_pt=1.35,
                                    marker_style="none",
                                    meta={"skip_legend": True, "_keep_source_color": True},
                                )
                            ],
                        )
                    )
                    band_point_callouts.append(
                        {
                            "x": 0.5 * (kv + kc),
                            "y": 0.5 * (ev + ec),
                            "text": gap_lbl,
                            "color": gap_col,
                            "font_size_pt": float(gap_cfg.get("font_size_pt") or 14.0),
                        }
                    )

    # Vertical high-symmetry dividers via native X major gridlines (aligned 1:1 with custom tick_positions, zero legend collisions)
    show_dividers = bool(kp_cfg.get("dividers", cfg.get("k_dividers", True))) and bool(tick_positions)
    band_panel_meta: Dict[str, Any] = {"locale": locale, "band_structure": True}
    if show_dividers:
        band_panel_meta["x_major_grid"] = {
            "show": True,
            "color": ot.normalize_hex(str(kp_cfg.get("divider_color") or cfg.get("divider_color") or "#94A3B8")),
            "style": str(kp_cfg.get("divider_style") or cfg.get("divider_style") or "solid"),
            "lw_pt": float(kp_cfg.get("divider_lw_pt") or cfg.get("divider_lw_pt") or 0.75),
        }
    if band_point_callouts:
        band_panel_meta["point_callouts"] = band_point_callouts

    raw_ku = str(cfg.get("k_unit") or "").strip()
    raw_xu = str(cfg.get("x_unit") or "").strip()
    if raw_ku and raw_xu and _norm_band_unit_key(raw_ku) != _norm_band_unit_key(raw_xu):
        raise ValueError(
            f"band_structure specifies conflicting x_unit ({raw_xu!r}) and k_unit ({raw_ku!r})."
        )
    x_unit_str = raw_xu or raw_ku
    raw_x_label = str(cfg.get("x_label") or "").strip()
    x_label_str = raw_x_label
    if raw_x_label:
        xl_base, xl_u, xl_uk = parse_header_label_unit(raw_x_label, allow_physical_suffix=False)
        if xl_u:
            if x_unit_str and _norm_band_unit_key(x_unit_str) != xl_uk:
                raise ValueError(
                    f"ERR_SHARED_AXIS_CONFLICT: band_structure x_label embedded unit ({xl_u!r}) conflicts with "
                    f"k_unit/x_unit ({x_unit_str!r})."
                )
            x_unit_str = x_unit_str or xl_u
            x_label_str = xl_base
    elif x_unit_str and not tick_labels:
        # Provide a real axis title when k_unit is present without high-symmetry tick labels so unit is visibly rendered.
        x_label_str = "k"
    x_show_ticks_val = cfg.get("x_show_ticks", False if tick_positions else None)
    band_x_axis = AxisSpec(
        which="x",
        label=x_label_str,
        unit=x_unit_str,
        axis_kind="quantitative",
        limits=x_limits,
        tick_positions=tick_positions,
        tick_labels=tick_labels,
        show_ticks=(bool(x_show_ticks_val) if x_show_ticks_val is not None else None),
    )
    band_y_axis = AxisSpec(
        which="y1",
        label=y_label_str,
        unit=y_unit_str,
        axis_kind="quantitative",
        limits=y_limits,
        major_step=(float(cfg["y_major_step"]) if cfg.get("y_major_step") is not None else None),
    )

    default_band_leg = "above_frame" if multi_group else "none"
    band_leg_style = str(cfg.get("legend_style") or default_band_leg)

    band_panel = PanelSpec(
        panel_id="band_panel",
        row=0,
        col=0,
        x_axis=band_x_axis,
        y1_axis=band_y_axis,
        layers=band_layers,
        guides=band_guides,
        legend_style=band_leg_style,
        box_linewidth_pt=float(theme.get("figure_box_linewidth", 2.0)),
        meta=band_panel_meta,
    )

    panels_out: List[PanelSpec] = [band_panel]
    layout_out: Optional[LayoutSpec] = None
    nrows_out, ncols_out = 1, 1
    w_ratios_out: Optional[List[float]] = None

    # 6. Optional coupled right-hand DOS / PDOS panel sharing energy Y-axis
    dos_cfg = cfg.get("dos")
    if isinstance(dos_cfg, dict) and (dos_cfg.get("series") or dos_cfg.get("energy")):
        raw_dos_u = dos_cfg.get("energy_unit")
        if raw_dos_u is not None:
            dos_unit = str(raw_dos_u).strip()
            if not dos_unit and energy_unit:
                raise ValueError(
                    f"ERR_SHARED_AXIS_CONFLICT: DOS energy_unit ('') cannot be blank when band_structure energy_unit is {energy_unit!r}; "
                    f"omit dos.energy_unit to inherit or specify {energy_unit!r}."
                )
        else:
            dos_unit = energy_unit
        if dos_unit and energy_unit and _norm_band_unit_key(dos_unit) != _norm_band_unit_key(energy_unit):
            raise ValueError(
                f"ERR_SHARED_AXIS_CONFLICT: DOS energy_unit ({dos_unit!r}) != band_structure energy_unit ({energy_unit!r})."
            )
        dos_ref = str(dos_cfg.get("energy_reference", raw_ref)).strip().lower()
        if dos_ref not in ("fermi_relative", "absolute", "as_provided"):
            raise ValueError(f"band_structure dos.energy_reference invalid: {dos_ref!r}.")
        if (raw_ref == "as_provided") != (dos_ref == "as_provided"):
            raise ValueError(
                f"ERR_SHARED_AXIS_CONFLICT: band energy_reference={raw_ref!r} incompatible with dos energy_reference={dos_ref!r}."
            )
        dos_ef_shift = 0.0
        if dos_ref == "absolute":
            d_ef_raw = dos_cfg.get("fermi_energy", raw_ef if raw_ref == "absolute" else None)
            if d_ef_raw is None or isinstance(d_ef_raw, bool):
                raise ValueError("band_structure dos with energy_reference='absolute' requires numeric 'fermi_energy'.")
            dos_ef_shift = float(d_ef_raw)
        elif dos_ref == "fermi_relative":
            d_ef_raw = dos_cfg.get("fermi_energy")
            if d_ef_raw is not None and not isinstance(d_ef_raw, bool) and abs(float(d_ef_raw)) > 1e-12:
                raise ValueError(
                    f"Ambiguous DOS energy reference: dos.energy_reference='fermi_relative' with non-zero fermi_energy={d_ef_raw!r}."
                )

        raw_dos_e = dos_cfg.get("energy")
        if not raw_dos_e or len(raw_dos_e) < 2:
            raise ValueError("band_structure dos requires numeric 'energy' array of length >= 2.")
        dos_e = [float(v) - dos_ef_shift for v in raw_dos_e]
        if not all(math.isfinite(v) for v in dos_e):
            raise ValueError("band_structure dos.energy contains non-finite values.")

        raw_dos_ser = dos_cfg.get("series") or []
        if not isinstance(raw_dos_ser, list) or not raw_dos_ser:
            raise ValueError("band_structure dos requires non-empty 'series' list.")
        dos_palette = ["#1E293B", "#2563EB", "#DC2626", "#059669", "#D97706", "#7C3AED"]
        dos_series_list: List[SeriesSpec] = []
        all_dos_x: List[float] = []
        for ds_i, ds_it in enumerate(raw_dos_ser):
            if not isinstance(ds_it, dict):
                raise TypeError(f"band_structure dos.series[{ds_i}] must be a dict.")
            ds_name = str(ds_it.get("name") or f"DOS {ds_i + 1}").strip()
            raw_dv = ds_it.get("values") if ds_it.get("values") is not None else ds_it.get("dos")
            if raw_dv is None or len(raw_dv) != len(dos_e):
                raise ValueError(
                    f"band_structure dos.series[{ds_i}] ('{ds_name}') length must match len(dos.energy)={len(dos_e)}."
                )
            dv = [float(v) for v in raw_dv]
            if not all(math.isfinite(v) for v in dv):
                raise ValueError(f"band_structure dos.series[{ds_i}] ('{ds_name}') contains non-finite values.")
            all_dos_x.extend(dv)
            ds_col = ot.normalize_hex(str(ds_it.get("color") or dos_palette[ds_i % len(dos_palette)]))
            is_tot = ds_i == 0 and ("tot" in ds_name.lower() or "total" in ds_name.lower())
            want_fill = bool(ds_it.get("fill", not is_tot))
            fill_a = float(ds_it.get("fill_alpha", 0.28)) if want_fill else None
            dos_series_list.append(
                SeriesSpec(
                    name=ds_name,
                    x=dv,
                    y=list(dos_e),
                    color=ds_col,
                    line_style=str(ds_it.get("line_style") or "solid"),
                    line_width_pt=float(ds_it.get("line_width_pt") or (1.35 if is_tot else 1.10)),
                    marker_style="none",
                    fill_to_baseline=want_fill,
                    fill_axis="x",
                    fill_baseline=float(ds_it.get("fill_baseline", 0.0)),
                    fill_alpha=fill_a,
                    meta={"skip_legend": bool(ds_it.get("skip_legend", False)), "_keep_source_color": True},
                )
            )

        raw_dx_lim = dos_cfg.get("x_limits")
        if raw_dx_lim is not None and len(raw_dx_lim) == 2:
            dos_x_limits = (float(raw_dx_lim[0]), float(raw_dx_lim[1]))
        else:
            dx_lo = min(0.0, min(all_dos_x))
            dx_hi = max(all_dos_x)
            if dx_hi <= dx_lo:
                dx_hi = dx_lo + 1.0
            pad_hi = dx_hi * 1.22 if dx_hi > 0 else 0.0
            pad_lo = dx_lo * 1.22 if dx_lo < 0 else 0.0
            dos_x_limits = (float(pad_lo), float(pad_hi))

        dos_guides: List[GuideSpec] = []
        if show_fermi and min(y_limits) <= 0.0 <= max(y_limits):
            dos_guides.append(
                GuideSpec(
                    kind="hline",
                    axis="y1",
                    value=0.0,
                    color=ot.normalize_hex(str(cfg.get("fermi_line_color") or "#475569")),
                    line_style=str(cfg.get("fermi_line_style") or "dashed"),
                    line_width_pt=float(cfg.get("fermi_line_width_pt") or 1.0),
                    label="",
                )
            )
        if dos_x_limits[0] < 0.0 < dos_x_limits[1]:
            dos_guides.append(
                GuideSpec(
                    kind="vline",
                    axis="y1",
                    value=0.0,
                    color="#94A3B8",
                    line_style="solid",
                    line_width_pt=0.75,
                    label="",
                )
            )

        dos_x_lbl = str(dos_cfg.get("x_label") or "DOS")
        dos_x_unit_raw = dos_cfg.get("x_unit")
        dos_x_unit = str(dos_x_unit_raw).strip() if (dos_x_unit_raw is not None and str(dos_x_unit_raw).strip()) else None
        # Validate DOS density unit consistency across inline/preloaded series names (e.g., states/eV vs states/meV)
        dos_ser_units: List[str] = []
        dos_ser_keys: List[str] = []
        for ds_s in dos_series_list:
            _, _u_ds_raw, _uk_ds = parse_header_label_unit(ds_s.name, allow_physical_suffix=True)
            dos_ser_units.append(str(_u_ds_raw or ""))
            dos_ser_keys.append(_uk_ds)
        _nonempty_dsu = {uk for uk in dos_ser_keys if uk}
        if len(_nonempty_dsu) >= 2 or (bool(_nonempty_dsu) and ("" in dos_ser_keys)):
            raise ValueError(
                f"band_structure dos.series have mixed or incompatible density units: {[s.name for s in dos_series_list]}."
            )
        _, _dxl_u_raw, _dxl_uk = parse_header_label_unit(dos_x_lbl, allow_physical_suffix=True)
        _dxl_u = str(_dxl_u_raw or "")
        if len(_nonempty_dsu) == 1:
            _inferred_dsu = next(u for u in dos_ser_units if u)
            _inferred_dsk = next(iter(_nonempty_dsu))
            if dos_x_unit and _norm_band_unit_key(dos_x_unit) != _inferred_dsk:
                raise ValueError(
                    f"band_structure dos.x_unit ({dos_x_unit!r}) conflicts with DOS series unit ({_inferred_dsu!r})."
                )
            if _dxl_u and _norm_band_unit_key(_dxl_u) != _inferred_dsk:
                raise ValueError(
                    f"band_structure dos.x_label ({dos_x_lbl!r}) embeds unit {_dxl_u!r} "
                    f"which conflicts with DOS series unit ({_inferred_dsu!r})."
                )
            if not dos_x_unit and not _dxl_u:
                dos_x_unit = _inferred_dsu
        elif dos_x_unit and _dxl_u and _norm_band_unit_key(dos_x_unit) != _norm_band_unit_key(_dxl_u):
            raise ValueError(
                f"band_structure dos.x_label ({dos_x_lbl!r}) embeds unit {_dxl_u!r} "
                f"which conflicts with dos.x_unit ({dos_x_unit!r})."
            )
        dos_panel = PanelSpec(
            panel_id="dos_panel",
            row=0,
            col=1,
            x_axis=AxisSpec(
                which="x",
                label=dos_x_lbl,
                unit=(str(dos_x_unit) if dos_x_unit else None),
                axis_kind="quantitative",
                limits=dos_x_limits,
                major_step=(float(dos_cfg["x_major_step"]) if dos_cfg.get("x_major_step") is not None else None),
            ),
            y1_axis=AxisSpec(
                which="y1",
                label=y_label_str,
                unit=y_unit_str,
                axis_kind="quantitative",
                limits=y_limits,
                major_step=(float(cfg["y_major_step"]) if cfg.get("y_major_step") is not None else None),
            ),
            layers=[LayerSpec(layer_id="dos_layer", mark="line_scatter", series=dos_series_list)],
            guides=dos_guides,
            legend_style=str(dos_cfg.get("legend_style") or ("auto" if len(dos_series_list) >= 2 else "none")),
            box_linewidth_pt=float(theme.get("figure_box_linewidth", 2.0)),
            meta={"locale": locale, "dos_panel": True, "x_major_grid": {"show": False}},
        )
        panels_out.append(dos_panel)
        nrows_out, ncols_out = 1, 2
        w_rats = list(cfg.get("width_ratios") or [2.6, 1.0])
        if len(w_rats) != 2:
            w_rats = [2.6, 1.0]
        w_ratios_out = [float(v) for v in w_rats]
        layout_out = LayoutSpec(
            type="grid",
            nrows=1,
            ncols=2,
            width_ratios=tuple(w_ratios_out),
            share_y="all",
            inner_y_labels=str(cfg.get("inner_y_labels") or "ticks_only"),
            gap_mm=(1.5, float(cfg.get("dos_gap_mm", 3.6))),
            panel_tags=str(cfg.get("panel_tags") or "none"),
            legend="per_panel",
            export_standalone_panels=False,
        )

    fig_meta = dict(cfg.get("meta") or {})
    fig_meta["locale"] = locale
    fig_meta["energy_reference"] = raw_ref
    if gap_summary:
        fig_meta["bandgap"] = gap_summary

    return FigureSpec(
        title=str(cfg.get("title", "Electronic_Band_Structure")),
        mode="band_structure",
        subtype=("band_dos" if len(panels_out) == 2 else ("spin_polarized" if multi_group else "single")),
        style_preset=str(cfg.get("style_preset", ot.DEFAULT_STYLE_PRESET)),
        journal_spec=cfg.get("journal_spec"),
        theme=theme,
        nrows=nrows_out,
        ncols=ncols_out,
        width_ratios=(w_ratios_out if w_ratios_out is not None else [1.0]),
        panels=panels_out,
        layout=layout_out,
        output_dir=cfg.get("output_dir"),
        build_opju=bool(cfg.get("build_opju", True)),
        summary_metrics={
            "n_bands": len(band_series),
            "n_groups": len(norm_groups),
            "n_kpoints": len(k_vals),
            "has_dos": len(panels_out) == 2,
            "energy_reference": raw_ref,
            **(
                {
                    "bandgap": gap_summary["eg"],
                    "bandgap_unit": gap_summary["unit"],
                    "gap_type": gap_summary["gap_type"],
                    "direct_gap": gap_summary["is_direct"],
                    **({"bandgap_ev": gap_summary["eg_ev"]} if "eg_ev" in gap_summary else {}),
                }
                if gap_summary
                else {}
            ),
        },
        meta=fig_meta,
    )


GRAMMAR_MODE_ALIASES: Dict[str, Tuple[str, Optional[str]]] = {
    **{m: (m, None) for m in SUPPORTED_GRAMMAR_MODES},
    # Short mode aliases
    "band": ("band_structure", None),
    "bands": ("band_structure", None),
    "band_dos": ("band_structure", None),
    "band_pdos": ("band_structure", None),
    "electronic_band": ("band_structure", None),
    "fit_band": ("xy_fit_and_band", None),
    "bode": ("bode_dual_panel", None),
    "stat_dist": ("stat_distribution", None),
    "heatmap": ("matrix_heatmap", None),
    "bar_dot_sig": ("stat_bar_dot_sig", None),
    "violin": ("stat_violin_raincloud", None),
    "raincloud": ("stat_violin_raincloud", None),
    "volcano": ("volcano_plot", None),
    "forest": ("forest_ablation_plot", None),
    "ablation": ("forest_ablation_plot", None),
    "free_energy": ("free_energy_diagram", None),
    "ic50": ("dose_response_4pl", None),
    "4pl": ("dose_response_4pl", None),
    "km": ("kaplan_meier_plot", None),
    "kaplan_meier": ("kaplan_meier_plot", None),
    "survival": ("kaplan_meier_plot", None),
    "roc": ("roc_pr_curve", "roc"),
    "pr_curve": ("roc_pr_curve", "pr"),
    "nmr": ("nmr_spectrum", None),
    "broken_axis": ("broken_axis_plot", None),
    "dual_x": ("dual_x_optical_spectrum", None),
    "optical_dual_x": ("dual_x_optical_spectrum", None),
    "ternary": ("ternary_diagram", None),
    "polar": ("polar_radar_plot", "polar"),
    "radar": ("polar_radar_plot", "radar"),
    "multi_track": ("multi_track_profile", None),
    "stratigraphic_profile": ("multi_track_profile", None),
    "quiver": ("vector_quiver_field", None),
    "vector_field": ("vector_quiver_field", None),
    "surface_4d": ("surface_4d_colormap", None),
    "drt_4d": ("surface_4d_colormap", None),
    "waterfall_3d": ("surface_4d_colormap", "waterfall_3d"),
    "marginal_joint": ("marginal_joint_lshape", None),
    "joint_lshape": ("marginal_joint_lshape", None),
    "lshape_marginal": ("marginal_joint_lshape", None),
    "operando_lshape": ("lshape_operando_triple", None),
    "lshape_triple": ("lshape_operando_triple", None),
    "eem_lshape": ("lshape_operando_triple", None),
    "ridgeline": ("ridge_joyplot", None),
    "joyplot": ("ridge_joyplot", None),
    "bubble_4d": ("bubble_4d_scatter", None),
    "pareto_bubble": ("bubble_4d_scatter", None),
    "enrichment_bubble": ("bubble_4d_scatter", None),
    "fit_residual": ("parity_residual_plot", None),
    "residual_dual": ("parity_residual_plot", None),
    "dumbbell": ("dumbbell_slope_plot", "dumbbell"),
    "slope_plot": ("dumbbell_slope_plot", "dumbbell"),
    "lollipop": ("dumbbell_slope_plot", "lollipop"),
    # Subtype & qualified mode:subtype aliases
    "pulse_align": ("electrochem_kinetics", "pulse_align"),
    "galvanostatic_dqdv": ("electrochem_kinetics", "galvanostatic_dqdv"),
    "ragone": ("electrochem_kinetics", "ragone"),
    "electrochem_kinetics:pulse_align": ("electrochem_kinetics", "pulse_align"),
    "electrochem_kinetics:galvanostatic_dqdv": ("electrochem_kinetics", "galvanostatic_dqdv"),
    "electrochem_kinetics:ragone": ("electrochem_kinetics", "ragone"),
    "polar_plot": ("polar_radar_plot", "polar"),
    "radar_plot": ("polar_radar_plot", "radar"),
    "polar_radar_plot:polar": ("polar_radar_plot", "polar"),
    "polar_radar_plot:radar": ("polar_radar_plot", "radar"),
}


def resolve_grammar_mode_alias(raw_mode: str) -> Optional[Tuple[str, Optional[str]]]:
    """
    Canonical SSOT resolver mapping any supported grammar mode or mode/subtype alias
    into `(canonical_mode, implied_subtype_or_none)`, or `None` if not a grammar mode.
    """
    key = str(raw_mode or "").strip()
    if not key:
        return None
    return GRAMMAR_MODE_ALIASES.get(key)


_SERIES_CONTAINER_KEYS: Tuple[str, ...] = (
    "series",
    "curves",
    "stacks",
    "groups",
    "pathways",
    "models",
    "tracks",
)

_LINE_CAPABLE_MARKS: Tuple[str, ...] = (
    "line_scatter",
    "line_band",
    "step_line",
    "energy_step",
    "km_step",
    "polar_line",
    "waterfall",
    "deconv_envelope",
)

_STRUCTURAL_SERIES_ROLES: Tuple[str, ...] = (
    "raw",
    "fit",
    "model",
    "ci_band",
    "envelope",
    "baseline",
    "censor",
    "chance",
    "cutoff",
)


def _iter_cfg_series_dicts(cfg: Dict[str, Any]):
    """Yield `(parent_block, item_dict)` for every series-like dictionary inside a config tree."""
    def _walk_block(blk: Any) -> Any:
        if not isinstance(blk, dict):
            return
        for seq_k in _SERIES_CONTAINER_KEYS:
            seq = blk.get(seq_k)
            if isinstance(seq, list):
                for it in seq:
                    if isinstance(it, dict):
                        yield blk, it
        for sub_k in ("left_y", "right_y", "side_panel", "main", "sub_spec"):
            if isinstance(blk.get(sub_k), dict):
                yield from _walk_block(blk[sub_k])
        for ins_k in ("insets",):
            ins_list = blk.get(ins_k)
            if isinstance(ins_list, list):
                for ins in ins_list:
                    if isinstance(ins, dict):
                        yield from _walk_block(ins)
        if isinstance(blk.get("inset"), dict):
            yield from _walk_block(blk["inset"])
        for ly in (blk.get("layers") or []):
            if isinstance(ly, dict):
                yield from _walk_block(ly)
        for pnl in (blk.get("panels") or []):
            if isinstance(pnl, dict):
                yield from _walk_block(pnl)

    yield from _walk_block(cfg)


def _extract_item_explicit_visual_fields(it: Dict[str, Any]) -> set[str]:
    """Return the set of visual style fields explicitly specified on a raw config series dict."""
    exp: set[str] = set()
    if it.get("color") is not None and str(it["color"]).strip():
        exp.add("color")
    if (it.get("line_style") is not None and str(it["line_style"]).strip()) or (
        it.get("linestyle") is not None and str(it["linestyle"]).strip()
    ):
        exp.add("line_style")
    if it.get("line_width_pt") is not None or it.get("linewidth_pt") is not None:
        exp.add("line_width_pt")
    if (it.get("marker_style") is not None and str(it["marker_style"]).strip()) or (
        it.get("marker") is not None and str(it["marker"]).strip()
    ):
        exp.add("marker_style")
    if it.get("marker_size_pt") is not None or it.get("markersize_pt") is not None:
        exp.add("marker_size_pt")
    if it.get("role") is not None and str(it["role"]).strip():
        exp.add("role")
    return exp


def _collect_explicit_series_fields(
    cfg: Dict[str, Any],
    paper_style_norm: Optional[Dict[str, Any]] = None,
) -> Dict[str, set[str]]:
    """Index explicitly set per-series visual overrides by raw, cleaned, lowercased, and canonical names."""
    index: Dict[str, set[str]] = {}
    for _blk, it in _iter_cfg_series_dicts(cfg):
        raw_nm = it.get("name")
        if raw_nm is None or not str(raw_nm).strip():
            continue
        exp = _extract_item_explicit_visual_fields(it)
        if not exp:
            continue
        nm_s = str(raw_nm).strip()
        keys = {
            nm_s,
            nm_s.lower(),
            ot.clean_semantic_sample_name(nm_s, False),
            ot.clean_semantic_sample_name(nm_s, False).lower(),
            ot.clean_semantic_sample_name(nm_s, True),
            ot.clean_semantic_sample_name(nm_s, True).lower(),
        }
        if paper_style_norm:
            sv = ot.resolve_sample_visual_spec(nm_s, paper_style_norm)
            if sv:
                keys.add(sv["canonical_name"])
                keys.add(sv["canonical_name"].lower())
        for k in keys:
            if k:
                index.setdefault(k, set()).update(exp)
    return index


def _lookup_explicit_series_fields(
    explicit_map: Dict[str, set[str]],
    name: str,
) -> set[str]:
    if not explicit_map or not name:
        return set()
    nm = str(name).strip()
    for cand in (
        nm,
        nm.lower(),
        ot.clean_semantic_sample_name(nm, False),
        ot.clean_semantic_sample_name(nm, False).lower(),
        ot.clean_semantic_sample_name(nm, True),
        ot.clean_semantic_sample_name(nm, True).lower(),
    ):
        if cand in explicit_map:
            return explicit_map[cand]
    return set()


def _hydrate_cfg_with_paper_style(
    work_cfg: Dict[str, Any],
    paper_style_norm: Dict[str, Any],
) -> None:
    """
    Pre-compile hydration on a deep-copied config: canonicalize sample names and inject
    paper_style visual defaults into series/categories ONLY where not explicitly set in `cfg`.
    """
    if not paper_style_norm.get("samples"):
        return

    for parent_blk, it in _iter_cfg_series_dicts(work_cfg):
        raw_nm = it.get("name")
        if raw_nm is None or not str(raw_nm).strip():
            continue
        sv = ot.resolve_sample_visual_spec(str(raw_nm), paper_style_norm)
        if not sv:
            continue
        it["name"] = sv["canonical_name"]
        if (it.get("color") is None or not str(it["color"]).strip()) and sv.get("color"):
            it["color"] = sv["color"]
        parent_mark = str(parent_blk.get("mark", "")).strip().lower()
        if parent_mark != "scatter":
            if (
                it.get("line_style") is None
                and it.get("linestyle") is None
                and sv.get("line_style")
            ):
                it["line_style"] = sv["line_style"]
            if (
                it.get("line_width_pt") is None
                and it.get("linewidth_pt") is None
                and sv.get("line_width_pt") is not None
            ):
                it["line_width_pt"] = sv["line_width_pt"]
        if (
            it.get("marker_style") is None
            and it.get("marker") is None
            and sv.get("marker_style")
        ):
            it["marker_style"] = sv["marker_style"]
        if (
            it.get("marker_size_pt") is None
            and it.get("markersize_pt") is None
            and sv.get("marker_size_pt") is not None
        ):
            it["marker_size_pt"] = sv["marker_size_pt"]
        if (it.get("role") is None or not str(it["role"]).strip()) and sv.get("role"):
            it["role"] = sv["role"]

    # Canonicalize category lists and single-series per-bar colors if categories match paper_style.samples
    def _hydrate_categories_in_block(blk: Any) -> None:
        if not isinstance(blk, dict):
            return
        cats = blk.get("categories")
        if isinstance(cats, list) and cats:
            new_cats: List[Any] = []
            matched_bar_cols: List[Optional[str]] = []
            any_matched_col = False
            for c in cats:
                sv = ot.resolve_sample_visual_spec(str(c), paper_style_norm) if isinstance(c, str) else None
                if sv:
                    new_cats.append(sv["canonical_name"])
                    matched_bar_cols.append(sv.get("color"))
                    if sv.get("color"):
                        any_matched_col = True
                else:
                    new_cats.append(c)
                    matched_bar_cols.append(None)
            blk["categories"] = new_cats
            # For single-series bar_grouped_gradient without explicit bar_colors, bind per-bar sample colors
            s_list = blk.get("series")
            is_bar_grad = (
                str(blk.get("mode", "")).strip() == "bar_grouped_gradient"
                or str(blk.get("mark", "")).strip() == "bar_grouped_gradient"
                or str(blk.get("geom", "")).strip() == "bar_grouped_gradient"
            )
            if is_bar_grad and any_matched_col and isinstance(s_list, list) and len(s_list) == 1 and isinstance(s_list[0], dict):
                s0 = s_list[0]
                if not s0.get("bar_colors"):
                    fallback_pal = paper_style_norm.get("color_cycle") or ot.resolve_series_colors(
                        len(new_cats), roles=s0.get("bar_roles"), scheme=blk.get("color_scheme", "paired_semantic")
                    )
                    s0["bar_colors"] = [
                        matched_bar_cols[i] or fallback_pal[i % len(fallback_pal)]
                        for i in range(len(new_cats))
                    ]
        for sub_k in ("left_y", "right_y"):
            if isinstance(blk.get(sub_k), dict):
                _hydrate_categories_in_block(blk[sub_k])
        for ly in (blk.get("layers") or []):
            if isinstance(ly, dict):
                _hydrate_categories_in_block(ly)
        for pnl in (blk.get("panels") or []):
            if isinstance(pnl, dict):
                _hydrate_categories_in_block(pnl)

    _hydrate_categories_in_block(work_cfg)


def _reconcile_figure_spec_styles(
    fig_spec: FigureSpec,
    theme: Dict[str, Any],
    paper_style_norm: Optional[Dict[str, Any]],
    explicit_series_fields: Dict[str, set[str]],
) -> List[str]:
    """
    Post-compile reconciliation ensuring paper_style sample specs (`canonical_name`, `color`,
    `line_style`, `line_width_pt`, `marker_style`, `marker_size_pt`, `role`) and custom palettes
    apply uniformly across all panels, layers, and insets while honoring strict precedence:
        explicit per-series cfg > paper_style.samples > figure palette > paper_style.color_cycle > theme auto-palette.
    """
    matched_sample_ids: set[str] = set()
    raw_cust_pal = (
        theme.get("_figure_palette_override")
        or theme.get("_paper_style_palette")
        or theme.get("_custom_palette_override")
        or theme.get("_preset_palette")
    )
    cust_pal: Optional[List[str]] = (
        [ot.normalize_hex(c) for c in raw_cust_pal]
        if isinstance(raw_cust_pal, list) and raw_cust_pal
        else None
    )

    def _set_series_color(sr: SeriesSpec, hex_col: str) -> None:
        c_norm = ot.normalize_hex(hex_col)
        sr.color = c_norm
        gi = ot.compute_gradient_pair_and_label_color(c_norm)
        if sr.label_color not in ("series", "auto_contrast") and not sr.meta.get("_explicit_label_color"):
            sr.label_color = gi.label_hex
        if sr.gradient_top_color is not None or sr.gradient_bottom_color is not None:
            sr.gradient_top_color = gi.top_hex
            sr.gradient_bottom_color = gi.bottom_hex

    def _reconcile_layer(ly: LayerSpec, *, is_zoom_inset: bool = False, pal_start_idx: int = 0) -> None:
        if paper_style_norm and ly.categories:
            ly.categories = [
                (ot.resolve_sample_visual_spec(c, paper_style_norm) or {}).get("canonical_name", c)
                for c in ly.categories
            ]

        is_line_capable = ly.mark in _LINE_CAPABLE_MARKS
        explicit_color_idx: set[int] = set()
        matched_sample_color_idx: set[int] = set()
        group_color_map: Dict[str, str] = {}
        colors_touched = False

        for s_idx, s in enumerate(ly.series):
            exp_fields = _lookup_explicit_series_fields(explicit_series_fields, s.name)
            # A single fit or a nested track can have no name in the source config.
            if s.meta.pop("_keep_source_color", False):
                exp_fields = exp_fields | {"color"}
            if "color" in exp_fields:
                explicit_color_idx.add(s_idx)

            is_struct_aux = (
                s.role in ("fit", "model", "ci_band", "envelope", "censor", "chance", "cutoff")
                and len(ly.series) > 1
            )
            if paper_style_norm and not is_struct_aux:
                sv = ot.resolve_sample_visual_spec(s.name, paper_style_norm)
                if sv:
                    matched_sample_ids.add(sv["sample_id"])
                    s.name = sv["canonical_name"]
                    # Re-check explicit fields under canonical name as well
                    exp_fields = exp_fields | _lookup_explicit_series_fields(explicit_series_fields, s.name)
                    if "color" in exp_fields:
                        explicit_color_idx.add(s_idx)
                    if "color" not in exp_fields and sv.get("color"):
                        matched_sample_color_idx.add(s_idx)
                        _set_series_color(s, sv["color"])
                        colors_touched = True

                    is_pure_scatter = (
                        ly.mark == "scatter"
                        or s.meta.get("mark_override") == "scatter"
                        or (ly.mark == "line_band" and s.role == "raw")
                    )
                    if is_line_capable and not is_pure_scatter:
                        if "line_style" not in exp_fields and sv.get("line_style"):
                            s.line_style = str(sv["line_style"])
                        if "line_width_pt" not in exp_fields and sv.get("line_width_pt") is not None:
                            s.line_width_pt = float(sv["line_width_pt"])
                    if (
                        "marker_style" not in exp_fields
                        and sv.get("marker_style")
                        and not getattr(s, "fill_to_baseline", False)
                        and str(s.role or "").strip().lower() not in ("baseline", "component", "fit", "envelope")
                    ):
                        s.marker_style = str(sv["marker_style"])
                    if (
                        "marker_size_pt" not in exp_fields
                        and sv.get("marker_size_pt") is not None
                        and not is_zoom_inset
                    ):
                        s.marker_size_pt = float(sv["marker_size_pt"])
                    if "role" not in exp_fields and sv.get("role") and s.role not in _STRUCTURAL_SERIES_ROLES:
                        s.role = str(sv["role"])
                    s.meta["paper_sample_id"] = sv["sample_id"]
            elif paper_style_norm and s.role == "fit" and s.meta.get("series_group"):
                grp_nm = str(s.meta["series_group"])
                sv = ot.resolve_sample_visual_spec(grp_nm, paper_style_norm)
                if sv:
                    grp_exp = _lookup_explicit_series_fields(explicit_series_fields, grp_nm)
                    if "line_style" not in grp_exp and sv.get("line_style"):
                        s.line_style = str(sv["line_style"])
                    if "line_width_pt" not in grp_exp and sv.get("line_width_pt") is not None:
                        s.line_width_pt = float(sv["line_width_pt"])

        # Apply custom palette (`figure style_overrides.colors.palette` or `paper_style.color_cycle`)
        # strictly to series without explicit per-series color or matched paper_style.samples color.
        if cust_pal:
            pal_idx = int(pal_start_idx)
            for s_idx, s in enumerate(ly.series):
                if s_idx in explicit_color_idx or s_idx in matched_sample_color_idx:
                    continue
                if s.meta.get("is_chance_line"):
                    continue
                if s.role in ("fit", "model", "ci_band", "envelope", "baseline") and len(ly.series) > 1:
                    continue
                if ly.mark in ("pie", "pie_2d", "pie_3d") and not s.meta.get("_auto_slice_colors"):
                    continue
                _set_series_color(s, cust_pal[pal_idx % len(cust_pal)])
                colors_touched = True
                if s.meta.get("series_group"):
                    group_color_map[str(s.meta["series_group"])] = s.color or cust_pal[pal_idx % len(cust_pal)]
                pal_idx += 1
            if group_color_map:
                for s in ly.series:
                    if s.role in ("fit", "model", "ci_band", "envelope") and s.meta.get("series_group") in group_color_map:
                        _set_series_color(s, group_color_map[str(s.meta["series_group"])])
            if (
                ly.mark in ("pie", "pie_2d", "pie_3d")
                and len(ly.series) == 1
                and ly.series[0].meta.get("_auto_slice_colors")
                and isinstance(ly.series[0].meta.get("slice_colors"), list)
            ):
                n_sc = len(ly.series[0].meta["slice_colors"])
                new_scols = [cust_pal[(int(pal_start_idx) + i_s) % len(cust_pal)] for i_s in range(n_sc)]
                ly.series[0].meta["slice_colors"] = new_scols
                ly.palette_colors = list(new_scols)
            if (
                len(ly.series) == 1
                and 0 not in explicit_color_idx
                and 0 not in matched_sample_color_idx
                and ly.series[0].meta.get("_auto_bar_colors")
                and isinstance(ly.series[0].meta.get("bar_colors"), list)
            ):
                n_bc = len(ly.series[0].meta["bar_colors"])
                new_bcols = [cust_pal[(int(pal_start_idx) + i_b) % len(cust_pal)] for i_b in range(n_bc)]
                new_bgrads = [ot.compute_gradient_pair_and_label_color(bc).to_dict() for bc in new_bcols]
                ly.series[0].meta["bar_colors"] = new_bcols
                ly.series[0].meta["bar_gradients"] = new_bgrads
                ly.series[0].meta["bar_label_colors"] = [bg["label_hex"] for bg in new_bgrads]

        if (colors_touched or paper_style_norm) and ly.mark not in (
            "contour_pseudocolor",
            "matrix_heatmap",
            "pie",
            "pie_2d",
            "pie_3d",
        ):
            ly.palette_colors = [s.color for s in ly.series if s.color]
        if paper_style_norm and ly.mark == "line_scatter":
            has_markers = any(sr.marker_style != "none" for sr in ly.series)
            has_lines = any(sr.line_style != "none" for sr in ly.series)
            ly.origin_plot_type = 202 if (has_markers and has_lines) else (201 if has_markers else 200)

    for pnl in fig_spec.panels:
        if paper_style_norm and pnl.x_axis.categories:
            pnl.x_axis.categories = [
                (ot.resolve_sample_visual_spec(c, paper_style_norm) or {}).get("canonical_name", c)
                for c in pnl.x_axis.categories
            ]
        y1_series_seen = 0
        for ly in pnl.layers:
            _reconcile_layer(
                ly,
                is_zoom_inset=False,
                pal_start_idx=(y1_series_seen if ly.y_axis == "y2" else
                               pnl.meta["track_index"] if pnl.meta.get("multi_track") else 0),
            )
            if ly.y_axis != "y2":
                y1_series_seen += len(ly.series)
        if pnl.meta.get("curve_fits"):
            # Fit records and drop lines were created before final palette resolution.
            fit_colors = {s.meta["series_group"]: s.color for layer in pnl.layers for s in layer.series
                          if s.role == "fit" and s.meta.get("series_group") and s.color}
            for record in pnl.meta["curve_fits"]:
                if record["name"] in fit_colors:
                    record["color"] = fit_colors[record["name"]]
            for guide in pnl.guides:
                if guide.meta.get("guide_role") == "ic50_drop" and guide.meta["series"] in fit_colors:
                    guide.color = fit_colors[guide.meta["series"]]
        for ins in pnl.insets:
            for ins_ly in ins.layers:
                _reconcile_layer(ins_ly, is_zoom_inset=(ins.mode == "zoom"))

    return sorted(matched_sample_ids)


_DATA_FILE_HYDRATE_KEYS: FrozenSet[str] = frozenset({
    "matrix_x", "matrix_y", "matrix_z", "matrix_c",
    "x_grid", "y_grid", "z_grid", "color_matrix", "slice_labels",
    "top_series", "right_series", "series", "groups", "points",
    "categories", "before", "after", "x_before", "x_after", "values", "deltas",
    "x", "y", "y_obs", "y_pred", "residuals", "bands",
    "left_series", "right_y_series", "left_y", "right_y", "inset", "insets", "panels", "layers",
    "stacks", "models", "matrix", "row_labels", "col_labels", "x_labels", "y_labels",
    "curves", "curves_left", "curves_right",
    "size", "sizes", "color_value", "c", "labels", "label_offsets", "pareto_frontier", "items",
    "y_fit", "y_lo", "y_hi", "y_low", "y_high", "y_err", "x_err", "z", "z_matrix", "guides",
    "vectors", "u", "v", "genes", "log2fc", "fdr", "p_values", "pvalue", "pvalues",
    "pathways", "steps", "step_labels", "integrals", "tracks", "horizons", "risk_times",
    "x_breaks", "y_breaks", "component_labels", "side_panel",
})


def hydrate_cfg_from_data_file(
    work_cfg: Dict[str, Any],
    *,
    _depth: int = 0,
    _visited: Optional[FrozenSet[str]] = None,
) -> None:
    """Safely populate pure-data array keys from a `.json` `data_file` (recursively up to depth 6, matching MCP validation).
    Honors verified in-memory cache (`_mcp_verified_json_cache`), MCP sandbox roots (`ORIGINSCI_MCP_ALLOWED_ROOTS`),
    and pinned digest receipts (`_mcp_staged_sha256s`)."""
    import hashlib
    import hmac
    import json
    import os
    import stat

    panels_base_dir: Optional[Path] = None
    panels_seen: FrozenSet[str] = _visited or frozenset()
    top_resolved_path: Optional[Path] = None
    top_norm_key: Optional[str] = None

    def _hydrate_from_path(raw_df_val: Any, base_hint_cur: Optional[str | Path], depth_cur: int, seen_cur: FrozenSet[str]) -> None:
        nonlocal panels_base_dir, panels_seen, top_resolved_path, top_norm_key
        if not isinstance(raw_df_val, str) or not raw_df_val.strip():
            return
        if depth_cur >= 6:
            raise ValueError("data_file exceeds maximum JSON nesting depth (6).")
        p = Path(raw_df_val.strip())
        if p.suffix.lower() != ".json":
            return
        if not p.is_absolute() and base_hint_cur:
            p = Path(str(base_hint_cur)) / p
        p = p.resolve()
        p_norm_key = os.path.normcase(str(p))
        if depth_cur == _depth and top_norm_key is None:
            top_resolved_path = p
            top_norm_key = p_norm_key
            if work_cfg.get("_data_file_hydrated_key") == p_norm_key:
                return
        if p_norm_key in seen_cur:
            raise ValueError(f"data_file contains a cyclic JSON reference: {p.name}")

        verified_cache = work_cfg.get("_mcp_verified_json_cache")
        if isinstance(verified_cache, dict) and p_norm_key in verified_cache:
            payload = verified_cache[p_norm_key]
            if not isinstance(payload, dict):
                raise ValueError(f"data_file JSON root must be a dict: {p}")
        else:
            if os.environ.get("ORIGINSCI_MCP_CALL") == "1" and os.environ.get("ORIGINSCI_MCP_ALLOWED_ROOTS"):
                roots_raw = [Path(r).resolve() for r in os.environ["ORIGINSCI_MCP_ALLOWED_ROOTS"].split(os.pathsep) if r.strip()]
                if roots_raw:
                    inside_any = False
                    for r_ok in roots_raw:
                        try:
                            p.relative_to(r_ok)
                            inside_any = True
                            break
                        except ValueError:
                            continue
                    if not inside_any:
                        raise PermissionError(f"ERR_PATH_OUTSIDE_ROOT: data_file '{p}' escapes authorized MCP roots.")
            if not p.is_file():
                raise FileNotFoundError(f"data_file JSON not found: {p}")
            open_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(str(p), open_flags)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError(f"ERR_CONFIG_TAMPERED: data_file '{p.name}' must be a regular file.")
                with os.fdopen(fd, "rb") as fh:
                    fd = -1
                    raw_bytes = fh.read()
            finally:
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            staged_map = work_cfg.get("_mcp_staged_sha256s")
            if isinstance(staged_map, dict) and staged_map:
                norm_staged = {
                    os.path.normcase(str(Path(k_s).resolve())): str(v_s).strip().lower()
                    for k_s, v_s in staged_map.items()
                    if isinstance(k_s, str) and isinstance(v_s, str) and k_s.strip() and v_s.strip()
                }
                exp_sha = norm_staged.get(p_norm_key)
                if not exp_sha:
                    if os.environ.get("ORIGINSCI_MCP_CALL") == "1":
                        raise ValueError(f"ERR_CONFIG_TAMPERED: unstaged data_file '{p.name}' missing from _mcp_staged_sha256s.")
                else:
                    actual_sha = hashlib.sha256(raw_bytes).hexdigest().lower()
                    if not hmac.compare_digest(actual_sha, exp_sha):
                        raise ValueError(f"ERR_CONFIG_TAMPERED: data_file '{p.name}' failed SHA-256 verification.")
            payload = json.loads(raw_bytes.decode("utf-8-sig"))
            if not isinstance(payload, dict):
                raise ValueError(f"data_file JSON root must be a dict: {p}")

        for k, v in payload.items():
            if str(k) in _DATA_FILE_HYDRATE_KEYS and work_cfg.get(str(k)) is None:
                work_cfg[str(k)] = copy.deepcopy(v)
                if str(k) == "panels":
                    panels_base_dir = p.parent
                    panels_seen = seen_cur | {p_norm_key}
        nested_df = payload.get("data_file")
        if isinstance(nested_df, str) and nested_df.strip():
            _hydrate_from_path(nested_df, p.parent, depth_cur + 1, seen_cur | {p_norm_key})

    _hydrate_from_path(
        work_cfg.get("data_file"),
        work_cfg.get("_config_dir") or work_cfg.get("_source_dir"),
        _depth,
        _visited or frozenset(),
    )
    if top_resolved_path is not None and top_norm_key is not None:
        work_cfg["data_file"] = str(top_resolved_path)
        work_cfg["_data_file_hydrated_key"] = top_norm_key
    raw_panels_h = work_cfg.get("panels")
    if isinstance(raw_panels_h, list):
        eff_panel_base = str(panels_base_dir) if panels_base_dir is not None else (work_cfg.get("_config_dir") or work_cfg.get("_source_dir"))
        for p_item_h in raw_panels_h:
            if isinstance(p_item_h, dict) and isinstance(p_item_h.get("data_file"), str) and p_item_h["data_file"].strip():
                saved_ctx: Dict[str, Any] = {}
                added_ctx: List[str] = []
                if eff_panel_base is not None:
                    if "_config_dir" in p_item_h:
                        saved_ctx["_config_dir"] = p_item_h["_config_dir"]
                    else:
                        added_ctx.append("_config_dir")
                    p_item_h["_config_dir"] = eff_panel_base
                for ctx_k in ("_source_dir", "_mcp_staged_sha256s", "_mcp_verified_json_cache"):
                    if ctx_k not in p_item_h and work_cfg.get(ctx_k) is not None:
                        p_item_h[ctx_k] = work_cfg[ctx_k]
                        added_ctx.append(ctx_k)
                try:
                    hydrate_cfg_from_data_file(p_item_h, _depth=_depth + 1, _visited=panels_seen)
                finally:
                    for ctx_k in added_ctx:
                        p_item_h.pop(ctx_k, None)
                    for ctx_k, orig_v in saved_ctx.items():
                        p_item_h[ctx_k] = orig_v


def compile_config_to_figure_spec(
    cfg: Dict[str, Any],
    loaded_tables: Optional[Dict[str, Any]] = None,
    resolved_theme: Optional[Dict[str, Any]] = None,
) -> FigureSpec:
    """
    Compile a declarative `task_config` dictionary (and optional pre-loaded tables)
    into a validated `FigureSpec` dataclass instance.
    """
    if not isinstance(cfg, dict):
        raise TypeError(f"cfg must be a dict, got {type(cfg).__name__}")
    raw_mode = str(cfg.get("mode", "")).strip()
    if not raw_mode:
        raise ValueError("Configuration dictionary is missing required `mode` field.")
    resolved_mode = resolve_grammar_mode_alias(raw_mode)
    if resolved_mode is None:
        raise ValueError(
            f"Unsupported chart grammar mode {raw_mode!r}; expected one of {SUPPORTED_GRAMMAR_MODES}"
        )
    mode, implied_subtype = resolved_mode
    work_cfg = copy.deepcopy(cfg)
    hydrate_cfg_from_data_file(work_cfg)
    work_cfg["mode"] = mode
    if implied_subtype is not None:
        if mode == "roc_pr_curve":
            if not work_cfg.get("curve_kind"):
                work_cfg["curve_kind"] = implied_subtype
        elif not work_cfg.get("subtype"):
            work_cfg["subtype"] = implied_subtype

    # Resolve optional `paper_style` (path or inline dict) through the single style center
    raw_ps = work_cfg.get("paper_style")
    paper_style_norm: Optional[Dict[str, Any]] = None
    if raw_ps is not None and not (isinstance(raw_ps, dict) and not raw_ps):
        if (
            isinstance(resolved_theme, dict)
            and isinstance(resolved_theme.get("paper_style"), dict)
            and resolved_theme["paper_style"].get("_normalized") is True
        ):
            paper_style_norm = copy.deepcopy(resolved_theme["paper_style"])
        else:
            paper_style_norm = ot.load_paper_style(raw_ps, base_dir=work_cfg.get("_config_dir"))
        work_cfg["paper_style"] = paper_style_norm

    # Record explicit per-series overrides BEFORE paper_style hydration
    explicit_series_fields = _collect_explicit_series_fields(work_cfg, paper_style_norm)
    if paper_style_norm is not None:
        _hydrate_cfg_with_paper_style(work_cfg, paper_style_norm)

    # Strict 5-layer precedence:
    #   Engine Defaults < Base Theme (preset) < Paper Style < Journal Spec < Figure Style Overrides
    style_ov = work_cfg.get("style_overrides")
    if isinstance(resolved_theme, dict) and resolved_theme:
        theme = copy.deepcopy(resolved_theme)
        j_spec = (
            work_cfg.get("journal_spec")
            or theme.get("journal_spec")
            or (paper_style_norm.get("journal_spec") if paper_style_norm else None)
        )
        if j_spec:
            theme = ot.apply_journal_spec(theme, str(j_spec))
        runtime_spec = ot.resolve_runtime_spec(
            theme,
            paper_style=paper_style_norm,
            style_overrides=(style_ov if isinstance(style_ov, dict) else None),
            journal_spec=j_spec,
        )
    else:
        theme, runtime_spec, _exp_unused, _ps_unused = ot.resolve_style_bundle(
            work_cfg,
            base_dir=work_cfg.get("_config_dir"),
            validate_overrides=False,
        )
        j_spec = work_cfg.get("journal_spec") or (paper_style_norm.get("journal_spec") if paper_style_norm else None)

    fig_spec: Optional[FigureSpec] = None
    if mode == "bar_grouped_gradient":
        fig_spec = _compile_bar_grouped_gradient(work_cfg, theme, loaded_tables)
    elif mode == "bar_stacked":
        fig_spec = _compile_bar_stacked(work_cfg, theme, loaded_tables, force_100pct=False)
    elif mode == "bar_stacked_100pct":
        fig_spec = _compile_bar_stacked(work_cfg, theme, loaded_tables, force_100pct=True)
    elif mode == "dual_y_combo":
        fig_spec = _compile_dual_y_combo(work_cfg, theme, loaded_tables)
    elif mode == "curve_with_inset":
        fig_spec = _compile_curve_with_inset(work_cfg, theme, loaded_tables)
    elif mode == "electrochem_kinetics":
        fig_spec = _compile_electrochem_kinetics(work_cfg, theme, loaded_tables)
    elif mode == "contour_pseudocolor_2d":
        fig_spec = _compile_contour_pseudocolor_2d(work_cfg, theme, loaded_tables)
    elif mode == "chart_grammar":
        fig_spec = _compile_universal_chart_grammar(work_cfg, theme, loaded_tables)
    elif mode == "xy_fit_and_band":
        fig_spec = _compile_xy_fit_and_band(work_cfg, theme, loaded_tables)
    elif mode == "bode_dual_panel":
        fig_spec = _compile_bode_dual_panel(work_cfg, theme, loaded_tables)
    elif mode == "stat_distribution":
        fig_spec = _compile_stat_distribution_new(work_cfg, theme, loaded_tables)
    elif mode == "matrix_heatmap":
        fig_spec = _compile_matrix_heatmap_new(work_cfg, theme, loaded_tables)
    elif mode == "stat_bar_dot_sig":
        fig_spec = _compile_stat_bar_dot_sig(work_cfg, theme, loaded_tables)
    elif mode == "stat_violin_raincloud":
        fig_spec = _compile_stat_violin_raincloud(work_cfg, theme, loaded_tables)
    elif mode == "volcano_plot":
        fig_spec = _compile_volcano_plot(work_cfg, theme, loaded_tables)
    elif mode == "forest_ablation_plot":
        fig_spec = _compile_forest_ablation_plot(work_cfg, theme, loaded_tables)
    elif mode == "free_energy_diagram":
        fig_spec = _compile_free_energy_diagram(work_cfg, theme, loaded_tables)
    elif mode == "dose_response_4pl":
        fig_spec = _compile_dose_response_4pl(work_cfg, theme, loaded_tables)
    elif mode == "kaplan_meier_plot":
        fig_spec = _compile_kaplan_meier_plot(work_cfg, theme, loaded_tables)
    elif mode == "roc_pr_curve":
        fig_spec = _compile_roc_pr_curve(work_cfg, theme, loaded_tables)
    elif mode == "nmr_spectrum":
        fig_spec = _compile_nmr_spectrum(work_cfg, theme, loaded_tables)
    elif mode == "broken_axis_plot":
        fig_spec = _compile_broken_axis_plot(work_cfg, theme, loaded_tables)
    elif mode == "dual_x_optical_spectrum":
        fig_spec = _compile_dual_x_optical_spectrum(work_cfg, theme, loaded_tables)
    elif mode == "ternary_diagram":
        fig_spec = _compile_ternary_diagram(work_cfg, theme, loaded_tables)
    elif mode == "polar_radar_plot":
        fig_spec = _compile_polar_radar_plot(work_cfg, theme, loaded_tables)
    elif mode == "multi_track_profile":
        fig_spec = _compile_multi_track_profile(work_cfg, theme, loaded_tables)
    elif mode == "vector_quiver_field":
        fig_spec = _compile_vector_quiver_field(work_cfg, theme, loaded_tables)
    elif mode == "surface_4d_colormap":
        fig_spec = _compile_surface_4d_colormap(work_cfg, theme, loaded_tables)
    elif mode == "marginal_joint_lshape":
        fig_spec = _compile_marginal_joint_lshape(work_cfg, theme, loaded_tables)
    elif mode == "lshape_operando_triple":
        fig_spec = _compile_lshape_operando_triple(work_cfg, theme, loaded_tables)
    elif mode == "ridge_joyplot":
        fig_spec = _compile_ridge_joyplot(work_cfg, theme, loaded_tables)
    elif mode == "bubble_4d_scatter":
        fig_spec = _compile_bubble_4d_scatter(work_cfg, theme, loaded_tables)
    elif mode == "parity_residual_plot":
        fig_spec = _compile_parity_residual_plot(work_cfg, theme, loaded_tables)
    elif mode == "dumbbell_slope_plot":
        fig_spec = _compile_dumbbell_slope_plot(work_cfg, theme, loaded_tables)
    elif mode == "band_structure":
        fig_spec = _compile_band_structure(work_cfg, theme, loaded_tables)

    if fig_spec is None:
        raise ValueError(
            f"Unsupported chart grammar mode {raw_mode!r}; expected one of {SUPPORTED_GRAMMAR_MODES}"
        )

    if not work_cfg.get("style_preset") and theme.get("preset_id"):
        fig_spec.style_preset = str(theme["preset_id"])

    explicit_w = "width_mm" in work_cfg and work_cfg["width_mm"] is not None
    explicit_h = "height_mm" in work_cfg and work_cfg["height_mm"] is not None
    fig_spec.meta["_explicit_width_mm"] = explicit_w
    fig_spec.meta["_explicit_height_mm"] = explicit_h
    if explicit_w:
        fig_spec.width_mm = float(work_cfg["width_mm"])
    if explicit_h:
        fig_spec.height_mm = float(work_cfg["height_mm"])

    if j_spec:
        fig_spec.journal_spec = str(theme.get("journal_spec") or j_spec)
        if fig_spec.journal_spec != "presentation_4_3" and "width_mm" in theme and "height_mm" in theme:
            if not explicit_w:
                fig_spec.width_mm = float(theme["width_mm"])
            if not explicit_h:
                fig_spec.height_mm = float(theme["height_mm"])
    fig_spec.theme = theme

    matched_sample_ids = _reconcile_figure_spec_styles(
        fig_spec, theme, paper_style_norm, explicit_series_fields
    )

    fig_spec.meta["style_provenance"] = runtime_spec.get("_provenance", {})
    if paper_style_norm is not None:
        fig_spec.meta["paper_id"] = paper_style_norm["paper_id"]
        fig_spec.meta["paper_style_matched_samples"] = matched_sample_ids

    # Attach & solve unified v8.6 `layout` when specified (preserving 100% v8.4/v8.5 when omitted)
    if work_cfg.get("layout") is not None:
        layout_obj = (
            fig_spec.layout
            if fig_spec.layout is not None
            else LayoutSpec.from_dict(_normalize_layout_cfg_dict(work_cfg["layout"]))
        )
        if fig_spec.layout is None:
            fig_spec.layout = layout_obj
            _apply_layout_to_figure_spec(fig_spec, layout_obj)
            fig_spec.validate()
        if not fig_spec.journal_spec or fig_spec.journal_spec == "presentation_4_3":
            if not explicit_w:
                fig_spec.width_mm = round(float(runtime_spec.get("page_rect_w_in", 10.40)) * MM_PER_INCH, 2)
            if not explicit_h:
                fig_spec.height_mm = round(float(runtime_spec.get("page_rect_h_in", 7.80)) * MM_PER_INCH, 2)
        solved_plan = solve_figure_layout_inches(fig_spec, runtime_spec)
        fig_spec.meta["layout_plan"] = solved_plan.to_dict()

    # Stamp explicit_legend_style provenance when raw `cfg` (or `cfg["panels"][i]`) explicitly set `legend_style` or `show_legend=False`
    top_has_leg_style = "legend_style" in cfg and cfg["legend_style"] is not None
    top_hide_leg = cfg.get("show_legend") is False
    raw_cfg_panels = cfg.get("panels") if isinstance(cfg.get("panels"), list) else []
    for idx_pnl, pnl_sp in enumerate(fig_spec.panels):
        raw_p = raw_cfg_panels[idx_pnl] if (idx_pnl < len(raw_cfg_panels) and isinstance(raw_cfg_panels[idx_pnl], dict)) else {}
        raw_p_has = "legend_style" in raw_p and raw_p["legend_style"] is not None
        raw_p_hide = raw_p.get("show_legend") is False
        raw_p_show = raw_p.get("show_legend") is True
        if top_has_leg_style or raw_p_has or raw_p_hide or (top_hide_leg and not raw_p_has and not raw_p_show):
            if (raw_p_hide and not raw_p_has) or (top_hide_leg and not raw_p_has and not raw_p_show and not top_has_leg_style):
                pnl_sp.legend_style = "none"
            pnl_sp.meta["explicit_legend_style"] = True

    # Allow top-level `x_breaks`, `y_breaks`, and `linked_top_x` across any single-panel mode
    if fig_spec.panels:
        p0 = fig_spec.panels[0]
        if work_cfg.get("x_breaks") and not p0.x_axis.breaks:
            p0.x_axis.breaks = _normalize_axis_breaks(work_cfg["x_breaks"])
        if work_cfg.get("y_breaks") and not p0.y1_axis.breaks:
            p0.y1_axis.breaks = _normalize_axis_breaks(work_cfg["y_breaks"])
        if work_cfg.get("linked_top_x") and p0.x_axis.linked_top is None:
            p0.x_axis.linked_top = _normalize_linked_top(work_cfg["linked_top_x"])
        p0.validate()

    # Apply optional top-level/panel/axis non-data-altering visual helpers (`line_only`, `marker_every`, `y_headroom_pct`)
    top_line_only = bool(work_cfg.get("line_only", False))
    top_marker_every = _validate_marker_every(work_cfg.get("marker_every"), field_name="marker_every")
    top_y_headroom = _validate_y_headroom_pct(work_cfg.get("y_headroom_pct"), field_name="y_headroom_pct")
    y1_user_explicit = {i_p: (p_o.y1_axis.limits is not None) for i_p, p_o in enumerate(fig_spec.panels)}
    for pnl_sp in fig_spec.panels:
        if top_line_only or top_marker_every is not None:
            for ly_sp in pnl_sp.layers:
                if top_marker_every is not None and ly_sp.marker_every is None:
                    ly_sp.marker_every = top_marker_every
                for s_sp in ly_sp.series:
                    if top_line_only and ly_sp.mark in ("line_scatter", "line_band"):
                        s_sp.marker_style = "none"
                    if top_marker_every is not None and s_sp.marker_every is None:
                        s_sp.marker_every = top_marker_every
                if top_line_only and ly_sp.mark == "line_scatter" and ly_sp.series and all(s_sp.marker_style == "none" for s_sp in ly_sp.series):
                    ly_sp.origin_plot_type = 200
        for ax_key, ax_obj in (("y1", pnl_sp.y1_axis), ("y2", pnl_sp.y2_axis)):
            if ax_obj is None:
                continue
            eff_hr = ax_obj.y_headroom_pct if ax_obj.y_headroom_pct is not None else top_y_headroom
            if eff_hr is not None and ax_obj.y_headroom_pct is None:
                ax_obj.y_headroom_pct = eff_hr
            if eff_hr is not None and eff_hr > 0.0 and ax_obj.limits is None:
                ax_layers = [ly_sp for ly_sp in pnl_sp.layers if ly_sp.y_axis == ax_key]
                y_vals_lo: List[float] = []
                y_vals_hi: List[float] = []
                is_bar_ax = any("bar" in ly_sp.mark for ly_sp in ax_layers)
                is_100pct_ax = any(ly_sp.mark == "bar_stacked_100pct" for ly_sp in ax_layers)
                for ly_sp in ax_layers:
                    if ly_sp.mark in ("bar_stacked", "bar_stacked_100pct"):
                        if ly_sp.mark == "bar_stacked_100pct":
                            y_vals_lo.append(0.0)
                            y_vals_hi.append(100.0)
                        elif ly_sp.series and all(s_sp.y is not None for s_sp in ly_sp.series):
                            n_st = min(len(s_sp.y or []) for s_sp in ly_sp.series)
                            for ri in range(n_st):
                                tot = sum(float((s_sp.y or [0.0])[ri]) for s_sp in ly_sp.series if math.isfinite(float((s_sp.y or [0.0])[ri])))
                                y_vals_lo.append(min(0.0, tot))
                                y_vals_hi.append(tot)
                        continue
                    for s_sp in ly_sp.series:
                        if s_sp.y is not None:
                            for idx_y, yv in enumerate(s_sp.y):
                                if not math.isfinite(yv):
                                    continue
                                ev = 0.0
                                if s_sp.y_err is not None and idx_y < len(s_sp.y_err) and math.isfinite(s_sp.y_err[idx_y]):
                                    ev = abs(float(s_sp.y_err[idx_y]))
                                y_vals_lo.append(yv - ev)
                                y_vals_hi.append(yv + ev)
                        if s_sp.y_low is not None:
                            y_vals_lo.extend(v for v in s_sp.y_low if math.isfinite(v))
                        if s_sp.y_high is not None:
                            y_vals_hi.extend(v for v in s_sp.y_high if math.isfinite(v))
                if y_vals_lo and y_vals_hi:
                    d_min = min(y_vals_lo)
                    d_max = max(y_vals_hi)
                    is_inv_ax = bool(getattr(ax_obj, "invert", False))
                    if ax_obj.scale == "log10":
                        pos_lo = [v for v in y_vals_lo if v > 0.0]
                        if pos_lo and d_max > 0.0:
                            if is_inv_ax:
                                lo_lim = min(pos_lo) / (10.0 ** (0.35 * eff_hr / 20.0))
                                hi_lim = d_max * 1.1
                            else:
                                lo_lim = min(pos_lo) * 0.9
                                hi_lim = d_max * (10.0 ** (0.35 * eff_hr / 20.0))
                            if hi_lim > lo_lim > 0.0:
                                ax_obj.limits = (lo_lim, hi_lim)
                    else:
                        anchor_zero_ax = bool(
                            is_bar_ax or pnl_sp.align_zero or getattr(ax_obj, "align_zero", False)
                        )
                        if is_inv_ax:
                            if anchor_zero_ax and d_min >= 0.0:
                                lo_base = 0.0
                                d_min_eff = 0.0
                            else:
                                lo_base = d_min
                                d_min_eff = d_min
                            raw_sp_inv = d_max - d_min_eff
                            if raw_sp_inv > 0.0:
                                span = raw_sp_inv
                            else:
                                mag_inv = max(abs(d_max), abs(d_min_eff))
                                span = (mag_inv * 0.1) if mag_inv > 0.0 else 1.0
                            if anchor_zero_ax and d_max <= 0.0:
                                hi_base = 0.0
                                d_max_eff = 0.0
                            else:
                                hi_base = d_max if is_100pct_ax else (d_max + 0.04 * span)
                                # When align_zero anchors 0 on an inverted positive axis, scale visual-top
                                # headroom off `hi_base` so both dual-Y zero lines land at identical fraction h/(1+h).
                                d_max_eff = hi_base if (anchor_zero_ax and d_min >= 0.0) else d_max
                        else:
                            if anchor_zero_ax and d_min >= 0.0:
                                lo_base = 0.0
                                d_min_eff = 0.0
                            else:
                                raw_sp_tmp = d_max - d_min
                                if raw_sp_tmp > 0.0:
                                    span_tmp = raw_sp_tmp
                                else:
                                    mag_tmp = max(abs(d_max), abs(d_min))
                                    span_tmp = (mag_tmp * 0.1) if mag_tmp > 0.0 else 1.0
                                lo_base = d_min - 0.04 * span_tmp
                                d_min_eff = d_min
                            if anchor_zero_ax and d_max <= 0.0:
                                hi_base = 0.0
                                d_max_eff = 0.0
                            else:
                                hi_base = d_max
                                d_max_eff = d_max
                        lo_lim, hi_lim = expand_visual_top_headroom_bounds(
                            lo_base,
                            hi_base,
                            data_min=d_min_eff,
                            data_max=d_max_eff,
                            headroom_frac=(eff_hr / 100.0),
                            invert=is_inv_ax,
                            is_log=False,
                        )
                        if hi_lim > lo_lim:
                            ax_obj.limits = (float(lo_lim), float(hi_lim))

    # Jointly align dual-Y zero fractions per shared-Y group (so share_y="all"/"row"/share_y_with never drifts!)
    n_pnls = len(fig_spec.panels)
    if n_pnls > 0:
        parent_y = list(range(n_pnls))

        def _find_y(x: int) -> int:
            while parent_y[x] != x:
                parent_y[x] = parent_y[parent_y[x]]
                x = parent_y[x]
            return x

        def _union_y(a: int, b: int) -> None:
            ra, rb = _find_y(a), _find_y(b)
            if ra != rb:
                parent_y[rb] = ra

        share_y_mode = fig_spec.layout.share_y if fig_spec.layout is not None else "none"
        if share_y_mode == "all":
            for i_p in range(1, n_pnls):
                _union_y(0, i_p)
        elif share_y_mode == "row":
            by_row_span: Dict[Tuple[int, int], int] = {}
            for i_p, p_obj in enumerate(fig_spec.panels):
                rk = (p_obj.row, p_obj.row + p_obj.row_span)
                if rk in by_row_span:
                    _union_y(by_row_span[rk], i_p)
                else:
                    by_row_span[rk] = i_p
        pid_to_idx = {p_obj.panel_id: i_p for i_p, p_obj in enumerate(fig_spec.panels)}
        for i_p, p_obj in enumerate(fig_spec.panels):
            if p_obj.share_y_with and p_obj.share_y_with in pid_to_idx:
                _union_y(i_p, pid_to_idx[p_obj.share_y_with])

        y_grp_members: Dict[int, List[int]] = {}
        for i_p in range(n_pnls):
            y_grp_members.setdefault(_find_y(i_p), []).append(i_p)

        for grp_idxs in y_grp_members.values():
            grp_pnls = [fig_spec.panels[i_p] for i_p in grp_idxs]
            # Handle shared-Y auto y_headroom_pct across BOTH linear and log10 groups so re-solving layout_plan
            # never clips panels without headroom and never conflicts with a peer's explicit y1_axis.limits!
            if len(grp_pnls) >= 2:
                has_explicit_y1 = any(y1_user_explicit.get(i_p, False) for i_p in grp_idxs)
                if has_explicit_y1:
                    for i_p, p_g in zip(grp_idxs, grp_pnls):
                        if not y1_user_explicit.get(i_p, False):
                            p_g.y1_axis.limits = None
                else:
                    auto_y1s = [p_g.y1_axis.limits for p_g in grp_pnls if p_g.y1_axis.limits is not None]
                    if auto_y1s:
                        is_log_grp = any(p_g.y1_axis.scale == "log10" for p_g in grp_pnls)
                        all_los: List[float] = []
                        all_his: List[float] = []
                        for p_g in grp_pnls:
                            if p_g.y1_axis.limits is not None:
                                l0 = min(float(p_g.y1_axis.limits[0]), float(p_g.y1_axis.limits[1]))
                                l1 = max(float(p_g.y1_axis.limits[0]), float(p_g.y1_axis.limits[1]))
                                if (not is_log_grp) or (l0 > 0.0 and l1 > 0.0):
                                    all_los.append(l0)
                                    all_his.append(l1)
                            else:
                                _, (d_lo_g, d_hi_g) = compute_panel_data_bounds(p_g, "y1")
                                if math.isfinite(d_lo_g) and math.isfinite(d_hi_g):
                                    if (not is_log_grp) or (d_lo_g > 0.0 and d_hi_g > 0.0):
                                        all_los.append(float(d_lo_g))
                                        all_his.append(float(d_hi_g))
                        if all_los and all_his:
                            u_lo, u_hi = min(all_los), max(all_his)
                            for p_g in grp_pnls:
                                p_g.y1_axis.limits = (u_lo, u_hi)

            if any(p_g.y1_axis.scale == "log10" for p_g in grp_pnls):
                continue
            y1_invs = {bool(p_g.y1_axis.invert) for p_g in grp_pnls}
            if len(y1_invs) > 1:
                continue
            y1_inv_g = next(iter(y1_invs))
            y1_resolved_lims = [p_g.y1_axis.limits for p_g in grp_pnls if p_g.y1_axis.limits is not None]
            if not y1_resolved_lims:
                continue
            # Ensure existing explicit y1 limits in a shared-Y group are span-aware compatible before unifying
            y1_asc_set = [(min(float(l[0]), float(l[1])), max(float(l[0]), float(l[1]))) for l in y1_resolved_lims]
            if any(not axis_limits_match(a, y1_asc_set[0]) for a in y1_asc_set[1:]):
                continue
            y2_targets_g: List[Tuple[int, Tuple[float, float], bool]] = []
            for p_g_idx, p_g in enumerate(grp_pnls):
                if (
                    p_g.align_zero
                    and p_g.y2_axis is not None
                    and p_g.y2_axis.limits is not None
                    and p_g.y2_axis.scale != "log10"
                    and bool(p_g.y2_axis.invert) == y1_inv_g
                ):
                    y2_desc_g = float(p_g.y2_axis.limits[0]) > float(p_g.y2_axis.limits[1])
                    y2_targets_g.append((p_g_idx, p_g.y2_axis.limits, y2_desc_g))
            if not y2_targets_g:
                continue
            # Only update shared y1 at compile time if ALL panels in the group have resolved y1 limits (or group size == 1)
            if len(grp_pnls) > 1 and len(y1_resolved_lims) != len(grp_pnls):
                continue
            y1_final_g, y2_finals_g = align_shared_y1_with_y2_zero_bounds(
                y1_asc_set[0], [t[1] for t in y2_targets_g]
            )
            for p_g in grp_pnls:
                y1_desc_p = p_g.y1_axis.limits is not None and float(p_g.y1_axis.limits[0]) > float(p_g.y1_axis.limits[1])
                p_g.y1_axis.limits = (y1_final_g[1], y1_final_g[0]) if y1_desc_p else (y1_final_g[0], y1_final_g[1])
            for (p_g_idx, _orig_l2, y2_desc_g), y2_f in zip(y2_targets_g, y2_finals_g):
                p_g = grp_pnls[p_g_idx]
                assert p_g.y2_axis is not None
                p_g.y2_axis.limits = (y2_f[1], y2_f[0]) if y2_desc_g else (y2_f[0], y2_f[1])

    # Re-solve cached layout_plan AFTER headroom & shared-Y dual-Y zero alignment so layout_plan never goes stale!
    if fig_spec.layout is not None:
        solved_plan_final = solve_figure_layout_inches(fig_spec, runtime_spec)
        fig_spec.meta["layout_plan"] = solved_plan_final.to_dict()

    if isinstance(work_cfg.get("export"), dict) or work_cfg.get("trim_pad_px") is not None:
        fig_spec.meta["export_spec"] = ot.resolve_export_spec(work_cfg, journal_spec=fig_spec.journal_spec)
    if work_cfg.get("export_pdf") is not None:
        fig_spec.meta["export_pdf"] = bool(work_cfg["export_pdf"])
    if "locale" in work_cfg and "locale" not in fig_spec.meta:
        fig_spec.meta["locale"] = str(work_cfg["locale"])
    return fig_spec


def compile_chart_config(
    cfg: Dict[str, Any],
    theme: Optional[Dict[str, Any]] = None,
    loaded_tables: Optional[Dict[str, Any]] = None,
) -> FigureSpec:
    """Compile a declarative chart config with optional resolved theme dict as second argument."""
    return compile_config_to_figure_spec(cfg, loaded_tables=loaded_tables, resolved_theme=theme)


# Convenient public alias
compile_figure_spec = compile_config_to_figure_spec


_MODE_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "bar_grouped_gradient": {
        "mode": "bar_grouped_gradient",
        "style_preset": "style_publication_minimal",
        "title": "Raman_ID_IG_Gradient_Bar",
        "output_dir": "path/to/new_output_folder",
        "x_label": "",
        "y_label": "I_D / I_G",
        "color_scheme": "paired_semantic",
        "show_value_labels": True,
        "categories": ["Control", "Stage 1", "Stage 2", "Stage 3"],
        "series": [
            {
                "name": "I_D / I_G",
                "values": [0.94, 1.05, 1.18, 1.29],
                "y_err": [0.02, 0.03, 0.02, 0.03],
                "bar_roles": ["pristine", "control", "pulse", "pulse_strong"],
            }
        ],
    },
    "bar_stacked": {
        "mode": "bar_stacked",
        "style_preset": "style_publication_minimal",
        "title": "Overpotential_Component_Stack",
        "output_dir": "path/to/new_output_folder",
        "x_label": "",
        "y_label": "Voltage Drop (V)",
        "color_scheme": "sandwich_stack",
        "normalize_100": False,
        "categories": ["1 C", "2 C", "5 C", "10 C"],
        "stacks": [
            {"name": "Delta E_0", "role": "inert", "values": [0.08, 0.11, 0.14, 0.16]},
            {"name": "Delta E_slow", "role": "control", "values": [0.12, 0.16, 0.21, 0.24]},
            {"name": "Delta V_slow,pol", "role": "pulse", "values": [0.19, 0.27, 0.35, 0.42]},
            {"name": "Delta V_0,pol", "role": "pulse_strong", "values": [0.31, 0.46, 0.62, 0.74]},
        ],
    },
    "bar_stacked_100pct": {
        "mode": "bar_stacked_100pct",
        "style_preset": "style_publication_minimal",
        "title": "XPS_C1s_Functional_Groups_100Pct",
        "output_dir": "path/to/new_output_folder",
        "x_label": "",
        "y_label": "Area Fraction (%)",
        "color_scheme": "sandwich_stack",
        "categories": ["Control", "Stage 1", "Stage 2", "Stage 3"],
        "stacks": [
            {"name": "C-C / C=C", "role": "inert", "values": [38.4, 44.1, 51.5, 62.2]},
            {"name": "C-O", "role": "control", "values": [28.6, 25.5, 22.8, 17.9]},
            {"name": "C=O", "role": "pulse", "values": [22.0, 20.0, 17.7, 13.9]},
            {"name": "O-C=O", "role": "pulse_strong", "values": [11.0, 10.4, 8.0, 6.0]},
        ],
    },
    "dual_y_combo": {
        "mode": "dual_y_combo",
        "style_preset": "style_publication_minimal",
        "title": "XPS_Elemental_Line_and_Group_Stack_DualY",
        "output_dir": "path/to/new_output_folder",
        "align_zero": True,
        "categories": ["Control", "Stage 1", "Stage 2", "Stage 3"],
        "left_y": {
            "label": "Elemental Content (at.%)",
            "unit": "at.%",
            "geom": "line_scatter",
            "relevant_elements": ["O", "C"],
            "series": [
                {"name": "O (at.%)", "element": "O", "y": [31.2, 26.8, 21.3, 14.5], "color": "#A02333"},
                {"name": "C (at.%)", "element": "C", "y": [66.5, 70.1, 74.9, 82.8], "color": "#111111"},
            ],
        },
        "right_y": {
            "label": "C 1s Fraction (%)",
            "unit": "%",
            "geom": "bar_stacked_100pct",
            "axis_color": "#3E86DE",
            "stacks": [
                {"name": "C-C / C=C", "role": "inert", "values": [28.4, 34.1, 41.5, 58.2]},
                {"name": "C-O", "role": "control", "values": [38.8, 36.3, 32.4, 24.3]},
                {"name": "C=O / O-C=O", "role": "pulse", "values": [32.8, 29.6, 26.1, 17.5]},
            ],
        },
    },
    "curve_with_inset": {
        "mode": "curve_with_inset",
        "style_preset": "style_publication_minimal",
        "title": "EIS_Nyquist_With_HF_Inset",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Z' (Ohm)",
        "y_label": "-Z'' (Ohm)",
        "equal_aspect": True,
        "series": [
            {"name": "Baseline", "role": "control", "x": [2.1, 4.5, 9.8, 22.0, 48.0], "y": [0.2, 3.8, 7.2, 12.5, 28.0]},
            {"name": "Modified", "role": "pulse", "x": [1.8, 3.2, 6.1, 14.0, 31.0], "y": [0.15, 2.4, 4.3, 8.2, 19.5]},
        ],
        "insets": [
            {
                "inset_id": "hf_zoom",
                "mode": "zoom",
                "bbox_pct": [51.0, 44.0, 42.0, 42.0],
                "xlim": [0.0, 16.0],
                "ylim": [0.0, 12.0],
                "equal_aspect": True,
                "show_zoom_box": True,
            }
        ],
    },
    "electrochem_kinetics": {
        "mode": "electrochem_kinetics",
        "subtype": "pulse_align",
        "style_preset": "style_publication_minimal",
        "title": "High_Rate_Short_Pulse_Alignment",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Time (s)",
        "y_label": "Voltage (V)",
        "series": [
            {"name": "5 C Pulse", "role": "control", "x": [-0.5, 0.0, 0.02, 1.0, 2.0, 3.0], "y": [2.82, 2.82, 2.38, 2.24, 2.18, 2.66]},
            {"name": "15 C Pulse", "role": "pulse_strong", "x": [-0.5, 0.0, 0.02, 1.0, 2.0, 3.0], "y": [2.82, 2.82, 1.96, 1.74, 1.62, 2.54]},
        ],
        "guides": [
            {"kind": "hline", "value": 2.82, "label": "V_before", "color": "#6579BE"},
        ],
        "span_annotations": [
            {"kind": "span_v", "start": 2.82, "end": 1.96, "anchor_pos": 0.15, "label": "Delta V_0,app", "color": "#A02333"},
        ],
    },
    "electrochem_kinetics:galvanostatic_dqdv": {
        "mode": "electrochem_kinetics",
        "subtype": "galvanostatic_dqdv",
        "style_preset": "style_publication_minimal",
        "title": "Galvanostatic_Discharge_and_dQdV",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Specific Capacity (mAh g^-1)",
        "y_label": "Voltage (V)",
        "series": [
            {
                "name": "Sample 1 (0.1 C)",
                "role": "control",
                "x": [0.0, 80.0, 220.0, 480.0, 720.0, 840.0],
                "y": [3.10, 2.68, 2.58, 2.54, 2.42, 1.50],
            }
        ],
    },
    "electrochem_kinetics:ragone": {
        "mode": "electrochem_kinetics",
        "subtype": "ragone",
        "style_preset": "style_publication_minimal",
        "title": "Ragone_Power_vs_Energy_Demo",
        "output_dir": "path/to/new_output_folder",
        "x_scale": "log10",
        "y_scale": "log10",
        "x_label": "Power Density (W kg^-1)",
        "y_label": "Energy Density (Wh kg^-1)",
        "series": [
            {"name": "Sample 1", "role": "control", "x": [180.0, 900.0, 4500.0, 18000.0], "y": [2050.0, 1820.0, 1340.0, 620.0]},
            {"name": "Sample 2", "role": "pulse_strong", "x": [210.0, 1100.0, 6200.0, 42000.0], "y": [2180.0, 2040.0, 1790.0, 1360.0]},
        ],
    },
    "contour_pseudocolor_2d": {
        "mode": "contour_pseudocolor_2d",
        "style_preset": "style_publication_minimal",
        "title": "InSitu_DRT_Pseudocolor_Cloud",
        "output_dir": "path/to/new_output_folder",
        "x_label": "log_10(\\tau / s)",
        "y_label": "Pulse Step",
        "z_label": "\\gamma(\\tau) (Ohm)",
        "color_scheme": "pseudocolor_zero_white",
        "matrix_x": [-5.0, -4.0, -3.0, -2.0, -1.0],
        "matrix_y": [1, 2, 3, 4],
        "matrix_z": [
            [0.0, 1.2, 4.8, 1.5, 0.1],
            [0.0, 1.5, 5.6, 2.1, 0.2],
            [0.0, 1.9, 6.8, 2.9, 0.3],
            [0.0, 2.4, 8.1, 3.6, 0.4],
        ],
        "side_panel": {
            "position": "left",
            "x_label": "Voltage (V)",
            "y_label": "Pulse Step",
            "x": [2.75, 2.58, 2.39, 2.15],
            "y": [1, 2, 3, 4],
        },
    },
    "chart_grammar": {
        "mode": "chart_grammar",
        "style_preset": "style_publication_minimal",
        "title": "Multi_Panel_Declarative_Figure",
        "output_dir": "path/to/new_output_folder",
        "nrows": 1,
        "ncols": 2,
        "width_ratios": [1.0, 1.0],
        "panels": [
            {
                "panel_id": "panel_a",
                "tag": "a",
                "panel_mode": "bar_grouped_gradient",
                "y_label": "I_D / I_G",
                "categories": ["Control", "Stage 1", "Stage 2"],
                "series": [{"name": "I_D / I_G", "values": [0.94, 1.05, 1.18], "y_err": [0.02, 0.02, 0.03]}],
            },
            {
                "panel_id": "panel_b",
                "tag": "b",
                "panel_mode": "bar_stacked_100pct",
                "y_label": "C 1s Fraction (%)",
                "categories": ["Control", "Stage 1", "Stage 2"],
                "stacks": [
                    {"name": "C-C", "role": "inert", "values": [28.4, 34.1, 41.5]},
                    {"name": "C-O", "role": "control", "values": [38.8, 36.3, 32.4]},
                    {"name": "C=O", "role": "pulse", "values": [32.8, 29.6, 26.1]},
                ],
            },
        ],
    },
    "xy_fit_and_band": {
        "mode": "xy_fit_and_band",
        "style_preset": "style_publication_minimal",
        "title": "Capacity_vs_Rate_LinearFit",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Current Rate (mA g⁻¹)",
        "y_label": "Capacity (mAh g⁻¹)",
        "model": "linear",
        "color": "#3E86DE",
        "band_alpha": 0.20,
        "subtype": "scatter_fit",
        "x": [0.1, 0.2, 0.5, 1.0, 2.0, 5.0],
        "y": [310.0, 298.0, 275.0, 251.0, 220.0, 183.0],
    },
    "bode_dual_panel": {
        "mode": "bode_dual_panel",
        "style_preset": "style_publication_minimal",
        "title": "EIS_Bode_Plot",
        "output_dir": "path/to/new_output_folder",
        "color_scheme": "sequential_blue_red",
        "series": [
            {
                "name": "Fresh",
                "freq": [100000.0, 10000.0, 1000.0, 100.0, 10.0, 1.0, 0.1],
                "z_mag": [1.5, 2.1, 5.3, 18.4, 62.1, 145.0, 310.0],
                "phase": [2.1, 5.8, 22.4, 48.6, 71.2, 83.4, 88.1],
            }
        ],
    },
    "stat_distribution": {
        "mode": "stat_distribution",
        "style_preset": "style_publication_minimal",
        "title": "Capacity_Distribution_Groups",
        "output_dir": "path/to/new_output_folder",
        "x_label": "",
        "y_label": "Capacity (mAh g⁻¹)",
        "subtype": "box_jitter",
        "color_scheme": "sequential_blue_red",
        "series": [
            {"name": "Control", "y": [302.0, 308.0, 311.0, 305.0, 299.0]},
            {"name": "Stage 1", "y": [285.0, 291.0, 295.0, 288.0, 280.0]},
            {"name": "Stage 2", "y": [260.0, 268.0, 272.0, 264.0, 255.0]},
        ],
    },
    "matrix_heatmap": {
        "mode": "matrix_heatmap",
        "style_preset": "style_publication_minimal",
        "title": "Correlation_Matrix",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Condition",
        "y_label": "Parameter",
        "color_scheme": "diverging_blue_white_red",
        "center_zero": True,
        "show_value_labels": True,
        "value_format": ".2f",
        "series": [
            {
                "name": "corr_matrix",
                "matrix_x": ["Control", "Stage 1", "Stage 2"],
                "matrix_y": ["Capacity", "ID/IG", "O_frac"],
                "matrix_z": [
                    [1.00, -0.82, -0.91],
                    [-0.82, 1.00,  0.74],
                    [-0.91, 0.74,  1.00],
                ],
            }
        ],
    },
    "stat_bar_dot_sig": {
        "mode": "stat_bar_dot_sig",
        "style_preset": "style_publication_minimal",
        "title": "Bio_Treatment_Bar_Dot_Significance",
        "output_dir": "path/to/new_output_folder",
        "y_label": "Relative Expression (a.u.)",
        "error_bar": "SD",
        "p_adjust": "fdr_bh",
        "locale": "en",
        "groups": {
            "Control": [1.02, 0.96, 1.05, 0.99, 1.01, 0.98],
            "Low Dose": [1.42, 1.35, 1.51, 1.48, 1.39, 1.44],
            "High Dose": [2.15, 2.28, 2.04, 2.19, 2.31, 2.12],
        },
    },
    "stat_violin_raincloud": {
        "mode": "stat_violin_raincloud",
        "style_preset": "style_arial_clean",
        "title": "Cell_Cluster_Violin_OkabeIto",
        "output_dir": "path/to/new_output_folder",
        "y_label": "Fluorescence Intensity (a.u.)",
        "color_scheme": "okabe_ito",
        "show_stats": True,
        "locale": "en",
        "groups": {
            "Cluster 1": [12.1, 13.4, 11.8, 12.9, 14.0, 12.5, 13.1, 11.9],
            "Cluster 2": [18.5, 19.2, 17.6, 20.1, 18.9, 19.5, 18.0, 19.8],
            "Cluster 3": [15.2, 14.8, 16.1, 15.6, 14.5, 15.9, 16.4, 15.0],
        },
    },
    "volcano_plot": {
        "mode": "volcano_plot",
        "style_preset": "style_arial_clean",
        "title": "Transcriptome_Volcano_Plot",
        "output_dir": "path/to/new_output_folder",
        "x_label": "log_2 Fold Change",
        "y_label": "-log_10(FDR)",
        "fc_cutoff": 1.0,
        "p_cutoff": 0.01,
        "top_n_labels": 6,
        "locale": "en",
        "genes": ["Gene A1", "Gene B2", "Gene C3", "Gene D4"],
        "log2fc": [-2.4, -0.3, 0.4, 2.8],
        "pval": [1.2e-6, 0.42, 0.18, 3.5e-8],
    },
    "forest_ablation_plot": {
        "mode": "forest_ablation_plot",
        "style_preset": "style_arial_clean",
        "title": "Model_Ablation_Forest_CI",
        "output_dir": "path/to/new_output_folder",
        "x_label": "\\g(D)AUROC (95% CI)",
        "null_value": 0.0,
        "locale": "en",
        "items": [
            {"name": "Full Model", "estimate": 0.000, "ci_low": -0.008, "ci_high": 0.008},
            {"name": "w/o Attention", "estimate": -0.042, "ci_low": -0.056, "ci_high": -0.028},
            {"name": "w/o Pretrain", "estimate": -0.078, "ci_low": -0.095, "ci_high": -0.061},
        ],
    },
    "free_energy_diagram": {
        "mode": "free_energy_diagram",
        "style_preset": "style_publication_minimal",
        "title": "OER_Free_Energy_Profile",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Reaction Coordinate",
        "y_label": "Free Energy \\g(D)\\i(G) (eV)",
        "step_labels": ["*", "*OH", "*O", "*OOH", "O_2"],
        "locale": "en",
        "pathways": [
            {"name": "Catalyst 1", "role": "control", "steps": [0.00, 0.92, 2.38, 3.65, 4.92]},
            {"name": "Catalyst 2", "role": "pulse", "steps": [0.00, 1.15, 2.52, 3.80, 4.92]},
        ],
    },
    "dose_response_4pl": {
        "mode": "dose_response_4pl",
        "style_preset": "style_publication_minimal",
        "title": "Inhibitor_Dose_Response_4PL",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Concentration (nM)",
        "y_label": "Cell Viability (%)",
        "locale": "en",
        "series": [
            {
                "name": "Compound 1",
                "role": "pulse",
                "x": [0.1, 1.0, 3.0, 10.0, 30.0, 100.0, 1000.0, 10000.0],
                "y": [98.5, 95.2, 86.4, 64.1, 35.8, 14.2, 5.8, 4.9],
            },
            {
                "name": "Compound 2",
                "role": "control",
                "x": [0.1, 1.0, 3.0, 10.0, 30.0, 100.0, 1000.0, 10000.0],
                "y": [99.1, 98.4, 96.8, 93.1, 85.0, 68.5, 22.4, 7.6],
            },
        ],
    },
    "kaplan_meier_plot": {
        "mode": "kaplan_meier_plot",
        "style_preset": "style_arial_clean",
        "title": "Clinical_Survival_Kaplan_Meier",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Time (months)",
        "y_label": "Survival Probability",
        "show_ci": True,
        "show_censor": True,
        "show_risk_table": True,
        "locale": "en",
        "groups": [
            {
                "name": "Targeted Therapy",
                "role": "pulse",
                "time": [3.0, 6.0, 8.5, 11.0, 14.0, 17.5, 20.0, 22.0, 24.0, 24.0],
                "event": [1, 0, 1, 0, 1, 0, 0, 1, 0, 0],
            },
            {
                "name": "Standard Care",
                "role": "control",
                "time": [1.5, 3.5, 5.0, 6.5, 8.0, 9.5, 12.0, 15.0, 18.0, 24.0],
                "event": [1, 1, 1, 0, 1, 1, 1, 1, 0, 1],
            },
        ],
    },
    "roc_pr_curve": {
        "mode": "roc_pr_curve",
        "curve_kind": "roc",
        "style_preset": "style_arial_clean",
        "title": "Classifier_ROC_Comparison",
        "output_dir": "path/to/new_output_folder",
        "show_optimal_point": True,
        "locale": "en",
        "models": [
            {
                "name": "Multimodal GNN",
                "role": "pulse",
                "y_true": [0, 0, 0, 0, 0, 1, 1, 1, 1, 1],
                "y_score": [0.08, 0.15, 0.24, 0.38, 0.52, 0.48, 0.71, 0.84, 0.91, 0.96],
            },
            {
                "name": "Linear Baseline",
                "role": "control",
                "y_true": [0, 0, 0, 0, 0, 1, 1, 1, 1, 1],
                "y_score": [0.12, 0.29, 0.44, 0.61, 0.68, 0.35, 0.55, 0.64, 0.79, 0.88],
            },
        ],
    },
    "nmr_spectrum": {
        "mode": "nmr_spectrum",
        "style_preset": "style_publication_minimal",
        "title": "Proton_NMR_400MHz_Spectrum",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Chemical Shift \\g(d) (ppm)",
        "y_label": "Intensity (a.u.)",
        "locale": "en",
        "series": [
            {
                "name": "1H NMR (400 MHz)",
                "x": [8.0, 7.32, 7.26, 7.20, 4.20, 4.12, 4.04, 1.35, 1.26, 1.17, 0.5],
                "y": [0.01, 0.32, 0.95, 0.31, 0.25, 0.68, 0.24, 0.38, 0.88, 0.36, 0.01],
                "integrals": [
                    {"ppm_range": [7.15, 7.38], "label": "2H"},
                    {"ppm_range": [4.00, 4.25], "label": "2H"},
                    {"ppm_range": [1.12, 1.40], "label": "3H"},
                ],
            }
        ],
        "peaks": [
            {"ppm": 7.26, "label": "Ar-H (m)"},
            {"ppm": 4.12, "label": "-OCH_2- (q)"},
            {"ppm": 1.26, "label": "-CH_3 (t)"},
        ],
    },
    "broken_axis_plot": {
        "mode": "broken_axis_plot",
        "style_preset": "style_publication_minimal",
        "title": "Bimodal_Time_Regime_Broken_X",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Reaction Time (s)",
        "y_label": "Conversion (%)",
        "x_limits": [0.0, 3600.0],
        "x_breaks": [{"from": 12.0, "to": 1200.0, "position_pct": 48.0}],
        "locale": "en",
        "series": [
            {
                "name": "Catalyst A",
                "role": "pulse",
                "x": [0.5, 2.0, 5.0, 10.0, 1400.0, 2200.0, 3400.0],
                "y": [12.0, 34.0, 58.0, 71.0, 86.0, 93.0, 97.5],
            },
            {
                "name": "Control",
                "role": "control",
                "x": [0.5, 2.0, 5.0, 10.0, 1400.0, 2200.0, 3400.0],
                "y": [4.0, 11.0, 21.0, 29.0, 48.0, 59.0, 66.0],
            },
        ],
    },
    "dual_x_optical_spectrum": {
        "mode": "dual_x_optical_spectrum",
        "style_preset": "style_publication_minimal",
        "title": "UV_Vis_Dual_Wavelength_Energy",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Wavelength \\g(l) (nm)",
        "y_label": "Absorbance (a.u.)",
        "linked_top_x": {"label": "Photon Energy (eV)", "formula": "1239.84193/x"},
        "locale": "en",
        "series": [
            {
                "name": "Perovskite Film",
                "role": "pulse",
                "x": [350.0, 420.0, 500.0, 600.0, 720.0, 780.0, 850.0],
                "y": [1.85, 1.52, 1.18, 0.89, 0.64, 0.12, 0.03],
            }
        ],
    },
    "ternary_diagram": {
        "mode": "ternary_diagram",
        "style_preset": "style_publication_minimal",
        "title": "Ternary_Composition_Phase_Map",
        "output_dir": "path/to/new_output_folder",
        "component_labels": ["Component A (wt%)", "Component B (wt%)", "Component C (wt%)"],
        "locale": "en",
        "series": [
            {
                "name": "Single Phase",
                "role": "control",
                "a": [70.0, 62.0, 55.0, 48.0],
                "b": [15.0, 22.0, 25.0, 32.0],
                "c": [15.0, 16.0, 20.0, 20.0],
                "marker_style": "circle",
            },
            {
                "name": "Two Phase",
                "role": "pulse",
                "a": [25.0, 20.0, 15.0],
                "b": [45.0, 50.0, 55.0],
                "c": [30.0, 30.0, 30.0],
                "marker_style": "open_circle",
            },
        ],
    },
    "polar_radar_plot": {
        "mode": "polar_radar_plot",
        "subtype": "polar",
        "style_preset": "style_publication_minimal",
        "title": "Radiation_Anisotropy_Polar_Pattern",
        "output_dir": "path/to/new_output_folder",
        "y_label": "Normalized Gain",
        "locale": "en",
        "series": [
            {
                "name": "TE Mode",
                "role": "pulse",
                "theta": [0.0, 45.0, 90.0, 135.0, 180.0, 225.0, 270.0, 315.0, 360.0],
                "r": [0.95, 0.68, 0.22, 0.65, 0.94, 0.66, 0.21, 0.69, 0.95],
            }
        ],
    },
    "polar_radar_plot:radar": {
        "mode": "polar_radar_plot",
        "subtype": "radar",
        "style_preset": "style_arial_clean",
        "title": "Benchmark_Multi_Metric_Radar",
        "output_dir": "path/to/new_output_folder",
        "categories": ["Accuracy", "Speed", "Memory", "Robustness", "Calibration", "Transfer"],
        "locale": "en",
        "series": [
            {"name": "Proposed Model", "role": "pulse", "y": [0.94, 0.86, 0.82, 0.91, 0.89, 0.88]},
            {"name": "Baseline Model", "role": "control", "y": [0.81, 0.78, 0.74, 0.72, 0.76, 0.69]},
        ],
    },
    "multi_track_profile": {
        "mode": "multi_track_profile",
        "style_preset": "style_arial_clean",
        "title": "Water_Column_Multi_Track_Profile",
        "output_dir": "path/to/new_output_folder",
        "depth_label": "Depth (m)",
        "depth_invert": True,
        "locale": "en",
        "horizons": [{"depth_start": 25.0, "depth_end": 42.0, "label": "Thermocline"}],
        "tracks": [
            {
                "name": "Temperature",
                "x_label": "Temp. (degC)",
                "color": "#D84B5C",
                "x": [24.2, 23.8, 19.5, 14.2, 10.8, 8.9],
                "depth": [0.0, 15.0, 30.0, 45.0, 75.0, 100.0],
            },
            {
                "name": "Salinity",
                "x_label": "Salinity (PSU)",
                "color": "#2B6CB0",
                "x": [34.1, 34.2, 34.6, 34.9, 35.1, 35.2],
                "depth": [0.0, 15.0, 30.0, 45.0, 75.0, 100.0],
            },
            {
                "name": "Dissolved O2",
                "x_label": "DO (mg L^-1)",
                "color": "#009E73",
                "x": [7.8, 7.6, 6.1, 4.8, 4.2, 3.9],
                "depth": [0.0, 15.0, 30.0, 45.0, 75.0, 100.0],
            },
        ],
    },
    "vector_quiver_field": {
        "mode": "vector_quiver_field",
        "style_preset": "style_publication_minimal",
        "title": "Vortex_Velocity_Quiver_Map",
        "output_dir": "path/to/new_output_folder",
        "x_label": "x (mm)",
        "y_label": "y (mm)",
        "z_label": "|V| (m s^-1)",
        "color_scheme": "viridis",
        "compute_magnitude_bg": True,
        "locale": "en",
        "x": [-1.0, 0.0, 1.0, -1.0, 0.0, 1.0, -1.0, 0.0, 1.0],
        "y": [-1.0, -1.0, -1.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
        "u": [1.0, 1.0, 1.0, 0.0, 0.0, 0.0, -1.0, -1.0, -1.0],
        "v": [-1.0, 0.0, 1.0, -1.0, 0.0, 1.0, -1.0, 0.0, 1.0],
    },
    "surface_4d_colormap": {
        "mode": "surface_4d_colormap",
        "sub_type": "surface_projection",
        "style_preset": "style_publication_minimal",
        "title": "DRT_4D_Relaxation_Surface",
        "output_dir": "path/to/new_output_folder",
        "x_label": "log10(tau / s)",
        "y_label": "SOC (%)",
        "z_label": "gamma(tau) (Ohm)",
        "c_label": "eta (mV)",
        "color_scheme": "viridis",
        "locale": "en",
        "matrix_x": [-3.0, -2.0, -1.0, 0.0, 1.0],
        "matrix_y": [10.0, 30.0, 50.0, 70.0, 90.0],
        "matrix_z": [
            [0.08, 0.42, 0.25, 0.12, 0.04],
            [0.10, 0.55, 0.36, 0.18, 0.05],
            [0.12, 0.48, 0.62, 0.28, 0.07],
            [0.09, 0.35, 0.85, 0.45, 0.11],
            [0.07, 0.24, 1.05, 0.68, 0.16],
        ],
        "matrix_c": [
            [26.0, 29.0, 32.0, 35.0, 38.0],
            [34.0, 37.0, 40.0, 43.0, 46.0],
            [42.0, 45.0, 48.0, 52.0, 55.0],
            [51.0, 54.0, 58.0, 62.0, 65.0],
            [60.0, 64.0, 68.0, 72.0, 76.0],
        ],
    },
    "marginal_joint_lshape": {
        "mode": "marginal_joint_lshape",
        "style_preset": "style_publication_minimal",
        "title": "MLIP_Energy_Parity_LShape",
        "output_dir": "path/to/new_output_folder",
        "x_label": "DFT Energy (meV/atom)",
        "y_label": "MLIP Energy (meV/atom)",
        "parity_line": True,
        "show_ellipse": True,
        "locale": "en",
        "series": [
            {
                "name": "Train",
                "x": [-4.2, -3.5, -2.8, -2.1, -1.4, -0.7, 0.1, 0.8],
                "y": [-4.15, -3.48, -2.75, -2.12, -1.35, -0.68, 0.08, 0.82],
                "color": "#2B6CB0",
            },
            {
                "name": "Test",
                "x": [-3.9, -3.0, -2.3, -1.6, -0.9, -0.2, 0.5],
                "y": [-3.82, -2.92, -2.38, -1.52, -0.96, -0.15, 0.58],
                "color": "#D84B5C",
            },
        ],
    },
    "lshape_operando_triple": {
        "mode": "lshape_operando_triple",
        "style_preset": "style_publication_minimal",
        "title": "Operando_XRD_LShape",
        "output_dir": "path/to/new_output_folder",
        "x_label": "2Theta (deg.)",
        "y_label": "Time (h)",
        "z_label": "Intensity (a.u.)",
        "right_x_label": "Voltage (V)",
        "color_scheme": "viridis",
        "locale": "en",
        "matrix_x": [18.0, 18.5, 19.0, 19.5, 20.0],
        "matrix_y": [0.0, 1.0, 2.0, 3.0, 4.0],
        "matrix_z": [
            [0.2, 0.9, 0.4, 0.1, 0.1],
            [0.2, 0.7, 0.7, 0.2, 0.1],
            [0.1, 0.4, 0.9, 0.5, 0.2],
            [0.1, 0.2, 0.6, 0.9, 0.3],
            [0.1, 0.1, 0.3, 1.0, 0.5],
        ],
        "right_series": [
            {"name": "Voltage", "x": [3.2, 3.6, 3.9, 4.1, 4.3], "y": [0.0, 1.0, 2.0, 3.0, 4.0], "color": "#111111"}
        ],
    },
    "ridge_joyplot": {
        "mode": "ridge_joyplot",
        "style_preset": "style_publication_minimal",
        "title": "InSitu_Peak_Evolution_Ridgeline",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Raman Shift (cm^-1)",
        "color_scheme": "viridis",
        "overlap": 0.42,
        "locale": "en",
        "curves": [
            {"name": "3.2 V", "x": [1320, 1340, 1360, 1380, 1400], "y": [0.1, 0.6, 1.0, 0.4, 0.1]},
            {"name": "3.8 V", "x": [1320, 1340, 1360, 1380, 1400], "y": [0.1, 0.4, 0.95, 0.65, 0.15]},
            {"name": "4.3 V", "x": [1320, 1340, 1360, 1380, 1400], "y": [0.1, 0.2, 0.55, 1.0, 0.35]},
        ],
    },
    "bubble_4d_scatter": {
        "mode": "bubble_4d_scatter",
        "style_preset": "style_publication_minimal",
        "title": "Battery_Pareto_4D_Bubble",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Specific Energy (Wh/kg)",
        "y_label": "Specific Power (W/kg)",
        "size_label": "Cycle Life",
        "c_label": "Retention (%)",
        "color_scheme": "viridis",
        "locale": "en",
        "x": [180, 240, 310, 360, 410],
        "y": [420, 490, 540, 510, 460],
        "size": [10, 15, 22, 18, 12],
        "color_value": [86.0, 91.5, 95.2, 93.0, 88.4],
    },
    "parity_residual_plot": {
        "mode": "parity_residual_plot",
        "style_preset": "style_publication_minimal",
        "title": "Tafel_Fit_and_Residual",
        "output_dir": "path/to/new_output_folder",
        "x_label": "log10(j / mA cm^-2)",
        "y_label": "Overpotential (mV)",
        "residual_label": "Residual (mV)",
        "locale": "en",
        "x": [-2.0, -1.5, -1.0, -0.5, 0.0],
        "y": [42.0, 68.0, 99.0, 126.0, 157.0],
        "y_fit": [40.5, 69.5, 98.5, 127.5, 156.5],
    },
    "dumbbell_slope_plot": {
        "mode": "dumbbell_slope_plot",
        "variant": "dumbbell",
        "style_preset": "style_publication_minimal",
        "title": "Impedance_Before_After_Aging",
        "output_dir": "path/to/new_output_folder",
        "x_label": "Impedance (Ohm cm^2)",
        "categories": ["R_0", "R_SEI", "R_ct", "R_w"],
        "before_label": "Fresh",
        "after_label": "500 Cycles",
        "x_before": [1.8, 3.2, 6.4, 4.1],
        "x_after": [2.4, 5.8, 11.2, 5.3],
        "locale": "en",
    },
    "band_structure": {
        "mode": "band_structure",
        "style_preset": "style_semiconductor",
        "journal_spec": "nature_single_89mm",
        "title": "Electronic_Band_Structure",
        "output_dir": "path/to/new_output_folder",
        "energy_reference": "fermi_relative",
        "energy_unit": "eV",
        "y_limits": [-4.0, 4.0],
        "fermi_line": True,
        "k_path": {
            "tick_positions": [0.0, 0.58, 1.0, 1.67],
            "tick_labels": ["Γ", "M", "K", "Γ"],
            "dividers": True,
        },
        "k": [0.0, 0.29, 0.58, 0.79, 1.0, 1.335, 1.67],
        "bands": [
            [-2.4, -1.9, -1.2, -0.9, -0.6, -1.5, -2.4],
            [-1.1, -0.8, -0.4, -0.2, -0.1, -0.6, -1.1],
            [1.6, 1.3, 1.1, 1.0, 0.9, 1.25, 1.6],
            [2.8, 2.5, 2.2, 2.1, 2.0, 2.4, 2.8],
        ],
        "gap": {"mode": "off"},
        "locale": "en",
    },
}


def generate_mode_template(mode: str) -> Dict[str, Any]:
    """
    Return a standard JSON-ready configuration template dictionary for `init-template`
    across all Chart Grammar modes (including cross-science modes and kinetics/radar subtypes).
    """
    resolved = resolve_grammar_mode_alias(mode)
    if resolved is None:
        raise ValueError(
            f"Unknown chart grammar template mode {mode!r}; supported: {list(_MODE_TEMPLATES.keys())}"
        )
    canon_mode, implied_sub = resolved
    sub_key = f"{canon_mode}:{implied_sub}" if implied_sub else canon_mode
    lookup = sub_key if sub_key in _MODE_TEMPLATES else canon_mode
    if lookup not in _MODE_TEMPLATES:
        raise ValueError(
            f"Unknown chart grammar template mode {mode!r}; supported: {list(_MODE_TEMPLATES.keys())}"
        )
    tpl = copy.deepcopy(_MODE_TEMPLATES[lookup])
    if implied_sub and lookup == canon_mode:
        if canon_mode == "roc_pr_curve":
            tpl["curve_kind"] = implied_sub
        else:
            tpl["subtype"] = implied_sub
    return tpl


def build_data_contract_starter_template(
    *,
    style_preset: str = "style_publication_minimal",
    data_source: str = "./processed_data.csv",
) -> Dict[str, Any]:
    """Return the clean single-table CSV/Excel `data` + `export` starter config for `chart_grammar --data-contract`."""
    return {
        "mode": "chart_grammar",
        "title": "Dataset_Figure",
        "output_dir": "./out_figure",
        "style_preset": str(style_preset or "style_publication_minimal"),
        "journal_spec": "presentation_4_3",
        "data": {
            "source": str(data_source or "./processed_data.csv"),
            "x": "x_col",
            "y": "y_col",
            "group": "sample_id",
            "x_unit": "",
            "y_unit": "",
            "y_error": None,
            "error_type": "sd",
            "mark": "line_scatter",
        },
        "export": {
            "formats": ["tif", "pdf"],
            "dpi": 300,
            "compression": "lzw",
            "crop": "tight_in_page",
            "build_opju": True,
        },
    }
