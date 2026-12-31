"""
origin_renderer.py - Universal OriginPro (2018-2026+ & legacy 9.0-2017 fallback) Native Multi-Chart Rendering Engine.

Renders declarative `chart_grammar.FigureSpec` specifications directly inside headless OriginPro
and exports publication-ready 300 DPI lossless LZW RGB `.tif` (plus optional `.png`/`.pdf` and `<=960 px` QA `.jpg` previews)
via `origin_compat` + native `expGraph`, with zero dependency on `matplotlib` and zero `GraphObject` overlines.
"""
from __future__ import annotations

import contextlib
import functools
import io
import math
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import chart_grammar as cg
import layout_solver as ls
import origin_builder as ob
import origin_compat as oc
import origin_domain_builders as _odb
import origin_project_io as pio
import origin_theme as ot
import tabular_core as tc

import origin_native_ops as _onops

# Re-export unified bar-gradient, publication-export, & native project/layout operations
apply_origin_bar_gradient_and_label = ob.apply_origin_bar_gradient_and_label
export_origin_publication_figures = ob.export_origin_publication_figures
_sanitize_file_stem = _onops._sanitize_file_stem
_sanitize_origin_short_name = _onops._sanitize_origin_short_name
_norm_axis_target = _onops._norm_axis_target
_build_axis_targets_from_graph_snap = _onops._build_axis_targets_from_graph_snap
_build_opju_snapshot = _onops._build_opju_snapshot
_tracked_origin_session = _onops._tracked_origin_session
apply_origin_extension_plan = _onops.apply_origin_extension_plan
render_template_origin = _onops.render_template_origin
update_existing_origin = _onops.update_existing_origin
compose_figure_origin = _onops.compose_figure_origin
export_compose_opju = _onops.export_compose_opju
sync_compose_layout = _onops.sync_compose_layout
export_opju_to_ppt_ole = _onops.export_opju_to_ppt_ole


# ---------------------------------------------------------------------------
# v8.7 Per-Graph Render Metadata, Post-Render `opju_snapshot`, & L3 Extension
# (Shared in-place with `OriginSessionContext.graph_render_meta` so session
# resets always clear stale graph render metadata.)
# ---------------------------------------------------------------------------

_GRAPH_RENDER_META: Dict[str, Dict[str, Any]] = ob._GRAPH_RENDER_META


def _clear_graph_render_meta() -> None:
    _GRAPH_RENDER_META.clear()
    _CUSTOM_TICK_BINDINGS.clear()


def _record_graph_render_meta(
    graph_name: str,
    panel_layers: Dict[str, Dict[str, Any]],
    axis_targets: List[Dict[str, Any]],
) -> None:
    if not graph_name:
        return
    _GRAPH_RENDER_META[str(graph_name)] = {
        "panel_layers": {str(k): dict(v) for k, v in panel_layers.items()},
        "axis_targets": [dict(t) for t in axis_targets],
    }


def _compute_colorbar_right_margin_in(
    *,
    has_title: bool,
    tick_pt: float,
    title_pt: float,
    max_tick_chars: int = 4,
    bar_w_in: Optional[float] = None,
) -> float:
    """
    Compute physical inches required to the right of a plot box for a native `SPECTRUM1` colorbar,
    its tick labels, optional 90-deg rotated title, and safe outer page edge padding (preventing
    right-edge or tight-crop clipping across `nature_single_89mm`..`presentation_4_3`).
    """
    s_f = max(0.22, float(title_pt) / 28.0)
    gap_in = max(0.06, 0.14 * s_f)
    bw_in = float(bar_w_in) if bar_w_in is not None else max(0.09, 0.24 * s_f)
    tk_w_in = max(0.14, (0.62 * max(2, int(max_tick_chars)) + 0.65) * float(tick_pt) / 72.0)
    tit_w_in = (max(0.16, 1.85 * float(title_pt) / 72.0) + max(0.06, 0.12 * s_f)) if has_title else 0.0
    edge_pad_in = max(0.08, 0.18 * s_f)
    return round(gap_in + bw_in + tk_w_in + tit_w_in + edge_pad_in, 4)


def _compute_error_bar_label_y_offset(
    err_val: float,
    *,
    y_span: float,
    box_h_in: float,
    eff_phys_pt: float,
    min_off: int = 24,
    max_off: int = 320,
) -> int:
    """Compute Origin `PosColumn=3` outward `YOffset` (% of font height) clearing an error bar cap."""
    e_abs = abs(float(err_val))
    if not math.isfinite(e_abs) or e_abs <= 0.0:
        return 14
    err_pt_h = (e_abs / max(abs(float(y_span)), 1e-6)) * max(float(box_h_in), 1.0) * 72.0
    return min(int(max_off), max(int(min_off), int(round((err_pt_h / max(float(eff_phys_pt), 6.0)) * 100.0 + 34.0))))


def _python_fmt_to_origin_fmt(fmt: Optional[str]) -> str:
    if not fmt:
        return ".2"
    s = str(fmt).strip()
    if s.startswith("."):
        return s
    m = re.search(r"\.(\d+)[fFgGeE]", s)
    if m:
        return f".{m.group(1)}"
    if "d" in s:
        return ".0"
    return ".2"


_ORIGIN_ESC_WRAP_RE = re.compile(r"\\(?:[igb+\-]|g)\(([^()]*)\)")


def _visible_origin_label_len(text: str) -> int:
    """Estimate visible character count after stripping Origin rich-text escape wrappers."""
    s = str(text or "")
    for _ in range(3):
        nxt = _ORIGIN_ESC_WRAP_RE.sub(r"\1", s)
        if nxt == s:
            break
        s = nxt
    return len(s.strip())


def _format_origin_cat_tick_text(raw_text: str) -> str:
    """Convert scientific categorical/heatmap tick labels (`tau`, `R_ct`, `sigma_e`, `E_1/2`) into Origin rich text."""
    s = str(raw_text or "").strip()
    if not s:
        return ""
    if any(tok in s for tok in ("\\-(", "\\+(", "\\g(", "\\i(")):
        return s
    s = ot.convert_unicode_scripts_to_origin(s)
    s = s.replace("$", "").replace("\\mathrm", "")
    # Greek words / Unicode symbols (uppercase high-symmetry k-point symbols before lowercase)
    greek_map = (
        (r"(?:\\Gamma|Γ|\bGamma\b)", r"\\g(G)"),
        (r"(?:\\Sigma|Σ|\bSigma\b)", r"\\g(S)"),
        (r"(?:\\Lambda|Λ|\bLambda\b)", r"\\g(L)"),
        (r"(?:\\Pi|Π|\bPi\b)", r"\\g(P)"),
        (r"(?:\\Phi|Φ|\bPhi\b)", r"\\g(F)"),
        (r"(?:\\Psi|Ψ|\bPsi\b)", r"\\g(Y)"),
        (r"(?:\\Theta|Θ|\bTheta\b)", r"\\g(Q)"),
        (r"(?:\\Delta|Δ|\bDelta\b)", r"\\g(D)"),
        (r"(?:\\tau|τ|\btau\b)", r"\\g(t)"),
        (r"(?:\\sigma|σ|\bsigma\b)", r"\\g(s)"),
        (r"(?:\\gamma|γ|\bgamma\b)", r"\\g(g)"),
        (r"(?:\\theta|θ|\btheta\b)", r"\\g(q)"),
        (r"(?:\\delta|δ|\bdelta\b)", r"\\g(d)"),
        (r"(?:\\lambda|λ|\blambda\b)", r"\\g(l)"),
        (r"(?:\\mu|μ|\bmu\b)", r"\\g(m)"),
        (r"(?:\\eta|η|\beta\b)", r"\\g(h)"),
        (r"(?:\\alpha|α|\balpha\b)", r"\\g(a)"),
        (r"(?:\\beta|β|\bbeta\b)", r"\\g(b)"),
        (r"(?:\\omega|ω|\bomega\b)", r"\\g(w)"),
        (r"(?:\\Omega|Ω|\bOhm\b)", r"\\g(W)"),
    )
    # Apply subscripts/superscripts first while token boundaries around `_` are intact
    s = re.sub(r"\^\{([^}]+)\}", r"\\+(\1)", s)
    s = re.sub(r"\^(-?\d+(?:/\d+)?)", r"\\+(\1)", s)
    s = re.sub(r"_\{([^}]+)\}", r"\\-(\1)", s)
    s = re.sub(r"\b([A-Za-z0-9]+)_([A-Za-z0-9,+/.-]+)\b", r"\1\\-(\2)", s)
    for pat, repl in greek_map:
        s = re.sub(pat, lambda _m, r=repl: r.replace("\\\\", "\\"), s)
    s = re.sub(r"\{\s*([^}]*)\s*\}", r"\1", s)
    return s


def _format_origin_guide_text(raw_text: str) -> str:
    """Convert scientific guide/span labels (`Delta V_0,app`, `ΔVslow`, `cm^-1`, `Al₂O₃`, `g⁻¹`) into clean Origin rich text."""
    s = str(raw_text or "").strip()
    if not s:
        return ""
    s = ot.convert_unicode_scripts_to_origin(s)
    s = s.replace("$", "").replace("\\mathrm", "")
    s = s.replace("\\Delta", "\\g(D)").replace("Δ", "\\g(D)")
    s = re.sub(r"\bDelta\s*", lambda _: "\\g(D)", s)
    s = s.replace("\\tau", "\\g(t)").replace("τ", "\\g(t)")
    s = s.replace("\\gamma", "\\g(g)").replace("γ", "\\g(g)")
    s = s.replace("\\theta", "\\g(q)").replace("θ", "\\g(q)")
    s = s.replace("\\delta", "\\g(d)").replace("δ", "\\g(d)")
    s = s.replace("\\lambda", "\\g(l)").replace("λ", "\\g(l)")
    s = s.replace("\\mu", "\\g(m)").replace("μ", "\\g(m)")
    s = s.replace("\\ddagger", "‡").replace("\\ddag", "‡")
    s = re.sub(r"\bOhm\b", lambda _: "\\g(W)", s)
    s = s.replace("pulse_end", "pulse,end")

    s = re.sub(r"\^\{([^}]+)\}", r"\\+(\1)", s)
    s = re.sub(r"\^(-?\d+)", r"\\+(\1)", s)
    s = re.sub(r"_\{([^}]+)\}", r"\\-(\1)", s)
    s = re.sub(
        r"\b([VEI])_(0,app|slow,app|0,pol|slow,pol|total,app|rec,app|before|instant|pulse,end|final)\b",
        r"\1\\-(\2)",
        s,
    )
    s = re.sub(r"\b([VE])(0,app|slow,app|0,pol|slow,pol)\b", r"\1\\-(\2)", s)
    s = re.sub(r"\b([A-Za-z0-9]+)_([A-Za-z0-9,+-]+)\b", r"\1\\-(\2)", s)
    s = re.sub(r"\{\s*([^}]*)\s*\}", r"\1", s)
    return s


def _line_style_code(style_name: str) -> int:
    s = str(style_name or "solid").strip().lower()
    if s in ("dashed", "dash", "--"):
        return 1
    if s in ("dotted", "dot", ":"):
        return 2
    if s in ("dashdot", "-."):
        return 3
    return 0


def _marker_cmd_and_interior(marker_style: str) -> Tuple[Optional[int], int]:
    """
    Map declarative marker names to `(shape_code, fill_mode)` (`shape_code`: `1=Sq, 2=Circle, 3=UpTri, 4=DownTri, 5=Diamond`;
    `fill_mode`: `1=Solid`, `2=Open`). Note: Origin's `Plot.symbol_interior` (`SetNumProp('symbol.interior')`) uses 0-based
    Origin C codes (`0=Solid ●`, `1=Open white-fill ○`), NOT LabTalk `-kf`'s 1-based codes.
    """
    m = str(marker_style or "none").strip().lower()
    if m in ("none", "", "false"):
        return None, 1
    if m in ("circle_open", "open_circle", "o_open"):
        return 2, 2
    if m in ("sphere_3d", "sphere", "ball", "3d", "circle_solid", "circle", "o"):
        return 2, 1
    if m in ("square", "s", "square_solid"):
        return 1, 1
    if m in ("square_open",):
        return 1, 2
    if m in ("triangle_up", "triangle", "^"):
        return 3, 1
    if m in ("triangle_down", "v"):
        return 4, 1
    if m in ("diamond", "d"):
        return 5, 1
    return 2, 1


def _resolve_1d_equal_aspect_bounds_and_step(
    panel: cg.PanelSpec,
    xs: Sequence[float],
    ys: Sequence[float],
    target_ratio: float = 4.0 / 3.0,
) -> Tuple[Tuple[float, float], Tuple[float, float], Optional[float]]:
    """
    Resolve isometric `X_span : Y_span == target_ratio` (`4:3` on standard `6.40 x 4.80 in` frame) bounds
    and shared `major_step` for 1D `panel.equal_aspect=True` charts (EIS Nyquist).
    - Auto-infer (`limits is None`): `(0, 4*step)` x `(0, 3*step)` with shared `step`.
    - Explicit `4:3` limits (within 2%): preserve exact `limits` and `major_step`.
    - Legacy square `(0, L)` x `(0, L)` or non-`4:3` limits: adapt cleanly to `4:3` without clipping any data point.
    """
    x_lim_in = panel.x_axis.limits
    y_lim_in = panel.y1_axis.limits
    user_step = panel.x_axis.major_step or panel.y1_axis.major_step
    xs_eff = [float(v) for v in xs if v is not None and math.isfinite(float(v))]
    ys_eff = [float(v) for v in ys if v is not None and math.isfinite(float(v))]
    x_tp_eq = [
        float(v)
        for v in (getattr(panel.x_axis, "tick_positions", None) or [])
        if v is not None and math.isfinite(float(v))
    ]
    if x_tp_eq:
        xs_eff.extend(x_tp_eq)
    y_tp_eq = [
        float(v)
        for v in (getattr(panel.y1_axis, "tick_positions", None) or [])
        if v is not None and math.isfinite(float(v))
    ]
    if y_tp_eq:
        ys_eff.extend(y_tp_eq)

    if x_lim_in is None and y_lim_in is None:
        has_neg_eq = (bool(xs_eff) and min(xs_eff) < 0.0) or (bool(ys_eff) and min(ys_eff) < 0.0)
        if not has_neg_eq:
            if abs(target_ratio - (4.0 / 3.0)) <= 0.03:
                xb, yb, st = cg.compute_isometric_4_3_bounds(xs_eff, ys_eff)
                # Explicit quantitative tick_positions are hard boundary requirements — NEVER allow Nyquist high-Y cap to clip them!
                req_x_tp = max(x_tp_eq) if x_tp_eq else 0.0
                req_y_tp = max(y_tp_eq) if y_tp_eq else 0.0
                if (x_tp_eq and xb[1] < req_x_tp - 1e-12) or (y_tp_eq and yb[1] < req_y_tp - 1e-12):
                    st = cg.pick_iso_4_3_step(max(xb[1], req_x_tp), max(yb[1], req_y_tp))
                    xb = (0.0, round(4.0 * st, 6))
                    yb = (0.0, round(3.0 * st, 6))
                return xb, yb, (float(user_step) if (user_step and user_step > 0) else st)
            max_x_e = max(xs_eff, default=1.0)
            max_y_e = max(ys_eff, default=1.0)
            need_y = max(max_y_e, max_x_e / max(target_ratio, 1e-6)) * 1.10
            st = ob.compute_nice_linear_step(0.0, need_y, max_ticks=5) or (need_y / 4.0 if need_y > 0.0 else 1.0)
            top = max(st, math.ceil(need_y / st) * st) if st > 0.0 else 1.0
            return (0.0, top * target_ratio), (0.0, top), st
        x0_e = min(xs_eff) if xs_eff else 0.0
        x1_e = max(xs_eff) if xs_eff else 1.0
        y0_e = min(ys_eff) if ys_eff else 0.0
        y1_e = max(ys_eff) if ys_eff else 1.0
        raw_dx = x1_e - x0_e
        raw_dy = y1_e - y0_e
        ref_sp = max(raw_dx, raw_dy)
        if ref_sp <= 0.0:
            mag_e = max(abs(x0_e), abs(y0_e))
            ref_sp = (1e-6 * mag_e) if mag_e > 0.0 else 1.0
        if raw_dx <= 0.0:
            hx = 0.5 * ref_sp * target_ratio
            x0_e, x1_e = x0_e - hx, x1_e + hx
        if raw_dy <= 0.0:
            hy = 0.5 * ref_sp / max(target_ratio, 1e-12)
            y0_e, y1_e = y0_e - hy, y1_e + hy
        dx_e = x1_e - x0_e
        dy_e = y1_e - y0_e
        if dx_e / dy_e < target_ratio:
            need_dx = dy_e * target_ratio
            pad_x = 0.5 * (need_dx - dx_e)
            x0_e -= pad_x
            x1_e += pad_x
        else:
            need_dy = dx_e / max(target_ratio, 1e-12)
            pad_y = 0.5 * (need_dy - dy_e)
            y0_e -= pad_y
            y1_e += pad_y
        st_neg = float(user_step) if (user_step and user_step > 0) else ob.compute_nice_linear_step(x0_e, x1_e, max_ticks=5)
        return (x0_e, x1_e), (y0_e, y1_e), st_neg

    if x_lim_in is not None:
        x0, x1 = float(min(x_lim_in)), float(max(x_lim_in))
    elif xs_eff:
        xmin_e, xmax_e = min(xs_eff), max(xs_eff)
        if xmin_e >= 0.0:
            x0 = 0.0
            x1 = xmax_e + 0.08 * xmax_e if xmax_e > 0.0 else 1.0
        else:
            sp_x = xmax_e - xmin_e
            pad_x = (0.08 * sp_x) if sp_x > 0.0 else (0.08 * abs(xmin_e))
            x0 = xmin_e - pad_x
            x1 = xmax_e + pad_x
    else:
        x0, x1 = 0.0, 1.0

    if y_lim_in is not None:
        y0, y1 = float(min(y_lim_in)), float(max(y_lim_in))
    elif ys_eff:
        ymin_e, ymax_e = min(ys_eff), max(ys_eff)
        if ymin_e >= 0.0:
            y0 = 0.0
            y1 = ymax_e + 0.08 * ymax_e if ymax_e > 0.0 else 1.0
        else:
            sp_y = ymax_e - ymin_e
            pad_y = (0.08 * sp_y) if sp_y > 0.0 else (0.08 * abs(ymin_e))
            y0 = ymin_e - pad_y
            y1 = ymax_e + pad_y
    else:
        y0, y1 = 0.0, 1.0

    raw_dx2 = x1 - x0
    raw_dy2 = y1 - y0
    ref_sp2 = max(raw_dx2, raw_dy2)
    if ref_sp2 <= 0.0:
        mag2 = max(abs(x0), abs(y0))
        ref_sp2 = (1e-6 * mag2) if mag2 > 0.0 else 1.0
    if raw_dx2 <= 0.0:
        hx2 = 0.5 * ref_sp2 * target_ratio
        x0, x1 = x0 - hx2, x1 + hx2
    if raw_dy2 <= 0.0:
        hy2 = 0.5 * ref_sp2 / max(target_ratio, 1e-12)
        y0, y1 = y0 - hy2, y1 + hy2
    dx = x1 - x0
    dy = y1 - y0
    if abs((dx / dy) - target_ratio) <= 0.02 * target_ratio:
        st_keep = float(user_step) if (user_step and user_step > 0) else ob.compute_nice_linear_step(x0, x1, max_ticks=5)
        return (x0, x1), (y0, y1), st_keep

    # Adapt legacy square or non-4:3 limits to exact `target_ratio` without clipping any data point or custom tick
    min_all_x = float(min(xs_eff)) if xs_eff else x0
    max_all_x = float(max(xs_eff)) if xs_eff else x1
    min_all_y = float(min(ys_eff)) if ys_eff else y0
    max_all_y = float(max(ys_eff)) if ys_eff else y1
    if abs(target_ratio - (4.0 / 3.0)) <= 0.03 and abs(x0) < 1e-9 and abs(y0) < 1e-9 and min_all_x >= 0.0 and min_all_y >= 0.0:
        # Only shrink Y to `0.75 * x1` when Y limits were omitted or explicitly legacy-square `(0, L) x (0, L)`
        # AND every data point AND custom tick position fits inside without clipping.
        is_legacy_square = (
            x_lim_in is not None
            and y_lim_in is not None
            and abs(x1 - y1) <= 1e-9 * max(abs(x1), abs(y1), 1.0)
        )
        if (y_lim_in is None or is_legacy_square) and ys_eff and max_all_x <= x1 and max_all_y <= 0.75 * x1 * 0.96 and (x1 / 4.0) in cg.ISO_4_3_STEPS:
            st = x1 / 4.0
            return (0.0, round(4.0 * st, 6)), (0.0, round(3.0 * st, 6)), st
        if (4.0 / 3.0) * y1 + 1e-9 >= x1 and (y1 / 3.0) in cg.ISO_4_3_STEPS:
            st = y1 / 3.0
            return (0.0, round(4.0 * st, 6)), (0.0, round(3.0 * st, 6)), st
        st = cg.pick_iso_4_3_step(x1, y1)
        return (0.0, round(4.0 * st, 6)), (0.0, round(3.0 * st, 6)), st

    if dx / dy < target_ratio:
        need_dx = target_ratio * dy
        if x0 < 0.0:
            extra_x = 0.5 * (need_dx - dx)
            nx0, nx1 = x0 - extra_x, x1 + extra_x
        else:
            nx0, nx1 = x0, x0 + need_dx
        st = ob.compute_nice_linear_step(nx0, nx1, max_ticks=5)
        return (nx0, nx1), (y0, y1), st
    need_dy = dx / max(target_ratio, 1e-12)
    if y0 < 0.0:
        extra_y = 0.5 * (need_dy - dy)
        ny0, ny1 = y0 - extra_y, y1 + extra_y
    else:
        ny0, ny1 = y0, y0 + need_dy
    st = ob.compute_nice_linear_step(x0, x1, max_ticks=5)
    return (x0, x1), (ny0, ny1), st


def _infer_panel_xy_bounds(
    panel: cg.PanelSpec,
    y_axis_filter: str = "y1",
    reserve_top_legend_space: bool = False,
    *,
    rect_pct: Optional[Tuple[float, float, float, float]] = None,
    page_w_in: Optional[float] = None,
    page_h_in: Optional[float] = None,
    base_legend_pt: Optional[float] = None,
    all_leg: Optional[Sequence[Tuple[Any, ...]]] = None,
) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    xs: List[float] = []
    ys: List[float] = []
    has_100_stack = False
    has_forest_ci = False
    forest_has_text = False

    for ly in panel.layers:
        if ly.y_axis != y_axis_filter:
            continue
        if ly.mark == "bar_stacked_100pct":
            has_100_stack = True
            ys.extend([0.0, 100.0])
            n_c = len(ly.categories or (ly.series[0].y if ly.series and ly.series[0].y else []))
            if n_c > 0:
                xs.extend([0.4, float(n_c) + 0.6])
            continue
        if ly.mark == "bar_stacked":
            if ly.series and all(s.y for s in ly.series):
                n_pts = len(ly.series[0].y or [])
                totals = [sum((s.y or [0.0])[i] for s in ly.series) for i in range(n_pts)]
                ys.extend([0.0] + totals)
                xs.extend([0.4, float(n_pts) + 0.6])
            continue
        if ly.mark in ("stat_distribution", "stat_box_jitter", "violin_box"):
            n_g = len(ly.series)
            if n_g > 0:
                xs.extend([0.4, float(n_g) + 0.6])
            for s in ly.series:
                if s.y:
                    v_arr = [float(v) for v in s.y if v is not None and math.isfinite(float(v))]
                    if v_arr:
                        ys.extend(v_arr)
                        if ly.mark == "violin_box" and len(v_arr) >= 2:
                            sd_v = float(np.std(v_arr, ddof=1))
                            ys.extend([min(v_arr) - 0.35 * sd_v, max(v_arr) + 0.35 * sd_v])
            continue
        if ly.mark == "bar_dot_error":
            n_g = len(ly.categories) if ly.categories else len(ly.series)
            if n_g > 0:
                xs.extend([0.4, float(n_g) + 0.6])
            ys.append(0.0)
            for s in ly.series:
                if s.y:
                    ys.extend([float(v) for v in s.y])
                    if s.y_err:
                        ys.extend([float(yv) + float(ev) for yv, ev in zip(s.y, s.y_err)])
                        ys.extend([float(yv) - float(ev) for yv, ev in zip(s.y, s.y_err)])
                raw_pts = s.meta.get("raw_points")
                if isinstance(raw_pts, (list, tuple)):
                    for rp in raw_pts:
                        if isinstance(rp, (int, float)):
                            ys.append(float(rp))
                        elif isinstance(rp, (list, tuple)):
                            ys.extend([float(vv) for vv in rp if isinstance(vv, (int, float))])
            continue
        if ly.mark == "forest_ci":
            has_forest_ci = True
            for s in ly.series:
                if ly.show_value_labels or s.show_value_labels:
                    forest_has_text = True
                if s.x:
                    xs.extend([float(xv) for xv in s.x if isinstance(xv, (int, float))])
                for ci_k in ("ci_low", "ci_high"):
                    ci_seq = s.meta.get(ci_k)
                    if isinstance(ci_seq, (list, tuple)):
                        xs.extend([float(cv) for cv in ci_seq if isinstance(cv, (int, float))])
                k_items = len(s.y or s.x or ly.categories or [])
                if k_items > 0:
                    ys.extend([0.4, float(k_items) + 0.6])
            for g in panel.guides:
                if g.kind == "vline" and g.value is not None:
                    xs.append(float(g.value))
            continue
        if ly.mark == "dumbbell_slope":
            for s in ly.series:
                if s.x:
                    xs.extend([float(xv) for xv in s.x if isinstance(xv, (int, float))])
                if s.meta.get("baseline") is not None:
                    xs.append(float(s.meta["baseline"]))
                k_items = len(s.y or s.x or ly.categories or [])
                if k_items > 0:
                    ys.extend([0.4, float(k_items) + 0.6])
            continue
        if ly.mark == "ridge_joyplot":
            for s in ly.series:
                if s.x:
                    xs.extend([float(xv) for xv in s.x if isinstance(xv, (int, float))])
                if s.y:
                    ys.extend([float(yv) for yv in s.y if isinstance(yv, (int, float))])
                if s.meta.get("baseline_y") is not None:
                    ys.append(float(s.meta["baseline_y"]))
            continue
        if ly.mark == "bubble_4d":
            for s in ly.series:
                if s.x:
                    xv_b = [float(xv) for xv in s.x if isinstance(xv, (int, float))]
                    if xv_b:
                        x_sp_b = ls._scale_safe_positive_span(max(xv_b) - min(xv_b), *xv_b)
                        xs.extend([min(xv_b) - 0.08 * x_sp_b, max(xv_b) + 0.08 * x_sp_b])
                if s.y:
                    yv_b = [float(yv) for yv in s.y if isinstance(yv, (int, float))]
                    if yv_b:
                        y_sp_b = ls._scale_safe_positive_span(max(yv_b) - min(yv_b), *yv_b)
                        ys.extend([min(yv_b) - 0.08 * y_sp_b, max(yv_b) + 0.08 * y_sp_b])
            continue
        if ly.mark == "energy_step":
            n_m = len(ly.categories) if ly.categories else max((len(s.y or []) for s in ly.series), default=2)
            hw_e = float(ly.style_overrides.get("plateau_half_width", 0.28))
            xs.extend([1.0 - hw_e - 0.25, float(n_m) + hw_e + 0.25])
            for s in ly.series:
                if s.y:
                    ys.extend([float(v) for v in s.y])
                for seg_key in ("connector_segments", "ts_segments"):
                    for _sx_p, sy_p in (s.meta.get(seg_key) or []):
                        ys.extend([float(vv) for vv in sy_p if isinstance(vv, (int, float))])
            continue
        if ly.mark == "km_step":
            for s in ly.series:
                if s.x:
                    xs.extend([float(xv) for xv in s.x if isinstance(xv, (int, float))])
                if s.y:
                    ys.extend([float(yv) for yv in s.y if isinstance(yv, (int, float))])
                if s.y_low:
                    ys.extend([float(yv) for yv in s.y_low if isinstance(yv, (int, float))])
                if s.y_high:
                    ys.extend([float(yv) for yv in s.y_high if isinstance(yv, (int, float))])
            ar_tbl = panel.meta.get("at_risk_table")
            if isinstance(ar_tbl, dict) and ar_tbl.get("times"):
                xs.extend([float(tv) for tv in ar_tbl["times"] if isinstance(tv, (int, float))])
            continue
        if ly.mark == "vector_quiver":
            for s in ly.series:
                xv_q = [float(v) for v in (s.x or []) if isinstance(v, (int, float))]
                yv_q = [float(v) for v in (s.y or []) if isinstance(v, (int, float))]
                xs.extend(xv_q)
                ys.extend(yv_q)
                xe_q = s.meta.get("x_end")
                ye_q = s.meta.get("y_end")
                if isinstance(xe_q, (list, tuple)) and isinstance(ye_q, (list, tuple)):
                    xs.extend([float(v) for v in xe_q if isinstance(v, (int, float))])
                    ys.extend([float(v) for v in ye_q if isinstance(v, (int, float))])
            continue
        if ly.mark in ("contour_pseudocolor", "matrix_heatmap") and ly.series:
            s0 = ly.series[0]
            if ly.mark == "matrix_heatmap" and s0.matrix_z is not None:
                z_arr_tmp = np.asarray(s0.matrix_z, dtype=float)
                if z_arr_tmp.ndim == 2:
                    xs.extend([0.5, float(z_arr_tmp.shape[1]) + 0.5])
                    ys.extend([0.5, float(z_arr_tmp.shape[0]) + 0.5])
                continue
            if s0.matrix_x:
                xs.extend([float(min(s0.matrix_x)), float(max(s0.matrix_x))])
            if s0.matrix_y:
                try:
                    ym = [float(v) for v in s0.matrix_y]
                    ys.extend([min(ym), max(ym)])
                except (TypeError, ValueError):
                    ys.extend([1.0, float(len(s0.matrix_y))])
            continue

        for s in ly.series:
            if s.y:
                ys.extend(s.y)
                if s.y_err:
                    ys.extend([yv + ev for yv, ev in zip(s.y, s.y_err)])
                    ys.extend([yv - ev for yv, ev in zip(s.y, s.y_err)])
                if s.y_high:
                    ys.extend(s.y_high)
                if s.y_low:
                    ys.extend(s.y_low)
            if s.x:
                num_x = [float(xv) for xv in s.x if isinstance(xv, (int, float)) and not isinstance(xv, bool)]
                if len(num_x) == len(s.x):
                    xs.extend(num_x)
                else:
                    xs.extend([0.4, float(len(s.x)) + 0.6])
            elif ly.categories:
                xs.extend([0.4, float(len(ly.categories)) + 0.6])

    # Include slope_triangle guide vertices in xs/ys so reference triangles never clip
    for g in panel.guides:
        if g.kind == "slope_triangle" and g.axis == y_axis_filter and g.x is not None and g.y is not None:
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
                is_ly = (panel.y2_axis.scale == "log10") if (y_axis_filter == "y2" and panel.y2_axis) else (panel.y1_axis.scale == "log10")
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

    # Include significance bracket heights + >=12% headroom guard in ys
    sig_bracket_ys = [
        float(g.value)
        for g in panel.guides
        if g.kind == "sig_bracket" and g.axis == y_axis_filter and g.value is not None
    ]
    if sig_bracket_ys:
        max_sig_y = max(sig_bracket_ys)
        min_base_y = min(ys) if ys else 0.0
        raw_sig_sp = max(max_sig_y - min(0.0, min_base_y), (max(ys) - min_base_y) if ys else 0.0)
        base_span = ls._scale_safe_positive_span(raw_sig_sp, max_sig_y, min_base_y)
        ys.append(max_sig_y + 0.14 * base_span)

    has_2d_mat = any(ly.mark in ("contour_pseudocolor", "matrix_heatmap") for ly in panel.layers)
    has_stat_any = any(ly.mark in ("stat_distribution", "stat_box_jitter", "violin_box") for ly in panel.layers)
    if (
        panel.equal_aspect
        and not has_2d_mat
        and not has_stat_any
        and not has_forest_ci
        and y_axis_filter == "y1"
        and panel.x_axis.scale != "log10"
        and panel.y1_axis.scale != "log10"
    ):
        eq_xb, eq_yb, _ = _resolve_1d_equal_aspect_bounds_and_step(panel, xs, ys)
        return eq_xb, eq_yb

    if panel.x_axis.limits is not None:
        x_bounds = (float(min(panel.x_axis.limits)), float(max(panel.x_axis.limits)))
    elif (panel.x_axis.axis_kind == "categorical" and panel.x_axis.categories) or has_stat_any:
        n_c = len(panel.x_axis.categories) if panel.x_axis.categories else max((len(ly.series) for ly in panel.layers), default=1)
        rc_x = ot.compute_nice_axis_range(1.0, float(max(1, n_c)), axis_kind="categorical", n_categories=max(1, n_c))
        x_bounds = (float(rc_x["from"]), float(rc_x["to"]))
    elif xs:
        x_lo, x_hi = min(xs), max(xs)
        if x_hi <= x_lo:
            x_hi = x_lo + 1.0
        x_sp = x_hi - x_lo
        if panel.x_axis.scale == "log10":
            pos_xs = [v for v in xs if v > 0]
            if pos_xs:
                min_px, max_px = min(pos_xs), max(pos_xs)
                lx0 = 10.0 ** math.floor(math.log10(min_px) + 1e-9)
                lx1 = 10.0 ** math.ceil(math.log10(max_px) - 1e-9)
                n_dec = round(math.log10(max(lx1 / max(lx0, 1e-30), 10.0)))
                if n_dec >= 4:
                    lo_use = lx0 * 0.55 if min_px <= 1.15 * lx0 else lx0
                    hi_use = lx1 * 1.85 if max_px >= 0.85 * lx1 else lx1
                    x_bounds = (lo_use, max(lo_use * 10.0, hi_use))
                else:
                    if min_px <= 1.12 * lx0:
                        lx0 /= 10.0
                    if max_px >= 0.88 * lx1:
                        lx1 *= 10.0
                    x_bounds = (lx0, max(lx0 * 10.0, lx1))
            else:
                x_bounds = (0.1, 10.0)
        elif has_forest_ci:
            max_ci_len = 18
            for ly_f in panel.layers:
                if ly_f.mark == "forest_ci" and ly_f.series:
                    fc_l = ly_f.series[0].meta.get("formatted_ci") or []
                    if fc_l:
                        max_ci_len = max((len(str(t)) for t in fc_l), default=18)
            r_pad_frac = max(1.26, min(1.62, 0.074 * max_ci_len)) if forest_has_text else 0.10
            x_bounds = (x_lo - 0.10 * x_sp, x_hi + r_pad_frac * x_sp)
        elif not has_2d_mat and not panel.equal_aspect:
            linked_top_cfg = getattr(panel.x_axis, "linked_top", None)
            if isinstance(linked_top_cfg, dict) and "/" in str(linked_top_cfg.get("formula", "")) and x_lo > 0.0:
                x_lo_cand = max(x_lo * 0.94, x_lo - 0.05 * x_sp, 1e-6)
                x_bounds = (x_lo_cand, x_hi + 0.05 * x_sp)
            else:
                x_touches_zero = (x_lo >= 0.0) and (x_lo <= 0.05 * x_sp)
                rx = ot.compute_nice_axis_range(
                    x_lo,
                    x_hi,
                    axis_kind="quantitative",
                    zero_anchor=x_touches_zero,
                    zero_breath_frac=(0.05 if x_touches_zero else 0.0),
                )
                x_bounds = (float(rx["from"]), float(rx["to"]))
        else:
            x_bounds = (x_lo, x_hi)
    else:
        x_bounds = (0.0, 1.0)

    target_ax = panel.y2_axis if (y_axis_filter == "y2" and panel.y2_axis is not None) else panel.y1_axis
    has_stat_y = any(ly.mark in ("stat_distribution", "stat_box_jitter", "violin_box") for ly in panel.layers if ly.y_axis == y_axis_filter)
    has_km_y = any(ly.mark == "km_step" for ly in panel.layers if ly.y_axis == y_axis_filter)
    if target_ax.limits is not None:
        y_bounds = (float(min(target_ax.limits)), float(max(target_ax.limits)))
    elif has_km_y:
        y_top_km = 105.0 if (ys and max(ys) > 1.5) else 1.05
        y_bounds = (0.0, y_top_km)
    elif has_100_stack:
        ry_100 = ot.compute_nice_axis_range(
            0.0,
            100.0,
            is_100pct_stacked=True,
            top_legend_headroom=bool(reserve_top_legend_space and not target_ax.invert),
        )
        y_bounds = (float(ry_100["from"]), float(ry_100["to"]))
        if reserve_top_legend_space:
            est_100_blk = _estimate_panel_legend_block(
                panel,
                rect_pct=rect_pct,
                page_w_in=page_w_in,
                page_h_in=page_h_in,
                base_legend_pt=base_legend_pt,
                horizontal=True,
                all_leg=all_leg,
            )
            leg_h_100 = float(est_100_blk.get("box_h_frac") or 0.0)
            if target_ax.invert:
                req_clear_100 = min(0.46, max(0.22, (leg_h_100 + 0.07) if leg_h_100 > 0.0 else 0.23))
                req_hr_100 = req_clear_100 / max(0.48, 1.0 - req_clear_100)
                lo_100, hi_100 = ls.expand_visual_top_headroom_bounds(
                    0.0, 100.0, data_min=0.0, data_max=100.0, headroom_frac=req_hr_100, invert=True
                )
                y_bounds = (float(-math.ceil(abs(lo_100) / 5.0) * 5.0), hi_100)
            elif leg_h_100 > 0.0:
                req_clear_100 = min(0.46, max(0.22, leg_h_100 + 0.07))
                req_top_100 = 100.0 / max(0.48, 1.0 - req_clear_100)
                if y_bounds[1] < req_top_100:
                    y_bounds = (0.0, float(math.ceil(req_top_100 / 5.0) * 5.0))
    elif ys:
        y_lo, y_hi = min(ys), max(ys)
        if y_hi <= y_lo:
            y_hi = y_lo + ls._scale_safe_positive_span(0.0, y_lo)
        span = y_hi - y_lo
        if target_ax.scale == "log10":
            pos_ys = [v for v in ys if v > 0]
            if pos_ys:
                ly0 = 10.0 ** math.floor(math.log10(min(pos_ys) * 0.85))
                ly1 = 10.0 ** math.ceil(math.log10(max(pos_ys) * 1.18))
                y_bounds = (ly0, max(ly0 * 10.0, ly1))
            else:
                y_bounds = (0.1, 10.0)
        elif has_stat_y:
            ry_st = ot.compute_nice_axis_range(
                y_lo - 0.04 * span,
                y_hi,
                axis_kind="quantitative",
                zero_anchor=False,
                zero_breath_frac=0.0,
                top_legend_headroom=bool(reserve_top_legend_space and not target_ax.invert),
            )
            y_bounds = (float(ry_st["from"]), float(ry_st["to"]))
            if reserve_top_legend_space and target_ax.invert:
                lo_st, _hi_st = ls.expand_visual_top_headroom_bounds(
                    y_bounds[0], y_bounds[1], data_min=y_lo, data_max=y_hi, headroom_frac=0.25, invert=True
                )
                if lo_st < y_bounds[0]:
                    ry_st_inv = ot.compute_nice_axis_range(
                        lo_st, y_bounds[1], axis_kind="quantitative", zero_anchor=False, zero_breath_frac=0.0, top_legend_headroom=False
                    )
                    y_bounds = (min(float(ry_st_inv["from"]), lo_st), y_bounds[1])
        else:
            has_bar_mark = any("bar" in ly.mark for ly in panel.layers if ly.y_axis == y_axis_filter)
            has_lbl = any(
                (
                    ly.show_value_labels
                    or ly.label_placement is not None
                    or any(s.show_value_labels or s.label_placement is not None for s in ly.series)
                )
                for ly in panel.layers
                if ly.y_axis == y_axis_filter
            )
            has_above_lbl = any(
                (
                    (s.show_value_labels or ly.show_value_labels or s.label_placement is not None or ly.label_placement is not None)
                    and str(s.label_placement or ly.label_placement or "above").strip().lower() in ("above", "outside_top", "auto")
                )
                for ly in panel.layers
                if ly.y_axis == y_axis_filter
                for s in ly.series
            )
            y_bounds = ls.compute_quantitative_y_nice_bounds(
                panel,
                y_axis_filter,
                y_lo,
                y_hi,
                invert=bool(target_ax.invert),
                reserve_top_legend_space=bool(reserve_top_legend_space),
            )
            if reserve_top_legend_space and (y_axis_filter == "y1" or target_ax.invert) and target_ax.limits is None and target_ax.scale != "log10":
                est_top_blk = _estimate_panel_legend_block(
                    panel,
                    rect_pct=rect_pct,
                    page_w_in=page_w_in,
                    page_h_in=page_h_in,
                    base_legend_pt=base_legend_pt,
                    horizontal=True,
                    all_leg=all_leg,
                )
                leg_h_frac = float(est_top_blk.get("box_h_frac") or 0.0)
                if leg_h_frac > 0.0:
                    req_clear_frac = min(0.46, max(0.22, leg_h_frac + (0.11 if has_above_lbl else 0.05)))
                    req_headroom_ratio = req_clear_frac / max(0.48, 1.0 - req_clear_frac)
                    d_min_tl = 0.0 if (has_bar_mark and y_lo >= 0.0 and target_ax.invert) else y_lo
                    new_lo_tl, new_hi_tl = ls.expand_visual_top_headroom_bounds(
                        y_bounds[0],
                        y_bounds[1],
                        data_min=d_min_tl,
                        data_max=y_hi,
                        headroom_frac=req_headroom_ratio,
                        invert=bool(target_ax.invert),
                        is_log=False,
                    )
                    if target_ax.invert and new_lo_tl < y_bounds[0]:
                        ry_tl = ot.compute_nice_axis_range(
                            new_lo_tl,
                            y_bounds[1],
                            axis_kind="quantitative",
                            zero_anchor=False,
                            zero_breath_frac=0.0,
                            top_legend_headroom=False,
                        )
                        y_bounds = (min(float(ry_tl["from"]), new_lo_tl), y_bounds[1])
                    elif (not target_ax.invert) and new_hi_tl > y_bounds[1]:
                        ry_tl = ot.compute_nice_axis_range(
                            y_bounds[0],
                            new_hi_tl,
                            axis_kind="quantitative",
                            zero_anchor=(y_bounds[0] == 0.0),
                            zero_breath_frac=0.0,
                            top_legend_headroom=False,
                        )
                        y_bounds = (y_bounds[0], max(float(ry_tl["to"]), new_hi_tl))
            if reserve_top_legend_space and has_bar_mark and target_ax.limits is None and target_ax.scale != "log10":
                tot_bar_s = sum(len(ly.series) for ly in panel.layers if ly.y_axis == y_axis_filter and "bar" in ly.mark)
                has_other_y_curve = (
                    panel.y2_axis is not None
                    and any("bar" not in ly.mark for ly in panel.layers if ly.y_axis != y_axis_filter)
                )
                pad_f = (
                    (0.62 if has_other_y_curve else (0.46 if tot_bar_s >= 4 else 0.30))
                    if has_lbl
                    else (0.38 if has_other_y_curve else 0.24)
                )
                d_min_bl = 0.0 if (y_lo >= 0.0 and target_ax.invert) else y_lo
                new_lo_bl, new_hi_bl = ls.expand_visual_top_headroom_bounds(
                    y_bounds[0],
                    y_bounds[1],
                    data_min=d_min_bl,
                    data_max=y_hi,
                    headroom_frac=pad_f,
                    invert=bool(target_ax.invert),
                    is_log=False,
                )
                if target_ax.invert and new_lo_bl < y_bounds[0]:
                    ry_bl = ot.compute_nice_axis_range(
                        new_lo_bl,
                        y_bounds[1],
                        axis_kind="quantitative",
                        zero_anchor=False,
                        zero_breath_frac=0.0,
                        top_legend_headroom=False,
                    )
                    y_bounds = (min(float(ry_bl["from"]), new_lo_bl), y_bounds[1])
                elif (not target_ax.invert) and new_hi_bl > y_bounds[1]:
                    ry_bl = ot.compute_nice_axis_range(
                        y_bounds[0],
                        new_hi_bl,
                        axis_kind="quantitative",
                        zero_anchor=(y_bounds[0] == 0.0),
                        zero_breath_frac=0.0,
                        top_legend_headroom=False,
                    )
                    y_bounds = (y_bounds[0], max(float(ry_bl["to"]), new_hi_bl))
    else:
        y_bounds = (0.0, 1.0)

    # Single-source visual-top headroom helper: snaps expanded bound cleanly via `ot.compute_nice_axis_range`
    # for BOTH normal (`invert=False`) and inverted (`invert=True`) linear Y axes.
    def _apply_visual_top_headroom(
        cur_bounds: Tuple[float, float],
        *,
        frac: float,
        d_min: Optional[float] = None,
        d_max: Optional[float] = None,
    ) -> Tuple[float, float]:
        is_inv = bool(getattr(target_ax, "invert", False))
        new_lo, new_hi = ls.expand_visual_top_headroom_bounds(
            cur_bounds[0],
            cur_bounds[1],
            data_min=d_min,
            data_max=d_max,
            headroom_frac=frac,
            invert=is_inv,
            is_log=(target_ax.scale == "log10"),
        )
        if is_inv:
            if new_lo < cur_bounds[0]:
                ry_inv = ot.compute_nice_axis_range(
                    new_lo,
                    cur_bounds[1],
                    axis_kind="quantitative",
                    zero_anchor=False,
                    zero_breath_frac=0.0,
                    top_legend_headroom=False,
                )
                return (min(float(ry_inv["from"]), new_lo), cur_bounds[1])
            return cur_bounds
        if new_hi > cur_bounds[1]:
            ry_n = ot.compute_nice_axis_range(
                cur_bounds[0],
                new_hi,
                axis_kind="quantitative",
                zero_anchor=(cur_bounds[0] == 0.0),
                zero_breath_frac=0.0,
                top_legend_headroom=False,
            )
            return (cur_bounds[0], max(float(ry_n["to"]), new_hi))
        return cur_bounds

    # Hard post-guard for XPS / spectral `peak_callout` bent arrows + legend headroom
    has_peak_callouts_y = y_axis_filter == "y1" and any(g.kind == "peak_callout" for g in panel.guides)
    if has_peak_callouts_y and target_ax.limits is None and target_ax.scale != "log10" and ys:
        pk_ys = [float(g.y) for g in panel.guides if g.kind == "peak_callout" and g.y is not None]
        n_pk_g = sum(1 for g in panel.guides if g.kind == "peak_callout")
        pk_pad = (0.58 if n_pk_g >= 3 else 0.44) if reserve_top_legend_space else 0.32
        y_bounds = _apply_visual_top_headroom(
            y_bounds,
            frac=pk_pad,
            d_min=min([min(ys)] + pk_ys),
            d_max=max([max(ys)] + pk_ys),
        )

    # Hard post-guard: ensure highest sig_bracket + star always has >=15% headroom (or >=26% with interior top legend)
    if sig_bracket_ys and target_ax.limits is None and target_ax.scale != "log10":
        y_bounds = _apply_visual_top_headroom(
            y_bounds,
            frac=(0.26 if reserve_top_legend_space else 0.15),
            d_min=min(sig_bracket_ys),
            d_max=max(sig_bracket_ys),
        )

    # Explicit non-data-altering visual headroom (e.g., user config or auto-heal `y_headroom_pct`)
    req_hr_pct = getattr(target_ax, "y_headroom_pct", None)
    if (
        req_hr_pct is not None
        and float(req_hr_pct) > 0.0
        and target_ax.limits is None
        and target_ax.scale != "log10"
        and ys
    ):
        y_bounds = _apply_visual_top_headroom(
            y_bounds,
            frac=(float(req_hr_pct) / 100.0),
            d_min=min(ys),
            d_max=max(ys),
        )

    # Ensure auto-computed bounds cover explicit custom tick_positions when limits is omitted
    x_tp_auto = getattr(panel.x_axis, "tick_positions", None)
    if panel.x_axis.limits is None and x_tp_auto:
        xt_fin = [
            float(v)
            for v in x_tp_auto
            if v is not None and math.isfinite(float(v)) and (panel.x_axis.scale != "log10" or float(v) > 0.0)
        ]
        if xt_fin:
            x_bounds = (min(float(x_bounds[0]), min(xt_fin)), max(float(x_bounds[1]), max(xt_fin)))
    y_tp_auto = getattr(target_ax, "tick_positions", None)
    if target_ax.limits is None and y_tp_auto:
        yt_fin = [
            float(v)
            for v in y_tp_auto
            if v is not None and math.isfinite(float(v)) and (target_ax.scale != "log10" or float(v) > 0.0)
        ]
        if yt_fin:
            y_bounds = (min(float(y_bounds[0]), min(yt_fin)), max(float(y_bounds[1]), max(yt_fin)))

    return x_bounds, y_bounds


def _resolve_clean_origin_template(panel_layers: Sequence[cg.LayerSpec]) -> Optional[str]:
    """Use `STACKCOLUMN` instead of `StackColP` when built-in ribbon links are disabled."""
    for ly in panel_layers:
        if ly.mark in ("bar_stacked", "bar_stacked_100pct"):
            if ly.mark == "bar_stacked_100pct" and ly.show_ribbon_links:
                return "StackColP"
            return "STACKCOLUMN"
        if ly.mark == "violin_box":
            return "ViolinBox"
        if ly.mark in ("stat_distribution", "stat_box_jitter"):
            return None
        if ly.origin_template:
            return ly.origin_template
    return None


def _should_use_interior_top_legend(
    panel: cg.PanelSpec,
    n_leg: int,
    *,
    allow_mark_auto: bool = True,
) -> bool:
    """
    Canonical interior-top horizontal legend policy shared across single-panel and regression/fit pages.
    Honors explicit `panel.legend_style == "interior_top"` everywhere while preserving automatic
    mark-driven top-band layout for stacked/grouped bars, XPS peak callouts, volcano callouts, and compact distributions.
    """
    leg_st = (panel.legend_style or "").strip().lower()
    if n_leg <= 0 or leg_st == "none":
        return False
    if leg_st == "interior_top":
        return True
    if bool(panel.meta.get("explicit_legend_style")) and leg_st.startswith("corner_"):
        return False
    if not allow_mark_auto:
        return False
    has_stacked = any(ly.mark in ("bar_stacked", "bar_stacked_100pct") for ly in panel.layers)
    has_grouped_bar = any(ly.mark in ("bar_grouped_gradient", "bar_dot_error") and len(ly.series) >= 2 for ly in panel.layers)
    has_stat = any(ly.mark in ("stat_distribution", "stat_box_jitter", "violin_box") for ly in panel.layers)
    has_volcano = any(ly.layer_id == "volcano_main" for ly in panel.layers) or bool(panel.meta.get("point_callouts"))
    has_deconv_peaks = any(ly.mark == "deconv_envelope" for ly in panel.layers) or any(
        g.kind == "peak_callout" for g in panel.guides
    )
    has_dense_guides = sum(1 for g in panel.guides if g.kind in ("hline", "span_v")) >= 3
    return bool(
        has_stacked
        or has_grouped_bar
        or has_volcano
        or has_deconv_peaks
        or (has_stat and n_leg <= 7)
        or (has_dense_guides and n_leg <= 4 and not panel.insets)
    )


def _collect_panel_legend_labels(
    panel: cg.PanelSpec,
    all_leg: Optional[Sequence[Tuple[Any, ...]]] = None,
) -> Tuple[List[str], bool]:
    if all_leg is not None:
        lbls = [str(ent[1]) for ent in all_leg if len(ent) >= 2 and str(ent[1] or "").strip()]
        has_box = any(len(ent) >= 4 and str(ent[3]) in ("bar", "box") for ent in all_leg)
        return lbls, has_box
    lbls_out: List[str] = []
    has_box_out = False
    for ly in panel.layers:
        if ly.mark in ("contour_pseudocolor", "matrix_heatmap", "pie", "pie_2d", "pie_3d"):
            continue
        if ly.mark == "bar_grouped_gradient" and len(ly.series) == 1 and panel.y2_axis is None:
            continue
        if "bar" in ly.mark:
            has_box_out = True
        has_base_fill_ly = any(sr.fill_to_baseline for sr in ly.series)
        for s in ly.series:
            if s.meta.get("skip_legend"):
                continue
            if has_base_fill_ly and str(s.role or "").strip().lower() == "baseline" and not s.meta.get("include_in_legend"):
                continue
            if str(s.name or "").strip():
                lbls_out.append(str(s.name))
    return lbls_out, has_box_out


def _estimate_panel_legend_block(
    panel: cg.PanelSpec,
    *,
    rect_pct: Optional[Tuple[float, float, float, float]] = None,
    page_w_in: Optional[float] = None,
    page_h_in: Optional[float] = None,
    base_legend_pt: Optional[float] = None,
    horizontal: bool = False,
    all_leg: Optional[Sequence[Tuple[Any, ...]]] = None,
) -> Dict[str, float]:
    lbls, has_box = _collect_panel_legend_labels(panel, all_leg)
    if not lbls:
        return {"width_pct": 0.0, "height_pct": 0.0, "box_w_frac": 0.0, "box_h_frac": 0.0, "n_rows": 0.0}
    spec = ob.get_active_spec()
    pw_in = float(page_w_in) if (page_w_in is not None and page_w_in > 0) else float(spec.get("page_rect_w_in", 8.0))
    ph_in = float(page_h_in) if (page_h_in is not None and page_h_in > 0) else float(spec.get("page_rect_h_in", 6.0))
    upi = float(ob._origin_units_per_inch(spec))
    w_pct = float(rect_pct[2]) if (rect_pct is not None and len(rect_pct) >= 4) else (
        (float(spec.get("box_rect_w_in", 6.4)) / max(pw_in, 1e-6)) * 100.0
    )
    h_pct = float(rect_pct[3]) if (rect_pct is not None and len(rect_pct) >= 4) else (
        (float(spec.get("box_rect_h_in", 4.8)) / max(ph_in, 1e-6)) * 100.0
    )
    fs_pt = float(base_legend_pt) if (base_legend_pt is not None and base_legend_pt > 0) else float(spec.get("legend_pt", 20.0))
    is_slide = bool(float(spec.get("axis_title_pt", 26.0)) >= 20.0 and pw_in >= 6.5)
    est_fn = getattr(ls, "estimate_legend_block_pct", None)
    if callable(est_fn):
        return est_fn(
            lbls,
            fs_pt,
            pw_in=pw_in,
            ph_in=ph_in,
            units_per_in=upi,
            w_pct=w_pct,
            h_pct=h_pct,
            horizontal=horizontal,
            has_box_swatch=has_box,
            is_slide_scale=is_slide,
        )
    # Pure-Python fallback using layout_solver swatch/em primitives
    m = ls.compute_legend_swatch_metrics_pct(
        fs_pt,
        pw_in=pw_in,
        ph_in=ph_in,
        units_per_in=upi,
        w_pct=w_pct,
        h_pct=h_pct,
        has_box_swatch=has_box,
        is_slide_scale=is_slide,
    )
    max_em = max((ls.estimate_origin_rich_text_em(lb) for lb in lbls), default=3.0)
    w_est = m["sw_w"] + m["txt_gap"] + (max_em + 0.35) * fs_pt * m["unit_to_pct_w"]
    n_rows = 1.0 if horizontal else float(len(lbls))
    h_est = n_rows * m["row_step"] + 1.2
    return {
        "width_pct": w_est,
        "height_pct": h_est,
        "box_w_frac": min(0.92, w_est / max(w_pct, 1.0)),
        "box_h_frac": min(0.85, h_est / max(h_pct, 1.0)),
        "n_rows": n_rows,
    }


def _build_panel_corner_scoring_inputs(
    panel: cg.PanelSpec,
    x_bounds: Tuple[float, float],
    y_bounds: Tuple[float, float],
) -> Tuple[List[Dict[str, Any]], List[Tuple[float, float]]]:
    x_lo, x_hi = min(x_bounds), max(x_bounds)
    y_lo, y_hi = min(y_bounds), max(y_bounds)
    inv_x = bool(panel.x_axis.invert)
    inv_y = bool(panel.y1_axis.invert)
    is_log_x = panel.x_axis.scale == "log10"
    is_log_y = panel.y1_axis.scale == "log10"

    series_xy: List[Dict[str, Any]] = []
    for ly in panel.layers:
        is_bar_ly = "bar" in ly.mark
        if ly.mark in ("bar_stacked", "bar_stacked_100pct"):
            m_len = max((len(s.y or []) for s in ly.series), default=0)
            if m_len > 0:
                s_ref = ly.series[0]
                if (
                    s_ref.x
                    and len(s_ref.x) == m_len
                    and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in s_ref.x)
                ):
                    x_st = [float(v) for v in s_ref.x]
                else:
                    x_st = [float(k + 1) for k in range(m_len)]
                is_100_ly = ly.mark == "bar_stacked_100pct" or bool(getattr(ly, "normalize_100", False))
                cum_pos: List[float] = []
                cum_neg: List[float] = []
                for k_st in range(m_len):
                    pos_k = 0.0
                    neg_k = 0.0
                    for s_st in ly.series:
                        if s_st.y and k_st < len(s_st.y):
                            v_st = s_st.y[k_st]
                            if isinstance(v_st, (int, float)) and math.isfinite(float(v_st)):
                                fv = float(v_st)
                                if fv >= 0.0:
                                    pos_k += fv
                                else:
                                    neg_k += fv
                    cum_pos.append((100.0 if pos_k > 0.0 else 0.0) if is_100_ly else pos_k)
                    cum_neg.append(0.0 if is_100_ly else neg_k)
                series_xy.append({"x": x_st, "y": cum_pos, "is_bar": True, "bar_baseline": 0.0})
                if any(v < 0.0 for v in cum_neg):
                    series_xy.append({"x": x_st, "y": cum_neg, "is_bar": True, "bar_baseline": 0.0})
            continue
        for s in ly.series:
            if not s.y:
                continue
            y_num = [float(v) for v in s.y if isinstance(v, (int, float)) and math.isfinite(float(v))]
            if not y_num:
                continue
            y_err_clean = (
                [float(e) if (e is not None and math.isfinite(float(e))) else 0.0 for e in s.y_err]
                if (s.y_err is not None and len(s.y_err) == len(y_num))
                else None
            )
            if s.x and len(s.x) == len(s.y) and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in s.x):
                x_num = [float(v) for v in s.x]
                if len(x_num) <= 16 and len(x_num) >= 2 and not is_bar_ly:
                    xd: List[float] = []
                    yd: List[float] = []
                    for i_seg in range(len(x_num) - 1):
                        ts = np.linspace(0.0, 1.0, 16)
                        xd.extend((x_num[i_seg] + ts * (x_num[i_seg + 1] - x_num[i_seg])).tolist())
                        yd.extend((y_num[i_seg] + ts * (y_num[i_seg + 1] - y_num[i_seg])).tolist())
                    series_xy.append(
                        {
                            "x": np.asarray(xd, dtype=float),
                            "y": np.asarray(yd, dtype=float),
                            "is_bar": False,
                            "bar_baseline": 0.0,
                        }
                    )
                    if y_err_clean is not None:
                        series_xy.append(
                            {
                                "x": x_num,
                                "y": y_num,
                                "y_err": y_err_clean,
                                "is_bar": False,
                                "bar_baseline": 0.0,
                            }
                        )
                else:
                    series_xy.append(
                        {
                            "x": x_num,
                            "y": y_num,
                            "y_err": y_err_clean,
                            "is_bar": is_bar_ly,
                            "bar_baseline": 0.0,
                        }
                    )
            else:
                series_xy.append(
                    {
                        "x": [float(k + 1) for k in range(len(y_num))],
                        "y": y_num,
                        "y_err": y_err_clean,
                        "is_bar": is_bar_ly,
                        "bar_baseline": 0.0,
                    }
                )

    guide_pts_frac: List[Tuple[float, float]] = []
    for ly in panel.layers:
        if "bar" in ly.mark:
            continue
        for s in ly.series:
            if not s.y or not (ly.show_value_labels or s.show_value_labels):
                continue
            plc_s = str(s.label_placement or ly.label_placement or "above").strip().lower()
            dy_lbl = -0.075 if plc_s == "below" else (0.075 if plc_s in ("above", "outside_top", "auto") else 0.0)
            if dy_lbl == 0.0:
                continue
            y_ns = [float(v) for v in s.y if isinstance(v, (int, float)) and math.isfinite(float(v))]
            if s.x and len(s.x) == len(s.y) and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in s.x):
                x_ns = [float(v) for v in s.x]
            else:
                x_ns = [float(k + 1) for k in range(len(y_ns))]
            for xv_l, yv_l in zip(x_ns, y_ns):
                fx_l = ls.axis_data_to_frac(xv_l, x_lo, x_hi, invert=inv_x, is_log=is_log_x)
                fy_lr = ls.axis_data_to_frac(yv_l, y_lo, y_hi, invert=False, is_log=is_log_y)
                fy_l = (1.0 - fy_lr) if inv_y else fy_lr
                guide_pts_frac.append((max(0.0, min(1.0, fx_l)), max(0.0, min(1.0, fy_l + dy_lbl))))
    for g in panel.guides:
        if g.kind == "equiv_circuit":
            gx_raw = float(g.x if g.x is not None else 0.56)
            gy_raw = float(g.y if g.y is not None else 0.80)
            if str(g.meta.get("coord") or "").lower() == "data" or gx_raw > 1.5 or gy_raw > 1.5:
                fx = ls.axis_data_to_frac(gx_raw, x_lo, x_hi, invert=inv_x, is_log=is_log_x)
                fy_r = ls.axis_data_to_frac(gy_raw, y_lo, y_hi, invert=False, is_log=is_log_y)
                fy = (1.0 - fy_r) if inv_y else fy_r
            else:
                fx, fy = gx_raw, gy_raw
            guide_pts_frac.append((max(0.0, min(1.0, fx)), max(0.0, min(1.0, fy))))
        elif g.kind in ("peak_callout", "peak_tag", "text") and (g.x is not None or g.value is not None):
            gx_v = float(g.x if g.x is not None else g.value)
            gy_v = float(g.y if g.y is not None else (y_lo + float(g.shoulder_y_frac or 0.77) * max(y_hi - y_lo, 1e-6)))
            fx = ls.axis_data_to_frac(gx_v, x_lo, x_hi, invert=inv_x, is_log=is_log_x)
            fy_r = ls.axis_data_to_frac(gy_v, y_lo, y_hi, invert=False, is_log=is_log_y)
            fy = (1.0 - fy_r) if inv_y else fy_r
            guide_pts_frac.append((max(0.0, min(1.0, fx)), max(0.0, min(1.0, fy))))
        elif g.kind == "sig_bracket" and g.value is not None and g.x is not None and g.x2 is not None:
            fx = ls.axis_data_to_frac(0.5 * (float(g.x) + float(g.x2)), x_lo, x_hi, invert=inv_x, is_log=is_log_x)
            fy_r = ls.axis_data_to_frac(float(g.value), y_lo, y_hi, invert=False, is_log=is_log_y)
            fy = (1.0 - fy_r) if inv_y else fy_r
            guide_pts_frac.append((max(0.0, min(1.0, fx)), max(0.0, min(1.0, fy))))

    pt_callouts = panel.meta.get("point_callouts")
    if isinstance(pt_callouts, list):
        for pc in pt_callouts:
            if isinstance(pc, dict) and pc.get("x") is not None and pc.get("y") is not None:
                fx = ls.axis_data_to_frac(float(pc["x"]), x_lo, x_hi, invert=inv_x, is_log=is_log_x)
                fy_r = ls.axis_data_to_frac(float(pc["y"]), y_lo, y_hi, invert=False, is_log=is_log_y)
                fy = (1.0 - fy_r) if inv_y else fy_r
                guide_pts_frac.append((max(0.0, min(1.0, fx)), max(0.0, min(1.0, fy))))

    return series_xy, guide_pts_frac


def _score_panel_legend_corners(
    panel: cg.PanelSpec,
    x_bounds: Tuple[float, float],
    y_bounds: Tuple[float, float],
    *,
    rect_pct: Optional[Tuple[float, float, float, float]] = None,
    page_w_in: Optional[float] = None,
    page_h_in: Optional[float] = None,
    base_legend_pt: Optional[float] = None,
    all_leg: Optional[Sequence[Tuple[Any, ...]]] = None,
) -> Tuple[str, Dict[str, float]]:
    style = (panel.legend_style or "").strip().lower()
    explicit_corner: Optional[str] = None
    if "lower_left" in style or "bottom_left" in style:
        explicit_corner = "corner_lower_left"
    elif "lower_right" in style or "bottom_right" in style:
        explicit_corner = "corner_lower_right"
    elif "right" in style:
        explicit_corner = "corner_upper_right"
    elif bool(panel.meta.get("explicit_legend_style")) and ("upper_left" in style or "top_left" in style):
        explicit_corner = "corner_upper_left"

    est = _estimate_panel_legend_block(
        panel,
        rect_pct=rect_pct,
        page_w_in=page_w_in,
        page_h_in=page_h_in,
        base_legend_pt=base_legend_pt,
        horizontal=False,
        all_leg=all_leg,
    )
    box_w_frac = min(0.86, max(0.24, float(est.get("box_w_frac") or 0.36) + 0.06))
    box_h_frac = min(0.76, max(0.22, float(est.get("box_h_frac") or 0.24) + 0.08))
    series_xy, guide_pts_frac = _build_panel_corner_scoring_inputs(panel, x_bounds, y_bounds)

    common_kw: Dict[str, Any] = {
        "invert_x": bool(panel.x_axis.invert),
        "box_w_frac": box_w_frac,
        "box_h_frac": box_h_frac,
        "invert_y": bool(panel.y1_axis.invert),
        "log_x": (panel.x_axis.scale == "log10"),
        "log_y": (panel.y1_axis.scale == "log10"),
        "obstacle_rects_pct": [ins.bbox_pct for ins in panel.insets],
        "hline_ys": [float(g.value) for g in panel.guides if g.kind == "hline" and g.value is not None],
        "explicit_corner": explicit_corner,
        "corner_priors": {
            "corner_upper_left": 0.0,
            "corner_upper_right": 0.1,
            "corner_lower_left": 0.25,
            "corner_lower_right": 0.35,
        },
        "max_points_per_series": 120,
    }
    score_fn = getattr(ob, "score_box_corners", None)
    if callable(score_fn):
        return score_fn(
            series_xy,
            x_bounds,
            y_bounds,
            guide_points_frac=guide_pts_frac,
            **common_kw,
        )
    best_c = ob.pick_cleanest_box_corner(series_xy, x_bounds, y_bounds, **common_kw)
    return best_c, {best_c: 0.0}


def _should_auto_promote_crowded_interior_top(
    panel: cg.PanelSpec,
    *,
    rect_pct: Optional[Tuple[float, float, float, float]] = None,
    page_w_in: Optional[float] = None,
    page_h_in: Optional[float] = None,
    base_legend_pt: Optional[float] = None,
    all_leg: Optional[Sequence[Tuple[Any, ...]]] = None,
) -> bool:
    """
    Auto-promote crowded 4-corner panels (`min_score >= 4.0`) to `interior_top` BEFORE
    `_infer_panel_xy_bounds` when `panel.y1_axis.limits is None` and `legend_style` was not explicit.
    """
    leg_st = (panel.legend_style or "").strip().lower()
    if leg_st in ("none", "above_frame", "shared_band", "outside_right", "interior_top", "interior_top_dual"):
        return False
    if panel.y1_axis.limits is not None or bool(panel.meta.get("explicit_legend_style")) or panel.equal_aspect:
        return False
    lbls, _ = _collect_panel_legend_labels(panel, all_leg)
    if not lbls:
        return False
    x_pre, y_pre = _infer_panel_xy_bounds(panel, y_axis_filter="y1", reserve_top_legend_space=False)
    _best_c, c_scores = _score_panel_legend_corners(
        panel,
        x_pre,
        y_pre,
        rect_pct=rect_pct,
        page_w_in=page_w_in,
        page_h_in=page_h_in,
        base_legend_pt=base_legend_pt,
        all_leg=all_leg,
    )
    return bool(len(c_scores) >= 4 and min(float(v) for v in c_scores.values()) >= 4.0)


def _configure_panel_main_legend(
    op: Any,
    gp: Any,
    gl: Any,
    panel: cg.PanelSpec,
    all_leg: Sequence[Tuple[Any, ...]],
    x_bounds: Tuple[float, float],
    y_bounds: Tuple[float, float],
    rect_pct: Tuple[float, float, float, float],
    *,
    use_interior_top: bool,
    page_h_in: float,
    base_legend_pt: float,
) -> str:
    """Configure or remove native `Legend` on Layer 1 under one shared placement & font-scaling rule."""
    n_leg = len(all_leg)
    leg_st_norm = (panel.legend_style or "").strip().lower()
    want_leg = (leg_st_norm != "none") and bool(all_leg)
    if not want_leg:
        ob.activate_layer(op, gp, 1)
        gl.lt_exec("label -r Legend;")
        return "none"
    if leg_st_norm in ("shared_band", "above_frame"):
        fs_band = (18.5 if n_leg >= 6 else 20.0) if (n_leg >= 5 and page_h_in >= 4.8) else float(base_legend_pt)
        band_h = max(6.5, float(rect_pct[1]) - 2.6)
        band_w = min(92.0, max(float(rect_pct[2]) + 18.0, 82.0))
        plot_cx = float(rect_pct[0]) + 0.5 * float(rect_pct[2])
        band_left = max(4.0, min(96.0 - band_w, plot_cx - 0.5 * band_w))
        band_rect = (band_left, 1.6, band_w, band_h)
        ob.configure_custom_legend(
            gl,
            all_leg,
            fontsize=fs_band,
            horizontal=True,
            pos_mode="shared_band",
            layer_rect_pct=band_rect,
            use_explicit_rect=True,
            op=op,
            gp=gp,
            layer_num_1based=1,
        )
        return "shared_band"
    if use_interior_top:
        fs_top = (18.5 if n_leg >= 6 else 20.0) if (n_leg >= 5 and page_h_in >= 4.8) else float(base_legend_pt)
        ob.configure_custom_legend(
            gl,
            all_leg,
            fontsize=fs_top,
            horizontal=True,
            pos_mode="interior_top",
            layer_rect_pct=rect_pct,
            op=op,
            gp=gp,
            layer_num_1based=1,
        )
        return "interior_top"
    pos_m = _pick_cleanest_legend_corner(
        panel,
        x_bounds,
        y_bounds,
        rect_pct=rect_pct,
        page_h_in=page_h_in,
        base_legend_pt=base_legend_pt,
        all_leg=all_leg,
    )
    ob.configure_custom_legend(
        gl,
        all_leg,
        fontsize=(19.5 if (n_leg >= 6 and page_h_in >= 4.8) else float(base_legend_pt)),
        horizontal=False,
        pos_mode=pos_m,
        layer_rect_pct=rect_pct,
        op=op,
        gp=gp,
        layer_num_1based=1,
    )
    return pos_m


def _pick_cleanest_legend_corner(
    panel: cg.PanelSpec,
    x_bounds: Tuple[float, float],
    y_bounds: Tuple[float, float],
    *,
    rect_pct: Optional[Tuple[float, float, float, float]] = None,
    page_w_in: Optional[float] = None,
    page_h_in: Optional[float] = None,
    base_legend_pt: Optional[float] = None,
    all_leg: Optional[Sequence[Tuple[Any, ...]]] = None,
) -> str:
    """Choose the interior corner (`corner_upper_left/right` or `corner_lower_left/right`) via physical `ob.score_box_corners`."""
    best_corner, _scores = _score_panel_legend_corners(
        panel,
        x_bounds,
        y_bounds,
        rect_pct=rect_pct,
        page_w_in=page_w_in,
        page_h_in=page_h_in,
        base_legend_pt=base_legend_pt,
        all_leg=all_leg,
    )
    return best_corner


def _resolve_series_twopass_label_color_int(
    s: cg.SeriesSpec,
    layer: cg.LayerSpec,
    series_hex: str,
    *,
    default_hex: str = "#222222",
) -> int:
    s_col = getattr(s, "label_color", None)
    ly_col = getattr(layer, "label_color", None)
    if s_col == "auto_contrast" or (not s.meta.get("_explicit_label_color") and ly_col == "auto_contrast"):
        return -9
    if s_col == "series" or (not s.meta.get("_explicit_label_color") and ly_col == "series"):
        return ot.hex_to_origin_rgb_int(series_hex)
    if s.meta.get("_explicit_label_color") and s_col:
        return ot.hex_to_origin_rgb_int(s_col)
    if ly_col and ly_col not in ("series", "auto_contrast"):
        return ot.hex_to_origin_rgb_int(ly_col)
    if s_col and s_col not in ("series", "auto_contrast"):
        return ot.hex_to_origin_rgb_int(s_col)
    return ot.hex_to_origin_rgb_int(default_hex)


def _format_python_value_safe(val: float, fmt_spec: str, *, is_pct: bool = False) -> str:
    raw = str(fmt_spec or "").strip()
    if not raw:
        return f"{val:.1f}%" if is_pct else f"{val:.2f}"
    try:
        if "{" in raw:
            out = raw.format(val)
        else:
            clean_f = raw.lstrip(":")
            out = format(val, clean_f)
    except Exception:
        out = f"{val:.1f}" if is_pct else f"{val:.2f}"
    if is_pct and "%" not in out:
        out += "%"
    return out


def _plot_layer_into_glayer(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    layer: cg.LayerSpec,
    panel: cg.PanelSpec,
    wb: Any,
    used_sheets: set[str],
    pal_tmp_dir: Path,
    *,
    categorical_linked_x: bool = False,
    is_inset_layer: bool = False,
    inset_scale: float = 1.0,
) -> List[Tuple[Any, ...]]:
    ob.activate_layer(op, gp, layer_num_1based)
    tnr_dword = ob.get_tnr_face_dword(op)
    leg_entries: List[Tuple[Any, ...]] = []
    sh_name = ob.unique_origin_short_name(layer.layer_id, used_sheets, default="Data")
    wks = wb[0] if len(used_sheets) == 1 else wb.add_sheet(sh_name)
    if len(used_sheets) == 1:
        wks.name = sh_name

    spec = ob.get_active_spec()
    bdr_lw = float(spec["bar_border_lw_pt"])
    sub_w_u = int(spec["sub_w_units"])
    base_callout_pt = float(spec["callout_pt"])
    if is_inset_layer:
        comp_val_pt = (base_callout_pt * 0.86) / max(float(inset_scale), 0.18)
    else:
        comp_val_pt = ot.compensate_origin_layer_pt(
            base_callout_pt,
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
            float(spec["page_rect_w_in"]),
            float(spec["page_rect_h_in"]),
        )
    comp_ratio = comp_val_pt / max(base_callout_pt, 1.0)

    # 1. Grouped Bars (Unified Pastel Solid Fill + Crisp Matching Deep Border)
    if layer.mark == "bar_grouped_gradient":
        K = len(layer.series)
        if K == 1:
            s0 = layer.series[0]
            y_vals = list(s0.y or [])
            N = len(y_vals)
            cats = list(layer.categories or [str(v) for v in (s0.x or [f"S{i+1}" for i in range(N)])])
            y_errs = list(s0.y_err) if s0.y_err is not None else None

            diag_cols: Dict[str, Any] = {"Category": cats}
            for i in range(N):
                diag_cols[f"Bar_{i+1}"] = [float(y_vals[i]) if r == i else np.nan for r in range(N)]
                diag_cols[f"Err_{i+1}"] = [
                    float(y_errs[i]) if (y_errs is not None and r == i) else np.nan for r in range(N)
                ]
            wks.from_df(pd.DataFrame(diag_cols))
            wks.set_label(0, panel.x_axis.label or "Category", "L")
            for i in range(N):
                wks.set_label(1 + 2 * i, str(cats[i]), "L")
                if s0.y_unit:
                    wks.set_label(1 + 2 * i, str(s0.y_unit), "U")
            wks.cols_axis("X" + "YE" * N)

            bar_cols = s0.meta.get("bar_colors") or ot.resolve_series_colors(
                N, scheme=("sequential_blue_red" if N > 6 else layer.color_scheme)
            )
            show_lbl = bool(
                s0.show_value_labels
                or layer.show_value_labels
                or s0.label_placement is not None
                or layer.label_placement is not None
            )
            raw_fmt_s0 = s0.label_format or layer.label_format or s0.value_format
            lbl_fmt = _python_fmt_to_origin_fmt(raw_fmt_s0)
            req_s0_pt = s0.label_fontsize_pt or layer.label_fontsize_pt
            lbl_sz = (float(req_s0_pt) * comp_ratio) if req_s0_pt is not None else (comp_val_pt * (0.85 if N >= 8 else 1.0))
            err_ink = ot.hex_to_origin_rgb_int("#222222")
            use_two_step_grad = bool(
                is_inset_layer
                or layer.style_overrides.get("shading_mode") == 2
                or layer.style_overrides.get("use_two_step_gradient")
                or s0.meta.get("shading_mode") == 2
            )

            def _opt_gap_single(n: int) -> int:
                if n <= 2:
                    return 50
                if n == 3:
                    return 38
                if n == 4:
                    return 28
                return 24

            opt_gap = _opt_gap_single(N)
            y_vals_s0_fin = [float(v) for v in (s0.y or []) if v is not None and math.isfinite(float(v))]
            y_err_s0_max = max(
                (abs(float(e)) for e in (y_errs or ()) if e is not None and math.isfinite(float(e))),
                default=0.0,
            )
            y_span_s0 = max(
                (max(y_vals_s0_fin, default=1.0) + y_err_s0_max) - min(0.0, min(y_vals_s0_fin, default=0.0)),
                1e-6,
            )
            box_h_s0 = max(1.2, float(spec.get("box_rect_h_in", 4.8)))
            eff_phys_s0 = max(6.0, float(req_s0_pt) if req_s0_pt is not None else float(spec.get("callout_pt", 18.0)))

            for i in range(N):
                has_err_i = bool(y_errs is not None and abs(float(y_errs[i])) > 0.0)
                before_cnt = len(gl.plot_list())
                p_i = gl.add_plot(
                    wks,
                    coly=1 + 2 * i,
                    colx=0,
                    colyerr=(2 + 2 * i if has_err_i else -1),
                    type="c",
                )
                after_cnt = len(gl.plot_list())
                bar_p_idx = before_cnt + 1
                if after_cnt >= before_cnt + 2:
                    gl.lt_exec(f"range re = !{after_cnt}; set re -w {sub_w_u}; set re -c {err_ink};")

                b_col_i = ot.normalize_hex(bar_cols[i % len(bar_cols)])
                pb = ot.compute_pastel_fill_and_border(
                    b_col_i,
                    pastel_weight=spec.get("pastel_fill_weight"),
                )
                if use_two_step_grad:
                    gi_bar = ot.compute_gradient_pair_and_label_color(b_col_i)
                    c_fill = ot.hex_to_origin_rgb_int(gi_bar.top_hex)
                    c_bot_opt: Optional[int] = ot.hex_to_origin_rgb_int(gi_bar.bottom_hex)
                    sh_mode_use = 2
                    c_bdr = ot.hex_to_origin_rgb_int(gi_bar.label_hex)
                else:
                    c_fill = ot.hex_to_origin_rgb_int(pb["fill_hex"])
                    c_bot_opt = None
                    sh_mode_use = 0
                    c_bdr = c_fill if bdr_lw <= 0.01 else ot.hex_to_origin_rgb_int(pb["border_hex"])

                c_lbl = (
                    _resolve_series_twopass_label_color_int(s0, layer, b_col_i, default_hex=pb["label_hex"])
                    if show_lbl
                    else None
                )
                y_off_single = s0.label_offset_y if s0.label_offset_y is not None else layer.label_offset_y
                eff_y_off_i = (
                    int(y_off_single)
                    if y_off_single is not None
                    else (
                        _compute_error_bar_label_y_offset(
                            float(y_errs[i]),
                            y_span=y_span_s0,
                            box_h_in=box_h_s0,
                            eff_phys_pt=eff_phys_s0,
                            min_off=24,
                        )
                        if has_err_i and y_errs is not None
                        else 14
                    )
                )
                ob.apply_origin_bar_gradient_and_label(
                    p_i,
                    c_fill,
                    c_bot_opt,
                    shading_mode=sh_mode_use,
                    gap=opt_gap,
                    border_color=c_bdr,
                    border_width=bdr_lw,
                    label_color=c_lbl,
                    label_size=lbl_sz,
                    label_fmt=lbl_fmt,
                    has_yerr=has_err_i,
                    label_y_offset=eff_y_off_i,
                    gl=gl,
                    plot_idx_1based=bar_p_idx,
                    tnr_face_dword=tnr_dword,
                )
                if show_lbl and c_lbl is not None:
                    pl_place = str(s0.label_placement or layer.label_placement or "outside_top").strip().lower()
                    pos_b_i = 0 if pl_place == "inside" else 3
                    ok_bar_lbl = oc.apply_dataplot_label_twopass(
                        p_i,
                        form=1,
                        format_string=lbl_fmt,
                        font_face_dword=tnr_dword,
                        size_pt=lbl_sz,
                        bold=int(spec["bold_int"]),
                        color_int=c_lbl,
                        pos_bar=pos_b_i,
                        y_offset=(0 if (pos_b_i == 0 and y_off_single is None) else eff_y_off_i),
                        op=op,
                        graph_name=gp.name,
                        layer_idx_0based=layer_num_1based - 1,
                        plot_idx_0based=max(0, bar_p_idx - 1),
                    )
                    if not ok_bar_lbl:
                        oc.record_compat_warning(
                            f"Single bar value label twopass failed on [{gp.name}]{layer_num_1based}!{bar_p_idx}; "
                            "bar top label may require native Theme inspection."
                        )
            if panel.y2_axis is not None and s0.name and N >= 1:
                return [(1, str(s0.name), bar_cols[0], "box")]
            return []

        s_first = layer.series[0]
        n_rows = len(s_first.y or [])
        cats = list(layer.categories or [str(v) for v in (s_first.x or [f"S{i+1}" for i in range(n_rows)])])
        axis_pattern = ["X"]
        series_col_plan: List[Tuple[int, int, cg.SeriesSpec]] = []
        col_payloads: List[Tuple[int, List[Any], str, Optional[str], str]] = [
            (0, cats, str(panel.x_axis.label or "Category"), None, "X")
        ]
        cur_col = 1
        any_err = False
        for s_idx, s in enumerate(layer.series):
            s_disp = str(s.name or f"Series {s_idx + 1}")
            y_vals_s = [float(v) for v in (s.y or [])]
            y_col_idx = cur_col
            col_payloads.append((y_col_idx, y_vals_s, s_disp, s.y_unit, "Y"))
            axis_pattern.append("Y")
            cur_col += 1

            has_s_err = bool(
                s.y_err is not None
                and any(v is not None and math.isfinite(float(v)) and abs(float(v)) > 0.0 for v in s.y_err)
            )
            if has_s_err and s.y_err is not None:
                err_col_idx = cur_col
                err_vals_s = [
                    float(v) if (v is not None and math.isfinite(float(v))) else np.nan
                    for v in s.y_err
                ]
                col_payloads.append((err_col_idx, err_vals_s, f"{s_disp}_Err", s.y_unit, "E"))
                axis_pattern.append("E")
                any_err = True
                cur_col += 1
            else:
                err_col_idx = -1
            series_col_plan.append((y_col_idx, err_col_idx, s))

        total_cols = len(axis_pattern)
        wks.cols = total_cols
        for c_idx, c_vals, l_nm, u_nm, ax_role in col_payloads:
            wks.from_list(c_idx, c_vals, lname=l_nm, units=(str(u_nm) if u_nm else ""), axis=ax_role)
        wks.cols_axis("".join(axis_pattern))

        s_colors = [ot.normalize_hex(s.color or "#3E86DE") for s in layer.series]
        pastel_fills = [
            ot.compute_pastel_fill_and_border(c, pastel_weight=spec.get("pastel_fill_weight"))["fill_hex"]
            for c in s_colors
        ]
        pal_file = pal_tmp_dir / f"{gp.name}_L{layer_num_1based}_grp.pal"
        ot.write_discrete_riff_pal(pal_file, pastel_fills)

        show_lbl = bool(
            layer.show_value_labels
            or layer.label_placement is not None
            or any(s.show_value_labels or s.label_placement is not None for s in layer.series)
        )
        all_y_grp = [float(v) for _, _, sp_item in series_col_plan for v in (sp_item.y or []) if v is not None and math.isfinite(float(v))]
        all_err_grp = [abs(float(v)) for _, ec_i, sp_item in series_col_plan if ec_i >= 0 and sp_item.y_err for v in sp_item.y_err if v is not None and math.isfinite(float(v))]

        def _resolve_bar_lbl_fmt(fmt_raw: str, vals_seq: Sequence[float]) -> str:
            if fmt_raw and fmt_raw != "{:.2f}":
                return _python_fmt_to_origin_fmt(fmt_raw)
            if vals_seq and all(abs(v - round(v)) < 1e-6 for v in vals_seq):
                return ".0"
            if vals_seq and all(abs(v * 10.0 - round(v * 10.0)) < 1e-5 for v in vals_seq):
                return ".1"
            return ".2"

        lbl_fmt = _resolve_bar_lbl_fmt(s_first.label_format or layer.label_format or s_first.value_format, all_y_grp)
        lbl_col_int = ot.hex_to_origin_rgb_int("#222222") if show_lbl else None
        bdr_grp_int = ot.hex_to_origin_rgb_int("#2B3440")
        use_grp_grad = bool(is_inset_layer or layer.style_overrides.get("shading_mode") == 2)
        K_grp = len(layer.series)
        grp_gap = 20 if K_grp >= 5 else (28 if K_grp == 4 else (38 if K_grp == 3 else 50))
        err_ink = ot.hex_to_origin_rgb_int("#111111")

        # Width-aware bar-top label sizing + error-cap clearance so clustered bars never collide horizontally or poke through numbers
        upi_grp = ob._origin_units_per_inch(spec)
        box_w_est = float(spec["box_rect_w_in"])
        box_h_est = float(spec["box_rect_h_in"])
        sub_pitch_in = (max(box_w_est, 1.8) / max(n_rows, 1)) * (1.0 - grp_gap / 100.0) / max(K_grp, 1) * 1.16
        dec_n = 0 if lbl_fmt == ".0" else (1 if lbl_fmt == ".1" else 2)
        max_int_ch = max((len(str(int(abs(round(v))))) for v in all_y_grp), default=2)
        est_lbl_ch = max_int_ch + (1 + dec_n if dec_n > 0 else 0)
        fit_phys_pt = (sub_pitch_in * 0.92 * upi_grp) / max(0.53 * est_lbl_ch, 1.2)
        base_phys_pt = float(spec["callout_pt"]) * 0.85
        lbl_angle_grp = 90 if (show_lbl and K_grp * n_rows >= 15 and fit_phys_pt < 10.5) else 0
        eff_phys_pt = min(base_phys_pt, max(11.0, fit_phys_pt)) if lbl_angle_grp == 0 else min(base_phys_pt, 13.5)
        grp_lbl_sz = eff_phys_pt * (comp_val_pt / max(float(spec["callout_pt"]), 1.0))
        y_lo_est = min(0.0, min(all_y_grp, default=0.0) - max(all_err_grp, default=0.0))
        y_hi_est = max(0.0, max(all_y_grp, default=0.0) + max(all_err_grp, default=0.0))
        y_span_est = max((y_hi_est - y_lo_est) * 1.32, 1e-6)

        ob.activate_layer(op, gp, layer_num_1based)
        pre_cnt = len(gl.plot_list())
        first_bar_num = pre_cnt + 1

        if any_err or show_lbl or pre_cnt > 0:
            added_bar_plots: List[Any] = []
            expected_err_cnt = 0
            for s_idx, (y_c, err_c, s_spec) in enumerate(series_col_plan):
                if err_c >= 0:
                    expected_err_cnt += 1
                p_s = gl.add_plot(wks, coly=y_c, colx=0, colyerr=err_c, type="c")
                added_bar_plots.append(p_s)
                s_lbl_col = (
                    lbl_col_int
                    if (layer.show_value_labels or s_spec.show_value_labels)
                    else None
                )
                s_vals_num = [float(v) for v in (s_spec.y or []) if v is not None and math.isfinite(float(v))]
                s_fmt_use = _resolve_bar_lbl_fmt(s_spec.value_format, s_vals_num)
                y_off_s: Optional[int] = None
                if err_c >= 0 and s_spec.y_err:
                    max_es = max((abs(float(v)) for v in s_spec.y_err if v is not None and math.isfinite(float(v))), default=0.0)
                    err_pt_h = (max_es / y_span_est) * max(box_h_est, 1.5) * 72.0
                    # Note: Origin `PosColumn=3` (`Outside End`) applies positive `YOffset` outward from bar end for BOTH + and - bars.
                    y_off_s = min(320, max(32, int(round((err_pt_h / max(eff_phys_pt, 8.0)) * 100.0 + 36.0))))
                ob.apply_origin_bar_gradient_and_label(
                    p_s,
                    ot.hex_to_origin_rgb_int(pastel_fills[s_idx]),
                    shading_mode=0,
                    gap=grp_gap,
                    border_color=bdr_grp_int,
                    border_width=bdr_lw,
                    label_color=s_lbl_col,
                    label_size=grp_lbl_sz,
                    label_fmt=s_fmt_use,
                    has_yerr=(err_c >= 0),
                    label_y_offset=y_off_s,
                    label_angle=lbl_angle_grp,
                    tnr_face_dword=tnr_dword,
                )
            if K_grp >= 2 and added_bar_plots:
                try:
                    tr_p0 = added_bar_plots[0].obj.Theme
                    if tr_p0.Spacing is not None:
                        tr_p0.Spacing.SetIntValue(-18, "Overlap")
                    added_bar_plots[0].obj.Theme = tr_p0
                except Exception:
                    pass
            ob.activate_layer(op, gp, layer_num_1based)
            post_add_cnt = len(gl.plot_list())
            if pre_cnt == 0:
                gl.group()
            elif post_add_cnt > pre_cnt:
                gl.group(True, pre_cnt, post_add_cnt - 1)

            post_cnt = len(gl.plot_list())
            expected_post = pre_cnt + K_grp + expected_err_cnt
            if post_cnt != expected_post:
                raise RuntimeError(
                    f"Grouped bar plot count mismatch on [{gp.name}]{layer_num_1based}: "
                    f"expected {expected_post} ({K_grp} bars + {expected_err_cnt} error bars), got {post_cnt}."
                )
        else:
            op.lt_exec(
                f"plotxy iy:={wks.lt_range(False)}!(1,2:{total_cols}) plot:=203 ogl:=[{gp.name}]{layer_num_1based}!;"
            )
            ob.activate_layer(op, gp, layer_num_1based)
            gl.group()
            dp0 = gl.obj.DataPlots[0]
            ob.apply_origin_bar_gradient_and_label(
                dp0,
                ot.hex_to_origin_rgb_int(pastel_fills[0]),
                shading_mode=0,
                gap=grp_gap,
                border_color=bdr_grp_int,
                border_width=bdr_lw,
                label_color=None,
                label_size=comp_val_pt * 0.85,
                label_fmt=lbl_fmt,
                has_yerr=False,
                tnr_face_dword=tnr_dword,
            )
            if K_grp >= 2:
                try:
                    tr_dp0 = dp0.Theme
                    if tr_dp0.Spacing is not None:
                        tr_dp0.Spacing.SetIntValue(-18, "Overlap")
                    dp0.Theme = tr_dp0
                except Exception:
                    pass
            post_cnt = len(gl.plot_list())

        bar_plot_nums: List[int] = []
        err_plot_nums: List[int] = []
        if any_err:
            for p_num in range(first_bar_num, post_cnt + 1):
                rng_p = oc.query_dataplot_range_strings(op, gp.name, layer_num_1based - 1, p_num - 1)
                parsed_p = pio._parse_origin_plot_range(
                    rng_p.get("plain", ""),
                    non_auto_str=rng_p.get("non_auto_rows", ""),
                )
                is_err_p = bool(parsed_p["err_cols"])
                if not is_err_p and parsed_p["x_col"] is None and parsed_p["y_col"] is not None:
                    _, y_ci_p = pio._resolve_col_short_name_and_idx(wks, parsed_p["y_col"])
                    if y_ci_p >= 0:
                        try:
                            if int(wks.obj[y_ci_p].GetType()) in (2, 6):
                                is_err_p = True
                        except Exception:
                            pass
                if is_err_p:
                    err_plot_nums.append(p_num)
                else:
                    bar_plot_nums.append(p_num)
            if len(bar_plot_nums) != K_grp:
                raise RuntimeError(
                    f"Grouped bar primary/error plot classification mismatch on [{gp.name}]{layer_num_1based}: "
                    f"expected {K_grp} bar plots, classified bars={bar_plot_nums}, errs={err_plot_nums}."
                )
        else:
            bar_plot_nums = list(range(first_bar_num, first_bar_num + K_grp))

        grp_head_num = bar_plot_nums[0]
        if not use_grp_grad:
            gl.set_str(f"plot{grp_head_num}.colorlist", str(pal_file))
            gl.set_int(f"plot{grp_head_num}.cmap.stretchpal", 0)
            gl.set_int(f"plot{grp_head_num}.colorinc", 1)

        plist_grp_after = gl.plot_list()
        for s_idx, bar_num in enumerate(bar_plot_nums):
            s_cur = layer.series[s_idx]
            if bdr_lw <= 0.01:
                fill_match_int = ot.hex_to_origin_rgb_int(pastel_fills[s_idx])
                gl.lt_exec(f"range rb = !{bar_num}; set rb -pbc {fill_match_int}; set rb -pbw 0;")
            else:
                gl.lt_exec(f"range rb = !{bar_num}; set rb -pbc {bdr_grp_int}; set rb -pbw {bdr_lw};")
            if use_grp_grad and (bar_num - 1) < len(plist_grp_after):
                gi_g = ot.compute_gradient_pair_and_label_color(s_colors[s_idx])
                apply_origin_bar_gradient_and_label(
                    plist_grp_after[bar_num - 1],
                    ot.hex_to_origin_rgb_int(s_cur.gradient_top_color or gi_g.top_hex),
                    ot.hex_to_origin_rgb_int(s_cur.gradient_bottom_color or gi_g.bottom_hex),
                    shading_mode=2,
                    gap=grp_gap,
                    border_color=ot.hex_to_origin_rgb_int(gi_g.label_hex),
                    border_width=bdr_lw,
                    label_color=None,
                    tnr_face_dword=tnr_dword,
                )
            want_s_lbl = bool(
                layer.show_value_labels
                or s_cur.show_value_labels
                or layer.label_placement is not None
                or s_cur.label_placement is not None
            )
            if want_s_lbl and (bar_num - 1) < len(plist_grp_after):
                s_vals_cur = [float(v) for v in (s_cur.y or []) if v is not None and math.isfinite(float(v))]
                s_fmt_cur = _resolve_bar_lbl_fmt(
                    s_cur.label_format or layer.label_format or s_cur.value_format,
                    s_vals_cur,
                )
                s_lcol_cur = _resolve_series_twopass_label_color_int(
                    s_cur,
                    layer,
                    s_colors[s_idx],
                    default_hex="#222222",
                )
                req_g_fs = s_cur.label_fontsize_pt or layer.label_fontsize_pt
                s_sz_cur = (float(req_g_fs) * comp_ratio) if req_g_fs is not None else grp_lbl_sz
                s_place_cur = str(s_cur.label_placement or layer.label_placement or "outside_top").strip().lower()
                pos_b_cur = 0 if s_place_cur == "inside" else 3
                err_c_cur = series_col_plan[s_idx][1]
                if s_cur.label_offset_y is not None or layer.label_offset_y is not None:
                    y_off_cur = int(s_cur.label_offset_y if s_cur.label_offset_y is not None else layer.label_offset_y)
                elif err_c_cur >= 0 and s_cur.y_err:
                    max_ec = max((abs(float(v)) for v in s_cur.y_err if v is not None and math.isfinite(float(v))), default=0.0)
                    err_pt_hc = (max_ec / y_span_est) * max(box_h_est, 1.5) * 72.0
                    y_off_cur = min(320, max(32, int(round((err_pt_hc / max(eff_phys_pt, 8.0)) * 100.0 + 36.0))))
                else:
                    y_off_cur = 0 if pos_b_cur == 0 else 18
                ok_grp_lbl = oc.apply_dataplot_label_twopass(
                    plist_grp_after[bar_num - 1],
                    form=1,
                    format_string=s_fmt_cur,
                    font_face_dword=tnr_dword,
                    size_pt=s_sz_cur,
                    bold=int(spec["bold_int"]),
                    color_int=s_lcol_cur,
                    pos_bar=pos_b_cur,
                    y_offset=y_off_cur,
                    angle_deg=lbl_angle_grp,
                    op=op,
                    graph_name=gp.name,
                    layer_idx_0based=layer_num_1based - 1,
                    plot_idx_0based=bar_num - 1,
                )
                if not ok_grp_lbl:
                    oc.record_compat_warning(
                        f"Grouped bar value label twopass failed on [{gp.name}]{layer_num_1based}!{bar_num} "
                        f"('{s_cur.name}'); verify Origin C bridge availability."
                    )
            leg_entries.append((bar_num, s_cur.name, s_colors[s_idx], "bar"))

        for err_num in err_plot_nums:
            gl.lt_exec(f"range re = !{err_num}; set re -w {sub_w_u}; set re -c {err_ink};")
        return leg_entries

    # 2. Stacked Bars (`bar_stacked` / `bar_stacked_100pct` — Unified Pastel Fill + Crisp Solid Border + Two-Pass Form=4 Labels)
    if layer.mark in ("bar_stacked", "bar_stacked_100pct"):
        K = len(layer.series)
        n_rows = len(layer.series[0].y or [])
        cats = list(layer.categories or [str(v) for v in (layer.series[0].x or [f"S{i+1}" for i in range(n_rows)])])
        want_st_labels = bool(
            layer.show_value_labels
            or layer.label_placement is not None
            or any(s.show_value_labels or s.label_placement is not None for s in layer.series)
        )
        stack_totals = [
            sum(abs(float((s_it.y or [0.0])[r_i])) for s_it in layer.series if r_i < len(s_it.y or []))
            for r_i in range(n_rows)
        ]

        wks.cols = 1 + K + (K if want_st_labels else 0)
        wks.from_list(0, cats, lname=(panel.x_axis.label or "Category"), axis="X")
        for idx, s in enumerate(layer.series, start=1):
            wks.from_list(
                idx,
                [float(v) for v in (s.y or [])],
                lname=s.name,
                units=(str(s.y_unit) if s.y_unit else ""),
                axis="Y",
            )
        st_lbl_col_1based: List[int] = []
        st_lbl_short_names: List[str] = []
        if want_st_labels:
            for k_idx, s in enumerate(layer.series):
                c_0based = 1 + K + k_idx
                c_1based = c_0based + 1
                fmt_spec_st = s.label_format or layer.label_format or s.value_format or ("{:.1f}%" if layer.normalize_100 else "{:.2f}")
                lbl_col_vals: List[str] = []
                s_y_vals = list(s.y or [])
                for r_i in range(n_rows):
                    v_rk = float(s_y_vals[r_i]) if r_i < len(s_y_vals) else 0.0
                    tot_r = max(stack_totals[r_i], 1e-12)
                    # Suppress thin stacked segments (< 4.5% of stack height) to prevent vertical overlap
                    if (abs(v_rk) / tot_r) < 0.045 or not (
                        layer.show_value_labels
                        or s.show_value_labels
                        or layer.label_placement is not None
                        or s.label_placement is not None
                    ):
                        lbl_col_vals.append("")
                    else:
                        lbl_col_vals.append(
                            _format_python_value_safe(v_rk, fmt_spec_st, is_pct=bool(layer.normalize_100))
                        )
                try:
                    wks.obj[c_0based].DataFormat = 1
                except Exception:
                    pass
                wks.from_list(c_0based, lbl_col_vals, lname=f"{s.name}_Lbl", axis="N")
                try:
                    wks.obj[c_0based].DataFormat = 1
                except Exception:
                    pass
                st_lbl_col_1based.append(c_1based)
                short_nm = ""
                try:
                    short_nm = str(wks.obj[c_0based].Name or "")
                except Exception:
                    short_nm = ""
                st_lbl_short_names.append(short_nm)
        wks.cols_axis("X" + "Y" * K + ("N" * K if want_st_labels else ""))

        op.lt_exec(
            f"plotxy iy:={wks.lt_range(False)}!(1,2:{1 + K}) plot:=213 ogl:=[{gp.name}]{layer_num_1based}!;"
        )
        ob.activate_layer(op, gp, layer_num_1based)

        st_colors = [ot.normalize_hex(s.color or "#3E86DE") for s in layer.series]
        st_pastels = [ot.compute_pastel_fill_and_border(c, pastel_weight=spec.get("pastel_fill_weight"))["fill_hex"] for c in st_colors]
        pal_file = pal_tmp_dir / f"{gp.name}_L{layer_num_1based}_stack.pal"
        ot.write_discrete_riff_pal(pal_file, st_pastels)
        gl.set_str("plot1.colorlist", str(pal_file))
        gl.set_int("plot1.cmap.stretchpal", 0)
        gl.set_int("plot1.colorinc", 1)

        if bdr_lw <= 0.01:
            div_int = ot.hex_to_origin_rgb_int("#FFFFFF")
            div_w = 0.65
        else:
            div_int = ot.hex_to_origin_rgb_int("#2B3440")
            div_w = bdr_lw
        for k_i in range(1, K + 1):
            gl.lt_exec(f"range rr = !{k_i}; set rr -pbc {div_int}; set rr -pbw {div_w};")
            leg_entries.append((k_i, layer.series[k_i - 1].name, st_colors[k_i - 1], "bar"))

        try:
            dp0 = gl.obj.DataPlots[0]
            tr = dp0.Theme
            pat_st = getattr(tr, "Pattern", None)
            bdr_st = getattr(pat_st, "Border", None) if pat_st is not None else None
            if bdr_st is not None:
                bdr_st.SetIntValue(div_int, "Color")
                bdr_st.SetDoubleValue(div_w, "Width")
            if getattr(tr, "Spacing", None) is not None:
                tr.Spacing.SetIntValue(26, "Gap")
            if not want_st_labels and getattr(tr, "Label", None) is not None:
                tr.Label.SetIntValue(0, "Enable")
            dp0.Theme = tr
        except Exception:
            pass

        if want_st_labels:
            plist_st = gl.plot_list()
            for k_idx, s in enumerate(layer.series):
                if k_idx >= len(plist_st):
                    break
                pl_st = str(s.label_placement or layer.label_placement or "inside").strip().lower()
                pos_st_col = 3 if pl_st in ("outside_top", "above") else 0
                st_lcol = _resolve_series_twopass_label_color_int(
                    s,
                    layer,
                    st_colors[k_idx],
                    default_hex="#141A22",
                )
                req_st_fs = s.label_fontsize_pt or layer.label_fontsize_pt
                base_st_fs = float(req_st_fs) if req_st_fs is not None else min(17.5, base_callout_pt * 0.85)
                comp_st_fs = ob._compute_compensated_layer_pt(op, gp, layer_num_1based, base_st_fs)
                y_off_st = (
                    int(s.label_offset_y if s.label_offset_y is not None else layer.label_offset_y)
                    if (s.label_offset_y is not None or layer.label_offset_y is not None)
                    else (14 if pos_st_col == 3 else 0)
                )
                wb_nm_st = str(getattr(wb, "name", "") or "")
                wks_nm_st = str(getattr(wks, "name", "") or "")
                st_fmt_expr = (
                    f"%([{wb_nm_st}]{wks_nm_st}, {st_lbl_col_1based[k_idx]}, i)"
                    if (wb_nm_st and wks_nm_st)
                    else f"%(col({st_lbl_col_1based[k_idx]})[i])"
                )
                ok_st_lbl = oc.apply_dataplot_label_twopass(
                    plist_st[k_idx],
                    form=4,
                    format_string=st_fmt_expr,
                    custom_col_name=(st_lbl_short_names[k_idx] or None),
                    font_face_dword=tnr_dword,
                    size_pt=comp_st_fs,
                    bold=int(spec["bold_int"]),
                    color_int=st_lcol,
                    pos_bar=pos_st_col,
                    y_offset=y_off_st,
                    op=op,
                    graph_name=gp.name,
                    layer_idx_0based=layer_num_1based - 1,
                    plot_idx_0based=k_idx,
                )
                if not ok_st_lbl:
                    oc.record_compat_warning(
                        f"Stacked bar segment label twopass failed on [{gp.name}]{layer_num_1based}!{k_idx + 1} "
                        f"('{s.name}'); verify Origin C bridge availability."
                    )

        return leg_entries

    # 3. Statistical Box + Whisker + Jitter Distribution (`stat_distribution` / `stat_box_jitter`)
    if layer.mark in ("stat_distribution", "stat_box_jitter"):
        K = len(layer.series)
        wks.cols = max(1, K)
        for idx, s in enumerate(layer.series):
            grp_lbl = str(s.meta.get("label") or s.name)
            wks.from_list(idx, list(s.y or []), lname=grp_lbl, axis="Y")
        wks.cols_axis("Y" * max(1, K))

        fallback_pal = ot.resolve_series_colors(max(1, K), scheme="paired_semantic")
        distinct_in = {ot.normalize_hex(s.color) for s in layer.series if s.color}
        use_fb_pal = K > 1 and len(distinct_in) <= 1

        hw = 0.24 if K <= 6 else 0.19
        cw = 0.52 * hw
        geom_cols: List[Tuple[str, str, List[float]]] = []
        group_geom_meta: List[Dict[str, Any]] = []

        for g_idx, s in enumerate(layer.series):
            grp_lbl = str(s.meta.get("label") or s.name)
            raw_c = (
                fallback_pal[g_idx % len(fallback_pal)]
                if use_fb_pal
                else (s.color or fallback_pal[g_idx % len(fallback_pal)])
            )
            c_hex = ot.normalize_hex(raw_c)
            vals = np.asarray(
                [float(v) for v in (s.y or []) if v is not None and np.isfinite(float(v))],
                dtype=float,
            )
            if vals.size == 0:
                continue
            q25, med, q75 = [float(v) for v in np.percentile(vals, [25.0, 50.0, 75.0])]
            iqr = max(q75 - q25, 0.0)
            if vals.size >= 3 and iqr > 1e-12:
                lo_in = vals[vals >= q25 - 1.5 * iqr]
                hi_in = vals[vals <= q75 + 1.5 * iqr]
                w_lo = float(np.min(lo_in)) if lo_in.size else float(np.min(vals))
                w_hi = float(np.max(hi_in)) if hi_in.size else float(np.max(vals))
            else:
                w_lo, w_hi = float(np.min(vals)), float(np.max(vals))
            if abs(q75 - q25) < 1e-9:
                eps_b = max(1e-4, 0.015 * max(abs(med), 1.0))
                q25, q75 = med - eps_b, med + eps_b

            x_c = float(g_idx + 1)
            base_col = len(geom_cols)
            # 0,1,2: Box fill X, Upper(Q75), Lower(Q25)
            geom_cols.append(("X", f"G{g_idx+1}_BX", [x_c - hw, x_c + hw]))
            geom_cols.append(("Y", f"G{g_idx+1}_Q75", [q75, q75]))
            geom_cols.append(("Y", f"G{g_idx+1}_Q25", [q25, q25]))
            # 3,4: Closed 4-sided box outline
            geom_cols.append(("X", f"G{g_idx+1}_OutX", [x_c - hw, x_c + hw, x_c + hw, x_c - hw, x_c - hw]))
            geom_cols.append(("Y", f"G{g_idx+1}_OutY", [q25, q25, q75, q75, q25]))
            # 5,6: Median line
            geom_cols.append(("X", f"G{g_idx+1}_MedX", [x_c - hw, x_c + hw]))
            geom_cols.append(("Y", f"G{g_idx+1}_MedY", [med, med]))
            # 7..14: Whisker stems & T-caps
            geom_cols.append(("X", f"G{g_idx+1}_WLoX", [x_c, x_c]))
            geom_cols.append(("Y", f"G{g_idx+1}_WLoY", [q25, w_lo]))
            geom_cols.append(("X", f"G{g_idx+1}_CLoX", [x_c - cw, x_c + cw]))
            geom_cols.append(("Y", f"G{g_idx+1}_CLoY", [w_lo, w_lo]))
            geom_cols.append(("X", f"G{g_idx+1}_WHiX", [x_c, x_c]))
            geom_cols.append(("Y", f"G{g_idx+1}_WHiY", [q75, w_hi]))
            geom_cols.append(("X", f"G{g_idx+1}_CHiX", [x_c - cw, x_c + cw]))
            geom_cols.append(("Y", f"G{g_idx+1}_CHiY", [w_hi, w_hi]))
            # 15,16: Deterministic symmetric jittered replicate points
            n_v = int(vals.size)
            order = np.argsort(vals, kind="mergesort")
            vals_sorted = vals[order]
            if n_v == 1:
                jit_x = [x_c]
            else:
                max_j = min(0.125, 0.54 * hw)
                jit_x = [
                    x_c + max_j * math.sin(2.39996323 * (rank_i + 1) + 0.65 * g_idx)
                    for rank_i in range(n_v)
                ]
            geom_cols.append(("X", f"G{g_idx+1}_PtX", jit_x))
            geom_cols.append(("Y", f"G{g_idx+1}_PtY", [float(v) for v in vals_sorted]))

            group_geom_meta.append(
                {
                    "base": base_col,
                    "label": grp_lbl,
                    "color_hex": c_hex,
                    "has_lo_w": (q25 - w_lo) > 1e-9,
                    "has_hi_w": (w_hi - q75) > 1e-9,
                }
            )

        bx_sh = ob.unique_origin_short_name(f"BoxGeomL{layer_num_1based}", used_sheets, default="BoxGeom")
        wks_bx = wb.add_sheet(bx_sh)
        wks_bx.cols = max(2, len(geom_cols))
        for c_i, (ax_r, c_nm, c_vs) in enumerate(geom_cols):
            wks_bx.from_list(c_i, c_vs, lname=c_nm, axis=ax_r)
        wks_bx.cols_axis("".join(cs[0] for cs in geom_cols))

        ob.activate_layer(op, gp, layer_num_1based)
        bx_out_w = int(round(max(650.0, bdr_lw * 550.0)))
        bx_med_w = int(spec["curve_w_units"])
        bx_wh_w = int(spec["sub_w_units"])
        bx_mk_sz = float(spec["marker_size_pt"])
        for gm in group_geom_meta:
            b0 = int(gm["base"])
            c_hex = str(gm["color_hex"])
            pb_bx = ot.compute_pastel_fill_and_border(c_hex, pastel_weight=spec.get("pastel_fill_weight"))
            c_oc = ob._hex_to_origin_color(op, pb_bx["border_hex"])
            pastel_oc = ob._hex_to_origin_color(op, pb_bx["fill_hex"])

            p_up = gl.add_plot(wks_bx, coly=b0 + 1, colx=b0, type="l")
            up_idx = len(gl.plot_list())
            p_lo = gl.add_plot(wks_bx, coly=b0 + 2, colx=b0, type="l")
            lo_idx = len(gl.plot_list())
            p_up.color = pastel_oc
            p_lo.color = pastel_oc
            p_up.set_fill_area(above=pastel_oc, type=9, below=pastel_oc)
            p_up.transparency = 14
            p_lo.transparency = 100
            gl.lt_exec(f"range rup = !{up_idx}; set rup -w 40; range rlo = !{lo_idx}; set rlo -w 40;")

            p_out = gl.add_plot(wks_bx, coly=b0 + 4, colx=b0 + 3, type="l")
            out_idx = len(gl.plot_list())
            p_out.color = c_oc
            gl.lt_exec(f"range rout = !{out_idx}; set rout -w {bx_out_w};")

            p_med = gl.add_plot(wks_bx, coly=b0 + 6, colx=b0 + 5, type="l")
            med_idx = len(gl.plot_list())
            p_med.color = c_oc
            gl.lt_exec(f"range rmed = !{med_idx}; set rmed -w {bx_med_w};")

            w_pairs = [(b0 + 9, b0 + 10)]
            if gm["has_lo_w"]:
                w_pairs.insert(0, (b0 + 7, b0 + 8))
            w_pairs.append((b0 + 13, b0 + 14))
            if gm["has_hi_w"]:
                w_pairs.insert(-1, (b0 + 11, b0 + 12))
            for cx_w, cy_w in w_pairs:
                p_w = gl.add_plot(wks_bx, coly=cy_w, colx=cx_w, type="l")
                w_idx = len(gl.plot_list())
                p_w.color = c_oc
                gl.lt_exec(f"range rw = !{w_idx}; set rw -w {bx_wh_w};")

            # Jittered replicate pure 2D solid circles (`symbol_kind=2, symbol_interior=0`)
            p_pt = gl.add_plot(wks_bx, coly=b0 + 16, colx=b0 + 15, type="s")
            p_pt.color = c_oc
            p_pt.symbol_size = bx_mk_sz
            p_pt.symbol_kind = 2
            p_pt.symbol_interior = 0

            leg_entries.append((out_idx, str(gm["label"]), pb_bx["border_hex"], "bar"))

        gl.lt_exec("label -r Legend;")
        return leg_entries

    # 3b. Bar + Individual Replicate Dots + Error Bars (`bar_dot_error`)
    if layer.mark == "bar_dot_error":
        grp_records: List[Dict[str, Any]] = []
        if len(layer.series) == 1 and len(layer.series[0].y or []) > 1:
            s0 = layer.series[0]
            y_vs = list(s0.y or [])
            N_b = len(y_vs)
            cats_b = list(layer.categories or [str(v) for v in (s0.x or [f"G{i+1}" for i in range(N_b)])])
            errs_b = list(s0.y_err) if s0.y_err is not None else [0.0] * N_b
            raw_seq = s0.meta.get("raw_points") or []
            pal_b = layer.palette_colors or ot.resolve_series_colors(N_b, scheme=layer.color_scheme)
            for i in range(N_b):
                rp_i = raw_seq[i] if (i < len(raw_seq) and isinstance(raw_seq[i], (list, tuple))) else []
                grp_records.append(
                    {
                        "name": str(cats_b[i]),
                        "mean": float(y_vs[i]),
                        "err": float(errs_b[i]) if i < len(errs_b) else 0.0,
                        "color": ot.normalize_hex(pal_b[i % len(pal_b)]),
                        "raw_points": [float(v) for v in rp_i if isinstance(v, (int, float))],
                        "y_unit": s0.y_unit,
                        "value_format": s0.value_format,
                    }
                )
        else:
            N_b = len(layer.series)
            pal_b = layer.palette_colors or ot.resolve_series_colors(max(1, N_b), scheme=layer.color_scheme)
            for i, s in enumerate(layer.series):
                yv0 = float(s.y[0]) if s.y else 0.0
                ev0 = float(s.y_err[0]) if s.y_err else 0.0
                rp_i = s.meta.get("raw_points") or []
                grp_records.append(
                    {
                        "name": str(s.name or (layer.categories[i] if layer.categories and i < len(layer.categories) else f"G{i+1}")),
                        "mean": yv0,
                        "err": ev0,
                        "color": ot.normalize_hex(s.color or pal_b[i % len(pal_b)]),
                        "raw_points": [float(v) for v in rp_i if isinstance(v, (int, float))],
                        "y_unit": s.y_unit,
                        "value_format": s.value_format,
                    }
                )

        N_g = len(grp_records)
        cats_bd = [g["name"] for g in grp_records]
        diag_bd: Dict[str, Any] = {"Category": cats_bd}
        for i, gr in enumerate(grp_records):
            diag_bd[f"Bar_{i+1}"] = [gr["mean"] if r == i else np.nan for r in range(N_g)]
            diag_bd[f"Err_{i+1}"] = [gr["err"] if r == i else np.nan for r in range(N_g)]
        wks.from_df(pd.DataFrame(diag_bd))
        wks.set_label(0, panel.x_axis.label or "Group", "L")
        for i, gr in enumerate(grp_records):
            wks.set_label(1 + 2 * i, gr["name"], "L")
            if gr["y_unit"]:
                wks.set_label(1 + 2 * i, str(gr["y_unit"]), "U")
        wks.cols_axis("X" + "YE" * N_g)

        has_any_dots = any(bool(gr["raw_points"]) for gr in grp_records)
        has_sig_brk = any(g.kind == "sig_bracket" for g in panel.guides)
        # Never show bar-top numeric labels when replicate dots or significance brackets are overlaid!
        allow_bar_lbl = bool(layer.show_value_labels) and not has_any_dots and not has_sig_brk
        opt_gap_bd = 50 if N_g <= 2 else (38 if N_g == 3 else (28 if N_g == 4 else 24))
        err_ink = ot.hex_to_origin_rgb_int("#222222")

        for i, gr in enumerate(grp_records):
            has_err_i = abs(gr["err"]) > 0.0
            before_cnt = len(gl.plot_list())
            p_bar = gl.add_plot(
                wks,
                coly=1 + 2 * i,
                colx=0,
                colyerr=(2 + 2 * i if has_err_i else -1),
                type="c",
            )
            after_cnt = len(gl.plot_list())
            bar_p_idx = before_cnt + 1
            if after_cnt >= before_cnt + 2:
                gl.lt_exec(f"range re = !{after_cnt}; set re -w {sub_w_u}; set re -c {err_ink};")

            pb = ot.compute_pastel_fill_and_border(gr["color"], pastel_weight=spec.get("pastel_fill_weight"))
            c_fill = ot.hex_to_origin_rgb_int(pb["fill_hex"])
            c_bdr = ot.hex_to_origin_rgb_int(pb["border_hex"])
            c_lbl = ot.hex_to_origin_rgb_int(pb["label_hex"]) if allow_bar_lbl else None
            apply_origin_bar_gradient_and_label(
                p_bar,
                c_fill,
                None,
                shading_mode=0,
                gap=opt_gap_bd,
                border_color=c_bdr,
                border_width=bdr_lw,
                label_color=c_lbl,
                label_size=comp_val_pt,
                label_fmt=_python_fmt_to_origin_fmt(gr["value_format"]),
                has_yerr=has_err_i,
                gl=gl,
                plot_idx_1based=bar_p_idx,
                tnr_face_dword=tnr_dword,
            )

        if has_any_dots:
            dot_sh = ob.unique_origin_short_name(f"RepDotsL{layer_num_1based}", used_sheets, default="RepDots")
            wks_dt = wb.add_sheet(dot_sh)
            dot_cols: List[Tuple[str, str, List[float]]] = []
            dot_meta: List[Tuple[int, str]] = []
            jit_w = min(0.13, float(layer.style_overrides.get("jitter_width", 0.13)))
            for i, gr in enumerate(grp_records):
                rpts = gr["raw_points"]
                if not rpts:
                    continue
                vals_s = sorted(float(v) for v in rpts)
                n_v = len(vals_s)
                xc = float(i + 1)
                if n_v == 1:
                    jx = [xc]
                else:
                    # Symmetric deterministic golden-angle offsets within ±jit_w (shifted slightly off x=xc center stem)
                    jx = [
                        xc + jit_w * math.sin(2.39996323 * (rk + 1) + 0.72 * i + 0.35)
                        for rk in range(n_v)
                    ]
                b_col = len(dot_cols)
                dot_cols.append(("X", f"D{i+1}_X", jx))
                dot_cols.append(("Y", f"D{i+1}_Y", vals_s))
                dot_meta.append((b_col, gr["color"]))

            if dot_cols:
                wks_dt.cols = len(dot_cols)
                for ci, (ax_r, c_nm, c_vs) in enumerate(dot_cols):
                    wks_dt.from_list(ci, c_vs, lname=c_nm, axis=ax_r)
                wks_dt.cols_axis("".join(c[0] for c in dot_cols))
                ob.activate_layer(op, gp, layer_num_1based)
                explicit_dot_sz = layer.style_overrides.get("dot_size_pt", layer.style_overrides.get("marker_size_pt"))
                if explicit_dot_sz is not None:
                    dot_sz = max(2.0, float(explicit_dot_sz))
                else:
                    page_w_cur = float(spec.get("page_rect_w_in", 10.4))
                    min_dot = 3.2 if page_w_cur < 5.0 else (4.2 if page_w_cur < 7.5 else 5.8)
                    dot_sz = max(min_dot, float(spec["marker_size_pt"]) * 0.88)
                for b_col, c_hex in dot_meta:
                    pb_d = ot.compute_pastel_fill_and_border(c_hex, pastel_weight=spec.get("pastel_fill_weight"))
                    bdr_oc = ob._hex_to_origin_color(op, pb_d["border_hex"])
                    p_d = gl.add_plot(wks_dt, coly=b_col + 1, colx=b_col, type="s")
                    p_d.color = bdr_oc
                    p_d.symbol_size = dot_sz
                    p_d.symbol_kind = 2
                    p_d.symbol_interior = 1  # White-filled 2D circle with crisp group-colored border

        gl.lt_exec("label -r Legend;")
        return []

    # 3c. Native OriginPro 2024 Violin + Quartile Box Distribution (`violin_box`)
    if layer.mark == "violin_box":
        K = len(layer.series)
        wks.cols = max(1, K)
        for idx, s in enumerate(layer.series):
            grp_lbl = str(s.meta.get("label") or s.name)
            wks.from_list(idx, [float(v) for v in (s.y or []) if v is not None], lname=grp_lbl, axis="Y")
        wks.cols_axis("Y" * max(1, K))

        dr = op.make_DataRange()
        for idx in range(K):
            dr.Add("Y", wks.obj, 0, idx, -1, idx)
        ob.activate_layer(op, gp, layer_num_1based)
        gl.add_plot(dr, type=206)
        gl.group(False)
        gl.rescale()

        fb_pal = ot.resolve_series_colors(max(1, K), scheme=(layer.color_scheme or "okabe_ito"))
        distinct_v = {ot.normalize_hex(s.color) for s in layer.series if s.color}
        use_fb_v = K > 1 and len(distinct_v) <= 1
        w_int = ot.hex_to_origin_rgb_int("#FFFFFF")

        for i, s in enumerate(layer.series):
            c_hex = fb_pal[i % len(fb_pal)] if use_fb_v else ot.normalize_hex(s.color or fb_pal[i % len(fb_pal)])
            pb = ot.compute_pastel_fill_and_border(c_hex, pastel_weight=spec.get("pastel_fill_weight"))
            fi = ot.hex_to_origin_rgb_int(pb["fill_hex"])
            bi = ot.hex_to_origin_rgb_int(pb["border_hex"])
            gl.lt_exec(
                f"range rv = !{i + 1}; "
                f"set rv -pf 1; set rv -pfb {w_int}; set rv -pbc {bi}; set rv -pbw {bdr_lw}; "
                f"set rv -p2f 1; set rv -p2fb {fi}; set rv -p2fc {fi}; set rv -p2bc {bi}; set rv -p2bw {bdr_lw}; "
                f"set rv -c {bi};"
            )
            grp_lbl = str(s.meta.get("label") or s.name)
            leg_entries.append((i + 1, grp_lbl, pb["border_hex"], "bar"))

        gl.lt_exec("label -r Legend;")
        return leg_entries

    # 3d. Horizontal Forest / Ablation Plot (`forest_ci`)
    if layer.mark == "forest_ci" and layer.series:
        s0 = layer.series[0]
        ests = [float(v) for v in (s0.x or [])]
        K_f = len(ests)
        y_pos = [float(v) for v in (s0.y or [float(i + 1) for i in range(K_f)])]
        ci_lo = [float(v) for v in (s0.meta.get("ci_low") or ests)]
        ci_hi = [float(v) for v in (s0.meta.get("ci_high") or ests)]
        it_cols = list(s0.meta.get("item_colors") or layer.palette_colors or ot.resolve_series_colors(max(1, K_f), scheme=layer.color_scheme))

        f_cols: List[Tuple[str, str, List[float]]] = []
        f_meta: List[Tuple[int, str]] = []
        cap_dy = 0.10
        for i in range(K_f):
            yi = y_pos[i]
            est_i = ests[i]
            lo_i = ci_lo[i] if i < len(ci_lo) else est_i
            hi_i = ci_hi[i] if i < len(ci_hi) else est_i
            c_hex = ot.normalize_hex(it_cols[i % len(it_cols)])
            b0 = len(f_cols)
            # 0,1: horizontal CI bar; 2,3: left end-cap; 4,5: right end-cap; 6,7: center point estimate
            f_cols.append(("X", f"F{i+1}_BarX", [lo_i, hi_i]))
            f_cols.append(("Y", f"F{i+1}_BarY", [yi, yi]))
            f_cols.append(("X", f"F{i+1}_CLoX", [lo_i, lo_i]))
            f_cols.append(("Y", f"F{i+1}_CLoY", [yi - cap_dy, yi + cap_dy]))
            f_cols.append(("X", f"F{i+1}_CHiX", [hi_i, hi_i]))
            f_cols.append(("Y", f"F{i+1}_CHiY", [yi - cap_dy, yi + cap_dy]))
            f_cols.append(("X", f"F{i+1}_PtX", [est_i]))
            f_cols.append(("Y", f"F{i+1}_PtY", [yi]))
            f_meta.append((b0, c_hex))

        wks.cols = max(2, len(f_cols))
        for ci, (ax_r, c_nm, c_vs) in enumerate(f_cols):
            wks.from_list(ci, c_vs, lname=c_nm, axis=ax_r)
        wks.cols_axis("".join(c[0] for c in f_cols))

        ob.activate_layer(op, gp, layer_num_1based)
        cw_u = int(spec["curve_w_units"])
        mk_sz_f = float(s0.marker_size_pt or spec["marker_size_pt"]) * 1.15
        for b0, c_hex in f_meta:
            c_oc = ob._hex_to_origin_color(op, c_hex)
            p_bar = gl.add_plot(wks, coly=b0 + 1, colx=b0, type="l")
            p_bar.color = c_oc
            gl.lt_exec(f"range rf = !{len(gl.plot_list())}; set rf -w {cw_u};")

            for cx_c, cy_c in ((b0 + 2, b0 + 3), (b0 + 4, b0 + 5)):
                p_cap = gl.add_plot(wks, coly=cy_c, colx=cx_c, type="l")
                p_cap.color = c_oc
                gl.lt_exec(f"range rc = !{len(gl.plot_list())}; set rc -w {sub_w_u};")

            p_pt = gl.add_plot(wks, coly=b0 + 7, colx=b0 + 6, type="s")
            p_pt.color = c_oc
            p_pt.symbol_kind = 2
            p_pt.symbol_interior = 0
            p_pt.symbol_size = mk_sz_f

        gl.lt_exec("label -r Legend;")
        return []

    # 3e. Reaction Free-Energy Step Profile (`energy_step`) + Optional `TS‡` Spline Saddle Barriers
    if layer.mark == "energy_step" and layer.series:
        hw_e = float(layer.style_overrides.get("plateau_half_width", 0.28))
        cw_plat = int(round(1.35 * float(spec["curve_w_units"])))
        cw_conn = max(750, int(spec["sub_w_units"]))
        e_cols: List[Tuple[str, str, List[float]]] = []
        # (name, c_hex, conn_cols_idx_with_is_spline, plat_cols_idx, skip_leg)
        pw_draw_plan: List[Tuple[str, str, List[Tuple[int, int, bool]], List[Tuple[int, int]], bool]] = []

        fb_pw = ot.resolve_series_colors(max(1, len(layer.series)), scheme=layer.color_scheme)
        for p_i, s in enumerate(layer.series):
            c_hex = ot.normalize_hex(s.color or fb_pw[p_i % len(fb_pw)])
            skip_leg_s = bool(s.meta.get("skip_legend", False))
            if str(s.meta.get("line_connect", "")).strip().lower() in ("spline", "bspline") and not s.meta.get("plateau_segments"):
                sx_sp = [float(v) for v in (s.x or [])]
                sy_sp = [float(v) for v in (s.y or [])]
                if len(sx_sp) >= 2 and len(sx_sp) == len(sy_sp):
                    cx_i = len(e_cols)
                    e_cols.append(("X", f"TS{p_i+1}_X", sx_sp))
                    e_cols.append(("Y", f"TS{p_i+1}_Y", sy_sp))
                    pw_draw_plan.append((s.name, c_hex, [(cx_i, cx_i + 1, True)], [], True))
                continue

            steps_v = [float(v) for v in (s.y or s.meta.get("steps") or [])]
            if len(steps_v) < 2:
                continue
            hw_s = float(s.meta.get("plateau_half_width", hw_e))
            plat_segs = s.meta.get("plateau_segments") or [
                ([float(k + 1) - hw_s, float(k + 1) + hw_s], [g_v, g_v]) for k, g_v in enumerate(steps_v)
            ]
            conn_segs = s.meta.get("connector_segments") or [
                ([float(k + 1) + hw_s, float(k + 2) - hw_s], [steps_v[k], steps_v[k + 1]])
                for k in range(len(steps_v) - 1)
            ]
            ts_segs = s.meta.get("ts_segments") or []
            plat_cols_idx: List[Tuple[int, int]] = []
            conn_cols_idx: List[Tuple[int, int, bool]] = []
            for k_s, (sx_pair, sy_pair) in enumerate(conn_segs):
                sx_l = [float(v) for v in sx_pair]
                sy_l = [float(v) for v in sy_pair]
                is_sp_seg = len(sx_l) >= 3
                cx_i = len(e_cols)
                e_cols.append(("X", f"PW{p_i+1}_CX{k_s+1}", sx_l))
                e_cols.append(("Y", f"PW{p_i+1}_CY{k_s+1}", sy_l))
                conn_cols_idx.append((cx_i, cx_i + 1, is_sp_seg))
            for k_t, (tsx_pair, tsy_pair) in enumerate(ts_segs):
                cx_i = len(e_cols)
                e_cols.append(("X", f"PW{p_i+1}_TSX{k_t+1}", [float(v) for v in tsx_pair]))
                e_cols.append(("Y", f"PW{p_i+1}_TSY{k_t+1}", [float(v) for v in tsy_pair]))
                conn_cols_idx.append((cx_i, cx_i + 1, True))
            for k_p, (px_pair, py_pair) in enumerate(plat_segs):
                px_i = len(e_cols)
                e_cols.append(("X", f"PW{p_i+1}_PX{k_p+1}", [float(px_pair[0]), float(px_pair[1])]))
                e_cols.append(("Y", f"PW{p_i+1}_PY{k_p+1}", [float(py_pair[0]), float(py_pair[1])]))
                plat_cols_idx.append((px_i, px_i + 1))
            pw_draw_plan.append((s.name, c_hex, conn_cols_idx, plat_cols_idx, skip_leg_s))

        wks.cols = max(2, len(e_cols))
        for ci, (ax_r, c_nm, c_vs) in enumerate(e_cols):
            wks.from_list(ci, c_vs, lname=c_nm, axis=ax_r)
        wks.cols_axis("".join(c[0] for c in e_cols))

        ob.activate_layer(op, gp, layer_num_1based)
        # Draw dashed connectors & TS spline saddles first so thick horizontal plateaus sit cleanly on top of joints!
        for _nm, c_hex, conn_list, _plat_list, _sk_l in pw_draw_plan:
            c_oc = ob._hex_to_origin_color(op, c_hex)
            for cx_i, cy_i, is_sp_seg in conn_list:
                p_c = gl.add_plot(wks, coly=cy_i, colx=cx_i, type="l")
                p_c.color = c_oc
                cur_c_idx = len(gl.plot_list())
                if is_sp_seg:
                    gl.lt_exec(f"range rcn = !{cur_c_idx}; set rcn -l 9; set rcn -w {cw_conn}; set rcn -d 0;")
                else:
                    gl.lt_exec(f"range rcn = !{cur_c_idx}; set rcn -w {cw_conn}; set rcn -d 1;")

        for nm, c_hex, _conn_list, plat_list, sk_l in pw_draw_plan:
            if not plat_list:
                continue
            c_oc = ob._hex_to_origin_color(op, c_hex)
            first_plat_plot_idx: Optional[int] = None
            for px_i, py_i in plat_list:
                p_p = gl.add_plot(wks, coly=py_i, colx=px_i, type="l")
                p_p.color = c_oc
                cur_p_idx = len(gl.plot_list())
                if first_plat_plot_idx is None:
                    first_plat_plot_idx = cur_p_idx
                gl.lt_exec(f"range rpl = !{cur_p_idx}; set rpl -w {cw_plat}; set rpl -d 0;")
            if first_plat_plot_idx is not None and not sk_l:
                leg_entries.append((first_plat_plot_idx, nm, c_hex, "line"))

        gl.lt_exec("label -r Legend;")
        return leg_entries

    # 3f. Kaplan-Meier Survival Step Curve + Greenwood 95% CI + Vertical Censor Ticks (`km_step`)
    if layer.mark == "km_step" and layer.series:
        km_cols: List[Tuple[str, str, List[float]]] = []
        km_plan: List[Dict[str, Any]] = []
        fb_km = ot.resolve_series_colors(max(1, len(layer.series)), scheme=layer.color_scheme)

        for a_i, s in enumerate(layer.series):
            xv_k = [float(v) for v in (s.x or [])]
            yv_k = [float(v) for v in (s.y or [])]
            if not xv_k or len(xv_k) != len(yv_k):
                continue
            c_hex = ot.normalize_hex(s.color or fb_km[a_i % len(fb_km)])
            plan_it: Dict[str, Any] = {
                "name": s.name,
                "c_hex": c_hex,
                "line_style": s.line_style,
                "line_width_pt": s.line_width_pt,
                "skip_legend": bool(s.meta.get("skip_legend", False)),
                "col_x": len(km_cols),
                "col_y": len(km_cols) + 1,
                "col_lo": None,
                "col_hi": None,
                "col_cx": None,
                "col_cy": None,
            }
            km_cols.append(("X", f"Arm{a_i+1}_Time", xv_k))
            km_cols.append(("Y", s.name, yv_k))
            if s.y_low is not None and s.y_high is not None and len(s.y_low) == len(xv_k) and len(s.y_high) == len(xv_k):
                plan_it["col_lo"] = len(km_cols)
                km_cols.append(("Y", f"Arm{a_i+1}_CILow", [float(v) for v in s.y_low]))
                plan_it["col_hi"] = len(km_cols)
                km_cols.append(("Y", f"Arm{a_i+1}_CIHigh", [float(v) for v in s.y_high]))
            cx_raw = s.meta.get("censored_x") if s.meta.get("censored_x") is not None else s.meta.get("censored_time")
            cy_raw = s.meta.get("censored_y") if s.meta.get("censored_y") is not None else s.meta.get("censored_surv")
            if cx_raw and cy_raw and len(cx_raw) == len(cy_raw):
                plan_it["col_cx"] = len(km_cols)
                km_cols.append(("X", f"Arm{a_i+1}_CensT", [float(v) for v in cx_raw]))
                plan_it["col_cy"] = len(km_cols)
                km_cols.append(("Y", f"Arm{a_i+1}_CensS", [float(v) for v in cy_raw]))
            km_plan.append(plan_it)

        wks.cols = max(2, len(km_cols))
        for ci, (ax_r, c_nm, c_vs) in enumerate(km_cols):
            wks.from_list(ci, c_vs, lname=c_nm, axis=ax_r)
        wks.cols_axis("".join(c[0] for c in km_cols))

        ob.activate_layer(op, gp, layer_num_1based)
        cw_main = int(spec["curve_w_units"])
        cens_sz = 8.5 if float(spec["page_rect_w_in"]) >= 6.0 else max(3.8, float(spec["marker_size_pt"]) * 1.15)

        # Pass 1: Step-Horz shaded 95% CI bands (`set rr -l 11`, `type=9`, `transparency=78`)
        for pit in km_plan:
            if pit["col_lo"] is not None and pit["col_hi"] is not None:
                c_oc = ob._hex_to_origin_color(op, pit["c_hex"])
                p_lo = gl.add_plot(wks, coly=int(pit["col_lo"]), colx=int(pit["col_x"]), type=200)
                lo_idx = len(gl.plot_list())
                p_hi = gl.add_plot(wks, coly=int(pit["col_hi"]), colx=int(pit["col_x"]), type=200)
                hi_idx = len(gl.plot_list())
                p_lo.color = c_oc
                p_hi.color = c_oc
                p_lo.set_fill_area(above=c_oc, type=9, below=c_oc)
                p_lo.transparency = 78
                p_hi.transparency = 100
                gl.lt_exec(
                    f"range rlo = !{lo_idx}; set rlo -l 11; set rlo -w 50; "
                    f"range rhi = !{hi_idx}; set rhi -l 11; set rhi -w 50;"
                )

        # Pass 2: Main survival Step-Horz curves + crisp `-k 10` vertical bar (`|`) censor ticks
        for pit in km_plan:
            c_oc = ob._hex_to_origin_color(op, pit["c_hex"])
            p_m = gl.add_plot(wks, coly=int(pit["col_y"]), colx=int(pit["col_x"]), type=200)
            m_idx = len(gl.plot_list())
            p_m.color = c_oc
            d_c = _line_style_code(pit["line_style"])
            gl.lt_exec(f"range rm = !{m_idx}; set rm -l 11; set rm -w {cw_main}; set rm -d {d_c};")
            if pit["col_cx"] is not None and pit["col_cy"] is not None:
                p_cs = gl.add_plot(wks, coly=int(pit["col_cy"]), colx=int(pit["col_cx"]), type=201)
                cs_idx = len(gl.plot_list())
                p_cs.color = c_oc
                cw_cens = int(max(600, cw_main * 0.65))
                gl.lt_exec(f"range rc = !{cs_idx}; set rc -k 10; set rc -z {cens_sz}; set rc -w {cw_cens};")
            if not pit["skip_legend"]:
                leg_entries.append((m_idx, pit["name"], pit["c_hex"], "line_dashed" if d_c == 1 else "line"))

        gl.lt_exec("label -r Legend;")
        return leg_entries

    # 3g. 2D Vector / Quiver Field (`vector_quiver`: NaN-separated 2-col native vector shafts + 26° V-arrowheads)
    if layer.mark == "vector_quiver" and layer.series:
        has_bg_contour = any(ly.mark in ("contour_pseudocolor", "matrix_heatmap") for ly in panel.layers)
        box_w_q = float(spec["box_sq_side_in"] if (has_bg_contour or panel.equal_aspect) else spec["box_rect_w_in"])
        box_h_q = float(spec["box_sq_side_in"] if (has_bg_contour or panel.equal_aspect) else spec["box_rect_h_in"])
        cos26 = math.cos(math.radians(26.0))
        sin26 = math.sin(math.radians(26.0))

        for v_i, s in enumerate(layer.series):
            xv_q = [float(v) for v in (s.x or [])]
            yv_q = [float(v) for v in (s.y or [])]
            if not xv_q or len(xv_q) != len(yv_q):
                continue
            xe_raw = s.meta.get("x_end")
            ye_raw = s.meta.get("y_end")
            if xe_raw is not None and ye_raw is not None and len(xe_raw) == len(xv_q) and len(ye_raw) == len(yv_q):
                x2_q = [float(v) for v in xe_raw]
                y2_q = [float(v) for v in ye_raw]
            else:
                u_q = [float(v) for v in (s.meta.get("u") or [0.0] * len(xv_q))]
                v_q = [float(v) for v in (s.meta.get("v") or [0.0] * len(yv_q))]
                ux = sorted(set(round(v, 8) for v in xv_q))
                uy = sorted(set(round(v, 8) for v in yv_q))
                dx_g = min((ux[k + 1] - ux[k] for k in range(len(ux) - 1)), default=max(max(xv_q) - min(xv_q), 1.0) / 10.0)
                dy_g = min((uy[k + 1] - uy[k] for k in range(len(uy) - 1)), default=max(max(yv_q) - min(yv_q), 1.0) / 10.0)
                mags = [math.hypot(uu, vv) for uu, vv in zip(u_q, v_q)]
                p95_m = float(np.percentile(mags, 95.0)) if mags else 1.0
                v_scale = float(s.meta.get("arrow_scale") or (0.78 * min(dx_g, dy_g) / max(p95_m, 1e-9)))
                x2_q = [xx + v_scale * uu for xx, uu in zip(xv_q, u_q)]
                y2_q = [yy + v_scale * vv for yy, vv in zip(yv_q, v_q)]

            x_sp_q = (
                abs(float(panel.x_axis.limits[1]) - float(panel.x_axis.limits[0]))
                if panel.x_axis.limits is not None
                else max(max(xv_q + x2_q) - min(xv_q + x2_q), 1e-6)
            )
            y_sp_q = (
                abs(float(panel.y1_axis.limits[1]) - float(panel.y1_axis.limits[0]))
                if panel.y1_axis.limits is not None
                else max(max(yv_q + y2_q) - min(yv_q + y2_q), 1e-6)
            )
            x_sp_q = max(x_sp_q, 1e-6)
            y_sp_q = max(y_sp_q, 1e-6)

            nan_v = float("nan")
            seg_x: List[float] = []
            seg_y: List[float] = []
            w_scale_ref = box_w_q / 4.80
            for x1_i, y1_i, x2_i, y2_i in zip(xv_q, yv_q, x2_q, y2_q):
                ux_in = ((x2_i - x1_i) / x_sp_q) * box_w_q
                uy_in = ((y2_i - y1_i) / y_sp_q) * box_h_q
                len_in = math.hypot(ux_in, uy_in)
                if len_in <= 1e-7:
                    continue
                ex, ey = ux_in / len_in, uy_in / len_in
                wing_in = min(0.105 * w_scale_ref, max(0.024 * w_scale_ref, 0.30 * len_in))
                bx_in, by_in = -ex, -ey
                lx_in = wing_in * (bx_in * cos26 - by_in * sin26)
                ly_in = wing_in * (bx_in * sin26 + by_in * cos26)
                rx_in = wing_in * (bx_in * cos26 + by_in * sin26)
                ry_in = wing_in * (-bx_in * sin26 + by_in * cos26)
                xh_l = x2_i + (lx_in / max(box_w_q, 1e-6)) * x_sp_q
                yh_l = y2_i + (ly_in / max(box_h_q, 1e-6)) * y_sp_q
                xh_r = x2_i + (rx_in / max(box_w_q, 1e-6)) * x_sp_q
                yh_r = y2_i + (ry_in / max(box_h_q, 1e-6)) * y_sp_q
                seg_x.extend([x1_i, x2_i, xh_l, nan_v, x2_i, xh_r, nan_v])
                seg_y.extend([y1_i, y2_i, yh_l, nan_v, y2_i, yh_r, nan_v])

            if not seg_x:
                continue
            if v_i == 0:
                wks_v = wks
            else:
                vq_sh = ob.unique_origin_short_name(f"Vec{v_i+1}", used_sheets, default="Vec")
                wks_v = wb.add_sheet(vq_sh)
            wks_v.cols = 2
            wks_v.from_list(0, seg_x, lname="Vec_X", axis="X")
            wks_v.from_list(1, seg_y, lname=s.name or "Vec_Y", axis="Y")
            wks_v.cols_axis("XY")

            ob.activate_layer(op, gp, layer_num_1based)
            vec_hex = ot.normalize_hex(s.color or ("#111111" if has_bg_contour else "#1E293B"))
            vec_int = ot.hex_to_origin_rgb_int(vec_hex)
            vec_w = max(480, int(round(0.88 * float(spec["sub_w_units"]))))
            p_vq = gl.add_plot(wks_v, coly=1, colx=0, type="l")
            p_vq.color = ob._hex_to_origin_color(op, vec_hex)
            vq_idx = len(gl.plot_list())
            gl.lt_exec(f"range rv = !{vq_idx}; set rv -c {vec_int}; set rv -w {vec_w}; set rv -d 0; label -r Legend;")
            if not s.meta.get("skip_legend") and not has_bg_contour and len(layer.series) > 1:
                leg_entries.append((vq_idx, s.name, vec_hex, "line"))
        return leg_entries

    # 3h. Stacked Ridgeline / Joyplot (`ridge_joyplot` — Opaque white occlusion + translucent color fill)
    if layer.mark == "ridge_joyplot" and layer.series:
        r_cols: List[Tuple[str, str, List[float]]] = []
        r_plan: List[Dict[str, Any]] = []
        for idx, s in enumerate(layer.series):
            xv = [float(v) for v in (s.x or [])]
            yv = [float(v) for v in (s.y or [])]
            if not xv or len(xv) != len(yv):
                continue
            by = float(s.meta.get("baseline_y", 0.0))
            cx_i = len(r_cols)
            r_cols.append(("X", f"R{idx+1}_X", xv))
            r_cols.append(("Y", f"R{idx+1}_Y", yv))
            r_cols.append(("Y", f"R{idx+1}_B", [by] * len(xv)))
            r_plan.append({
                "cx": cx_i,
                "cy": cx_i + 1,
                "cb": cx_i + 2,
                "color": ot.normalize_hex(s.color or "#3E86DE"),
                "alpha": float(s.fill_alpha if s.fill_alpha is not None else 0.80),
                "lw": float(s.line_width_pt or 1.8),
            })
        if r_cols:
            wks.cols = len(r_cols)
            for ci, (ax_r, c_nm, c_vs) in enumerate(r_cols):
                wks.from_list(ci, c_vs, lname=c_nm, axis=ax_r)
            wks.cols_axis("".join(c[0] for c in r_cols))
            ob.activate_layer(op, gp, layer_num_1based)
            white_oc = ob._hex_to_origin_color(op, "#FFFFFF")
            for rp_it in r_plan:
                # Pass 1: Opaque white occlusion polygon hiding lower ridges behind this foreground ridge
                pm_top = gl.add_plot(wks, coly=int(rp_it["cy"]), colx=int(rp_it["cx"]), type="l")
                pm_idx = len(gl.plot_list())
                pm_base = gl.add_plot(wks, coly=int(rp_it["cb"]), colx=int(rp_it["cx"]), type="l")
                pmb_idx = len(gl.plot_list())
                pm_top.color = white_oc
                pm_base.color = white_oc
                pm_top.set_fill_area(above=white_oc, type=9, below=white_oc)
                pm_top.transparency = 0
                pm_base.transparency = 100
                gl.lt_exec(f"range rwt = !{pm_idx}; set rwt -w 1; range rwb = !{pmb_idx}; set rwb -w 1;")

                # Pass 2: Translucent colored fill + crisp foreground ridge outline
                c_oc = ob._hex_to_origin_color(op, str(rp_it["color"]))
                pr_top = gl.add_plot(wks, coly=int(rp_it["cy"]), colx=int(rp_it["cx"]), type="l")
                prt_idx = len(gl.plot_list())
                pr_base = gl.add_plot(wks, coly=int(rp_it["cb"]), colx=int(rp_it["cx"]), type="l")
                prb_idx = len(gl.plot_list())
                pr_top.color = c_oc
                pr_base.color = c_oc
                pr_top.set_fill_area(above=c_oc, type=9, below=c_oc)
                pr_top.transparency = int(round((1.0 - max(0.05, min(0.95, float(rp_it["alpha"])))) * 100.0))
                pr_base.transparency = 100
                w_u_r = max(350, int(round(float(rp_it["lw"]) * 500.0)))
                ink_oc_r = ob._hex_to_origin_color(op, "#1E293B")
                pr_outline = gl.add_plot(wks, coly=int(rp_it["cy"]), colx=int(rp_it["cx"]), type="l")
                pro_idx = len(gl.plot_list())
                pr_outline.color = ink_oc_r
                gl.lt_exec(f"range rrtop = !{prt_idx}; set rrtop -w 0; range rrbot = !{prb_idx}; set rrbot -w 0; range rro = !{pro_idx}; set rro -w {w_u_r};")
        gl.lt_exec("label -r Legend;")
        return leg_entries

    def _add_xyl_label_overlay(
        tag_prefix: str,
        lx_vals: List[float],
        ly_vals: List[float],
        lbl_texts: List[str],
        *,
        color_hex: str = "#111111",
        base_pt_cap: float = 16.5,
        x_offset_pts: int = 0,
        y_offset_pts: int = 0,
    ) -> None:
        """Add an XYL scatter+label overlay and style its native DataPlot Label layer without invalid FormatStrings."""
        if not (lx_vals and ly_vals and lbl_texts):
            return
        n_ov = min(len(lx_vals), len(ly_vals), len(lbl_texts))
        if n_ov <= 0:
            return
        ov_sh = ob.unique_origin_short_name(f"{tag_prefix}L{layer_num_1based}", used_sheets, default=tag_prefix)
        wks_ov = wb.add_sheet(ov_sh)
        wks_ov.cols = 3
        wks_ov.from_list(0, [float(v) for v in lx_vals[:n_ov]], lname="LX", axis="X")
        wks_ov.from_list(1, [float(v) for v in ly_vals[:n_ov]], lname="LY", axis="Y")
        try:
            wks_ov.obj[2].DataFormat = 1
        except Exception:
            pass
        wks_ov.from_list(2, [str(v) for v in lbl_texts[:n_ov]], lname="Label", axis="L")
        wks_ov.cols_axis("XYL")
        ob.activate_layer(op, gp, layer_num_1based)
        pre_cnt_ov = len(gl.plot_list())
        dr_ov = op.make_DataRange()
        dr_ov.Add("X", wks_ov.obj, 0, 0, -1, 0)
        dr_ov.Add("Y", wks_ov.obj, 0, 1, -1, 1)
        dr_ov.Add("L", wks_ov.obj, 0, 2, -1, 2)
        gl.add_plot(dr_ov, type=201)
        post_plist = gl.plot_list()
        if len(post_plist) > pre_cnt_ov:
            post_plist[pre_cnt_ov].symbol_size = 0
        if len(post_plist) >= pre_cnt_ov + 2:
            raw_base_pt = float(spec.get("callout_pt") or spec.get("tick_pt") or base_pt_cap) * 0.90
            ov_pt = min(float(base_pt_cap), raw_base_pt)
            comp_ov_fs = ob._compute_compensated_layer_pt(op, gp, layer_num_1based, ov_pt)
            tr_ov = post_plist[pre_cnt_ov + 1].obj.Theme
            if tr_ov is not None:
                tr_ov.SetIntValue(ot.hex_to_origin_rgb_int(color_hex), "Color")
                if int(tnr_dword) != 0:
                    tr_ov.SetIntValue(int(tnr_dword), "Face")
                tr_ov.SetDoubleValue(float(comp_ov_fs), "Size")
                tr_ov.SetIntValue(int(spec["bold_int"]), "Bold")
                if x_offset_pts:
                    tr_ov.SetIntValue(int(x_offset_pts), "XOffset")
                if y_offset_pts:
                    tr_ov.SetIntValue(int(y_offset_pts), "YOffset")
                post_plist[pre_cnt_ov + 1].obj.Theme = tr_ov

    # 3i. 4D Bubble Plot (`bubble_4d`: sorted size- & color-mapped scatter + optional SPECTRUM1 colorbar)
    if layer.mark == "bubble_4d" and layer.series:
        s0 = layer.series[0]
        xv = [float(v) for v in (s0.x or [])]
        yv = [float(v) for v in (s0.y or [])]
        n_pts = min(len(xv), len(yv))
        if n_pts == 0:
            return leg_entries
        x_sp_b = max(max(xv) - min(xv), 1e-6)
        y_sp_b = max(max(yv) - min(yv), 1e-6)
        sz_vals = [float(v) for v in (s0.meta.get("sizes") or [1.0] * n_pts)][:n_pts]
        c_vals = [float(v) for v in (s0.meta.get("color_values") or [float(i) for i in range(n_pts)])][:n_pts]
        pw_bub = float(spec.get("page_rect_w_in") or 10.4)
        default_sz_rng = [10.0, 28.0] if pw_bub >= 8.0 else [7.0, 22.0]
        sz_range = s0.meta.get("size_range_pt") or default_sz_rng
        if list(sz_range) == [7.0, 25.0] and pw_bub >= 8.0:
            sz_range = default_sz_rng
        sz_lo_pt, sz_hi_pt = float(sz_range[0]), float(sz_range[1])

        sz_min, sz_max = min(sz_vals), max(sz_vals)
        sz_span = max(sz_max - sz_min, 1e-12)
        c_lims_raw = s0.meta.get("c_limits")
        if isinstance(c_lims_raw, (list, tuple)) and len(c_lims_raw) == 2:
            c_min, c_max = float(min(c_lims_raw)), float(max(c_lims_raw))
        else:
            c_min, c_max = min(c_vals), max(c_vals)
        c_span = max(c_max - c_min, 1e-12)

        stops = list(layer.palette_colors or ot.get_scheme_color_stops(layer.color_scheme or "viridis"))
        lut_256 = ot.interpolate_color_stops(stops, 256)

        # Optional 100%-transparent 2x2 dummy contour to bind native `SPECTRUM1` colorbar over exact `[c_min..c_max]`
        mb_cb = op.new_book("m", lname=f"{gp.name}_BubCB")
        ms_cb = mb_cb[0]
        ms_cb.from_np(np.array([[c_min, c_max], [c_min, c_max]], dtype=float))
        ms_cb.xymap = (min(xv), max(xv), min(yv), max(yv))
        ob.activate_layer(op, gp, layer_num_1based)
        p_cb = gl.add_mplot(ms_cb, 0, type=105)
        gl.lt_exec("if (exist(3DCOLOR, 16)) { label -r 3DCOLOR; }; layer.speed.mode=0;")
        pal_cb_f = pal_tmp_dir / f"{gp.name}_L{layer_num_1based}_bub.pal"
        _apply_2d_mplot_colormap_and_zlevels(p_cb, layer, pal_cb_f, c_min, c_max)
        p_cb.transparency = 100
        cb_p_idx = len(gl.plot_list())
        gl.lt_exec(f"range rcb = !{cb_p_idx}; set rcb -l 0; set rcb -Z 0;")

        # Plot bubbles largest-to-smallest so smaller bubbles always remain visible on top
        order = sorted(range(n_pts), key=lambda i: -sz_vals[i])
        b_cols: List[Tuple[str, str, List[float]]] = []
        b_meta: List[Tuple[int, float, str]] = []
        pt_lbls_raw = s0.meta.get("point_labels")
        lbl_offs_raw = s0.meta.get("label_offsets")
        lbl_xs: List[float] = []
        lbl_ys: List[float] = []
        lbl_txts: List[str] = []
        for rank_i, idx in enumerate(order):
            t_sz = (sz_vals[idx] - sz_min) / sz_span if sz_span > 1e-11 else 0.5
            pt_sz = sz_lo_pt + math.sqrt(max(0.0, min(1.0, t_sz))) * (sz_hi_pt - sz_lo_pt)
            t_c = max(0.0, min(1.0, (c_vals[idx] - c_min) / c_span))
            hex_c = ot.normalize_hex(lut_256[min(255, int(round(t_c * 255)))])
            c_idx_b = len(b_cols)
            b_cols.append(("X", f"BX_{rank_i+1}", [xv[idx]]))
            b_cols.append(("Y", f"BY_{rank_i+1}", [yv[idx]]))
            b_meta.append((c_idx_b, pt_sz, hex_c))
            if isinstance(pt_lbls_raw, (list, tuple)) and idx < len(pt_lbls_raw) and str(pt_lbls_raw[idx] or "").strip():
                off_dx, off_dy = 0.045, 0.025
                if (
                    isinstance(lbl_offs_raw, (list, tuple))
                    and idx < len(lbl_offs_raw)
                    and isinstance(lbl_offs_raw[idx], (list, tuple))
                    and len(lbl_offs_raw[idx]) >= 2
                ):
                    off_dx = float(lbl_offs_raw[idx][0])
                    off_dy = float(lbl_offs_raw[idx][1])
                lbl_xs.append(xv[idx] + off_dx * x_sp_b)
                lbl_ys.append(yv[idx] + off_dy * y_sp_b)
                lbl_txts.append(str(pt_lbls_raw[idx]))

        wks.cols = max(2, len(b_cols))
        for ci, (ax_r, c_nm, c_vs) in enumerate(b_cols):
            wks.from_list(ci, c_vs, lname=c_nm, axis=ax_r)
        wks.cols_axis("".join(c[0] for c in b_cols))

        ob.activate_layer(op, gp, layer_num_1based)
        alpha_t = int(s0.meta.get("alpha_pct", 18))
        for c_idx_b, pt_sz, hex_c in b_meta:
            pb_c = ob._hex_to_origin_color(op, hex_c)
            p_b = gl.add_plot(wks, coly=c_idx_b + 1, colx=c_idx_b, type="s")
            p_b.color = pb_c
            p_b.symbol_kind = 2
            p_b.symbol_interior = 0
            p_b.symbol_size = round(float(pt_sz), 2)
            p_b.transparency = alpha_t

        if lbl_txts:
            _add_xyl_label_overlay(
                "BubLbl",
                lbl_xs,
                lbl_ys,
                lbl_txts,
                color_hex="#1E293B",
                base_pt_cap=18.5,
                x_offset_pts=0,
                y_offset_pts=0,
            )
        gl.lt_exec("label -r Legend;")
        return leg_entries

    # 3j. Paired Dumbbell / Lollipop Comparison (`dumbbell_slope`)
    if layer.mark == "dumbbell_slope" and layer.series:
        s0 = layer.series[0]
        variant = str(s0.meta.get("variant") or "dumbbell").strip().lower()
        db_cols: List[Tuple[str, str, List[Any]]] = []
        nan_v = float("nan")

        if variant == "lollipop":
            xv = [float(v) for v in (s0.x or [])]
            yv = [float(v) for v in (s0.y or [float(i + 1) for i in range(len(xv))])]
            base_v = float(s0.meta.get("baseline", 0.0))
            pos_hex = ot.normalize_hex(s0.meta.get("positive_color") or "#D84B5C")
            neg_hex = ot.normalize_hex(s0.meta.get("negative_color") or "#2B6CB0")
            pos_sx, pos_sy, pos_px, pos_py = [], [], [], []
            neg_sx, neg_sy, neg_px, neg_py = [], [], [], []
            for xi, yi in zip(xv, yv):
                if xi >= base_v:
                    pos_sx.extend([base_v, xi, nan_v])
                    pos_sy.extend([yi, yi, nan_v])
                    pos_px.append(xi)
                    pos_py.append(yi)
                else:
                    neg_sx.extend([base_v, xi, nan_v])
                    neg_sy.extend([yi, yi, nan_v])
                    neg_px.append(xi)
                    neg_py.append(yi)
            col_specs_db: List[Tuple[str, str, List[float], str, str]] = []
            if pos_px:
                col_specs_db.append(("l", pos_hex, pos_sx, pos_sy, "PosStem"))
                col_specs_db.append(("s", pos_hex, pos_px, pos_py, "PosDot"))
            if neg_px:
                col_specs_db.append(("l", neg_hex, neg_sx, neg_sy, "NegStem"))
                col_specs_db.append(("s", neg_hex, neg_px, neg_py, "NegDot"))
            for k_it, (_, _, xs_k, ys_k, nm_k) in enumerate(col_specs_db):
                db_cols.append(("X", f"{nm_k}_X", xs_k))
                db_cols.append(("Y", f"{nm_k}_Y", ys_k))
            wks.cols = max(2, len(db_cols))
            for ci, (ax_r, c_nm, c_vs) in enumerate(db_cols):
                wks.from_list(ci, c_vs, lname=c_nm, axis=ax_r)
            wks.cols_axis("".join(c[0] for c in db_cols))
            ob.activate_layer(op, gp, layer_num_1based)
            w_stem = int(spec["curve_w_units"])
            pw_db = float(spec.get("page_rect_w_in") or 10.4)
            def_mk_db = max(11.0, float(spec.get("marker_size_pt") or 7.5) * 1.45) if pw_db >= 8.0 else 8.5
            mk_sz_l = float(s0.marker_size_pt or def_mk_db)
            if abs(mk_sz_l - 8.5) < 0.05 and pw_db >= 8.0:
                mk_sz_l = def_mk_db
            for k_it, (pt_k, hx_k, _, _, _) in enumerate(col_specs_db):
                p_k = gl.add_plot(wks, coly=2 * k_it + 1, colx=2 * k_it, type=pt_k)
                p_k.color = ob._hex_to_origin_color(op, hx_k)
                if pt_k == "l":
                    gl.lt_exec(f"range rdl = !{len(gl.plot_list())}; set rdl -w {w_stem};")
                else:
                    p_k.symbol_kind = 2
                    p_k.symbol_interior = 0
                    p_k.symbol_size = mk_sz_l
            lbls_d = s0.meta.get("delta_labels") or []
            if lbls_d and xv:
                x_sp_l = max(max(xv + [base_v]) - min(xv + [base_v]), 1e-6)
                lx_pos = [
                    (max(xi, base_v) + 0.065 * x_sp_l) if xi >= base_v else (xi - 0.21 * x_sp_l)
                    for xi in xv
                ]
                _add_xyl_label_overlay(
                    "LolLbl",
                    lx_pos,
                    yv,
                    [str(v) for v in lbls_d[:len(xv)]],
                    color_hex="#111111",
                    base_pt_cap=19.0,
                )
        else:
            x_bef = [float(v) for v in (s0.x or [])]
            x_aft = [float(v) for v in (s0.meta.get("x_after") or (layer.series[1].x if len(layer.series) > 1 and layer.series[1].x else x_bef))]
            yv = [float(v) for v in (s0.y or [float(i + 1) for i in range(len(x_bef))])]
            sx_conn, sy_conn = [], []
            for xb_i, xa_i, yi in zip(x_bef, x_aft, yv):
                sx_conn.extend([xb_i, xa_i, nan_v])
                sy_conn.extend([yi, yi, nan_v])
            db_cols = [
                ("X", "Conn_X", sx_conn),
                ("Y", "Conn_Y", sy_conn),
                ("X", "Bef_X", x_bef),
                ("Y", "Bef_Y", yv),
                ("X", "Aft_X", x_aft),
                ("Y", "Aft_Y", yv),
            ]
            wks.cols = 6
            for ci, (ax_r, c_nm, c_vs) in enumerate(db_cols):
                wks.from_list(ci, c_vs, lname=c_nm, axis=ax_r)
            wks.cols_axis("XYXYXY")
            ob.activate_layer(op, gp, layer_num_1based)
            p_conn = gl.add_plot(wks, coly=1, colx=0, type="l")
            p_conn.color = ob._hex_to_origin_color(op, "#64748B")
            gl.lt_exec(f"range rdbc = !{len(gl.plot_list())}; set rdbc -w {int(spec['sub_w_units'])};")

            c_bef = ot.normalize_hex(s0.color or "#2B6CB0")
            c_aft = ot.normalize_hex(layer.series[1].color if len(layer.series) > 1 and layer.series[1].color else "#D84B5C")
            pw_db2 = float(spec.get("page_rect_w_in") or 10.4)
            def_mk_db2 = max(11.0, float(spec.get("marker_size_pt") or 7.5) * 1.45) if pw_db2 >= 8.0 else 8.5
            mk_sz_db = float(s0.marker_size_pt or def_mk_db2)
            if abs(mk_sz_db - 8.5) < 0.05 and pw_db2 >= 8.0:
                mk_sz_db = def_mk_db2
            p_b = gl.add_plot(wks, coly=3, colx=2, type="s")
            p_b.color = ob._hex_to_origin_color(op, c_bef)
            p_b.symbol_kind = 2
            p_b.symbol_interior = 0
            p_b.symbol_size = mk_sz_db
            leg_entries.append((len(gl.plot_list()), s0.name, c_bef, "scatter"))

            p_a = gl.add_plot(wks, coly=5, colx=4, type="s")
            p_a.color = ob._hex_to_origin_color(op, c_aft)
            p_a.symbol_kind = 2
            p_a.symbol_interior = 0
            p_a.symbol_size = mk_sz_db
            if len(layer.series) > 1:
                leg_entries.append((len(gl.plot_list()), layer.series[1].name, c_aft, "scatter"))

            lbls_d = s0.meta.get("delta_labels") or []
            if lbls_d and x_bef:
                x_sp_d = max(max(x_bef + x_aft) - min(x_bef + x_aft), 1e-6)
                lx_db = [max(xb_i, xa_i) + 0.065 * x_sp_d for xb_i, xa_i in zip(x_bef, x_aft)]
                _add_xyl_label_overlay(
                    "DbLbl",
                    lx_db,
                    yv,
                    [str(v) for v in lbls_d[:len(x_bef)]],
                    color_hex="#111111",
                    base_pt_cap=19.0,
                )
        gl.lt_exec("label -r Legend;")
        return leg_entries

    # 4. Line / Scatter / Step-Line / Shaded Band / Waterfall (`line_scatter`, `scatter`, `step_line`, `waterfall`, `deconv_envelope`)
    def _expand_cols_with_row_breaks(
        cols: List[List[Any]],
        raw_breaks: Optional[Sequence[int]],
    ) -> List[List[Any]]:
        if not raw_breaks or not cols:
            return cols
        n_len = len(cols[0])
        brk_set = {int(r) for r in raw_breaks if 0 < int(r) < n_len}
        if not brk_set:
            return cols
        out_cols: List[List[Any]] = [[] for _ in cols]
        for row_i in range(n_len):
            if row_i in brk_set:
                for ci in range(len(cols)):
                    out_cols[ci].append(float("nan"))
            for ci, col_vals in enumerate(cols):
                out_cols[ci].append(col_vals[row_i])
        return out_cols

    def _build_horizontal_fill_polygon(
        xv_seq: Sequence[Any],
        yv_seq: Sequence[Any],
        x_base: float,
    ) -> Tuple[List[float], List[float]]:
        poly_x: List[float] = []
        poly_y: List[float] = []
        seg_x: List[float] = []
        seg_y: List[float] = []

        def _flush_seg() -> None:
            if len(seg_x) >= 2:
                if poly_x:
                    poly_x.append(float("nan"))
                    poly_y.append(float("nan"))
                poly_x.append(x_base)
                poly_y.append(seg_y[0])
                poly_x.extend(seg_x)
                poly_y.extend(seg_y)
                poly_x.append(x_base)
                poly_y.append(seg_y[-1])
            seg_x.clear()
            seg_y.clear()

        for xv_i, yv_i in zip(xv_seq, yv_seq):
            if (
                isinstance(xv_i, (int, float))
                and not isinstance(xv_i, bool)
                and isinstance(yv_i, (int, float))
                and not isinstance(yv_i, bool)
                and math.isfinite(float(xv_i))
                and math.isfinite(float(yv_i))
            ):
                seg_x.append(float(xv_i))
                seg_y.append(float(yv_i))
            else:
                _flush_seg()
        _flush_seg()
        return poly_x, poly_y

    # Restricted shared-X grouped `plotxy` fast path for dense pure-line multi-series (e.g., 10-80 electronic bands):
    # writes 1+N columns (shared X + N Ys), issues 1 `plotxy` per style run, ungroups in descending index order,
    # and applies uniform color/width/dash in ONE LabTalk command (5-15x faster than N serial COM `add_plot` loops).
    def _can_use_shared_x_grouped_fast_path() -> bool:
        if not bool(getattr(oc.get_session_capabilities(), "supports_grouped_line_plotxy", True)):
            return False
        if layer.mark != "line_scatter" or categorical_linked_x or len(layer.series) < 6:
            return False
        s0_fp = layer.series[0]
        if s0_fp.x is None or len(s0_fp.x) != len(s0_fp.y or []) or len(s0_fp.x) < 2:
            return False
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in s0_fp.x):
            return False
        ref_x_fp = [float(v) for v in s0_fp.x]
        ref_brk_fp = tuple(int(r) for r in (getattr(s0_fp, "break_before_rows", None) or ()))
        for s_fp in layer.series:
            if s_fp.x is None or len(s_fp.x) != len(ref_x_fp) or len(s_fp.y or []) != len(ref_x_fp):
                return False
            if tuple(int(r) for r in (getattr(s_fp, "break_before_rows", None) or ())) != ref_brk_fp:
                return False
            if str(s_fp.role or "").strip().lower() == "baseline":
                return False
            if _marker_cmd_and_interior(s_fp.marker_style)[0] is not None:
                return False
            if str(s_fp.line_style or "solid").strip().lower() in ("none", "", "false"):
                return False
            lc_fp = str(s_fp.meta.get("line_connect") or s_fp.meta.get("connect") or "").strip().lower()
            if lc_fp in ("step", "step_horz", "spline", "bspline"):
                return False
            if s_fp.y_err is not None or s_fp.y_low is not None or s_fp.y_high is not None:
                return False
            if bool(getattr(s_fp, "fill_to_baseline", False)) or (s_fp.fill_alpha is not None and float(s_fp.fill_alpha) > 0.0):
                return False
            if (
                s_fp.show_value_labels
                or layer.show_value_labels
                or s_fp.label_placement is not None
                or layer.label_placement is not None
            ):
                return False
            if not all(
                isinstance(v, (int, float))
                and not isinstance(v, bool)
                and math.isfinite(float(v))
                and float(v) == rx
                for v, rx in zip(s_fp.x, ref_x_fp)
            ):
                return False
        return True

    if _can_use_shared_x_grouped_fast_path():
        s0_fp = layer.series[0]
        raw_brk_fp = getattr(s0_fp, "break_before_rows", None)
        if raw_brk_fp and not bool(getattr(oc.get_session_capabilities(), "supports_missing_row_line_break", True)):
            raise RuntimeError("ERR_ORIGIN_CAPABILITY: Active Origin version does not support missing-row line breaks.")
        exp_cols_fp = _expand_cols_with_row_breaks(
            [[float(v) for v in (s0_fp.x or [])]] + [[float(v) for v in (s.y or [])] for s in layer.series],
            raw_brk_fp,
        )
        n_ser_fp = len(layer.series)
        wks.cols = 1 + n_ser_fp
        wks.from_list(0, exp_cols_fp[0], lname=str(s0_fp.meta.get("x_col_name") or "X"), axis="X")
        for idx_fp, s_fp in enumerate(layer.series):
            wks.from_list(idx_fp + 1, exp_cols_fp[idx_fp + 1], lname=s_fp.name, axis="Y")
        wks.cols_axis("X" + "Y" * n_ser_fp)

        style_keys_fp: List[Tuple[str, int, int]] = []
        for s_fp in layer.series:
            c_hex_fp = ot.normalize_hex(s_fp.color or "#3E86DE")
            raw_lw_fp = float(s_fp.line_width_pt or spec["curve_lw_pt"])
            if abs(raw_lw_fp - 2.8) < 0.25 or abs(raw_lw_fp - 3.0) < 0.15:
                w_u_fp = int(spec["curve_w_units"])
            else:
                w_u_fp = max(250, int(round(raw_lw_fp * 500.0)))
            d_c_fp = _line_style_code(s_fp.line_style)
            style_keys_fp.append((c_hex_fp, w_u_fp, d_c_fp))

        # Partition contiguous style runs: e.g. 60 bands -> 1 run, 30 spin-up + 30 spin-down -> 2 runs.
        runs_fp: List[Tuple[int, int, str, int, int]] = []
        r_start = 0
        for idx_fp in range(1, n_ser_fp + 1):
            if idx_fp == n_ser_fp or style_keys_fp[idx_fp] != style_keys_fp[r_start]:
                c_h, w_u, d_c = style_keys_fp[r_start]
                runs_fp.append((r_start, idx_fp - 1, c_h, w_u, d_c))
                r_start = idx_fp

        ob.activate_layer(op, gp, layer_num_1based)
        before_total_fp = len(gl.plot_list())
        wks_rng_fp = wks.lt_range(False)
        plotted_runs_fp: List[Tuple[int, int, str, int, int]] = []
        for s_i0, s_i1, c_h, w_u, d_c in runs_fp:
            p_start_1 = len(gl.plot_list()) + 1
            if s_i1 > s_i0:
                op.lt_exec(
                    f"plotxy iy:={wks_rng_fp}!(1,{s_i0 + 2}:{s_i1 + 2}) plot:=200 ogl:=[{gp.name}]{layer_num_1based}!;"
                )
            else:
                gl.add_plot(wks, coly=s_i0 + 1, colx=0, type="l")
            plotted_runs_fp.append((p_start_1, s_i1 - s_i0 + 1, c_h, w_u, d_c))

        ob.activate_layer(op, gp, layer_num_1based)
        after_total_fp = len(gl.plot_list())
        if after_total_fp == before_total_fp + n_ser_fp:
            lt_parts_fp: List[str] = []
            # Ungroup in descending start-index order so every grouped run ungroups cleanly without shifting earlier indices
            for p_start_1, r_len, _c_h, _w_u, _d_c in reversed(plotted_runs_fp):
                if r_len >= 2:
                    lt_parts_fp.append(f"layer -gu {p_start_1};")
            for p_start_1, r_len, c_h, w_u, d_c in plotted_runs_fp:
                p_end_1 = p_start_1 + r_len - 1
                rgb_fp = ot.hex_to_origin_rgb_int(c_h)
                lt_parts_fp.append(
                    f"for(ii={p_start_1}; ii<={p_end_1}; ii++) {{ range rr = !$(ii); set rr -c {rgb_fp}; set rr -w {w_u}; set rr -d {d_c}; }};"
                )
            gl.lt_exec(" ".join(lt_parts_fp))
            if len(gl.plot_list()) != after_total_fp:
                raise RuntimeError(
                    f"ERR_ORIGIN_FASTPATH_STYLE: plot count drifted during grouped style loop ({len(gl.plot_list())} != {after_total_fp})."
                )
            for idx_fp, s_fp in enumerate(layer.series):
                if not s_fp.meta.get("skip_legend"):
                    c_h, _w_u, d_c = style_keys_fp[idx_fp]
                    sw_fp = "line_dashed" if d_c == 1 else "line"
                    leg_entries.append((before_total_fp + idx_fp + 1, s_fp.name, c_h, sw_fp))
            return leg_entries
        # Unexpected plotxy count mismatch (e.g., legacy Origin): roll back partial plots and verify restored count before serial fallback
        for rm_idx in range(after_total_fp, before_total_fp, -1):
            gl.lt_exec(f"layer -e {rm_idx};")
        if len(gl.plot_list()) != before_total_fp:
            raise RuntimeError(
                f"ERR_ORIGIN_FASTPATH_ROLLBACK: failed to restore plot count after grouped plotxy mismatch "
                f"(expected {before_total_fp}, got {len(gl.plot_list())})."
            )

    col_specs: List[Tuple[str, str, List[Any]]] = []
    series_col_map: List[Dict[str, Optional[int]]] = []

    def _try_parse_finite_floats(seq: Sequence[Any]) -> Optional[List[float]]:
        out_f: List[float] = []
        for item in seq:
            if isinstance(item, bool):
                return None
            try:
                fv = float(item)
            except (TypeError, ValueError):
                return None
            if not math.isfinite(fv):
                return None
            out_f.append(fv)
        return out_f

    for s in layer.series:
        yv = list(s.y or [])
        n_pts = len(yv)
        if categorical_linked_x:
            xv: List[Any] = [float(i + 1) for i in range(n_pts)]
        elif s.x is not None and len(s.x) == n_pts:
            if panel.x_axis.axis_kind == "categorical":
                xv = [str(v) for v in s.x]
            else:
                parsed_num_x = _try_parse_finite_floats(s.x)
                xv = parsed_num_x if parsed_num_x is not None else [str(v) for v in s.x]
        elif layer.categories and len(layer.categories) == n_pts:
            xv = list(layer.categories)
        else:
            xv = [float(i + 1) for i in range(n_pts)]

        has_err_s = s.y_err is not None and len(s.y_err) == n_pts and any(abs(v) > 0 for v in s.y_err)
        has_band_s = s.y_low is not None and s.y_high is not None and len(s.y_low) == n_pts and len(s.y_high) == n_pts
        s_breaks = getattr(s, "break_before_rows", None)
        if s_breaks:
            if not bool(getattr(oc.get_session_capabilities(), "supports_missing_row_line_break", True)):
                raise RuntimeError("ERR_ORIGIN_CAPABILITY: Active Origin version does not support missing-row line breaks.")
        if s_breaks and not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in xv):
            # Single-layer categorical string X with explicit row breaks: plot on 1..N numeric slots and store
            # renderer-only tick override in panel.meta (NEVER mutate panel.x_axis, keeping AxisSpec.validate() intact).
            orig_cat_labels = [str(v) for v in xv]
            if isinstance(panel.meta, dict) and "_renderer_cat_tick_override" not in panel.meta:
                panel.meta["_renderer_cat_tick_override"] = {
                    "positions": [float(i + 1) for i in range(n_pts)],
                    "labels": orig_cat_labels,
                }
            xv = [float(i + 1) for i in range(n_pts)]
        if s_breaks and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in xv):
            pack_cols: List[List[Any]] = [xv, yv]
            if has_err_s:
                pack_cols.append(list(s.y_err or []))
            if has_band_s:
                pack_cols.append(list(s.y_high or []))
                pack_cols.append(list(s.y_low or []))
            exp_pack = _expand_cols_with_row_breaks(pack_cols, s_breaks)
            xv, yv = exp_pack[0], exp_pack[1]
            p_cur = 2
            y_err_use = exp_pack[p_cur] if has_err_s else None
            if has_err_s:
                p_cur += 1
            y_high_use = exp_pack[p_cur] if has_band_s else None
            y_low_use = exp_pack[p_cur + 1] if has_band_s else None
        else:
            y_err_use = list(s.y_err) if has_err_s else None
            y_high_use = list(s.y_high) if has_band_s else None
            y_low_use = list(s.y_low) if has_band_s else None

        c_map: Dict[str, Optional[int]] = {
            "x": len(col_specs),
            "y": None,
            "err": None,
            "up": None,
            "lo": None,
            "hfill_x": None,
            "hfill_y": None,
            "vfill_y": None,
        }
        col_specs.append(("X", f"{s.name}_X", xv))
        c_map["y"] = len(col_specs)
        col_specs.append(("Y", s.name, yv))

        if y_err_use is not None:
            c_map["err"] = len(col_specs)
            col_specs.append(("E", f"{s.name}_Err", y_err_use))
        if y_high_use is not None and y_low_use is not None:
            c_map["up"] = len(col_specs)
            col_specs.append(("Y", f"{s.name}_Upper", y_high_use))
            c_map["lo"] = len(col_specs)
            col_specs.append(("Y", f"{s.name}_Lower", y_low_use))

        want_hfill = (
            str(getattr(s, "fill_axis", "y") or "y").strip().lower() == "x"
            and str(s.role or "").strip().lower() != "baseline"
            and not has_band_s
            and (
                bool(getattr(s, "fill_to_baseline", False))
                or (s.fill_alpha is not None and float(s.fill_alpha) > 0.0)
            )
        )
        if want_hfill:
            x0_hf = float(s.fill_baseline) if getattr(s, "fill_baseline", None) is not None else 0.0
            px_hf, py_hf = _build_horizontal_fill_polygon(xv, yv, x0_hf)
            if len(px_hf) >= 4:
                c_map["hfill_x"] = len(col_specs)
                col_specs.append(("X", f"{s.name}_FillX", px_hf))
                c_map["hfill_y"] = len(col_specs)
                col_specs.append(("Y", f"{s.name}_FillY", py_hf))

        want_vfill_const = (
            str(getattr(s, "fill_axis", "y") or "y").strip().lower() == "y"
            and getattr(s, "fill_baseline", None) is not None
            and str(s.role or "").strip().lower() != "baseline"
            and not has_band_s
            and (
                bool(getattr(s, "fill_to_baseline", False))
                or (s.fill_alpha is not None and float(s.fill_alpha) > 0.0)
            )
        )
        if want_vfill_const:
            y0_vf = float(s.fill_baseline)  # type: ignore[arg-type]
            vfill_vals = [
                (float("nan") if (isinstance(v, float) and math.isnan(v)) else y0_vf)
                for v in yv
            ]
            c_map["vfill_y"] = len(col_specs)
            col_specs.append(("Y", f"{s.name}_FillBaseY", vfill_vals))

        series_col_map.append(c_map)

    wks.cols = len(col_specs)
    for c_i, (ax_role, c_lname, c_vals) in enumerate(col_specs):
        wks.from_list(c_i, c_vals, lname=c_lname, axis=ax_role)
    wks.cols_axis("".join(cs[0] for cs in col_specs))

    err_ink = ot.hex_to_origin_rgb_int("#111111")
    baseline_col_xy: Optional[Tuple[int, int]] = None
    baseline_by_name: Dict[str, Tuple[int, int]] = {}
    baseline_by_group: Dict[str, Tuple[int, int]] = {}
    has_any_baseline_fill = any(bool(getattr(sr, "fill_to_baseline", False)) for sr in layer.series)
    for sr_b, cm_b in zip(layer.series, series_col_map):
        if str(sr_b.role or "").strip().lower() == "baseline":
            b_xy = (int(cm_b["x"]), int(cm_b["y"]))  # type: ignore[arg-type]
            if baseline_col_xy is None:
                baseline_col_xy = b_xy
            b_nm = str(sr_b.name or "").strip().casefold()
            if b_nm:
                baseline_by_name[b_nm] = b_xy
            b_grp = str(getattr(sr_b, "stack_group", None) or "").strip().casefold()
            if b_grp:
                baseline_by_group[b_grp] = b_xy

    active_baseline_xy: Optional[Tuple[int, int]] = baseline_col_xy
    for s, c_map in zip(layer.series, series_col_map):
        c_hex = ot.normalize_hex(s.color or "#3E86DE")
        c_color = ob._hex_to_origin_color(op, c_hex)
        col_x = int(c_map["x"])  # type: ignore[arg-type]
        col_y = int(c_map["y"])  # type: ignore[arg-type]
        is_baseline_role = str(s.role or "").strip().lower() == "baseline"
        if is_baseline_role:
            active_baseline_xy = (col_x, col_y)

        line_conn = str(s.meta.get("line_connect") or s.meta.get("connect") or "").strip().lower()
        is_step_mark = layer.mark == "step_line" or line_conn in ("step", "step_horz")
        is_spline_conn = line_conn in ("spline", "bspline")

        if c_map["up"] is not None and c_map["lo"] is not None:
            if s.fill_alpha is not None:
                band_oc = c_color
                band_trans = int(round((1.0 - max(0.05, min(0.85, float(s.fill_alpha)))) * 100.0))
                band_edge_w = 0
            else:
                pb_band = ot.compute_pastel_fill_and_border(c_hex)
                band_oc = ob._hex_to_origin_color(op, pb_band["fill_hex"])
                band_trans = 22
                band_edge_w = 50
            p_up = gl.add_plot(wks, coly=int(c_map["up"]), colx=col_x, type="l")
            up_idx = len(gl.plot_list())
            p_lo = gl.add_plot(wks, coly=int(c_map["lo"]), colx=col_x, type="l")
            lo_idx = len(gl.plot_list())
            p_up.color = band_oc
            p_lo.color = band_oc
            p_up.set_fill_area(above=band_oc, type=9, below=band_oc)
            p_up.transparency = band_trans
            p_lo.transparency = 100
            step_band_cmd = "set rup -l 11; set rlo -l 11; " if is_step_mark else ""
            gl.lt_exec(f"range rup = !{up_idx}; range rlo = !{lo_idx}; {step_band_cmd}set rup -w {band_edge_w}; set rlo -w {band_edge_w};")

        m_shape, m_int = _marker_cmd_and_interior(s.marker_style)
        is_scatter_mark = layer.mark == "scatter"
        has_line = (not is_scatter_mark) and (
            is_step_mark or is_spline_conn or str(s.line_style or "solid").strip().lower() not in ("none", "", "false")
        )
        if is_scatter_mark and m_shape is None:
            m_shape, m_int = 2, 1
        has_marker = m_shape is not None

        if has_line and has_marker:
            p_type: Any = "y"
        elif has_marker:
            p_type = "s"
        else:
            p_type = "l"

        has_hfill_s = c_map.get("hfill_x") is not None and c_map.get("hfill_y") is not None and has_line
        if has_hfill_s:
            p_hf = gl.add_plot(wks, coly=int(c_map["hfill_y"]), colx=int(c_map["hfill_x"]), type="l")
            hf_idx = len(gl.plot_list())
            p_hf.color = c_color
            eff_alpha_hf = float(s.fill_alpha if s.fill_alpha is not None else 0.28)
            trans_hf = int(round((1.0 - max(0.02, min(0.95, eff_alpha_hf))) * 100.0))
            rgb_hf = ot.hex_to_origin_rgb_int(c_hex)
            gl.lt_exec(f"range rpf = !{hf_idx}; set rpf -w 0; set rpf -pf 1; set rpf -pfb {rgb_hf};")
            p_hf.transparency = trans_hf

        before_cnt = len(gl.plot_list())
        p_main = gl.add_plot(
            wks,
            coly=col_y,
            colx=col_x,
            colyerr=(int(c_map["err"]) if c_map["err"] is not None else -1),
            type=p_type,
        )
        after_cnt = len(gl.plot_list())
        main_idx = before_cnt + 1
        p_main.color = c_color

        raw_lw = float(s.line_width_pt or spec["curve_lw_pt"])
        if abs(raw_lw - 2.8) < 0.25 or abs(raw_lw - 3.0) < 0.15:
            w_units = int(spec["curve_w_units"])
        else:
            w_units = max(250, int(round(raw_lw * 500.0)))
        d_code = _line_style_code(s.line_style)
        cmd_parts: List[str] = []
        if has_line:
            if is_step_mark:
                cmd_parts.append("set rm -l 11;")
            elif is_spline_conn:
                cmd_parts.append("set rm -l 9;")
            cmd_parts.append(f"set rm -w {w_units}; set rm -d {d_code};")
        if has_marker and m_shape == 20:
            cmd_parts.append("set rm -k 20;")

        want_fill_base = bool(getattr(s, "fill_to_baseline", False)) and (not is_baseline_role) and has_line and (not has_hfill_s)
        if c_map["up"] is None and want_fill_base:
            eff_alpha_b = float(s.fill_alpha if s.fill_alpha is not None else 0.28)
            trans_b = int(round((1.0 - max(0.02, min(0.95, eff_alpha_b))) * 100.0))
            eff_b_xy: Optional[Tuple[int, int]] = None
            b_ref_tok = str(getattr(s, "baseline_ref", None) or "").strip().casefold()
            s_grp_tok = str(getattr(s, "stack_group", None) or "").strip().casefold()
            if b_ref_tok and b_ref_tok in baseline_by_name:
                eff_b_xy = baseline_by_name[b_ref_tok]
            elif c_map.get("vfill_y") is not None:
                eff_b_xy = (col_x, int(c_map["vfill_y"]))  # type: ignore[arg-type]
            elif s_grp_tok and s_grp_tok in baseline_by_group:
                eff_b_xy = baseline_by_group[s_grp_tok]
            else:
                eff_b_xy = active_baseline_xy
            if eff_b_xy is not None:
                p_bg_anch = gl.add_plot(wks, coly=eff_b_xy[1], colx=eff_b_xy[0], type="l")
                bg_anch_idx = len(gl.plot_list())
                p_bg_anch.color = c_color
                p_bg_anch.transparency = 100
                gl.lt_exec(f"range rba = !{bg_anch_idx}; set rba -w 0;")
                p_main.set_fill_area(above=c_color, type=9, below=c_color)
            else:
                p_main.set_fill_area(above=c_color, type=1, below=c_color)
            p_main.transparency = trans_b
        elif c_map["up"] is None and (not has_hfill_s) and s.fill_alpha is not None and s.fill_alpha > 0 and has_line:
            if c_map.get("vfill_y") is not None:
                p_vb_anch = gl.add_plot(wks, coly=int(c_map["vfill_y"]), colx=col_x, type="l")  # type: ignore[arg-type]
                vb_anch_idx = len(gl.plot_list())
                p_vb_anch.color = c_color
                p_vb_anch.transparency = 100
                gl.lt_exec(f"range rba = !{vb_anch_idx}; set rba -w 0;")
                p_main.set_fill_area(above=c_color, type=9, below=c_color)
            else:
                p_main.set_fill_area(above=c_color, type=1, below=c_color)
            p_main.transparency = int(round((1.0 - float(s.fill_alpha)) * 100.0))

        # High-density scatter transparency (`volcano_plot` or >=150 points without connecting line)
        n_data_pts = len(s.y or [])
        is_dense_scatter = (not has_line) and has_marker and (n_data_pts >= 150 or s.meta.get("alpha_pct") is not None)
        if is_dense_scatter:
            alpha_t = int(s.meta.get("alpha_pct", 35))
            p_main.transparency = alpha_t
            cmd_parts.append(f"set rm -t {alpha_t};")

        # Display-only symbol & error-bar skip stride (`set rm -sk <N>` keeps 100% raw X/Y/E cells in `.opju`!)
        raw_me = getattr(s, "marker_every", None)
        if raw_me is None:
            raw_me = getattr(layer, "marker_every", None)
        disp_stride = (
            int(raw_me)
            if isinstance(raw_me, int) and not isinstance(raw_me, bool) and raw_me > 1 and n_data_pts > raw_me * 2
            else 1
        )
        if disp_stride > 1 and (has_marker or after_cnt >= before_cnt + 2):
            cmd_parts.append(f"set rm -sk {disp_stride};")

        if cmd_parts:
            gl.lt_exec(f"range rm = !{main_idx}; " + " ".join(cmd_parts))

        if has_marker and m_shape is not None and m_shape != 20:
            if is_dense_scatter and s.marker_size_pt is None:
                eff_mk_sz = 4.8 if "ns" in str(s.name).lower() else 6.5
            else:
                eff_mk_sz = float(s.marker_size_pt or spec["marker_size_pt"])
            p_main.symbol_size = eff_mk_sz
            # Python symbol_kind matches LabTalk shape code (1=sq, 2=circle, 3=up-tri, 4=down-tri, 5=diamond)
            p_main.symbol_kind = int(m_shape)
            # Python symbol_interior: 0 = Solid filled, 1 = Open white-filled (m_int is 1 for solid, 2 for open)
            p_main.symbol_interior = 1 if int(m_int) == 2 else 0

        if after_cnt >= before_cnt + 2:
            gl.lt_exec(f"range re = !{after_cnt}; set re -w {sub_w_u}; set re -c {err_ink};")

        want_ls_lbl = (
            not is_baseline_role
            and layer.mark != "forest_ci"
            and bool(
                s.show_value_labels
                or layer.show_value_labels
                or s.label_placement is not None
                or layer.label_placement is not None
            )
        )
        if want_ls_lbl:
            ls_place = str(s.label_placement or layer.label_placement or "above").strip().lower()
            raw_yo = s.label_offset_y if s.label_offset_y is not None else layer.label_offset_y
            if ls_place == "below":
                yo_use = -abs(int(raw_yo)) if raw_yo is not None else (-82 if has_marker else -38)
            elif ls_place == "inside":
                yo_use = int(raw_yo) if raw_yo is not None else 0
            else:
                yo_use = abs(int(raw_yo)) if raw_yo is not None else (78 if has_marker else 32)
            ls_fmt_str = _python_fmt_to_origin_fmt(
                s.label_format or layer.label_format or s.value_format or "{:.2f}"
            )
            ls_lcol_int = _resolve_series_twopass_label_color_int(
                s,
                layer,
                c_hex,
                default_hex=c_hex,
            )
            req_ls_fs = s.label_fontsize_pt or layer.label_fontsize_pt
            base_ls_fs = float(req_ls_fs) if req_ls_fs is not None else min(19.0, base_callout_pt * 0.90)
            comp_ls_fs = (base_ls_fs * comp_ratio) if is_inset_layer else ob._compute_compensated_layer_pt(
                op, gp, layer_num_1based, base_ls_fs
            )
            oc.apply_dataplot_label_twopass(
                p_main,
                form=1,
                format_string=ls_fmt_str,
                font_face_dword=tnr_dword,
                size_pt=comp_ls_fs,
                bold=int(spec["bold_int"]),
                color_int=ls_lcol_int,
                pos_scatter=0,
                y_offset=yo_use,
                op=op,
                graph_name=gp.name,
                layer_idx_0based=layer_num_1based - 1,
                plot_idx_0based=max(0, main_idx - 1),
            )

        if has_line and has_marker:
            sw_kind = "open_circle" if m_int == 2 else "line_sphere"
        elif want_fill_base:
            sw_kind = "bar"
        elif has_marker:
            sw_kind = "scatter_open" if m_int == 2 else "scatter"
        elif d_code == 1:
            sw_kind = "line_dashed"
        else:
            sw_kind = "line"

        skip_leg_s = bool(
            s.meta.get("skip_legend")
            or (has_any_baseline_fill and is_baseline_role and not s.meta.get("include_in_legend"))
        )
        if not skip_leg_s:
            leg_entries.append((main_idx, s.name, c_hex, sw_kind))

    return leg_entries


def _render_equiv_circuit_guide(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    guide_idx: int,
    g: cg.GuideSpec,
    x_bounds: Tuple[float, float],
    y_bounds: Tuple[float, float],
    rect_pct: Tuple[float, float, float, float],
    *,
    invert_x: bool = False,
    invert_y: bool = False,
    log_x: bool = False,
    log_y: bool = False,
) -> None:
    """
    Render native relative-coordinate vector EIS equivalent circuit macros (`randles_warburg`,
    `randles_cpe`, `two_rc_cpe`) as `Circ_*` vector `GraphObject`s + `CircLbl_*` symbol labels.
    """
    spec = ob.get_active_spec()
    ob.activate_layer(op, gp, layer_num_1based)
    preset = str(g.meta.get("preset") or "randles_warburg").strip().lower()
    sc = max(0.35, min(2.0, float(g.meta.get("scale", 1.0))))
    c_hex = ot.normalize_hex(g.color or "#141A22")
    r_c, g_c, b_c = int(c_hex[1:3], 16), int(c_hex[3:5], 16), int(c_hex[5:7], 16)
    lt_col = f"color({r_c},{g_c},{b_c})"
    c_int = ot.hex_to_origin_rgb_int(c_hex)
    s_stroke = max(0.35, min(1.15, float(spec.get("axis_title_pt", 26.0)) / 26.0))
    lw_pt = max(0.60, round(float(g.line_width_pt or 1.6) * s_stroke, 2))
    lbl_fs = max(4.8, round(min(float(spec.get("callout_pt", 18.0)), 15.0) * 0.85, 2))
    lbl_map = dict(g.meta.get("labels") or {}) if isinstance(g.meta.get("labels"), dict) else {}

    x_lo, x_hi = float(min(x_bounds)), float(max(x_bounds))
    y_lo, y_hi = float(min(y_bounds)), float(max(y_bounds))
    l_p, t_p, w_p, h_p = [float(v) for v in rect_pct]

    gx_raw = float(g.x if g.x is not None else 0.56)
    gy_raw = float(g.y if g.y is not None else 0.78)
    if str(g.meta.get("coord") or "").lower() == "data" or gx_raw > 1.5 or gy_raw > 1.5:
        fx0 = ls.axis_data_to_frac(gx_raw, x_lo, x_hi, invert=invert_x, is_log=log_x)
        fy0_r = ls.axis_data_to_frac(gy_raw, y_lo, y_hi, invert=False, is_log=log_y)
        fy_top = (1.0 - fy0_r) if invert_y else fy0_r
    else:
        fx0, fy_top = gx_raw, gy_raw

    tot_w = (0.40 if preset == "two_rc_cpe" else (0.35 if preset == "randles_warburg" else 0.30)) * sc
    loop_h = 0.13 * sc
    fx0 = max(0.05, min(0.95 - tot_w, fx0))
    fy_top = max(0.10 + loop_h, min(0.90, fy_top))
    fy_bot = fy_top - loop_h
    amp_y = 0.024 * sc
    cpe_hh = 0.034 * sc
    seg_seq = [0]
    base_nm = f"Circ_{layer_num_1based}_{guide_idx + 1}"

    def _frac_to_data(fx: float, fy_scr: float) -> Tuple[float, float]:
        fy_d = (1.0 - fy_scr) if invert_y else fy_scr
        dx_d = ls.frac_to_axis_data(fx, x_lo, x_hi, invert=invert_x, is_log=log_x)
        dy_d = ls.frac_to_axis_data(fy_d, y_lo, y_hi, invert=False, is_log=log_y)
        return dx_d, dy_d

    def _seg(fx1: float, fy1: float, fx2: float, fy2: float) -> None:
        seg_seq[0] += 1
        nm = f"{base_nm}_{seg_seq[0]}"
        x1d, y1d = _frac_to_data(fx1, fy1)
        x2d, y2d = _frac_to_data(fx2, fy2)
        gl.lt_exec(
            f"draw -n {nm} -l {{{x1d:.12g},{y1d:.12g},{x2d:.12g},{y2d:.12g}}}; "
            f"{nm}.color={lt_col}; {nm}.linewidth={lw_pt:.2f};"
        )

    def _resistor(fx_a: float, fx_b: float, fy_c: float, n_peaks: int = 5) -> None:
        pts_r = [(fx_a, fy_c)]
        dfx = (fx_b - fx_a) / float(n_peaks + 1)
        for k_p in range(1, n_peaks + 1):
            pts_r.append((fx_a + k_p * dfx, fy_c + (amp_y if k_p % 2 == 1 else -amp_y)))
        pts_r.append((fx_b, fy_c))
        for k_p in range(len(pts_r) - 1):
            _seg(pts_r[k_p][0], pts_r[k_p][1], pts_r[k_p + 1][0], pts_r[k_p + 1][1])

    def _cpe(fx_mid: float, fy_c: float) -> Tuple[float, float]:
        hw = 0.011 * sc
        gap = 0.014 * sc
        x_l = fx_mid - 0.5 * gap
        x_r = fx_mid + 0.5 * gap
        _seg(x_l + hw, fy_c + cpe_hh, x_l, fy_c)
        _seg(x_l, fy_c, x_l + hw, fy_c - cpe_hh)
        _seg(x_r + hw, fy_c + cpe_hh, x_r, fy_c)
        _seg(x_r, fy_c, x_r + hw, fy_c - cpe_hh)
        return x_l, x_r + 0.35 * hw

    def _warburg(fx_a: float, fx_b: float, fy_c: float) -> None:
        dfx = (fx_b - fx_a) / 4.0
        pts_w = [
            (fx_a, fy_c),
            (fx_a + dfx, fy_c - 1.15 * amp_y),
            (fx_a + 2.0 * dfx, fy_c + 1.15 * amp_y),
            (fx_a + 3.0 * dfx, fy_c - 1.15 * amp_y),
            (fx_b, fy_c),
        ]
        for k_w in range(4):
            _seg(pts_w[k_w][0], pts_w[k_w][1], pts_w[k_w + 1][0], pts_w[k_w + 1][1])

    def _lbl(tag_id: str, default_rich: str, fx_c: float, fy_c: float) -> None:
        txt_use = str(lbl_map.get(tag_id, default_rich)).strip()
        if not txt_use:
            return
        xp = l_p + fx_c * w_p
        yp = t_p + (1.0 - fy_c) * h_p
        ob.add_page_text_label(
            op,
            gp,
            gl,
            layer_num_1based,
            f"CircLbl_{layer_num_1based}_{guide_idx + 1}_{tag_id}",
            txt_use,
            xp,
            yp,
            fontsize=lbl_fs,
            color_int=c_int,
            pos_scatter=0,
            format_math=False,
        )

    lbl_up = 0.055 * sc
    if preset == "randles_warburg":
        x_rs0 = fx0 + 0.025 * sc
        x_rs1 = fx0 + 0.085 * sc
        x_sp = fx0 + 0.115 * sc
        x_rj = fx0 + 0.325 * sc
        x_end = fx0 + 0.350 * sc
        _seg(fx0, fy_top, x_rs0, fy_top)
        _resistor(x_rs0, x_rs1, fy_top)
        _lbl("Rs", "\\i(\\b(R))\\-(\\b(s))", 0.5 * (x_rs0 + x_rs1), fy_top + lbl_up)
        _seg(x_rs1, fy_top, x_sp, fy_top)
        cpe_mid = 0.5 * (x_sp + x_rj)
        cl, cr = _cpe(cpe_mid, fy_top)
        _seg(x_sp, fy_top, cl, fy_top)
        _seg(cr, fy_top, x_rj, fy_top)
        _lbl("CPE", "\\b(CPE)", cpe_mid, fy_top + lbl_up)
        _seg(x_sp, fy_top, x_sp, fy_bot)
        x_rct0 = x_sp + 0.022 * sc
        x_rct1 = x_sp + 0.088 * sc
        x_w0 = x_sp + 0.118 * sc
        x_w1 = x_sp + 0.188 * sc
        _seg(x_sp, fy_bot, x_rct0, fy_bot)
        _resistor(x_rct0, x_rct1, fy_bot)
        _lbl("Rct", "\\i(\\b(R))\\-(\\b(ct))", 0.5 * (x_rct0 + x_rct1), fy_bot + lbl_up)
        _seg(x_rct1, fy_bot, x_w0, fy_bot)
        _warburg(x_w0, x_w1, fy_bot)
        _lbl("Zw", "\\i(\\b(Z))\\-(\\b(w))", 0.5 * (x_w0 + x_w1), fy_bot + lbl_up)
        _seg(x_w1, fy_bot, x_rj, fy_bot)
        _seg(x_rj, fy_bot, x_rj, fy_top)
        _seg(x_rj, fy_top, x_end, fy_top)
    elif preset == "randles_cpe":
        x_rs0 = fx0 + 0.025 * sc
        x_rs1 = fx0 + 0.085 * sc
        x_sp = fx0 + 0.115 * sc
        x_rj = fx0 + 0.275 * sc
        x_end = fx0 + 0.300 * sc
        _seg(fx0, fy_top, x_rs0, fy_top)
        _resistor(x_rs0, x_rs1, fy_top)
        _lbl("Rs", "\\i(\\b(R))\\-(\\b(s))", 0.5 * (x_rs0 + x_rs1), fy_top + lbl_up)
        _seg(x_rs1, fy_top, x_sp, fy_top)
        cpe_mid = 0.5 * (x_sp + x_rj)
        cl, cr = _cpe(cpe_mid, fy_top)
        _seg(x_sp, fy_top, cl, fy_top)
        _seg(cr, fy_top, x_rj, fy_top)
        _lbl("CPE", "\\b(CPE)", cpe_mid, fy_top + lbl_up)
        _seg(x_sp, fy_top, x_sp, fy_bot)
        x_rct0 = x_sp + 0.035 * sc
        x_rct1 = x_rj - 0.035 * sc
        _seg(x_sp, fy_bot, x_rct0, fy_bot)
        _resistor(x_rct0, x_rct1, fy_bot)
        _lbl("Rct", "\\i(\\b(R))\\-(\\b(ct))", 0.5 * (x_rct0 + x_rct1), fy_bot + lbl_up)
        _seg(x_rct1, fy_bot, x_rj, fy_bot)
        _seg(x_rj, fy_bot, x_rj, fy_top)
        _seg(x_rj, fy_top, x_end, fy_top)
    else:  # two_rc_cpe
        x_rs0 = fx0 + 0.020 * sc
        x_rs1 = fx0 + 0.072 * sc
        x_sp1 = fx0 + 0.096 * sc
        x_rj1 = fx0 + 0.222 * sc
        x_sp2 = fx0 + 0.250 * sc
        x_rj2 = fx0 + 0.376 * sc
        x_end = fx0 + 0.400 * sc
        _seg(fx0, fy_top, x_rs0, fy_top)
        _resistor(x_rs0, x_rs1, fy_top)
        _lbl("Rs", "\\i(\\b(R))\\-(\\b(s))", 0.5 * (x_rs0 + x_rs1), fy_top + lbl_up)
        _seg(x_rs1, fy_top, x_sp1, fy_top)
        for lp_i, (xa_l, xb_l) in enumerate(((x_sp1, x_rj1), (x_sp2, x_rj2)), start=1):
            cm_l = 0.5 * (xa_l + xb_l)
            cl, cr = _cpe(cm_l, fy_top)
            _seg(xa_l, fy_top, cl, fy_top)
            _seg(cr, fy_top, xb_l, fy_top)
            _lbl(f"CPE{lp_i}", f"\\b(CPE\\-({lp_i}))", cm_l, fy_top + lbl_up)
            _seg(xa_l, fy_top, xa_l, fy_bot)
            xr0 = xa_l + 0.025 * sc
            xr1 = xb_l - 0.025 * sc
            _seg(xa_l, fy_bot, xr0, fy_bot)
            _resistor(xr0, xr1, fy_bot)
            _lbl(f"R{lp_i}", f"\\i(\\b(R))\\-(\\b({lp_i}))", cm_l, fy_bot + lbl_up)
            _seg(xr1, fy_bot, xb_l, fy_bot)
            _seg(xb_l, fy_bot, xb_l, fy_top)
        _seg(x_rj1, fy_top, x_sp2, fy_top)
        _seg(x_rj2, fy_top, x_end, fy_top)


def _render_guides_into_glayer(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    guides: Sequence[cg.GuideSpec],
    wb: Any,
    used_sheets: set[str],
    x_bounds: Tuple[float, float],
    y_bounds: Tuple[float, float],
    *,
    rect_pct: Optional[Tuple[float, float, float, float]] = None,
    invert_x: bool = False,
    invert_y: bool = False,
    log_x: bool = False,
    log_y: bool = False,
    top_reserved_pct: float = 10.5,
) -> None:
    if not guides:
        return

    ob.activate_layer(op, gp, layer_num_1based)
    x_lo, x_hi = min(x_bounds), max(x_bounds)
    y_lo, y_hi = min(y_bounds), max(y_bounds)
    x_span = max(x_hi - x_lo, 1e-6)
    y_span = max(y_hi - y_lo, 1e-6)

    if rect_pct is not None:
        l_p, t_p, w_p, h_p = rect_pct
    else:
        l_p, t_p, w_p, h_p = ob._query_layer_rect_page_pct(op, gp, layer_num_1based, {})[:4]

    seg_cols: List[Tuple[str, List[float], str, List[float], str, int, int]] = []
    # (data_x, data_y, rich_lbl, c_int, fs, pos_scatter, dx_pct, dy_top_pct, no_repel)
    callouts: List[Tuple[float, float, str, int, float, int, float, float, bool]] = []

    spec = ob.get_active_spec()
    sub_w = int(spec["sub_w_units"])
    base_callout_fs = float(spec["callout_pt"])

    all_hline_ys = sorted(
        [float(g.value) for g in guides if g.kind == "hline" and g.value is not None],
        reverse=True,
    )
    ic50_drop_xs = [
        float(g.value)
        for g in guides
        if g.kind == "vline" and g.value is not None and g.meta.get("guide_role") == "ic50_drop"
    ]

    for idx, g in enumerate(guides):
        c_hex = g.color or "#3E86DE"
        c_int = ot.hex_to_origin_rgb_int(c_hex)
        w_units = sub_w
        d_code = _line_style_code(g.line_style)
        fs = min(base_callout_fs, float(g.font_size_pt or base_callout_fs))
        rich_lbl = _format_origin_guide_text(g.label)
        g_role = str(g.meta.get("guide_role", ""))

        if g.kind == "sig_bracket" and g.value is not None and g.x is not None and (g.x2 is not None or g.x_end is not None):
            x1 = float(g.x)
            x2 = float(g.x2 if g.x2 is not None else g.x_end)
            y_bar = float(g.value)
            drop = float(g.tip_drop) if (g.tip_drop is not None and float(g.tip_drop) > 0.0) else (0.026 * y_span)
            brk_hex = g.color or "#111111"
            brk_int = ot.hex_to_origin_rgb_int(brk_hex)
            seg_cols.append(
                (
                    f"SBX{idx+1}",
                    [x1, x1, x2, x2],
                    f"SBY{idx+1}",
                    [y_bar - drop, y_bar, y_bar, y_bar - drop],
                    brk_hex,
                    sub_w,
                    0,
                )
            )
            raw_star = str(g.label or "").strip()
            if raw_star:
                xm = 0.5 * (x1 + x2)
                xf_m = ob._map_data_to_frac(xm, x_lo, x_hi, invert_x, log_x)
                yf_raw = ob._map_data_to_frac(y_bar, y_lo, y_hi, False, log_y)
                yf_b = (1.0 - yf_raw) if invert_y else yf_raw
                xp_star = l_p + xf_m * w_p
                is_star_only = all(ch == "*" for ch in raw_star)
                dy_star_pct = -0.95 if is_star_only else -1.85
                yp_star = max(t_p + 1.8, t_p + (1.0 - yf_b) * h_p + dy_star_pct)
                star_fs = min(float(spec.get("annotation_pt", spec.get("callout_pt", 22.0))), 19.5 if is_star_only else 18.0)
                ob.add_page_text_label(
                    op,
                    gp,
                    gl,
                    layer_num_1based,
                    f"SigBrk_{idx+1}",
                    raw_star,
                    xp_star,
                    yp_star,
                    fontsize=star_fs,
                    color_int=brk_int,
                    pos_scatter=0,
                    format_math=False,
                )

        elif g.kind == "vline" and g.value is not None:
            xv = float(g.value)
            if g_role == "ic50_drop":
                ref_y_top = float(g.meta.get("ref_y", g.meta.get("mid_y", 50.0)))
                seg_cols.append((f"GX{idx+1}", [xv, xv], f"GY{idx+1}", [y_lo, min(y_hi, ref_y_top)], c_hex, w_units, d_code))
            else:
                seg_cols.append((f"GX{idx+1}", [xv, xv], f"GY{idx+1}", [y_lo, y_hi], c_hex, w_units, d_code))
                if rich_lbl:
                    _side_left = g.label_side == "left"
                    pos_sc = 1 if _side_left else 2
                    # Offset by 2.2% of the X span (page-%) so the text anchor never
                    # straddles the dashed guide line: left-aligned on the right side,
                    # right-aligned on the left side.
                    dx_p = (0.022 * w_p) * (-1.0 if _side_left else 1.0)
                    ly = y_lo + float(g.shoulder_y_frac or 0.80) * y_span
                    callouts.append((xv, ly, rich_lbl, c_int, fs, pos_sc, dx_p, 0.0, False))

        elif g.kind == "hline" and g.value is not None:
            yv = float(g.value)
            if g_role == "ic50_mid_response" and ic50_drop_xs:
                x_end_h = max(ic50_drop_xs) if not invert_x else min(ic50_drop_xs)
                x_start_h = x_hi if invert_x else x_lo
                seg_cols.append((f"GX{idx+1}", [x_start_h, x_end_h], f"GY{idx+1}", [yv, yv], c_hex, w_units, d_code))
            else:
                seg_cols.append((f"GX{idx+1}", [x_lo, x_hi], f"GY{idx+1}", [yv, yv], c_hex, w_units, d_code))
            if rich_lbl:
                has_close_upper = any(0.001 * y_span < (yu - yv) < 0.14 * y_span for yu in all_hline_ys)
                dy_hl = 4.6 if has_close_upper else -5.0
                lx = x_lo + (0.04 if invert_x else 0.97) * x_span
                callouts.append((lx, yv, rich_lbl, c_int, min(fs, 20.0), 1, -0.6, dy_hl, False))

        elif g.kind == "span_v" and g.start is not None and g.end is not None:
            xp = float(g.anchor_pos if g.anchor_pos is not None else (g.x if g.x is not None else (x_lo + 0.35 * x_span)))
            ys0, ys1 = float(min(g.start, g.end)), float(max(g.start, g.end))
            cap_dx = 0.014 * x_span
            arr_dy = min(0.022 * y_span, 0.22 * max(ys1 - ys0, 1e-6))
            arr_dx = 0.009 * x_span
            seg_cols.append((f"SVX{idx+1}a", [xp, xp], f"SVY{idx+1}a", [ys0, ys1], c_hex, w_units, 0))
            seg_cols.append((f"SVX{idx+1}b", [xp - cap_dx, xp + cap_dx], f"SVY{idx+1}b", [ys0, ys0], c_hex, w_units, 0))
            seg_cols.append((f"SVX{idx+1}c", [xp - cap_dx, xp + cap_dx], f"SVY{idx+1}c", [ys1, ys1], c_hex, w_units, 0))
            seg_cols.append(
                (f"SVX{idx+1}d", [xp - arr_dx, xp, xp + arr_dx], f"SVY{idx+1}d", [ys0 + arr_dy, ys0, ys0 + arr_dy], c_hex, w_units, 0)
            )
            seg_cols.append(
                (f"SVX{idx+1}e", [xp - arr_dx, xp, xp + arr_dx], f"SVY{idx+1}e", [ys1 - arr_dy, ys1, ys1 - arr_dy], c_hex, w_units, 0)
            )
            if rich_lbl:
                fs_sp = min(fs, 19.0)
                x_rel = (x_hi - xp) / x_span if invert_x else (xp - x_lo) / x_span
                if (ys1 - ys0) < 0.18 * y_span:
                    lowest_ref = min([ys0] + all_hline_ys) if all_hline_ys else ys0
                    ly = max(y_lo + 0.11 * y_span, lowest_ref - 0.14 * y_span)
                    seg_cols.append(
                        (f"SVX{idx+1}ld", [xp, xp], f"SVY{idx+1}ld", [ys0 - 0.012 * y_span, ly + 0.042 * y_span], c_hex, max(500, sub_w - 150), 2)
                    )
                    callouts.append((xp, ly, rich_lbl, c_int, fs_sp, 0, 0.0, 0.0, False))
                elif g.label_side == "left" or x_rel >= 0.42:
                    ly = 0.5 * (ys0 + ys1)
                    callouts.append((xp, ly, rich_lbl, c_int, fs_sp, 1, -1.2, 0.0, False))
                elif " = " in rich_lbl and x_rel < 0.35:
                    # Stack narrow two-line equation (`\Delta V_{0,app}` / `= 1.269 V`) inside pulse trough
                    lhs_sp, rhs_sp = rich_lbl.split(" = ", 1)
                    ly = 0.5 * (ys0 + ys1)
                    callouts.append((xp, ly, lhs_sp.strip(), c_int, fs_sp, 2, 0.85, -2.5, True))
                    callouts.append((xp, ly, f"= {rhs_sp.strip()}", c_int, fs_sp, 2, 0.85, +2.5, True))
                else:
                    ly = 0.5 * (ys0 + ys1)
                    callouts.append((xp, ly, rich_lbl, c_int, fs_sp, 2, 0.85, 0.0, False))

        elif g.kind == "span_h" and g.start is not None and g.end is not None:
            yp = float(g.anchor_pos if g.anchor_pos is not None else (g.y if g.y is not None else (y_lo + 0.5 * y_span)))
            xs0, xs1 = float(min(g.start, g.end)), float(max(g.start, g.end))
            cap_dy = 0.018 * y_span
            seg_cols.append((f"SHX{idx+1}a", [xs0, xs1], f"SHY{idx+1}a", [yp, yp], c_hex, w_units, 0))
            seg_cols.append((f"SHX{idx+1}b", [xs0, xs0], f"SHY{idx+1}b", [yp - cap_dy, yp + cap_dy], c_hex, w_units, 0))
            seg_cols.append((f"SHX{idx+1}c", [xs1, xs1], f"SHY{idx+1}c", [yp - cap_dy, yp + cap_dy], c_hex, w_units, 0))
            if rich_lbl:
                callouts.append((0.5 * (xs0 + xs1), yp, rich_lbl, c_int, fs, 0, 0.0, -2.5, False))

        elif g.kind == "trend_arrow" and g.x is not None and g.y is not None and g.x_end is not None and g.y_end is not None:
            x0, y0, x1, y1 = float(g.x), float(g.y), float(g.x_end), float(g.y_end)
            seg_cols.append((f"TAX{idx+1}", [x0, x1], f"TAY{idx+1}", [y0, y1], c_hex, w_units, d_code))
            if rich_lbl:
                callouts.append((0.5 * (x0 + x1), 0.5 * (y0 + y1), rich_lbl, c_int, fs, 0, 0.0, -2.4, False))

        elif g.kind == "slope_triangle" and g.x is not None and g.y is not None and (g.x2 is not None or g.x_end is not None):
            x1_t = float(g.x)
            x2_t = float(g.x2 if g.x2 is not None else g.x_end)
            y1_t = float(g.y)
            if g.y_end is not None:
                y2_t = float(g.y_end)
            else:
                m_sl = float(g.value if g.value is not None else 1.0)
                if log_x and log_y and x1_t > 0 and x2_t > 0 and y1_t > 0:
                    y2_t = y1_t * ((x2_t / x1_t) ** m_sl)
                elif (not log_x) and log_y and y1_t > 0:
                    y2_t = 10.0 ** (math.log10(y1_t) + m_sl * (x2_t - x1_t))
                elif log_x and (not log_y) and x1_t > 0 and x2_t > 0:
                    y2_t = y1_t + m_sl * (math.log10(x2_t) - math.log10(x1_t))
                else:
                    y2_t = y1_t + m_sl * (x2_t - x1_t)
            tri_hex = g.color or "#334155"
            tri_int = ot.hex_to_origin_rgb_int(tri_hex)
            seg_cols.append(
                (
                    f"STX{idx+1}",
                    [x1_t, x2_t, x2_t, x1_t],
                    f"STY{idx+1}",
                    [y1_t, y1_t, y2_t, y1_t],
                    tri_hex,
                    w_units,
                    0,
                )
            )
            if rich_lbl:
                xm_t = math.sqrt(x1_t * x2_t) if (log_x and x1_t > 0 and x2_t > 0) else 0.5 * (x1_t + x2_t)
                ym_t = math.sqrt(y1_t * y2_t) if (log_y and y1_t > 0 and y2_t > 0) else 0.5 * (y1_t + y2_t)
                xf_b = ob._map_data_to_frac(x2_t, x_lo, x_hi, invert_x, log_x)
                xf_m = ob._map_data_to_frac(xm_t, x_lo, x_hi, invert_x, log_x)
                yf_b_raw = ob._map_data_to_frac(y1_t, y_lo, y_hi, False, log_y)
                yf_m_raw = ob._map_data_to_frac(ym_t, y_lo, y_hi, False, log_y)
                yf_b = (1.0 - yf_b_raw) if invert_y else yf_b_raw
                yf_m = (1.0 - yf_m_raw) if invert_y else yf_m_raw
                pos_sc_t = 1 if xf_b >= xf_m else 2
                dx_t = -0.95 if pos_sc_t == 1 else 0.95
                dy_t = -2.1 if yf_b <= yf_m else 2.1
                callouts.append((xm_t, ym_t, rich_lbl, tri_int, min(fs, 19.5), pos_sc_t, dx_t, dy_t, True))

        elif g.kind in ("peak_tag", "text") and rich_lbl:
            tx = float(g.x if g.x is not None else (g.value if g.value is not None else x_lo + 0.5 * x_span))
            ty = float(g.y if g.y is not None else (y_lo + float(g.shoulder_y_frac or 0.77) * y_span))
            callouts.append((tx, ty, rich_lbl, c_int, fs, 0, 0.0, 0.0, False))

        elif g.kind == "equiv_circuit":
            _render_equiv_circuit_guide(
                op,
                gp,
                gl,
                layer_num_1based,
                idx,
                g,
                x_bounds,
                y_bounds,
                (l_p, t_p, w_p, h_p),
                invert_x=invert_x,
                invert_y=invert_y,
                log_x=log_x,
                log_y=log_y,
            )

    peak_callout_items = [
        {
            "x": float(g.x if g.x is not None else g.value),
            "y": g.y,
            "label": g.label,
            "color": g.color or "#3E86DE",
        }
        for g in guides
        if g.kind == "peak_callout" and (g.x is not None or g.value is not None) and str(g.label or "").strip()
    ]
    if peak_callout_items:
        _odb.solve_and_render_repulsive_peak_arrows(
            op,
            gp,
            gl,
            layer_num_1based,
            peak_callout_items,
            x_bounds,
            y_bounds,
            (l_p, t_p, w_p, h_p),
            invert_x=invert_x,
            invert_y=invert_y,
            log_x=log_x,
            log_y=log_y,
            top_reserved_pct=top_reserved_pct,
        )

    if seg_cols:
        g_sh_name = ob.unique_origin_short_name(f"GuidesL{layer_num_1based}", used_sheets, default="Guides")
        wks_g = wb.add_sheet(g_sh_name)
        wks_g.cols = len(seg_cols) * 2
        wks_g.cols_axis("XY" * len(seg_cols))
        ob.activate_layer(op, gp, layer_num_1based)
        for s_i, (xn, xv_l, yn, yv_l, chx, wu, dc) in enumerate(seg_cols):
            wks_g.from_list(2 * s_i, xv_l, lname=xn, axis="X")
            wks_g.from_list(2 * s_i + 1, yv_l, lname=yn, axis="Y")
            p_g = gl.add_plot(wks_g, coly=2 * s_i + 1, colx=2 * s_i, type="l")
            p_g.color = ob._hex_to_origin_color(op, chx)
            p_idx = len(gl.plot_list())
            gl.lt_exec(f"range rg = !{p_idx}; set rg -w {wu}; set rg -d {dc};")
        gl.lt_exec("label -r Legend;")

    for tx, ty, r_lbl, c_int, fs, pos_sc, dx_p, dy_p, no_rep in callouts:
        ob.queue_overlay_data_text(
            op,
            gp,
            layer_num_1based,
            tx,
            ty,
            x_bounds,
            y_bounds,
            rich_text=r_lbl,
            fontsize=fs,
            color_int=c_int,
            invert_x=invert_x,
            log_x=log_x,
            log_y=log_y,
            pos_scatter=pos_sc,
            dx_pct=dx_p,
            dy_top_pct=dy_p,
            format_math=False,
            no_repel=no_rep,
        )


def _render_point_callouts_into_glayer(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    point_callouts: Sequence[Dict[str, Any]],
    wb: Any,
    used_sheets: set[str],
    x_bounds: Tuple[float, float],
    y_bounds: Tuple[float, float],
    rect_pct: Tuple[float, float, float, float],
    *,
    invert_x: bool = False,
    log_x: bool = False,
    log_y: bool = False,
    top_reserved_pct: float = 0.0,
) -> None:
    """
    Render non-overlapping leader segments + borderless (`FrameType=0`) gene/protein labels inside the plot frame.
    """
    if not point_callouts:
        return

    spec = ob.get_active_spec()
    pw_in, _ph_in = ob._PAGE_TARGET_INCHES.get(gp.name, (float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])))
    upi = ob._origin_units_per_inch(spec)
    fs_lbl = min(float(spec["callout_pt"]), 18.5)
    ldr_w = max(520, int(round(float(spec["sub_w_units"]) * 0.80)))
    l_p, t_p, w_p, h_p = rect_pct
    x_lo, x_hi = min(x_bounds), max(x_bounds)
    y_lo, y_hi = min(y_bounds), max(y_bounds)

    def _pct_to_data_x(xp: float) -> float:
        fx = max(0.01, min(0.99, (xp - l_p) / max(w_p, 1e-6)))
        a, b = (x_hi, x_lo) if invert_x else (x_lo, x_hi)
        if log_x and a > 0 and b > 0:
            return 10.0 ** (math.log10(a) + fx * (math.log10(b) - math.log10(a)))
        return a + fx * (b - a)

    def _pct_to_data_y(yp_top: float) -> float:
        fy = max(0.01, min(0.99, 1.0 - (yp_top - t_p) / max(h_p, 1e-6)))
        if log_y and y_lo > 0 and y_hi > 0:
            return 10.0 ** (math.log10(y_lo) + fy * (math.log10(y_hi) - math.log10(y_lo)))
        return y_lo + fy * (y_hi - y_lo)

    y_min_safe = t_p + max(4.2, top_reserved_pct)
    y_max_safe = t_p + h_p - 5.2

    # Detect vertical guide thresholds (e.g. ±fc_cutoff in volcano_plot) so callout labels stay cleanly inside their wing when possible
    neg_cut_xf = 0.46
    pos_cut_xf = 0.54
    items_left: List[Dict[str, Any]] = []
    items_right: List[Dict[str, Any]] = []
    for c_idx, pc in enumerate(point_callouts):
        if not isinstance(pc, dict) or pc.get("x") is None or pc.get("y") is None:
            continue
        lbl = str(pc.get("label", "")).strip()
        if not lbl:
            continue
        xv, yv = float(pc["x"]), float(pc["y"])
        xf = ob._map_data_to_frac(xv, x_lo, x_hi, invert_x, log_x)
        yf = ob._map_data_to_frac(yv, y_lo, y_hi, False, log_y)
        px = l_p + xf * w_p
        py = t_p + (1.0 - yf) * h_p
        txt_w_pct = max(5.0, ((0.52 * len(lbl) + 0.30) * fs_lbl / (pw_in * upi)) * 100.0)

        if xf < 0.5:
            # Prefer placing right of outer-left points while staying left of vertical threshold if it fits; else outer-left
            wing_right_lim = l_p + (0.34 if x_lo < -1.5 < x_hi else neg_cut_xf) * w_p
            can_go_left = (px - 3.0 - txt_w_pct) >= (l_p + 1.6)
            can_fit_wing_inward = (px + 2.8 + txt_w_pct) <= wing_right_lim
            if can_fit_wing_inward and (not can_go_left or xf < 0.22):
                ax = px + 2.8
                pos_sc = 2
            elif can_go_left:
                ax = px - 2.8
                pos_sc = 1
            else:
                ax = min(l_p + 0.45 * w_p - txt_w_pct, max(l_p + 1.8, px + 2.6))
                pos_sc = 2
            ay = max(y_min_safe, min(y_max_safe, py - 2.0))
            items_left.append(
                {
                    "idx": c_idx,
                    "lbl": lbl,
                    "color": str(pc.get("color") or "#222222"),
                    "px": px,
                    "py": py,
                    "ax": ax,
                    "ay": ay,
                    "pos_sc": pos_sc,
                    "w": txt_w_pct,
                }
            )
        else:
            wing_left_lim = l_p + (0.66 if x_lo < 1.5 < x_hi else pos_cut_xf) * w_p
            can_go_right = (px + 3.0 + txt_w_pct) <= (l_p + w_p - 1.6)
            can_fit_wing_inward = (px - 2.8 - txt_w_pct) >= wing_left_lim
            if can_fit_wing_inward and (not can_go_right or xf > 0.78):
                ax = px - 2.8
                pos_sc = 1
            elif can_go_right:
                ax = px + 2.8
                pos_sc = 2
            else:
                ax = max(l_p + 0.55 * w_p + txt_w_pct, min(l_p + w_p - 1.8, px - 2.6))
                pos_sc = 1
            ay = max(y_min_safe, min(y_max_safe, py - 2.0))
            items_right.append(
                {
                    "idx": c_idx,
                    "lbl": lbl,
                    "color": str(pc.get("color") or "#222222"),
                    "px": px,
                    "py": py,
                    "ax": ax,
                    "ay": ay,
                    "pos_sc": pos_sc,
                    "w": txt_w_pct,
                }
            )

    min_dy = 5.1
    for grp in (items_left, items_right):
        grp.sort(key=lambda d: d["ay"])
        for _it in range(20):
            moved = False
            for i in range(len(grp) - 1):
                a, b = grp[i], grp[i + 1]
                # Check horizontal overlap of label boxes before forcing vertical push
                ax0 = a["ax"] if a["pos_sc"] == 2 else (a["ax"] - a["w"])
                ax1 = a["ax"] + a["w"] if a["pos_sc"] == 2 else a["ax"]
                bx0 = b["ax"] if b["pos_sc"] == 2 else (b["ax"] - b["w"])
                bx1 = b["ax"] + b["w"] if b["pos_sc"] == 2 else b["ax"]
                if min(ax1, bx1) + 1.8 > max(ax0, bx0) and (b["ay"] - a["ay"]) < min_dy:
                    push = 0.52 * (min_dy - (b["ay"] - a["ay"]))
                    a["ay"] = max(y_min_safe, a["ay"] - push)
                    b["ay"] = min(y_max_safe, b["ay"] + push)
                    if (b["ay"] - a["ay"]) < min_dy * 0.92:
                        if a["ay"] <= y_min_safe + 0.2:
                            b["ay"] = min(y_max_safe, a["ay"] + min_dy)
                        else:
                            a["ay"] = max(y_min_safe, b["ay"] - min_dy)
                    moved = True
            if not moved:
                break

    resolved_all = items_left + items_right
    if not resolved_all:
        return

    ldr_sh = ob.unique_origin_short_name(f"CalloutL{layer_num_1based}", used_sheets, default="Callouts")
    wks_ldr = wb.add_sheet(ldr_sh)
    wks_ldr.cols = 2 * len(resolved_all)
    wks_ldr.cols_axis("XY" * len(resolved_all))
    ob.activate_layer(op, gp, layer_num_1based)

    ldr_ink_oc = ob._hex_to_origin_color(op, "#3B4252")
    ink_lbl_int = ot.hex_to_origin_rgb_int("#111111")

    for k_i, it in enumerate(resolved_all):
        dx_v = it["ax"] - it["px"]
        dy_v = it["ay"] - it["py"]
        dist_pct = math.hypot(dx_v, dy_v)
        # Trim 0.45% at point rim and 0.35% before text edge so leader segment never touches circle center or glyphs
        t0 = min(0.32, 0.48 / max(dist_pct, 1e-3))
        t1 = max(0.68, 1.0 - 0.38 / max(dist_pct, 1e-3))
        sx_p = it["px"] + t0 * dx_v
        sy_p = it["py"] + t0 * dy_v
        ex_p = it["px"] + t1 * dx_v
        ey_p = it["py"] + t1 * dy_v

        wks_ldr.from_list(2 * k_i, [_pct_to_data_x(sx_p), _pct_to_data_x(ex_p)], lname=f"LX{k_i+1}", axis="X")
        wks_ldr.from_list(2 * k_i + 1, [_pct_to_data_y(sy_p), _pct_to_data_y(ey_p)], lname=f"LY{k_i+1}", axis="Y")
        p_ldr = gl.add_plot(wks_ldr, coly=2 * k_i + 1, colx=2 * k_i, type="l")
        p_ldr.color = ldr_ink_oc
        gl.lt_exec(f"range rld = !{len(gl.plot_list())}; set rld -w {ldr_w}; set rld -d 0;")

        ob.add_page_text_label(
            op,
            gp,
            gl,
            layer_num_1based,
            f"PtCall_{k_i+1}",
            it["lbl"],
            it["ax"],
            it["ay"],
            fontsize=fs_lbl,
            color_int=ink_lbl_int,
            pos_scatter=it["pos_sc"],
            format_math=False,
        )

    gl.lt_exec("label -r Legend;")


def _format_cat_label_chem_subscripts(raw_c: str) -> str:
    """Convert explicit `O_2` / `H_2O` / `CO_2` subscript tokens in reaction step labels to Origin `\\-(...)`."""
    s = str(raw_c or "").strip()
    if "_" not in s and "^" not in s:
        return s
    s = s.replace("$", "")
    s = re.sub(r"_\{([^{}]+)\}", r"\\-(\1)", s)
    s = re.sub(r"([A-Za-z0-9)])_(\d+)", r"\1\\-(\2)", s)
    s = re.sub(r"\^\{([^{}]+)\}", r"\\+(\1)", s)
    return s


def _extract_panel_categories(panel: cg.PanelSpec) -> List[str]:
    has_energy = any(ly.mark == "energy_step" for ly in panel.layers)
    fmt_fn = _format_cat_label_chem_subscripts if has_energy else str
    if panel.x_axis.categories:
        return [fmt_fn(str(c)) for c in panel.x_axis.categories]
    for ly in panel.layers:
        if ly.categories and ly.mark != "forest_ci":
            return [fmt_fn(str(c)) for c in ly.categories]
        if ly.mark in ("stat_distribution", "stat_box_jitter", "violin_box", "bar_dot_error") and ly.series:
            return [str(s.meta.get("label") or s.name) for s in ly.series]
        if ly.series and ly.series[0].x and all(isinstance(v, str) for v in ly.series[0].x):
            return [fmt_fn(str(v)) for v in ly.series[0].x]
    return []


def _compact_axis_formula(formula: str) -> Tuple[str, str, str]:
    """Strip whitespace so LabTalk `layadd ... x1:=... x2:=...` never splits on spaces."""
    raw_compact = re.sub(r"\s+", "", str(formula or "1239.84193/x").strip()) or "x"
    expr_x1 = re.sub(r"\b[xX]\b", "X1", raw_compact)
    expr_x2 = re.sub(r"\b[xX]\b", "X2", raw_compact)
    return raw_compact, expr_x1, expr_x2


def _attach_linked_top_x_axis(
    op: Any,
    gp: Any,
    gl: Any,
    panel: cg.PanelSpec,
    x_bounds: Tuple[float, float],
    box_in: Tuple[float, float, float, float],
    pw: float,
    ph: float,
    spec: Dict[str, Any],
) -> bool:
    """Attach a formula-linked secondary top X layer via Origin `layadd` without clobbering Layer 1."""
    linked_top = getattr(panel.x_axis, "linked_top", None)
    if not isinstance(linked_top, dict) or not linked_top:
        return False

    axis_frame = str(spec.get("axis_frame", "box")).strip().lower()
    is_open_l = axis_frame in ("open_l", "l_frame", "open")
    raw_formula = str(linked_top.get("formula") or "1239.84193/x").strip()
    _compact, expr_x1, expr_x2 = _compact_axis_formula(raw_formula)

    ob.activate_layer(op, gp, 1)
    gl.lt_exec(f"layer.x.showAxes=1; layer.y.showAxes={1 if is_open_l else 3};")
    prev_layers = int(gp.obj.Layers.Count)
    gp.activate()
    op.lt_exec(
        f"layadd userdef:=1 bottom:=0 top:=1 left:=0 right:=0 linkto:=1 xaxis:=custom x1:={expr_x1} x2:={expr_x2};"
    )
    lay_tx_num = int(gp.obj.Layers.Count)
    if lay_tx_num <= prev_layers:
        if not is_open_l:
            gl.lt_exec("layer.x.showAxes=3;")
        ob.activate_layer(op, gp, 1)
        return False

    gl_tx = gp[lay_tx_num - 1]
    ob.activate_layer(op, gp, lay_tx_num)
    bt_tx = float(spec["box_lw_pt"])
    ink_tx = ot.hex_to_origin_rgb_int(panel.y1_axis.color or "#111111")
    fid_tx = ob.get_font_id(op)
    bold_tx = int(spec["bold_int"])
    tk_mask_tx = ot.resolve_origin_tick_bitmask(spec.get("tick_direction", "in"), show_minor=False)
    comp_tk_tx = ot.compensate_origin_layer_pt(float(spec["tick_label_pt"]), box_in[2], box_in[3], pw, ph)
    f_tx_clause = f"layer.x.label.font={fid_tx}; layer.x2.label.font={fid_tx}; " if fid_tx > 0 else ""
    gl_tx.lt_exec(
        f"layer.x.grid.show=0; layer.y.grid.show=0; "
        f"layer.x.thickness={bt_tx}; layer.x2.thickness={bt_tx}; "
        f"layer.x.color={ink_tx}; layer.x2.color={ink_tx}; "
        f"layer.x.ticks={tk_mask_tx}; layer.x2.ticks={tk_mask_tx}; "
        f"layer.x.showMinorTicks=0; layer.x2.showMinorTicks=0; "
        f"layer.x.maxTicks=5; layer.x2.maxTicks=5; "
        f"{f_tx_clause}"
        f"layer.x.label.pt={comp_tk_tx}; layer.x2.label.pt={comp_tk_tx}; "
        f"layer.x.label.bold={bold_tx}; layer.x2.label.bold={bold_tx}; "
        f"layer.x.label.color={ink_tx}; layer.x2.label.color={ink_tx}; "
        f"XB.show=0; XT.show=0; YL.show=0; YR.show=0; label -r Legend;"
    )
    try:
        xf0_cur = x_bounds[1] if panel.x_axis.invert else x_bounds[0]
        xf1_cur = x_bounds[0] if panel.x_axis.invert else x_bounds[1]
        tx1 = _eval_axis_formula(raw_formula, xf0_cur)
        tx2 = _eval_axis_formula(raw_formula, xf1_cur)
        auto_tx_step = linked_top.get("major_step") or ob.compute_nice_linear_step(
            min(tx1, tx2), max(tx1, tx2), max_ticks=5
        )
        if auto_tx_step and abs(float(auto_tx_step)) > 0:
            tx_inc_val = -abs(float(auto_tx_step)) if tx1 > tx2 else abs(float(auto_tx_step))
            gl_tx.lt_exec(f"layer.x.inc={tx_inc_val}; layer.x2.inc={tx_inc_val};")
    except Exception:
        pass
    top_lbl = str(linked_top.get("label") or "").strip()
    if top_lbl:
        ob.style_origin_native_axis_title(
            gl_tx,
            "XT",
            top_lbl,
            fontsize=float(spec["axis_title_pt"]),
            color_int=ink_tx,
            op=op,
            gp=gp,
            layer_num_1based=lay_tx_num,
        )
    ob.activate_layer(op, gp, 1)
    return True


def _eval_axis_formula(formula: str, x_val: float) -> float:
    expr = re.sub(r"\b[xX]\b", f"({float(x_val):.12g})", str(formula or "x").replace("^", "**"))
    safe_ns = {
        "__builtins__": {},
        "math": math,
        "ln": math.log,
        "log": math.log10,
        "log10": math.log10,
        "exp": math.exp,
        "sqrt": math.sqrt,
        "abs": abs,
    }
    return float(eval(expr, safe_ns, {}))


def _apply_axis_breaks_if_any(
    gl: Any,
    panel: cg.PanelSpec,
    x_bounds: Tuple[float, float],
    y_bounds: Tuple[float, float],
) -> None:
    x_ax = panel.x_axis
    y_ax = panel.y1_axis
    x_breaks = getattr(x_ax, "breaks", None) or []
    if x_breaks:
        bx = x_breaks[0]
        b0, b1 = float(bx["from"]), float(bx["to"])
        if not x_ax.invert:
            b0, b1 = min(b0, b1), max(b0, b1)
        pos_pct = float(bx.get("position_pct", bx.get("position", 48.0)))
        sc_after = str(bx.get("scale_after", "linear")).strip().lower()
        sc2_code = 2 if sc_after in ("log10", "log") else 1
        inc1 = bx.get("inc_before") or bx.get("inc1") or ob.compute_nice_linear_step(x_bounds[0], min(b0, b1), max_ticks=3) or 1.0
        inc2 = bx.get("inc_after") or bx.get("inc2") or (
            1 if sc2_code == 2 else (ob.compute_nice_linear_step(max(b0, b1), x_bounds[1], max_ticks=3) or 1.0)
        )
        gl.lt_exec(
            f"layer.x.breaks.enable=1; layer.x.breaks.count=1; "
            f"layer.x.break1.from={b0}; layer.x.break1.to={b1}; "
            f"layer.x.break1.pos={pos_pct}; "
            f"layer.x.inc={inc1}; layer.x.break1.inc={inc2}; layer.x.break1.inc1={inc1}; layer.x.break1.inc2={inc2}; "
            f"layer.x.break1.scale2={sc2_code};"
        )

    y_breaks = getattr(y_ax, "breaks", None) or []
    if y_breaks:
        by = y_breaks[0]
        yb0, yb1 = float(by["from"]), float(by["to"])
        if not y_ax.invert:
            yb0, yb1 = min(yb0, yb1), max(yb0, yb1)
        ypos_pct = float(by.get("position_pct", by.get("position", 48.0)))
        ysc_after = str(by.get("scale_after", "linear")).strip().lower()
        ysc2_code = 2 if ysc_after in ("log10", "log") else 1
        yinc1 = by.get("inc_before") or by.get("inc1") or ob.compute_nice_linear_step(y_bounds[0], min(yb0, yb1), max_ticks=3) or 1.0
        yinc2 = by.get("inc_after") or by.get("inc2") or (
            1 if ysc2_code == 2 else (ob.compute_nice_linear_step(max(yb0, yb1), y_bounds[1], max_ticks=3) or 1.0)
        )
        gl.lt_exec(
            f"layer.y.breaks.enable=1; layer.y.breaks.count=1; "
            f"layer.y.break1.from={yb0}; layer.y.break1.to={yb1}; "
            f"layer.y.break1.pos={ypos_pct}; "
            f"layer.y.inc={yinc1}; layer.y.break1.inc={yinc2}; layer.y.break1.inc1={yinc1}; layer.y.break1.inc2={yinc2}; "
            f"layer.y.break1.scale2={ysc2_code};"
        )


def _normalize_axis_label_mode(mode: Optional[str]) -> str:
    s = str(mode or "show").strip().lower()
    if s in ("hide", "hidden", "none"):
        return "hide"
    if s in ("ticks_only", "ticks"):
        return "ticks_only"
    return "show"


def _validate_layout_coord_compatibility(fig_spec: cg.FigureSpec) -> None:
    lay = getattr(fig_spec, "layout", None)
    if lay is None:
        return
    share_x = str(getattr(lay, "share_x", "none") or "none").strip().lower()
    share_y = str(getattr(lay, "share_y", "none") or "none").strip().lower()
    for pnl in fig_spec.panels:
        coord = str(getattr(pnl, "coord", "cartesian") or "cartesian").strip().lower()
        has_non_cart_mark = any(ly.mark in ("ternary_scatter", "polar_line", "pie", "pie_2d", "pie_3d") for ly in pnl.layers)
        if coord in ("ternary", "polar", "radar", "pie") or has_non_cart_mark:
            if (
                share_x != "none"
                or share_y != "none"
                or getattr(pnl, "share_x_with", None)
                or getattr(pnl, "share_y_with", None)
                or len(fig_spec.panels) > 1
            ):
                raise ValueError(
                    f"ERR_LAYOUT_UNSUPPORTED: Panel '{pnl.panel_id}' uses non-Cartesian coord={coord!r} "
                    f"which is unsupported with multi-panel/shared layout (share_x={share_x!r}, share_y={share_y!r})."
                )


def _format_panel_tag_text(tag_raw: str, tag_case: str) -> str:
    raw = str(tag_raw or "").strip()
    if not raw:
        return ""
    if raw.startswith("("):
        return raw
    tc = str(tag_case or "paren_lower").strip().lower()
    if tc == "lower_bold":
        return raw.lower()
    if tc == "upper_bold":
        return raw.upper()
    if tc == "paren_upper":
        return f"({raw.upper()})"
    return f"({raw.lower()})"


def _resolve_layout_tag_pct(
    pl: Any,
    rect_in: Tuple[float, float, float, float],
    layout_plan: Any,
    s_font: float,
) -> Tuple[float, float]:
    """
    Convert `pl.tag_anchor_in` (solved collision-free by `chart_grammar.solve_figure_layout_inches`)
    directly into page-% coordinates, preserving exact column/spine/seam clearance.
    """
    pw = float(layout_plan.page_w_in)
    ph = float(layout_plan.page_h_in)
    anchor = getattr(pl, "tag_anchor_in", None)
    if anchor is not None:
        return (
            max(0.8, min(98.5, (float(anchor[0]) / pw) * 100.0)),
            max(0.8, min(98.5, (float(anchor[1]) / ph) * 100.0)),
        )
    li, ti, _wi, _hi = rect_in
    tx_in = max(0.08, li - max(0.08, 0.24 * s_font))
    ty_in = max(0.06, ti - max(0.06, 0.18 * s_font))
    return ((tx_in / pw) * 100.0, (ty_in / ph) * 100.0)


def _suppress_touching_seam_end_ticks(
    op: Any,
    gp: Any,
    lay_num_1based: int,
    pl: Any,
    layout_plan: Any,
    *,
    y2_lay_num_1based: Optional[int] = None,
    y2_invert: bool = False,
    dual_y_panel_ids: Optional[set[str]] = None,
) -> None:
    """
    On zero-gap (`<= 1e-3 in`) touching panel seams, hide the colliding end tick label via Origin
    native Special Ticks (`SAT_POS_BEGIN/END | SAT_HIDE`) without altering limits or increments:
    - Touching vertical seam (`row_gap_in <= 1e-3`): hide top-end Y tick label on lower panel (and Y2 if touching dual-Y).
    - Touching horizontal seam (`col_gap_in <= 1e-3`): hide left-end X tick label on right panel.
    """
    placements = tuple(getattr(layout_plan, "placements", ()) or ())
    if len(placements) < 2:
        return

    row_gap_in = float(getattr(layout_plan, "row_gap_in", 1.0))
    col_gap_in = float(getattr(layout_plan, "col_gap_in", 1.0))

    if row_gap_in <= 1e-3 and _normalize_axis_label_mode(getattr(pl.y1_plan, "label_mode", "show")) == "show" and not getattr(pl.y1_plan, "tick_positions", None):
        has_touching_above = any(
            o.panel_id != pl.panel_id
            and (int(o.row) + int(o.row_span)) == int(pl.row)
            and int(o.col) == int(pl.col)
            and _normalize_axis_label_mode(getattr(o.y1_plan, "label_mode", "show")) == "show"
            for o in placements
        )
        if has_touching_above:
            y_inv = bool(getattr(pl.y1_plan, "invert", False))
            oc.hide_axis_end_tick_labels(
                op,
                gp.name,
                lay_num_1based - 1,
                axis="y",
                hide_begin=y_inv,
                hide_end=(not y_inv),
            )

    if row_gap_in <= 1e-3 and y2_lay_num_1based is not None and dual_y_panel_ids:
        has_touching_y2_above = any(
            o.panel_id != pl.panel_id
            and o.panel_id in dual_y_panel_ids
            and (int(o.row) + int(o.row_span)) == int(pl.row)
            and (int(o.col) + int(o.col_span)) == (int(pl.col) + int(pl.col_span))
            for o in placements
        )
        if has_touching_y2_above:
            oc.hide_axis_end_tick_labels(
                op,
                gp.name,
                y2_lay_num_1based - 1,
                axis="y2",
                hide_begin=bool(y2_invert),
                hide_end=(not bool(y2_invert)),
            )

    if col_gap_in <= 1e-3 and _normalize_axis_label_mode(getattr(pl.x_plan, "label_mode", "show")) == "show" and not getattr(pl.x_plan, "tick_positions", None):
        has_touching_left = any(
            o.panel_id != pl.panel_id
            and (int(o.col) + int(o.col_span)) == int(pl.col)
            and (int(o.row) + int(o.row_span)) == (int(pl.row) + int(pl.row_span))
            and _normalize_axis_label_mode(getattr(o.x_plan, "label_mode", "show")) == "show"
            for o in placements
        )
        if has_touching_left:
            x_inv = bool(getattr(pl.x_plan, "invert", False))
            oc.hide_axis_end_tick_labels(
                op,
                gp.name,
                lay_num_1based - 1,
                axis="x",
                hide_begin=(not x_inv),
                hide_end=x_inv,
            )


def _dedup_legend_entries(entries: Sequence[Tuple[Any, ...]]) -> List[Tuple[Any, ...]]:
    out: List[Tuple[Any, ...]] = []
    seen: set[Tuple[str, str, str]] = set()
    for item in entries:
        if len(item) >= 4:
            p_idx, lbl, c_hex, sw_kind = item[0], str(item[1]), str(item[2] or "#3E86DE"), str(item[3] or "line")
        elif len(item) == 3:
            p_idx, lbl, c_hex = item[0], str(item[1]), str(item[2] or "#3E86DE")
            sw_kind = "line_sphere"
        else:
            p_idx, lbl = item[0], str(item[1])
            c_hex = "#3E86DE"
            sw_kind = "line_sphere"
        key = (lbl.strip(), ot.normalize_hex(c_hex).upper(), sw_kind.strip().lower())
        if key in seen:
            continue
        seen.add(key)
        out.append((p_idx, lbl, c_hex, sw_kind))
    return out


def _snap_layout_rects_for_origin(layout_plan: Any) -> Dict[str, Tuple[Tuple[float, float, float, float], Tuple[float, float, float, float]]]:
    """
    Snap `LayoutPlan` track coordinates onto OriginPro's exact internal 1/600-inch grid (step `0.005 in = 3/600 in`
    for canvases < 10 in, `0.01 in = 6/600 in` for >= 10 in) so LabTalk 4-sig-fig readback and Origin's 600 DPI
    internal coordinate quantization produce 0.0000 in alignment drift and 0.0000 in touching seams at `gap_mm == 0`.
    Returns `{panel_id: (snapped_rect_in, snapped_rect_pct)}`.
    """
    pw = float(layout_plan.page_w_in)
    ph = float(layout_plan.page_h_in)
    q = 0.005 if max(pw, ph) < 10.0 else 0.01

    def _q(v: float) -> float:
        return round(round(float(v) / q) * q, 6)

    col_tracks = list(layout_plan.col_tracks_in)
    row_tracks = list(layout_plan.row_tracks_in)
    col_gap_q = 0.0 if float(layout_plan.col_gap_in) <= 1e-6 else max(q, _q(layout_plan.col_gap_in))
    row_gap_q = 0.0 if float(layout_plan.row_gap_in) <= 1e-6 else max(q, _q(layout_plan.row_gap_in))

    def _snap_axis_tracks(tracks: List[Tuple[float, float]], gap_q: float, page_lim: float) -> List[Tuple[float, float]]:
        if not tracks:
            return []
        start_q = _q(tracks[0][0])
        widths = [max(q, _q(w)) for _s, w in tracks]
        # Guard against cumulative +q rounding pushing past page edge
        for _ in range(len(widths) + 2):
            tot_end = round(start_q + sum(widths) + gap_q * max(0, len(widths) - 1), 6)
            if tot_end <= page_lim - 1e-6:
                break
            widest_i = max(range(len(widths)), key=lambda i: widths[i])
            if widths[widest_i] > 2.0 * q:
                widths[widest_i] = round(widths[widest_i] - q, 6)
            else:
                break
        out: List[Tuple[float, float]] = []
        cur = start_q
        for w in widths:
            out.append((round(cur, 6), round(w, 6)))
            cur = round(cur + w + gap_q, 6)
        return out

    s_cols = _snap_axis_tracks(col_tracks, col_gap_q, pw)
    s_rows = _snap_axis_tracks(row_tracks, row_gap_q, ph)

    out_map: Dict[str, Tuple[Tuple[float, float, float, float], Tuple[float, float, float, float]]] = {}
    for pl in layout_plan.placements:
        if s_cols and s_rows and 0 <= pl.col < len(s_cols) and 0 <= pl.row < len(s_rows):
            c_end = min(len(s_cols) - 1, pl.col + max(1, pl.col_span) - 1)
            r_end = min(len(s_rows) - 1, pl.row + max(1, pl.row_span) - 1)
            li = s_cols[pl.col][0]
            wi = round((s_cols[c_end][0] + s_cols[c_end][1]) - li, 6)
            ti = s_rows[pl.row][0]
            hi = round((s_rows[r_end][0] + s_rows[r_end][1]) - ti, 6)
            r_in = (li, ti, wi, hi)
        else:
            r_in = tuple(_q(v) for v in pl.rect_in)  # type: ignore[assignment]
        r_pct = ot.rect_in_to_page_pct(r_in[0], r_in[1], r_in[2], r_in[3], pw, ph)
        out_map[pl.panel_id] = (r_in, r_pct)
    return out_map


def _resolve_layout_font_pts(
    spec: Dict[str, Any],
    nrows: int,
    ncols: int,
    placements: Sequence[Any],
) -> Tuple[float, float, float, float]:
    ax_pt = float(spec.get("axis_title_pt", 28.0))
    tk_pt = float(spec.get("tick_label_pt", 24.0))
    leg_pt = float(spec.get("legend_pt", 22.0))
    tag_pt = float(spec.get("panel_tag_pt", ax_pt))
    # Journal specs (Nature/Science/Cell/ACS/IEEE <= 14 pt) always keep exact physical publication point sizes
    if ax_pt <= 14.0 or not bool(spec.get("preserve_theme_typography", True)):
        return ax_pt, tk_pt, leg_pt, tag_pt
    min_dim = min(
        (min(float(pl.rect_in[2]), float(pl.rect_in[3])) for pl in placements),
        default=4.8,
    )
    if (nrows >= 2 and ncols >= 2) or min_dim < 2.2:
        return min(ax_pt, 19.0), min(tk_pt, 15.5), min(leg_pt, 15.0), min(tag_pt, 20.0)
    if len(placements) >= 2:
        return min(ax_pt, 23.0), min(tk_pt, 19.0), min(leg_pt, 18.0), min(tag_pt, 23.0)
    return ax_pt, tk_pt, leg_pt, tag_pt


_CUSTOM_TICK_BINDINGS: Dict[Tuple[str, int, str], Tuple[str, Optional[str], str]] = {}


def _apply_panel_major_grid_overrides(gl: Any, panel: cg.PanelSpec) -> None:
    p_meta = getattr(panel, "meta", None) or {}
    parts: List[str] = []
    for ax_k, meta_k in (("x", "x_major_grid"), ("y", "y_major_grid")):
        mg = p_meta.get(meta_k)
        if not isinstance(mg, dict):
            continue
        if mg.get("show"):
            c_int = ot.hex_to_origin_rgb_int(str(mg.get("color") or "#94A3B8"))
            st_tok = str(mg.get("style") or "solid").strip().lower()
            st_code = {"solid": 0, "dashed": 2, "dash": 2, "dotted": 3, "dot": 3}.get(st_tok, 0)
            lw_val = max(0.25, float(mg.get("lw_pt") or 0.75))
            parts.append(
                f"layer.{ax_k}.grid.show=1; layer.{ax_k}.grid.majorColor={c_int}; "
                f"layer.{ax_k}.grid.majorType={st_code}; layer.{ax_k}.grid.majorWidth={lw_val:.3f}; "
                f"layer.{ax_k}.grid.minorShow=0; layer.{ax_k}.grid.opposite=0;"
            )
        else:
            parts.append(f"layer.{ax_k}.grid.show=0; layer.{ax_k}.grid.minorShow=0;")
    if parts:
        gl.lt_exec(" ".join(parts))


def _apply_custom_quantitative_ticks(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    *,
    axis: str,
    tick_positions: Sequence[float],
    tick_labels: Optional[Sequence[str]],
    wb: Any,
    used_sheets: set,
    comp_tick_pt: float,
    font_id: int,
    bold_i: int,
    ink_int: int,
    show_labels: bool = True,
    show_ticks: bool = True,
    rotation_deg: Optional[float] = None,
    label_show_code: int = 1,
) -> Tuple[Any, set]:
    """Bind native OriginPro non-uniform quantitative ticks (`Scale.MajorTicksFromDataset` + `label.type=2`)."""
    if not bool(getattr(oc.get_session_capabilities(), "supports_custom_quantitative_ticks", True)):
        raise RuntimeError(
            "ERR_ORIGIN_CAPABILITY: Active Origin version does not support dataset-backed custom quantitative ticks."
        )
    ax_k = "x" if str(axis).strip().lower() == "x" else "y"
    if wb is None:
        wb = op.new_book("w", lname=f"{gp.name}_Ticks")
    if used_sheets is None:
        used_sheets = set()
    sh_nm = ob.unique_origin_short_name(f"{ax_k.upper()}TkL{layer_num_1based}", used_sheets, default=f"{ax_k.upper()}Tk")
    wks_tk = (
        wb[0]
        if (len(used_sheets) == 1 and int(wb.obj.Layers.Count) == 1 and int(wb[0].cols) == 0)
        else wb.add_sheet(sh_nm)
    )
    wks_tk.name = sh_nm
    pos_vals = [float(v) for v in tick_positions]
    has_lbls = bool(tick_labels) and len(tick_labels) == len(pos_vals)
    wks_tk.cols = 2 if has_lbls else 1
    wks_tk.from_list(0, pos_vals, lname=f"{ax_k.upper()}TickPos", axis="X")
    pos_rng = f"[{wb.name}]{wks_tk.name}!A"
    lbl_rng: Optional[str] = None
    if has_lbls:
        fmt_lbls = [_format_origin_cat_tick_text(str(v)) for v in (tick_labels or [])]
        try:
            wks_tk.obj[1].DataFormat = 1
        except Exception:
            pass
        wks_tk.from_list(1, fmt_lbls, lname=f"{ax_k.upper()}TickLabel", axis="N")
        try:
            wks_tk.obj[1].DataFormat = 1
        except Exception:
            pass
        lbl_rng = f"[{wb.name}]{wks_tk.name}!B"

    ob.activate_layer(op, gp, layer_num_1based)
    ok_tk = oc.set_axis_ticks_dataset(op, gp.name, layer_num_1based - 1, axis=ax_k, dataset_range=pos_rng)
    if not ok_tk:
        raise RuntimeError(
            f"ERR_ORIGIN_CUSTOM_TICKS_BIND_FAILED: Failed to bind dataset-backed custom ticks "
            f"for {gp.name} layer {layer_num_1based} {ax_k}-axis ({pos_rng})."
        )

    show_code = int(label_show_code)
    use_opp = bool(show_code & 2)
    lbl_targets = (ax_k, f"{ax_k}2") if use_opp else (ax_k,)
    tk_clause = "" if show_ticks else f"layer.{ax_k}.ticks=0; layer.{ax_k}2.ticks=0; "
    minor_clause = (
        f"layer.{ax_k}.minorTicks=0; layer.{ax_k}.showMinorTicks=0; "
        + (f"layer.{ax_k}2.minorTicks=0; layer.{ax_k}2.showMinorTicks=0; " if use_opp else "")
    )
    style_parts: List[str] = []
    for lk in lbl_targets:
        if has_lbls and show_labels and lbl_rng:
            style_parts.append(f'layer.{lk}.label.type=2; layer.{lk}.label.dataset$="{lbl_rng}";')
        if font_id > 0:
            style_parts.append(f"layer.{lk}.label.font={font_id};")
        if rotation_deg is not None and math.isfinite(float(rotation_deg)):
            style_parts.append(f"layer.{lk}.label.rotate={float(rotation_deg):.1f};")
        style_parts.append(
            f"layer.{lk}.label.pt={comp_tick_pt:.4f}; "
            f"layer.{lk}.label.bold={bold_i}; layer.{lk}.label.color={ink_int};"
        )
    post_lt = (
        f"{tk_clause}{minor_clause}"
        f"layer.{ax_k}.showLabels={show_code if show_labels else 0}; "
        + " ".join(style_parts)
    )
    gl.lt_exec(post_lt)
    _CUSTOM_TICK_BINDINGS[(str(gp.name), int(layer_num_1based), ax_k)] = (pos_rng, lbl_rng, post_lt)
    return wb, used_sheets


def _rebind_custom_quantitative_ticks(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    panel: Optional[cg.PanelSpec] = None,
) -> None:
    gname = str(gp.name)
    rebound = False
    for ax_k in ("x", "y"):
        rec = _CUSTOM_TICK_BINDINGS.get((gname, int(layer_num_1based), ax_k))
        if rec is None:
            continue
        pos_rng, _lbl_rng, post_lt = rec
        ob.activate_layer(op, gp, layer_num_1based)
        ok_rb = oc.set_axis_ticks_dataset(op, gname, layer_num_1based - 1, axis=ax_k, dataset_range=pos_rng)
        if not ok_rb:
            raise RuntimeError(
                f"ERR_ORIGIN_CUSTOM_TICKS_BIND_FAILED: Failed to rebind dataset-backed custom ticks "
                f"for {gname} layer {layer_num_1based} {ax_k}-axis ({pos_rng})."
            )
        if post_lt:
            gl.lt_exec(post_lt)
        rebound = True
    if panel is not None and (rebound or (getattr(panel, "meta", None) or {}).get("x_major_grid") or (getattr(panel, "meta", None) or {}).get("y_major_grid")):
        ob.activate_layer(op, gp, layer_num_1based)
        _apply_panel_major_grid_overrides(gl, panel)


def _apply_single_axis_layer_style(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    panel: cg.PanelSpec,
    *,
    rect_pct: Optional[Tuple[float, float, float, float]] = None,
    rect_in: Optional[Tuple[float, float, float, float]] = None,
    axis_title_pt: Optional[float] = None,
    tick_label_pt: Optional[float] = None,
    hide_y_override: bool = False,
    reserve_top_legend_space: bool = False,
    max_x_ticks_override: Optional[int] = None,
    x_label_mode: str = "show",
    y_label_mode: str = "show",
    show_x_title: bool = True,
    show_y_title: bool = True,
    yl_align_group: Optional[str] = None,
    x_plan: Optional[Any] = None,
    y1_plan: Optional[Any] = None,
    xb_offset_in: Optional[float] = None,
    yl_offset_in: Optional[float] = None,
    use_fixed_layer_scale: bool = False,
    compose_unit_in_title: bool = False,
    wb: Optional[Any] = None,
    used_sheets: Optional[set[str]] = None,
) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    spec = ob.get_active_spec()
    use_fixed_layer_scale = bool(use_fixed_layer_scale or spec.get("fixed_layer_scale", False))
    ob.activate_layer(op, gp, layer_num_1based)

    tgt_wh = ob._PAGE_TARGET_INCHES.get(gp.name, (float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])))
    pw_in, ph_in = tgt_wh

    has_2d_mat = any(ly.mark in ("contour_pseudocolor", "matrix_heatmap") for ly in panel.layers)
    if rect_in is not None:
        li, ti, wi, hi = rect_in
        gl.lt_exec(f"layer.unit=2; layer.left={li}; layer.top={ti}; layer.width={wi}; layer.height={hi};")
        lw_in, lh_in = float(wi), float(hi)
        eff_rect_pct = ot.rect_in_to_page_pct(li, ti, wi, hi, pw_in, ph_in)
    elif rect_pct is not None and not (has_2d_mat and panel.equal_aspect):
        l_p, t_p, w_p, h_p = rect_pct
        gl.lt_exec(f"layer.unit=1; layer.left={l_p}; layer.top={t_p}; layer.width={w_p}; layer.height={h_p};")
        lw_in, lh_in = pw_in * (float(w_p) / 100.0), ph_in * (float(h_p) / 100.0)
        eff_rect_pct = rect_pct
    else:
        lw_in = float(spec["box_sq_side_in"] if has_2d_mat else spec["box_rect_w_in"])
        lh_in = float(spec["box_sq_side_in"] if has_2d_mat else spec["box_rect_h_in"])
        eff_rect_pct = rect_pct or ob._query_layer_rect_page_pct(op, gp, layer_num_1based, {})[:4]

    raw_bt = float(panel.box_linewidth_pt or spec["box_lw_pt"])
    bt = float(spec["box_lw_pt"]) if abs(raw_bt - 3.0) < 0.05 else raw_bt
    ax_pt_use = float(spec["axis_title_pt"] if axis_title_pt is None else axis_title_pt)
    tk_pt_use = float(spec["tick_label_pt"] if tick_label_pt is None else tick_label_pt)
    if use_fixed_layer_scale:
        # Lock Origin Scale Elements = Fixed Factor 1.0 so `layer.*.label.pt` renders at exact true physical points
        # across arbitrary aspect ratios (1:1:1, 3:1 residual, 2x2 grids) matching `gl_ov` typography!
        gl.lt_exec("layer.fixed=1; layer.factor=1;")
        comp_tick_pt = tk_pt_use
    else:
        comp_tick_pt = ot.compensate_origin_layer_pt(tk_pt_use, lw_in, lh_in, pw_in, ph_in)
    bold_i = int(spec["bold_int"])

    x_ax = panel.x_axis
    y_ax = panel.y1_axis

    # Resolve optional AxisPlan overrides (v8.6 layout solver) while keeping v8.4 defaults 100% intact
    x_mode = _normalize_axis_label_mode(getattr(x_plan, "label_mode", x_label_mode) if x_plan is not None else x_label_mode)
    y_mode = _normalize_axis_label_mode(getattr(y1_plan, "label_mode", y_label_mode) if y1_plan is not None else y_label_mode)
    eff_show_x_title = bool(show_x_title) and (bool(getattr(x_plan, "show_title", True)) if x_plan is not None else True)
    eff_show_y_title = bool(show_y_title) and (not hide_y_override) and (bool(getattr(y1_plan, "show_title", True)) if y1_plan is not None else True)
    x_plan_limits = getattr(x_plan, "limits", None) if x_plan is not None else None
    x_plan_step = getattr(x_plan, "major_step", None) if x_plan is not None else None
    y_plan_limits = getattr(y1_plan, "limits", None) if y1_plan is not None else None
    y_plan_step = getattr(y1_plan, "major_step", None) if y1_plan is not None else None
    x_custom_tpos = (getattr(x_plan, "tick_positions", None) if x_plan is not None else None) or getattr(x_ax, "tick_positions", None)
    x_custom_tlbl = (getattr(x_plan, "tick_labels", None) if x_plan is not None else None) or getattr(x_ax, "tick_labels", None)
    cat_brk_ov = (panel.meta or {}).get("_renderer_cat_tick_override") if isinstance(panel.meta, dict) else None
    has_cat_brk_ticks = False
    if x_custom_tpos is None and isinstance(cat_brk_ov, dict) and cat_brk_ov.get("positions") and cat_brk_ov.get("labels"):
        x_custom_tpos = list(cat_brk_ov["positions"])
        x_custom_tlbl = list(cat_brk_ov["labels"])
        has_cat_brk_ticks = True
    y_custom_tpos = (getattr(y1_plan, "tick_positions", None) if y1_plan is not None else None) or getattr(y_ax, "tick_positions", None)
    y_custom_tlbl = (getattr(y1_plan, "tick_labels", None) if y1_plan is not None else None) or getattr(y_ax, "tick_labels", None)
    x_invert = bool(getattr(x_plan, "invert", x_ax.invert)) if x_plan is not None else bool(x_ax.invert)
    y_invert = bool(getattr(y1_plan, "invert", y_ax.invert)) if y1_plan is not None else bool(y_ax.invert)

    ax_ink = y_ax.color if (y_ax.color and y_ax.color.upper() != "#111111") else str(spec.get("ink_color") or "#111111")
    ink_int = ot.hex_to_origin_rgb_int(ax_ink)
    f_id = ob.get_font_id(op)
    font_clause = f"layer.x.label.font={f_id}; layer.y.label.font={f_id}; " if f_id > 0 else ""

    x_is_log = (getattr(x_plan, "scale", x_ax.scale) == "log10") if x_plan is not None else (x_ax.scale == "log10")
    y_is_log = (getattr(y1_plan, "scale", y_ax.scale) == "log10") if y1_plan is not None else (y_ax.scale == "log10")
    x_type = 2 if x_is_log else 1
    y_type = 2 if y_is_log else 1

    has_heatmap_mat = any(ly.mark == "matrix_heatmap" for ly in panel.layers)
    has_2d_state_y = any(
        ly.mark == "contour_pseudocolor" and any(s.meta.get("state_labels") for s in ly.series)
        for ly in panel.layers
    )
    has_stat = any(ly.mark in ("stat_distribution", "stat_box_jitter", "violin_box", "bar_dot_error") for ly in panel.layers)
    has_forest = any(ly.mark in ("forest_ci", "dumbbell_slope") for ly in panel.layers)
    is_cat_x = ((x_ax.axis_kind == "categorical") or has_stat) and not has_2d_mat and not has_forest
    is_cat_y = (y_ax.axis_kind == "categorical" or has_forest) and not has_2d_mat
    has_custom_x_ticks = bool(x_custom_tpos) and (not is_cat_x or has_cat_brk_ticks) and not has_heatmap_mat and not x_is_log
    has_custom_y_ticks = bool(y_custom_tpos) and not is_cat_y and not has_heatmap_mat and not has_2d_state_y and not y_is_log

    minor_lin = max(0, int(spec.get("minor_ticks_linear", 1)))
    minor_log = max(0, int(spec.get("minor_ticks_log", 8)))
    tk_dir = spec.get("tick_direction", "in")
    tk_with_min = ot.resolve_origin_tick_bitmask(tk_dir, show_minor=True)
    tk_lin_mask = ot.resolve_origin_tick_bitmask(tk_dir, show_minor=(minor_lin > 0))
    tk_log_mask = ot.resolve_origin_tick_bitmask(tk_dir, show_minor=(minor_log > 0))
    tk_maj_only = ot.resolve_origin_tick_bitmask(tk_dir, show_minor=False)
    eff_x_mask = tk_log_mask if x_is_log else (tk_maj_only if has_2d_mat else tk_lin_mask)
    eff_y_mask = tk_log_mask if y_is_log else (tk_maj_only if (has_2d_mat or any(ly.mark == "bar_stacked_100pct" for ly in panel.layers if ly.y_axis == "y1")) else tk_lin_mask)

    if x_mode == "hide" or getattr(x_ax, "show_ticks", None) is False:
        x_ticks = 0
        x_labels = 0
    elif x_mode == "ticks_only":
        x_ticks = 0 if is_cat_x else eff_x_mask
        x_labels = 0
    else:
        x_ticks = 0 if is_cat_x else eff_x_mask
        x_labels = 1

    if y_ax.axis_kind == "intensity_arbitrary" or hide_y_override or is_cat_y or y_mode == "hide" or getattr(y_ax, "show_ticks", None) is False:
        y_ticks = 0
        y_labels = 0
    elif y_mode == "ticks_only":
        y_ticks = eff_y_mask
        y_labels = 0
    else:
        y_ticks = eff_y_mask
        y_labels = 1
    y_is_100 = any(ly.mark == "bar_stacked_100pct" for ly in panel.layers if ly.y_axis == "y1")

    has_linked_top_x = bool(getattr(x_ax, "linked_top", None))
    axis_frame = str(spec.get("axis_frame", "box")).strip().lower()
    is_open_l = axis_frame in ("open_l", "l_frame", "open")
    x_show_axes = 1 if (has_linked_top_x or is_open_l) else 3
    y_show_axes = 1 if is_open_l else 3
    mirror_ticks = bool(spec.get("mirror_ticks", False))
    x2_ticks = x_ticks if (mirror_ticks and x_show_axes == 3) else 0
    y2_ticks = y_ticks if (mirror_ticks and y_show_axes == 3 and (y_labels or y_ticks > 0)) else 0

    grid_clause_main = ob.build_origin_grid_lt_clause(
        spec,
        allow_x=(not is_cat_x and not has_2d_mat),
        allow_y=(not is_cat_y and not has_2d_mat),
    )
    gl.lt_exec(
        f"{grid_clause_main}"
        f"layer.x.type={x_type}; layer.y.type={y_type}; "
        f"layer.x.showAxes={x_show_axes}; layer.y.showAxes={y_show_axes}; "
        f"layer.x.thickness={bt}; layer.y.thickness={bt}; "
        f"layer.x2.thickness={bt}; layer.y2.thickness={bt}; "
        f"layer.x.color={ink_int}; layer.y.color={ink_int}; "
        f"layer.x2.color={ink_int}; layer.y2.color={ink_int}; "
        f"layer.x.label.color={ink_int}; layer.y.label.color={ink_int}; "
        f"layer.x.ticks={x_ticks}; layer.x.showLabels={x_labels}; "
        f"layer.y.ticks={y_ticks}; layer.y.showLabels={y_labels}; "
        f"layer.x2.ticks={x2_ticks}; layer.y2.ticks={y2_ticks}; "
        f"{font_clause}"
        f"layer.x.label.pt={comp_tick_pt}; layer.y.label.pt={comp_tick_pt}; "
        f"layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i};"
    )
    if x_ticks == 0:
        gl.lt_exec("layer.x.minorTicks=0; layer.x.showMinorTicks=0;")
    elif x_is_log:
        gl.lt_exec(f"layer.x.ticks={tk_with_min}; layer.x.minorTicks={minor_log}; layer.x.label.numFormat=2;")
    elif not is_cat_x and not has_2d_mat:
        gl.lt_exec(f"layer.x.ticks={tk_lin_mask}; layer.x.minorTicks={minor_lin};")

    if y_ticks == 0:
        gl.lt_exec("layer.y.minorTicks=0; layer.y.showMinorTicks=0;")
    elif y_is_log and (y_labels or y_mode == "ticks_only"):
        gl.lt_exec(f"layer.y.ticks={tk_with_min}; layer.y.minorTicks={minor_log}; layer.y.label.numFormat=2;")
    elif (y_labels or y_mode == "ticks_only") and not has_2d_mat and not is_cat_y and not y_is_100:
        gl.lt_exec(f"layer.y.ticks={tk_lin_mask}; layer.y.minorTicks={minor_lin};")

    gl.rescale()
    x_bounds, y_bounds = _infer_panel_xy_bounds(
        panel, y_axis_filter="y1", reserve_top_legend_space=reserve_top_legend_space
    )
    cats = _extract_panel_categories(panel) if is_cat_x else []

    is_1d_eq = panel.equal_aspect and not has_2d_mat and not is_cat_x and not is_cat_y and not x_is_log and not y_is_log and x_plan_limits is None and y_plan_limits is None
    eq_step_resolved: Optional[float] = None
    if is_1d_eq:
        xs_eq = [
            float(xv)
            for ly in panel.layers
            if ly.y_axis == "y1"
            for s in ly.series
            for xv in (s.x or [])
            if isinstance(xv, (int, float)) and not isinstance(xv, bool)
        ]
        ys_eq = [float(yv) for ly in panel.layers if ly.y_axis == "y1" for s in ly.series for yv in (s.y or [])]
        tgt_ratio = lw_in / max(lh_in, 1e-6)
        x_bounds, y_bounds, eq_step_resolved = _resolve_1d_equal_aspect_bounds_and_step(
            panel, xs_eq, ys_eq, target_ratio=tgt_ratio
        )
        x_from, x_to = (x_bounds[1], x_bounds[0]) if x_invert else (x_bounds[0], x_bounds[1])
        y_from, y_to = (y_bounds[1], y_bounds[0]) if y_invert else (y_bounds[0], y_bounds[1])
        gl.set_xlim(x_from, x_to)
        gl.set_ylim(y_from, y_to)
        gl.lt_exec(f"layer.x.from={x_from}; layer.x.to={x_to}; layer.y.from={y_from}; layer.y.to={y_to};")
        if eq_step_resolved is not None and eq_step_resolved > 0:
            eq_inc_parts: List[str] = []
            if not has_custom_x_ticks:
                eq_x_inc = -abs(float(eq_step_resolved)) if x_invert else abs(float(eq_step_resolved))
                eq_inc_parts.append(f"layer.x.inc={eq_x_inc};")
            if not has_custom_y_ticks:
                eq_y_inc = -abs(float(eq_step_resolved)) if y_invert else abs(float(eq_step_resolved))
                eq_inc_parts.append(f"layer.y.inc={eq_y_inc};")
            if eq_inc_parts:
                gl.lt_exec(" ".join(eq_inc_parts))
    else:
        if x_plan_limits is not None:
            x0, x1 = float(min(x_plan_limits)), float(max(x_plan_limits))
            x_bounds = (x0, x1)
        elif x_ax.limits is not None:
            x0, x1 = float(x_ax.limits[0]), float(x_ax.limits[1])
            if x0 > x1:
                x_invert = True
            x_bounds = (min(x0, x1), max(x0, x1))
        elif is_cat_x and cats:
            rc_x = ot.compute_nice_axis_range(1.0, float(len(cats)), axis_kind="categorical", n_categories=len(cats))
            x_bounds = (float(rc_x["from"]), float(rc_x["to"]))
        elif has_custom_x_ticks and x_custom_tpos:
            x_bounds = (min(x_bounds[0], min(float(v) for v in x_custom_tpos)), max(x_bounds[1], max(float(v) for v in x_custom_tpos)))

        if y_plan_limits is not None:
            y_bounds = (float(min(y_plan_limits)), float(max(y_plan_limits)))
        elif y_ax.limits is not None:
            y0, y1 = float(y_ax.limits[0]), float(y_ax.limits[1])
            if y0 > y1:
                y_invert = True
            y_bounds = (min(y0, y1), max(y0, y1))
        elif has_custom_y_ticks and y_custom_tpos:
            y_bounds = (min(y_bounds[0], min(float(v) for v in y_custom_tpos)), max(y_bounds[1], max(float(v) for v in y_custom_tpos)))

        max_auto_tks = (
            4
            if (has_forest or lw_in < 5.9 or (not x_is_log and abs(x_bounds[1] - x_bounds[0]) < 0.5))
            else (5 if panel.equal_aspect else 6)
        )
        eff_x_tks = int(max_x_ticks_override) if max_x_ticks_override is not None else max_auto_tks
        step_x_val: Optional[float] = None
        if has_custom_x_ticks:
            step_x_val = None
        elif x_plan_step is not None and abs(float(x_plan_step)) > 0 and not x_is_log:
            step_x_val = abs(float(x_plan_step))
        elif x_ax.major_step is not None and abs(float(x_ax.major_step)) > 0:
            step_x_val = abs(float(x_ax.major_step))
        elif not is_cat_x and not x_is_log and not has_2d_mat:
            auto_xs = ob.compute_nice_linear_step(x_bounds[0], x_bounds[1], max_ticks=eff_x_tks)
            if auto_xs:
                step_x_val = abs(float(auto_xs))

        step_y_val: Optional[float] = None
        if has_custom_y_ticks:
            step_y_val = None
        elif y_plan_step is not None and abs(float(y_plan_step)) > 0 and not y_is_log:
            step_y_val = abs(float(y_plan_step))
        elif y_ax.major_step is not None and abs(float(y_ax.major_step)) > 0:
            step_y_val = abs(float(y_ax.major_step))
        elif (y_labels or y_mode == "ticks_only") and not y_is_log and not has_2d_mat and not is_cat_y:
            auto_ys = ob.compute_nice_linear_step(y_bounds[0], y_bounds[1], max_ticks=max_auto_tks)
            if auto_ys:
                step_y_val = abs(float(auto_ys))

        # Apply inverted axes atomically (`from`, `to`, and signed `inc` in one LabTalk statement)
        # so OriginPro COM never enters an intermediate reversed-bounds + positive-step hang state!
        x_from, x_to = (x_bounds[1], x_bounds[0]) if x_invert else (x_bounds[0], x_bounds[1])
        if is_cat_x and cats:
            cat_x_inc = -1 if x_invert else 1
            if x_invert:
                gl.lt_exec(f"layer.x.from={x_from}; layer.x.to={x_to}; layer.x.inc={cat_x_inc};")
            gl.set_xlim(x_from, x_to)
            gl.lt_exec(f"layer.x.inc={cat_x_inc};")
        elif x_invert:
            inc_x_clause = f" layer.x.inc={-step_x_val};" if (step_x_val is not None and step_x_val > 0) else ""
            gl.lt_exec(f"layer.x.from={x_from}; layer.x.to={x_to};{inc_x_clause}")
            gl.set_xlim(x_from, x_to)
            if inc_x_clause:
                gl.lt_exec(inc_x_clause.strip())
        else:
            gl.set_xlim(x_from, x_to)
            if x_plan_limits is not None:
                gl.lt_exec(f"layer.x.from={x_from}; layer.x.to={x_to};")
            if step_x_val is not None and step_x_val > 0:
                gl.lt_exec(f"layer.x.inc={step_x_val};")

        y_from, y_to = (y_bounds[1], y_bounds[0]) if y_invert else (y_bounds[0], y_bounds[1])
        if is_cat_y:
            gl.set_ylim(y_from, y_to)
        elif y_invert:
            inc_y_clause = f" layer.y.inc={-step_y_val};" if (step_y_val is not None and step_y_val > 0) else ""
            gl.lt_exec(f"layer.y.from={y_from}; layer.y.to={y_to};{inc_y_clause}")
            gl.set_ylim(y_from, y_to)
            if inc_y_clause:
                gl.lt_exec(inc_y_clause.strip())
        else:
            gl.set_ylim(y_from, y_to)
            gl.lt_exec(f"layer.y.from={y_from}; layer.y.to={y_to};")
            if step_y_val is not None and step_y_val > 0:
                gl.lt_exec(f"layer.y.inc={step_y_val};")

    _apply_axis_breaks_if_any(gl, panel, x_bounds, y_bounds)

    if has_custom_x_ticks and x_custom_tpos:
        x_tp_rot = (x_ax.tick_policy or {}).get("rotation") if isinstance(x_ax.tick_policy, dict) else None
        wb, used_sheets = _apply_custom_quantitative_ticks(
            op,
            gp,
            gl,
            layer_num_1based,
            axis="x",
            tick_positions=x_custom_tpos,
            tick_labels=x_custom_tlbl,
            wb=wb,
            used_sheets=used_sheets,
            comp_tick_pt=comp_tick_pt,
            font_id=f_id,
            bold_i=bold_i,
            ink_int=ink_int,
            show_labels=(x_mode == "show"),
            show_ticks=(x_ticks != 0 and getattr(x_ax, "show_ticks", None) is not False),
            rotation_deg=(float(x_tp_rot) if x_tp_rot is not None else None),
        )
    if has_custom_y_ticks and y_custom_tpos:
        y_tp_rot = (y_ax.tick_policy or {}).get("rotation") if isinstance(y_ax.tick_policy, dict) else None
        wb, used_sheets = _apply_custom_quantitative_ticks(
            op,
            gp,
            gl,
            layer_num_1based,
            axis="y",
            tick_positions=y_custom_tpos,
            tick_labels=y_custom_tlbl,
            wb=wb,
            used_sheets=used_sheets,
            comp_tick_pt=comp_tick_pt,
            font_id=f_id,
            bold_i=bold_i,
            ink_int=ink_int,
            show_labels=(y_mode == "show" and not hide_y_override),
            show_ticks=(y_ticks != 0 and getattr(y_ax, "show_ticks", None) is not False),
            rotation_deg=(float(y_tp_rot) if y_tp_rot is not None else None),
        )

    def _alloc_cat_label_col(col_lname: str, labels_seq: Sequence[str]) -> str:
        nonlocal wb, used_sheets
        if wb is None:
            wb = op.new_book("w", lname=f"{gp.name}_AxisCats")
        if used_sheets is None:
            used_sheets = set()
        sh_nm = ob.unique_origin_short_name(f"AxCatL{layer_num_1based}", used_sheets, default="AxCat")
        wks_c = wb[0] if (len(used_sheets) == 1 and int(wb.obj.Layers.Count) == 1 and int(wb[0].cols) == 0) else wb.add_sheet(sh_nm)
        wks_c.name = sh_nm
        wks_c.cols = 1
        wks_c.from_list(0, [str(v) for v in labels_seq], lname=col_lname, axis="N")
        return f"[{wb.name}]{wks_c.name}!A"

    if is_cat_x and cats and x_mode == "show":
        rng_cat_x = _alloc_cat_label_col(x_ax.label or "CategoryX", cats)
        ob.render_categorical_x_labels_clean(
            op,
            gp,
            gl,
            layer_num_1based,
            cats,
            xlim_lo=x_bounds[0],
            xlim_hi=x_bounds[1],
            tick_label_pt=tk_pt_use,
            color_int=ink_int,
            show_outward_ticks=False,
            dataset_range=rng_cat_x,
        )
    elif is_cat_x and cats:
        # Suppressed inner categorical X axis: ensure native tick labels & ticks stay hidden
        ob.activate_layer(op, gp, layer_num_1based)
        gl.lt_exec("layer.x.showLabels=0; layer.x.ticks=0; layer.x.showMinorTicks=0;")

    if is_cat_y and y_mode == "show" and not hide_y_override:
        y_cats = list(y_ax.categories or [])
        if not y_cats:
            for ly in panel.layers:
                if ly.categories:
                    y_cats = [str(c) for c in ly.categories]
                    break
        if y_cats:
            upi_yc = ob._origin_units_per_inch(spec)
            max_yc_len = max((len(str(c)) for c in y_cats), default=6)
            max_yc_em = max(
                (
                    sum(
                        0.28
                        if ch in " .,'|!"
                        else (0.35 if ch in "iltfr1()-/" else (0.64 if (ch.isupper() or ch in "%+*=#") else 0.49))
                        for ch in str(c)
                    )
                    for c in y_cats
                ),
                default=4.0,
            )
            ob.register_custom_y_label_layer(gp, layer_num_1based, extra_gap=(3.6 if max_yc_len >= 12 else 1.8))
            left_edge_in = pw_in * (eff_rect_pct[0] / 100.0)
            avail_left_in = max(1.0, left_edge_in - (0.85 if y_ax.label else 0.52))
            fit_yc_pt = (avail_left_in * upi_yc) / max(max_yc_em * 1.16 + 0.35, 1.0)
            yc_fs = min(19.5 if len(y_cats) >= 9 else tk_pt_use, max(15.0 if tk_pt_use >= 15.0 else 5.5, fit_yc_pt))
            comp_yc_pt = yc_fs if use_fixed_layer_scale else ot.compensate_origin_layer_pt(yc_fs, lw_in, lh_in, pw_in, ph_in)
            y_cats_fmt = [_format_origin_cat_tick_text(str(c)) for c in y_cats]
            rng_cat_y = _alloc_cat_label_col(y_ax.label or "CategoryY", y_cats_fmt)
            eff_yc_inc = -1 if y_invert else 1
            f_yc_clause = f"layer.y.label.font={f_id}; " if f_id > 0 else ""
            ob.activate_layer(op, gp, layer_num_1based)
            gl.lt_exec(
                f"layer.y.showLabels=1; layer.y.ticks=0; layer.y2.ticks=0; "
                f"layer.y.minorTicks=0; layer.y.showMinorTicks=0; layer.y.inc={eff_yc_inc}; "
                f'layer.y.label.type=2; layer.y.label.dataset$="{rng_cat_y}"; '
                f"{f_yc_clause}layer.y.label.pt={comp_yc_pt:.4f}; layer.y.label.bold={bold_i}; layer.y.label.color={ink_int};"
            )
            y_span_c = max(y_bounds[1] - y_bounds[0], 1e-6)

            # Right-side formatted `est [low, high]` column bound to native `XYL` DataPlot Label inside reserved headroom
            for ly in panel.layers:
                if ly.mark == "forest_ci" and ly.series:
                    s_f = ly.series[0]
                    fmt_cis = s_f.meta.get("formatted_ci") or []
                    if (ly.show_value_labels or s_f.show_value_labels) and fmt_cis:
                        ci_fs = min(float(spec["callout_pt"]), 17.5 if len(y_cats) >= 6 else 18.5)
                        comp_ci_fs = ci_fs if use_fixed_layer_scale else ot.compensate_origin_layer_pt(ci_fs, lw_in, lh_in, pw_in, ph_in)
                        raw_ci_xs: List[float] = []
                        for s_it in ly.series:
                            raw_ci_xs.extend(float(v) for v in (s_it.x or []) if isinstance(v, (int, float)))
                            for k_ci in ("ci_low", "ci_high"):
                                raw_ci_xs.extend(float(v) for v in (s_it.meta.get(k_ci) or []) if isinstance(v, (int, float)))
                        d_x_lo = min(raw_ci_xs) if raw_ci_xs else x_bounds[0]
                        d_x_hi = max(raw_ci_xs) if raw_ci_xs else (x_bounds[0] + 0.4 * (x_bounds[1] - x_bounds[0]))
                        d_x_sp = max(d_x_hi - d_x_lo, 1e-6)
                        x_ci_anchor = (d_x_lo - 0.10 * d_x_sp) if x_invert else (d_x_hi + 0.10 * d_x_sp)
                        ci_rows_x: List[float] = []
                        ci_rows_y: List[float] = []
                        ci_rows_est: List[float] = []
                        ci_rows_lo: List[float] = []
                        ci_rows_hi: List[float] = []
                        ci_rows_lbl: List[str] = []
                        y_pos_f = list(s_f.y or [float(i + 1) for i in range(len(fmt_cis))])
                        ests_f = list(s_f.x or [])
                        los_f = list(s_f.meta.get("ci_low") or ests_f)
                        his_f = list(s_f.meta.get("ci_high") or ests_f)
                        for i_ci, ci_txt in enumerate(fmt_cis):
                            if not str(ci_txt or "").strip():
                                continue
                            ci_rows_x.append(float(x_ci_anchor))
                            ci_rows_y.append(float(y_pos_f[i_ci]) if i_ci < len(y_pos_f) else float(i_ci + 1))
                            est_v = float(ests_f[i_ci]) if i_ci < len(ests_f) else 0.0
                            ci_rows_est.append(est_v)
                            ci_rows_lo.append(float(los_f[i_ci]) if i_ci < len(los_f) else est_v)
                            ci_rows_hi.append(float(his_f[i_ci]) if i_ci < len(his_f) else est_v)
                            ci_rows_lbl.append(str(ci_txt))
                        if ci_rows_lbl:
                            if wb is None:
                                wb = op.new_book("w", lname=f"{gp.name}_AxisCats")
                            if used_sheets is None:
                                used_sheets = set()
                            fci_sh = ob.unique_origin_short_name(f"ForestCIL{layer_num_1based}", used_sheets, default="ForestCI")
                            wks_fci = wb.add_sheet(fci_sh)
                            wks_fci.cols = 6
                            wks_fci.from_list(0, ci_rows_x, lname="CI_Anchor_X", axis="X")
                            wks_fci.from_list(1, ci_rows_y, lname="Row_Y", axis="Y")
                            wks_fci.from_list(2, ci_rows_est, lname="Estimate", axis="N")
                            wks_fci.from_list(3, ci_rows_lo, lname="CI_Low", axis="N")
                            wks_fci.from_list(4, ci_rows_hi, lname="CI_High", axis="N")
                            wks_fci.from_list(5, ci_rows_lbl, lname="Formatted_CI", axis="L")
                            wks_fci.cols_axis("XYNNNL")
                            # Bind live Origin column formula on `Formatted_CI` when strings follow standard numeric `est [low, high]` format
                            m_dec = re.match(r"^[+-]?\d+\.(\d+)\s*\[", ci_rows_lbl[0].strip())
                            if m_dec and all(
                                re.fullmatch(r"\d+(?:\.\d+)?\s*\[\s*[+-]?\d+(?:\.\d+)?,\s*[+-]?\d+(?:\.\d+)?\s*\]", s_l.strip().lstrip("+-"))
                                for s_l in ci_rows_lbl
                            ):
                                dec_fci = len(m_dec.group(1))
                                has_plus = ci_rows_lbl[0].strip().startswith("+") and ci_rows_est[0] > 0
                                if not has_plus:
                                    try:
                                        wks_fci.set_formula(
                                            5,
                                            f'Text(C, ".{dec_fci}")$ + " [" + Text(D, ".{dec_fci}")$ + ", " + Text(E, ".{dec_fci}")$ + "]"',
                                        )
                                    except Exception:
                                        pass
                            ob.activate_layer(op, gp, layer_num_1based)
                            pre_fci_cnt = len(gl.plot_list())
                            dr_fci = op.make_DataRange()
                            dr_fci.Add("X", wks_fci.obj, 0, 0, -1, 0)
                            dr_fci.Add("Y", wks_fci.obj, 0, 1, -1, 1)
                            dr_fci.Add("L", wks_fci.obj, 0, 5, -1, 5)
                            gl.add_plot(dr_fci, type=201)
                            post_fci_plist = gl.plot_list()
                            if len(post_fci_plist) > pre_fci_cnt:
                                post_fci_plist[pre_fci_cnt].symbol_size = 0
                                tr_fci = post_fci_plist[-1].obj.Theme
                                if tr_fci is not None:
                                    tr_fci.SetIntValue(int(ink_int), "Color")
                                    tr_fci.SetIntValue(int(ob.get_font_face_dword(op)), "Face")
                                    tr_fci.SetDoubleValue(float(comp_ci_fs), "Size")
                                    tr_fci.SetIntValue(int(bold_i), "Bold")
                                    post_fci_plist[-1].obj.Theme = tr_fci
                            # Re-lock exact X/Y bounds, disable edge clipping for margin CI column (`layer.clip=0`), & restore categorical Y ticks
                            xf_f0, xf_f1 = (x_bounds[1], x_bounds[0]) if x_invert else (x_bounds[0], x_bounds[1])
                            yf_f0, yf_f1 = (y_bounds[1], y_bounds[0]) if y_invert else (y_bounds[0], y_bounds[1])
                            gl.set_xlim(xf_f0, xf_f1)
                            gl.set_ylim(yf_f0, yf_f1)
                            gl.lt_exec(
                                f"layer.clip=0; layer.y.showLabels=1; layer.y.ticks=0; layer.y2.ticks=0; "
                                f"layer.y.minorTicks=0; layer.y.showMinorTicks=0; layer.y.inc={eff_yc_inc}; "
                                f'layer.y.label.type=2; layer.y.label.dataset$="{rng_cat_y}"; '
                                f"{f_yc_clause}layer.y.label.pt={comp_yc_pt:.4f}; layer.y.label.bold={bold_i}; layer.y.label.color={ink_int}; "
                                f"label -r Legend;"
                            )

    raw_xb_lbl = x_ax.label or x_ax.origin_rich_label
    raw_yl_lbl = y_ax.label or y_ax.origin_rich_label
    xb_title_txt = (
        (cg.compose_axis_title_unit(raw_xb_lbl, x_ax.unit) if compose_unit_in_title else raw_xb_lbl)
        if (eff_show_x_title and x_mode == "show")
        else ""
    )
    yl_title_txt = (
        (cg.compose_axis_title_unit(raw_yl_lbl, y_ax.unit) if compose_unit_in_title else raw_yl_lbl)
        if (eff_show_y_title and y_mode == "show" and not hide_y_override)
        else ""
    )
    ob.style_origin_native_axis_title(
        gl,
        "XB",
        xb_title_txt,
        fontsize=ax_pt_use,
        color_int=ink_int,
        offset_in=xb_offset_in,
        op=op,
        gp=gp,
        layer_num_1based=layer_num_1based,
    )
    ob.style_origin_native_axis_title(
        gl,
        "YL",
        yl_title_txt,
        fontsize=ax_pt_use,
        color_int=ink_int,
        offset_in=yl_offset_in,
        align_group=(yl_align_group if yl_title_txt else None),
        op=op,
        gp=gp,
        layer_num_1based=layer_num_1based,
    )
    ob.sanitize_layer_frames_and_grids(
        gl,
        remove_default_legend=True,
        op=op,
        gp=gp,
        layer_num_1based=layer_num_1based,
        allow_grid_x=(not is_cat_x and not has_2d_mat),
        allow_grid_y=(not is_cat_y and not has_2d_mat),
    )
    _apply_panel_major_grid_overrides(gl, panel)
    return x_bounds, y_bounds


def _resolve_inset_bbox_pct(ins: cg.InsetSpec, panel: cg.PanelSpec) -> Tuple[float, float, float, float]:
    l_p, t_p, w_p, h_p = [float(v) for v in ins.bbox_pct]
    show_ins_titles = ins.mode in ("subchart", "subpanel", "custom")
    if panel.equal_aspect or ins.equal_aspect:
        if show_ins_titles:
            l_p = max(l_p, 48.0)
            t_p = min(t_p, 34.0)
            side_p = min(w_p, h_p, 42.0)
            w_p, h_p = side_p, side_p
        else:
            # Inside a 6.40 x 4.80 in (4:3) parent frame, equal % width & height (42% x 42%)
            # yields exact 4:3 physical dimensions (2.688 x 2.016 in) in the lower-right quadrant!
            l_p = max(l_p, 51.0)
            t_p = max(43.0, min(t_p, 46.0))
            side_p = min(w_p, h_p, 42.0)
            w_p, h_p = side_p, side_p
    return l_p, t_p, w_p, h_p


def _resolve_inset_xy_bounds(
    ins: cg.InsetSpec,
    panel: cg.PanelSpec,
    par_w_in: float,
    par_h_in: float,
) -> Tuple[Optional[Tuple[float, float]], Optional[Tuple[float, float]]]:
    """
    Resolve inset `(xlim, ylim)` so when `ins.equal_aspect=True`, `ins_x_span / ins_y_span` matches
    the physical inch aspect ratio of the inset (`4:3` inside standard `6.40 x 4.80 in` frame),
    expanding whichever axis is tighter so zero data points are clipped.
    """
    if ins.xlim is None or ins.ylim is None:
        return (
            (float(ins.xlim[0]), float(ins.xlim[1])) if ins.xlim is not None else None,
            (float(ins.ylim[0]), float(ins.ylim[1])) if ins.ylim is not None else None,
        )
    ix0, ix1 = float(ins.xlim[0]), float(ins.xlim[1])
    iy0, iy1 = float(ins.ylim[0]), float(ins.ylim[1])
    if not ins.equal_aspect:
        return (ix0, ix1), (iy0, iy1)

    _lp, _tp, w_p, h_p = _resolve_inset_bbox_pct(ins, panel)
    ins_w_in = max(par_w_in * (w_p / 100.0), 1e-6)
    ins_h_in = max(par_h_in * (h_p / 100.0), 1e-6)
    target_ratio = ins_w_in / ins_h_in
    dx = abs(ix1 - ix0)
    dy = abs(iy1 - iy0)
    if dx <= 1e-12 or dy <= 1e-12 or abs((dx / dy) - target_ratio) <= 0.02 * target_ratio:
        return (ix0, ix1), (iy0, iy1)

    if abs(ix0) < 1e-9 and abs(iy0) < 1e-9 and ix1 > 0 and iy1 > 0 and abs(target_ratio - (4.0 / 3.0)) <= 0.03:
        u_raw = max(ix1 / 4.0, iy1 / 3.0)
        if u_raw >= 25.0:
            u = math.ceil((u_raw - 1e-9) / 5.0) * 5.0
        elif u_raw >= 5.0:
            u = math.ceil((u_raw - 1e-9) / 1.0) * 1.0
        else:
            u = round(u_raw, 6)
        return (0.0, round(4.0 * u, 6)), (0.0, round(3.0 * u, 6))

    if dx / dy < target_ratio:
        new_dx = target_ratio * dy
        return (ix0, ix0 + (new_dx if ix1 >= ix0 else -new_dx)), (iy0, iy1)
    new_dy = dx / target_ratio
    return (ix0, ix1), (iy0, iy0 + (new_dy if iy1 >= iy0 else -new_dy))


def _render_insets_for_panel(
    op: Any,
    gp: Any,
    gl_main: Any,
    main_layer_num_1based: int,
    panel: cg.PanelSpec,
    wb: Any,
    used_sheets: set[str],
    pal_tmp_dir: Path,
    main_x_bounds: Tuple[float, float],
    main_y_bounds: Tuple[float, float],
) -> None:
    if not panel.insets:
        return

    spec = ob.get_active_spec()
    f_id = ob.get_font_id(op)
    bold_i = int(spec["bold_int"])
    sub_w = int(spec["sub_w_units"])
    font_clause = f"layer.x.label.font={f_id}; layer.y.label.font={f_id}; " if f_id > 0 else ""
    mx_span = max(abs(main_x_bounds[1] - main_x_bounds[0]), 1e-6)
    my_span = max(abs(main_y_bounds[1] - main_y_bounds[0]), 1e-6)
    tgt_wh = ob._PAGE_TARGET_INCHES.get(gp.name, (float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])))
    pw_in, ph_in = tgt_wh
    par_w_in = float(spec["box_rect_w_in"])
    par_h_in = float(spec["box_rect_h_in"])

    for ins_idx, ins in enumerate(panel.insets, start=1):
        ix_lim_res, iy_lim_res = _resolve_inset_xy_bounds(ins, panel, par_w_in, par_h_in)
        if ix_lim_res is None and ins.x_axis.limits is not None:
            ix_lim_res = (float(ins.x_axis.limits[0]), float(ins.x_axis.limits[1]))
        if iy_lim_res is None and ins.y_axis.limits is not None:
            iy_lim_res = (float(ins.y_axis.limits[0]), float(ins.y_axis.limits[1]))

        ins_cats: List[str] = list(ins.x_axis.categories or [])
        has_ins_bar = any("bar" in sub_ly.mark for sub_ly in ins.layers)
        if not ins_cats:
            for sub_ly in ins.layers:
                if sub_ly.categories:
                    ins_cats = [str(c) for c in sub_ly.categories]
                    break
                if has_ins_bar and sub_ly.series and sub_ly.series[0].x:
                    if any(isinstance(v, str) for v in sub_ly.series[0].x):
                        ins_cats = [str(v) for v in sub_ly.series[0].x]
                        break
        if ix_lim_res is None and (has_ins_bar or ins_cats):
            n_ic = len(ins_cats) or max((len(s.y or []) for ly_i in ins.layers for s in ly_i.series), default=2)
            ix_lim_res = (0.4, float(max(1, n_ic)) + 0.6)
        if iy_lim_res is None and ins.layers:
            ins_ys = [
                float(v) + (abs(float(e)) if e is not None else 0.0)
                for ly_i in ins.layers
                for s_i in ly_i.series
                for v, e in zip(s_i.y or [], (s_i.y_err or [0.0] * len(s_i.y or [])))
                if isinstance(v, (int, float)) and math.isfinite(float(v))
            ]
            ins_ys_lo = [
                float(v) - (abs(float(e)) if e is not None else 0.0)
                for ly_i in ins.layers
                for s_i in ly_i.series
                for v, e in zip(s_i.y or [], (s_i.y_err or [0.0] * len(s_i.y or [])))
                if isinstance(v, (int, float)) and math.isfinite(float(v))
            ]
            if ins_ys:
                if has_ins_bar and min(ins_ys_lo) >= 0.0:
                    iy_lim_res = (0.0, round(max(ins_ys) * 1.30, 6) if max(ins_ys) > 0 else 1.0)
                elif ins.mode in ("subchart", "subpanel", "custom"):
                    lo_i, hi_i = min(ins_ys_lo), max(ins_ys)
                    sp_i = max(hi_i - lo_i, 1e-6)
                    iy_lim_res = (lo_i - 0.08 * sp_i, hi_i + 0.16 * sp_i)

        if ins.show_zoom_box and ix_lim_res is not None and iy_lim_res is not None:
            ob.activate_layer(op, gp, main_layer_num_1based)
            zx0, zx1 = float(ix_lim_res[0]), float(ix_lim_res[1])
            zy0, zy1 = float(iy_lim_res[0]), float(iy_lim_res[1])
            zx0_vis = max(zx0, main_x_bounds[0] + 0.008 * mx_span) if abs(zx0 - main_x_bounds[0]) < 0.01 * mx_span else zx0
            zy0_vis = max(zy0, main_y_bounds[0] + 0.008 * my_span) if abs(zy0 - main_y_bounds[0]) < 0.01 * my_span else zy0
            zb_sh = ob.unique_origin_short_name(f"ZoomBox{ins_idx}", used_sheets, default="ZBox")
            wks_zb = wb.add_sheet(zb_sh)
            wks_zb.cols = 2
            wks_zb.from_list(0, [zx0_vis, zx1, zx1, zx0_vis, zx0_vis], lname="ZBox_X", axis="X")
            wks_zb.from_list(1, [zy0_vis, zy0_vis, zy1, zy1, zy0_vis], lname="ZBox_Y", axis="Y")
            p_zb = gl_main.add_plot(wks_zb, coly=1, colx=0, type="l")
            p_zb.color = ob._hex_to_origin_color(op, ins.zoom_box_color or "#6579BE")
            zb_p_idx = len(gl_main.plot_list())
            gl_main.lt_exec(f"range rzb = !{zb_p_idx}; set rzb -d 1; set rzb -w {sub_w}; label -r Legend;")

        gl_in = gp.add_layer(6)
        ins_lay_num = main_layer_num_1based + ins_idx
        ob.activate_layer(op, gp, ins_lay_num)
        gl_in.lt_exec("layer.fsize=1;")

        ix_bg0 = float(ix_lim_res[0]) if ix_lim_res is not None else 0.0
        ix_bg1 = float(ix_lim_res[1]) if ix_lim_res is not None else 1.0
        iy_bg0 = float(iy_lim_res[0]) if iy_lim_res is not None else 0.0
        iy_bg1 = float(iy_lim_res[1]) if iy_lim_res is not None else 1.0
        bg_sh = ob.unique_origin_short_name(f"InsBG{ins_idx}", used_sheets, default="IBG")
        wks_ibg = wb.add_sheet(bg_sh)
        wks_ibg.cols = 3
        wks_ibg.from_list(0, [ix_bg0, ix_bg1], axis="X")
        wks_ibg.from_list(1, [iy_bg1, iy_bg1], axis="Y")
        wks_ibg.from_list(2, [iy_bg0, iy_bg0], axis="Y")
        bg_oc = ob._hex_to_origin_color(op, ins.background_color or "#FFFFFF")
        p_ibu = gl_in.add_plot(wks_ibg, coly=1, colx=0, type="l")
        p_ibl = gl_in.add_plot(wks_ibg, coly=2, colx=0, type="l")
        p_ibu.color = bg_oc
        p_ibl.color = bg_oc
        p_ibu.set_fill_area(above=bg_oc, type=9, below=bg_oc)
        p_ibu.transparency = 0
        p_ibl.transparency = 100
        gl_in.lt_exec("range rbu = !1; set rbu -w 0; range rbl = !2; set rbl -w 0;")

        l_p, t_p, w_p, h_p = _resolve_inset_bbox_pct(ins, panel)
        ins_w_in = par_w_in * (w_p / 100.0)
        ins_h_in = par_h_in * (h_p / 100.0)
        ins_scale = ot.compute_origin_layer_scale(ins_w_in, ins_h_in, pw_in, ph_in)
        ins_target_lw = round((float(spec["curve_lw_pt"]) * 0.72) / ins_scale, 2)
        ins_target_mk = round(4.8 / ins_scale, 1)

        for sub_ly in ins.layers:
            saved_styles = [(sub_s, sub_s.line_width_pt, sub_s.marker_size_pt) for sub_s in sub_ly.series]
            for sub_s, _, _ in saved_styles:
                sub_s.line_width_pt = ins_target_lw
                sub_s.marker_size_pt = ins_target_mk
            try:
                _plot_layer_into_glayer(
                    op,
                    gp,
                    gl_in,
                    ins_lay_num,
                    sub_ly,
                    panel,
                    wb,
                    used_sheets,
                    pal_tmp_dir,
                    is_inset_layer=True,
                    inset_scale=ins_scale,
                )
            finally:
                for sub_s, orig_lw, orig_mk in saved_styles:
                    sub_s.line_width_pt = orig_lw
                    sub_s.marker_size_pt = orig_mk

        ob.activate_layer(op, gp, ins_lay_num)
        gl_in.rescale()
        if ix_lim_res is not None:
            gl_in.set_xlim(float(ix_lim_res[0]), float(ix_lim_res[1]))
        if iy_lim_res is not None:
            gl_in.set_ylim(float(iy_lim_res[0]), float(iy_lim_res[1]))

        white_int = ot.hex_to_origin_rgb_int(ins.background_color or "#FFFFFF")
        ink_int = ot.hex_to_origin_rgb_int("#111111")
        base_ins_lw = (
            float(ins.box_linewidth_pt)
            if (getattr(ins, "box_linewidth_pt", None) is not None and float(ins.box_linewidth_pt) > 0.0)
            else float(panel.box_linewidth_pt or spec["inset_box_lw_pt"])
        )
        # Damped equal-weight border compensation so shrunk inset frame visually matches parent spine weight
        ins_bt = round(min(6.2, max(base_ins_lw, base_ins_lw / (max(float(ins_scale), 0.18) ** 0.58))), 3)
        ins_comp_pt = ot.compensate_origin_layer_pt(float(spec["inset_tick_pt"]), ins_w_in, ins_h_in, pw_in, ph_in)
        x_log = 1 if ins.x_axis.scale == "log10" else 0
        y_log = 1 if ins.y_axis.scale == "log10" else 0
        ins_xt = 0 if (ins_cats or has_ins_bar) else (5 if x_log else 1)
        ins_yt = 5 if y_log else 1

        caps_ins = oc.get_session_capabilities()
        if caps_ins.supports_layer_unit_7:
            unit_clause = f"layer.unit=7; layer.left={l_p}; layer.top={t_p}; layer.width={w_p}; layer.height={h_p};"
        else:
            par_pct = ot.rect_in_to_page_pct(
                float(spec["box_rect_left_in"]),
                float(spec["box_rect_top_in"]),
                par_w_in,
                par_h_in,
                pw_in,
                ph_in,
            )
            pg_l = round(par_pct[0] + par_pct[2] * (float(l_p) / 100.0), 3)
            pg_t = round(par_pct[1] + par_pct[3] * (float(t_p) / 100.0), 3)
            pg_w = round(par_pct[2] * (float(w_p) / 100.0), 3)
            pg_h = round(par_pct[3] * (float(h_p) / 100.0), 3)
            unit_clause = f"layer.unit=1; layer.left={pg_l}; layer.top={pg_t}; layer.width={pg_w}; layer.height={pg_h};"
            oc.record_compat_warning(
                f"{caps_ins.release_name} (< 9.6) converted inset positioning from layer.unit=7 to page-% layer.unit=1."
            )

        gl_in.lt_exec(
            f"layer.fsize=1; "
            f"{unit_clause} "
            f"layer.color={white_int}; "
            f"layer.x.grid.show=0; layer.y.grid.show=0; "
            f"layer.x.type={2 if x_log else 1}; layer.y.type={2 if y_log else 1}; "
            f"layer.x.showAxes=3; layer.y.showAxes=3; "
            f"layer.x.thickness={ins_bt}; layer.y.thickness={ins_bt}; "
            f"layer.x2.thickness={ins_bt}; layer.y2.thickness={ins_bt}; "
            f"layer.x.color={ink_int}; layer.y.color={ink_int}; "
            f"layer.x2.color={ink_int}; layer.y2.color={ink_int}; "
            f"layer.x.label.color={ink_int}; layer.y.label.color={ink_int}; "
            f"layer.x.ticks={ins_xt}; layer.y.ticks={ins_yt}; "
            f"layer.x2.ticks=0; layer.y2.ticks=0; "
            f"layer.x.maxTicks=4; layer.y.maxTicks=4; "
            f"{font_clause}"
            f"layer.x.label.pt={ins_comp_pt}; layer.y.label.pt={ins_comp_pt}; "
            f"layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i}; "
            f"XB.show=0; YL.show=0; label -r Legend;"
        )
        if x_log:
            gl_in.lt_exec("layer.x.minorTicks=8; layer.x.label.numFormat=2;")
        if y_log:
            gl_in.lt_exec("layer.y.minorTicks=8; layer.y.label.numFormat=2;")
        elif ix_lim_res is not None and iy_lim_res is not None and not x_log:
            gl_in.lt_exec(
                f"layer.x.from={ix_lim_res[0]}; layer.x.to={ix_lim_res[1]}; "
                f"layer.y.from={iy_lim_res[0]}; layer.y.to={iy_lim_res[1]};"
            )
            inc_x = (
                float(ins.x_axis.major_step)
                if (ins.x_axis.major_step is not None and ins.x_axis.major_step > 0)
                else ob.compute_nice_linear_step(float(ix_lim_res[0]), float(ix_lim_res[1]), max_ticks=4)
            )
            inc_y = (
                float(ins.y_axis.major_step)
                if (ins.y_axis.major_step is not None and ins.y_axis.major_step > 0)
                else ob.compute_nice_linear_step(float(iy_lim_res[0]), float(iy_lim_res[1]), max_ticks=4)
            )
            if inc_x and inc_x > 0 and not ins_cats:
                gl_in.lt_exec(f"layer.x.inc={inc_x};")
            if inc_y and inc_y > 0:
                gl_in.lt_exec(f"layer.y.inc={inc_y};")

        if ins_cats and not x_log:
            ic_sh = ob.unique_origin_short_name(f"InsCat{ins_idx}", used_sheets, default="ICat")
            wks_ic = wb.add_sheet(ic_sh)
            wks_ic.cols = 1
            wks_ic.from_list(0, [_format_origin_cat_tick_text(str(c)) for c in ins_cats], lname="InsCatX", axis="N")
            rng_ic = f"[{wb.name}]{wks_ic.name}!A"
            gl_in.lt_exec(
                f'layer.x.showLabels=1; layer.x.ticks=0; layer.x2.ticks=0; layer.x.minorTicks=0; '
                f'layer.x.showMinorTicks=0; layer.x.inc=1; layer.x.label.type=2; layer.x.label.dataset$="{rng_ic}"; '
                f"layer.x.thickness={ins_bt}; layer.x2.thickness={ins_bt}; layer.y.thickness={ins_bt}; layer.y2.thickness={ins_bt};"
            )

        show_ins_titles = ins.mode in ("subchart", "subpanel", "custom")
        ins_ax_fs = min(15.5, max(5.0, float(spec["axis_title_pt"]) * 0.68))
        ob.style_origin_native_axis_title(
            gl_in,
            "XB",
            (ins.x_axis.label or "") if show_ins_titles else "",
            fontsize=ins_ax_fs,
            color_int=ink_int,
            op=op,
            gp=gp,
            layer_num_1based=ins_lay_num,
        )
        ob.style_origin_native_axis_title(
            gl_in,
            "YL",
            (ins.y_axis.label or "") if show_ins_titles else "",
            fontsize=ins_ax_fs,
            color_int=ink_int,
            op=op,
            gp=gp,
            layer_num_1based=ins_lay_num,
        )

        if ins.guides:
            ix_b = ix_lim_res if ix_lim_res is not None else (0.0, 1.0)
            iy_b = iy_lim_res if iy_lim_res is not None else (0.0, 1.0)
            _render_guides_into_glayer(
                op, gp, gl_in, ins_lay_num, ins.guides, wb, used_sheets, ix_b, iy_b
            )


def _render_dual_y_panel_page(
    op: Any,
    panel: cg.PanelSpec,
    page_lname: str,
    pal_tmp_dir: Path,
) -> Any:
    assert panel.y2_axis is not None
    spec = ob.get_active_spec()
    pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
    li, ti, wi, hi = (
        float(spec["box_rect_left_in"]),
        float(spec["box_rect_top_in"]),
        float(spec["box_rect_w_in"]),
        float(spec["box_rect_h_in"]),
    )
    rect_pct = ot.rect_in_to_page_pct(li, ti, wi, hi, pw, ph)
    comp_tk_pt = ot.compensate_origin_layer_pt(float(spec["tick_label_pt"]), wi, hi, pw, ph)
    ax_title_pt = float(spec["axis_title_pt"])
    bold_i = int(spec["bold_int"])

    wb = op.new_book("w", lname=f"{page_lname}_Book")
    used_sheets: set[str] = set()
    f_id = ob.get_font_id(op)
    font_clause = (
        f"layer.x.label.font={f_id}; layer.y.label.font={f_id}; layer.y2.label.font={f_id}; "
        if f_id > 0
        else ""
    )

    y1_layers = [ly for ly in panel.layers if ly.y_axis == "y1"]
    y2_layers = [ly for ly in panel.layers if ly.y_axis == "y2"]
    y1_has_bar = any("bar" in ly.mark for ly in y1_layers)
    y2_has_bar = any("bar" in ly.mark for ly in y2_layers)

    if y2_has_bar and not y1_has_bar:
        bot_side, top_side = "y2", "y1"
        bot_layers, top_layers = y2_layers, y1_layers
    else:
        bot_side, top_side = "y1", "y2"
        bot_layers, top_layers = y1_layers, y2_layers

    bot_template = _resolve_clean_origin_template(bot_layers)
    gp = oc.safe_new_graph(op, lname=page_lname, template=bot_template)
    for _ck_d in [k for k in _CUSTOM_TICK_BINDINGS if k[0] == str(gp.name)]:
        _CUSTOM_TICK_BINDINGS.pop(_ck_d, None)
    ob.set_graph_page_inches(gp, pw, ph)

    gl_bot = gp[0]
    bot_leg: List[Tuple[Any, ...]] = []
    for ly in bot_layers:
        for e_b in _plot_layer_into_glayer(op, gp, gl_bot, 1, ly, panel, wb, used_sheets, pal_tmp_dir):
            bot_leg.append((f"1.{e_b[0]}", *e_b[1:]))

    gl_top = gp.add_layer(2)
    is_cat_x = panel.x_axis.axis_kind == "categorical" or y1_has_bar or y2_has_bar
    top_leg: List[Tuple[Any, ...]] = []
    for ly in top_layers:
        for e_t in _plot_layer_into_glayer(
            op,
            gp,
            gl_top,
            2,
            ly,
            panel,
            wb,
            used_sheets,
            pal_tmp_dir,
            categorical_linked_x=(is_cat_x and "bar" not in ly.mark),
        ):
            top_leg.append((f"2.{e_t[0]}", *e_t[1:]))

    raw_bt = float(panel.box_linewidth_pt or spec["box_lw_pt"])
    bt = float(spec["box_lw_pt"]) if abs(raw_bt - 3.0) < 0.05 else raw_bt
    c_left_hex = panel.y1_axis.color or "#111111"
    c_right_hex = panel.y2_axis.color or "#A02333"
    c_left_int = ot.hex_to_origin_rgb_int(c_left_hex)
    c_right_int = ot.hex_to_origin_rgb_int(c_right_hex)
    ink_int = ot.hex_to_origin_rgb_int("#111111")
    dual_tk_maj = ot.resolve_origin_tick_bitmask(spec.get("tick_direction", "in"), show_minor=False)
    x_ticks = 0 if is_cat_x else dual_tk_maj
    x_log = 1 if panel.x_axis.scale == "log10" else 0

    ob.activate_layer(op, gp, 1)
    gl_bot.rescale()
    ob.activate_layer(op, gp, 2)
    gl_top.rescale()

    has_leg_any = (panel.legend_style != "none") and bool(bot_leg or top_leg)
    has_100_any_panel = any(ly.mark == "bar_stacked_100pct" for ly in panel.layers)
    top_100_pad_panel = 150.0 if (has_leg_any and bot_leg and top_leg) else (130.0 if has_leg_any else 100.0)
    x_b1, y1_bounds = _infer_panel_xy_bounds(panel, "y1", reserve_top_legend_space=has_leg_any)
    x_b2, y2_bounds = _infer_panel_xy_bounds(panel, "y2", reserve_top_legend_space=has_leg_any)
    if (
        panel.align_zero
        and panel.y2_axis is not None
        and panel.y1_axis.scale != "log10"
        and panel.y2_axis.scale != "log10"
        and bool(panel.y1_axis.invert) == bool(panel.y2_axis.invert)
    ):
        y1_bounds, y2_bounds = ls.align_dual_y_zero_bounds(y1_bounds, y2_bounds)

    cats = _extract_panel_categories(panel)
    n_cats = len(cats)
    if n_cats == 0:
        for ly in panel.layers:
            if ly.series and ly.series[0].y:
                n_cats = len(ly.series[0].y)
                break
    rc_dual_x = ot.compute_nice_axis_range(1.0, float(max(1, n_cats)), axis_kind="categorical", n_categories=max(1, n_cats)) if is_cat_x else None
    x_lo_use = float(panel.x_axis.limits[0]) if panel.x_axis.limits is not None else (float(rc_dual_x["from"]) if rc_dual_x else x_b1[0])
    x_hi_use = float(panel.x_axis.limits[1]) if panel.x_axis.limits is not None else (float(rc_dual_x["to"]) if rc_dual_x else x_b1[1])

    def _style_dual_half(gl_target: Any, lay_num: int, side: str, is_bottom_layer: bool) -> None:
        nonlocal y1_bounds, y2_bounds
        ob.activate_layer(op, gp, lay_num)
        ax_spec = panel.y1_axis if side == "y1" else panel.y2_axis
        assert ax_spec is not None
        c_y = c_left_int if side == "y1" else c_right_int
        c_y_hex = c_left_hex if side == "y1" else c_right_hex
        y_show_ax = 1 if side == "y1" else 2
        y_show_lbl = 1 if side == "y1" else 2
        y_log = 1 if ax_spec.scale == "log10" else 0
        y_lim_use = y1_bounds if side == "y1" else y2_bounds
        side_layers = y1_layers if side == "y1" else y2_layers

        if is_bottom_layer:
            is_open_l_dual = str(spec.get("axis_frame", "box")).strip().lower() in ("open_l", "l_frame", "open")
            x_show_dual = 1 if is_open_l_dual else 3
            x_clause = (
                f"layer.x.type={2 if x_log else 1}; layer.x.showAxes={x_show_dual}; "
                f"layer.x.thickness={bt}; layer.x2.thickness={bt}; "
                f"layer.x.color={ink_int}; layer.x2.color={ink_int}; "
                f"layer.x.label.color={ink_int}; "
                f"layer.x.ticks={x_ticks}; layer.x.showMinorTicks={x_log}; layer.x2.ticks=0; "
                f"layer.x.label.pt={comp_tk_pt}; layer.x.label.bold={bold_i};"
            )
        else:
            x_clause = (
                f"layer.x.type={2 if x_log else 1}; layer.x.link=1; "
                f"layer.x.showAxes=0; layer.x.showLabels=0; layer.x.ticks=0; layer.x2.ticks=0;"
            )

        dual_grid_clause = ob.build_origin_grid_lt_clause(
            spec,
            allow_x=(lay_num == 1 and not is_cat_x),
            allow_y=(lay_num == 1),
        )
        gl_target.lt_exec(
            f"layer.unit=2; layer.left={li}; layer.top={ti}; layer.width={wi}; layer.height={hi}; "
            f"{dual_grid_clause}"
            f"{font_clause}"
            f"{x_clause} "
            f"layer.y.type={2 if y_log else 1}; "
            f"layer.y.showAxes={y_show_ax}; layer.y.showLabels={y_show_lbl}; "
            f"layer.y.thickness={bt}; layer.y2.thickness={bt}; "
            f"layer.y.ticks={dual_tk_maj}; layer.y2.ticks={dual_tk_maj}; "
            f"layer.y.showMinorTicks={y_log}; layer.y2.showMinorTicks={y_log}; "
            f"layer.y.color={c_y}; layer.y2.color={c_y}; "
            f"layer.y.label.color={c_y}; layer.y2.label.color={c_y}; "
            f"layer.y.label.pt={comp_tk_pt}; layer.y2.label.pt={comp_tk_pt}; "
            f"layer.y.label.bold={bold_i}; layer.y2.label.bold={bold_i};"
        )

        gl_target.set_xlim(x_lo_use, x_hi_use)
        if is_cat_x and n_cats > 0:
            gl_target.lt_exec("layer.x.inc=1;")

        has_custom_y_dual_spec = bool(getattr(ax_spec, "tick_positions", None)) and not y_log
        if (
            any(ly.mark == "bar_stacked_100pct" for ly in side_layers)
            and not ax_spec.invert
            and not has_custom_y_dual_spec
            and float(y_lim_use[0]) >= 0.0
        ):
            eff_t100 = ob.apply_clamped_0_100_y_ticks(
                op,
                gp,
                gl_target,
                lay_num,
                wb,
                used_sheets,
                x_lo_use,
                x_hi_use,
                ylim_top=top_100_pad_panel,
                max_tick_val=100.0,
                step_val=20.0,
                side=("left" if side == "y1" else "right"),
                color_hex=c_y_hex,
                tick_pt=float(spec["tick_label_pt"]),
            )
            if side == "y1":
                y1_bounds = (0.0, eff_t100)
            else:
                y2_bounds = (0.0, eff_t100)
        elif (
            has_100_any_panel
            and has_leg_any
            and not y_log
            and not ax_spec.invert
            and not has_custom_y_dual_spec
            and float(y_lim_use[0]) >= 0.0
        ):
            raw_data_ys = [float(v) for ly in side_layers for s in ly.series for v in (s.y or [])]
            raw_max_v = max(raw_data_ys) if raw_data_ys else float(y_lim_use[1])
            step_c2 = ob.compute_nice_linear_step(0.0, max(raw_max_v * 1.06, 1.0), max_ticks=6) or 10.0
            nice_max_c2 = max(step_c2, math.ceil((raw_max_v * 1.04) / step_c2) * step_c2)
            scaled_top_c2 = nice_max_c2 * (top_100_pad_panel / 100.0)
            eff_tc2 = ob.apply_clamped_0_100_y_ticks(
                op,
                gp,
                gl_target,
                lay_num,
                wb,
                used_sheets,
                x_lo_use,
                x_hi_use,
                ylim_top=scaled_top_c2,
                max_tick_val=nice_max_c2,
                step_val=step_c2,
                side=("left" if side == "y1" else "right"),
                color_hex=c_y_hex,
                tick_pt=float(spec["tick_label_pt"]),
            )
            if side == "y1":
                y1_bounds = (0.0, eff_tc2)
            else:
                y2_bounds = (0.0, eff_tc2)
        else:
            raw_side_ys: List[float] = []
            raw_side_uppers: List[float] = []
            for ly in side_layers:
                for s in ly.series:
                    s_ys = [float(v) for v in (s.y or []) if v is not None and math.isfinite(float(v))]
                    raw_side_ys.extend(s_ys)
                    raw_side_uppers.extend(s_ys)
                    if s.y_err and s.y:
                        for yv_i, ev_i in zip(s.y, s.y_err):
                            if yv_i is not None and ev_i is not None and math.isfinite(float(yv_i)) and math.isfinite(float(ev_i)):
                                raw_side_uppers.append(float(yv_i) + abs(float(ev_i)))
                    if s.y_high:
                        raw_side_uppers.extend(float(vh) for vh in s.y_high if vh is not None and math.isfinite(float(vh)))
            raw_side_max = max(raw_side_ys) if raw_side_ys else -1.0
            raw_upper_max = max(raw_side_uppers) if raw_side_uppers else -1.0
            has_bar_side = any("bar" in ly.mark for ly in side_layers)
            ax_lbl_unit = f"{ax_spec.label or ''} {ax_spec.unit or ''}".lower()
            is_pct_axis = any(tok in ax_lbl_unit for tok in ("%", "percent", "pct"))
            if (
                not y_log
                and not ax_spec.invert
                and not has_custom_y_dual_spec
                and not has_bar_side
                and is_pct_axis
                and ax_spec.limits is None
                and float(y_lim_use[0]) >= 0.0
                and float(y_lim_use[1]) <= 135.0
                and raw_side_ys
                and all(0.0 <= v <= 100.0 for v in raw_side_ys)
                and raw_upper_max <= 100.0
                and 94.0 <= raw_side_max <= 100.0
            ):
                eff_tpct = ob.apply_clamped_0_100_y_ticks(
                    op,
                    gp,
                    gl_target,
                    lay_num,
                    wb,
                    used_sheets,
                    x_lo_use,
                    x_hi_use,
                    ylim_top=max(float(y_lim_use[1]), 134.0 if has_leg_any else 107.0),
                    max_tick_val=100.0,
                    step_val=20.0,
                    side=("left" if side == "y1" else "right"),
                    color_hex=c_y_hex,
                    tick_pt=float(spec["tick_label_pt"]),
                )
                if side == "y1":
                    y1_bounds = (0.0, eff_tpct)
                else:
                    y2_bounds = (0.0, eff_tpct)
            else:
                y_from_d, y_to_d = (
                    (float(y_lim_use[1]), float(y_lim_use[0]))
                    if ax_spec.invert
                    else (float(y_lim_use[0]), float(y_lim_use[1]))
                )
                has_custom_y_dual = bool(getattr(ax_spec, "tick_positions", None)) and not y_log
                if not y_log and not has_custom_y_dual:
                    inc_dy = ob.compute_nice_linear_step(float(y_lim_use[0]), float(y_lim_use[1]), max_ticks=5)
                    if inc_dy:
                        eff_inc = -abs(float(inc_dy)) if ax_spec.invert else abs(float(inc_dy))
                        inc_cmd = f" layer.y.inc={eff_inc}; layer.y2.inc={eff_inc};"
                    else:
                        inc_cmd = ""
                    if ax_spec.invert:
                        gl_target.lt_exec(
                            f"layer.y.from={y_from_d}; layer.y.to={y_to_d}; "
                            f"layer.y.maxTicks=6; layer.y2.maxTicks=6;{inc_cmd}"
                        )
                        gl_target.set_ylim(y_from_d, y_to_d)
                        if inc_cmd:
                            gl_target.lt_exec(inc_cmd.strip())
                    else:
                        gl_target.set_ylim(y_from_d, y_to_d)
                        gl_target.lt_exec(f"layer.y.maxTicks=6; layer.y2.maxTicks=6;{inc_cmd}")
                else:
                    gl_target.set_ylim(y_from_d, y_to_d)
                    if has_custom_y_dual and ax_spec.tick_positions:
                        _apply_custom_quantitative_ticks(
                            op,
                            gp,
                            gl_target,
                            lay_num,
                            axis="y",
                            tick_positions=ax_spec.tick_positions,
                            tick_labels=ax_spec.tick_labels,
                            wb=wb,
                            used_sheets=used_sheets,
                            comp_tick_pt=comp_tk_pt,
                            font_id=f_id,
                            bold_i=bold_i,
                            ink_int=c_y,
                            show_labels=True,
                            show_ticks=(getattr(ax_spec, "show_ticks", None) is not False),
                            label_show_code=y_show_lbl,
                        )

        if is_bottom_layer:
            if is_cat_x and cats:
                dx_sh = ob.unique_origin_short_name(f"DualCatL{lay_num}", used_sheets, default="DualCat")
                wks_dcat = wb.add_sheet(dx_sh)
                wks_dcat.cols = 1
                wks_dcat.from_list(0, [str(c) for c in cats], lname=(panel.x_axis.label or "Category"), axis="N")
                rng_dcat = f"[{wb.name}]{wks_dcat.name}!A"
                ob.render_categorical_x_labels_clean(
                    op,
                    gp,
                    gl_target,
                    lay_num,
                    cats,
                    xlim_lo=x_lo_use,
                    xlim_hi=x_hi_use,
                    tick_label_pt=float(spec["tick_label_pt"]),
                    color_int=ink_int,
                    show_outward_ticks=False,
                    dataset_range=rng_dcat,
                )
            elif getattr(panel.x_axis, "tick_positions", None) and not x_log:
                _apply_custom_quantitative_ticks(
                    op,
                    gp,
                    gl_target,
                    lay_num,
                    axis="x",
                    tick_positions=panel.x_axis.tick_positions,
                    tick_labels=panel.x_axis.tick_labels,
                    wb=wb,
                    used_sheets=used_sheets,
                    comp_tick_pt=comp_tk_pt,
                    font_id=f_id,
                    bold_i=bold_i,
                    ink_int=ink_int,
                    show_labels=True,
                    show_ticks=(getattr(panel.x_axis, "show_ticks", None) is not False),
                )
            ob.style_origin_native_axis_title(
                gl_target,
                "XB",
                panel.x_axis.label,
                fontsize=ax_title_pt,
                color_int=ink_int,
                op=op,
                gp=gp,
                layer_num_1based=lay_num,
            )

        if side == "y1":
            ob.style_origin_native_axis_title(
                gl_target, "YL", cg.compose_axis_title_unit(ax_spec.label, ax_spec.unit), fontsize=ax_title_pt, color_int=c_y, op=op, gp=gp, layer_num_1based=lay_num
            )
        else:
            ob.style_origin_native_axis_title(
                gl_target, "YR", cg.compose_axis_title_unit(ax_spec.label, ax_spec.unit), fontsize=ax_title_pt, color_int=c_y, op=op, gp=gp, layer_num_1based=lay_num
            )

        ob.sanitize_layer_frames_and_grids(
            gl_target,
            remove_default_legend=True,
            op=op,
            gp=gp,
            layer_num_1based=lay_num,
            allow_grid_x=(lay_num == 1 and not is_cat_x),
            allow_grid_y=(lay_num == 1),
        )

    _style_dual_half(gl_bot, 1, bot_side, is_bottom_layer=True)
    _style_dual_half(gl_top, 2, top_side, is_bottom_layer=False)

    if panel.guides:
        g_y1 = [g for g in panel.guides if g.axis == "y1"]
        g_y2 = [g for g in panel.guides if g.axis == "y2"]
        if g_y1:
            gl_for_y1, lnum_y1 = (gl_bot, 1) if bot_side == "y1" else (gl_top, 2)
            _render_guides_into_glayer(op, gp, gl_for_y1, lnum_y1, g_y1, wb, used_sheets, x_b1, y1_bounds)
        if g_y2:
            gl_for_y2, lnum_y2 = (gl_bot, 1) if bot_side == "y2" else (gl_top, 2)
            _render_guides_into_glayer(op, gp, gl_for_y2, lnum_y2, g_y2, wb, used_sheets, x_b2, y2_bounds)
    _rebind_custom_quantitative_ticks(op, gp, gl_bot, 1, panel=panel)
    _rebind_custom_quantitative_ticks(op, gp, gl_top, 2, panel=panel)

    if has_leg_any:
        any_bar_leg = y1_has_bar or y2_has_bar
        leg_fs = (
            19.5
            if max(len(bot_leg), len(top_leg)) >= 4
            else (min(float(spec["legend_pt"]), 20.0) if any_bar_leg else float(spec["legend_pt"]))
        )
        if bot_leg and top_leg and (len(bot_leg) + len(top_leg)) > 4:
            ob.configure_custom_legend(
                gl_bot, bot_leg, fontsize=leg_fs, horizontal=True, pos_mode="interior_top",
                layer_rect_pct=rect_pct, op=op, gp=gp, layer_num_1based=1
            )
            ob.configure_custom_legend(
                gl_top, top_leg, fontsize=leg_fs, horizontal=True, pos_mode="interior_top_row2",
                layer_rect_pct=rect_pct, op=op, gp=gp, layer_num_1based=2
            )
        else:
            ob.activate_layer(op, gp, 2)
            gl_top.lt_exec("label -r Legend;")
            comb_leg = list(bot_leg) + list(top_leg)
            explicit_corner = panel.legend_style in (
                "corner_upper_left",
                "corner_upper_right",
                "corner_lower_left",
                "corner_lower_right",
            )
            ob.configure_custom_legend(
                gl_bot,
                comb_leg,
                fontsize=leg_fs,
                horizontal=(not explicit_corner),
                pos_mode=(panel.legend_style if explicit_corner else "interior_top"),
                layer_rect_pct=rect_pct,
                op=op,
                gp=gp,
                layer_num_1based=1,
            )
    else:
        ob.activate_layer(op, gp, 1)
        gl_bot.lt_exec("label -r Legend;")
        ob.activate_layer(op, gp, 2)
        gl_top.lt_exec("label -r Legend;")

    y1_lay_meta = 1 if bot_side == "y1" else 2
    y2_lay_meta = 2 if bot_side == "y1" else 1
    _dy_align_active = bool(
        panel.align_zero
        and panel.y2_axis is not None
        and panel.y1_axis.scale != "log10"
        and panel.y2_axis.scale != "log10"
        and bool(panel.y1_axis.invert) == bool(panel.y2_axis.invert)
    )
    # When align_zero solved exact rendered bounds (for either explicit or auto axes, even with legends),
    # record those exact rendered bounds with auto_padded=False so audit_rendered_deliverables verifies them!
    _dy_y1_meta_lim = y1_bounds if _dy_align_active else panel.y1_axis.limits
    _dy_y2_meta_lim = y2_bounds if _dy_align_active else panel.y2_axis.limits
    _dy_auto_pad = False if _dy_align_active else bool(has_leg_any)
    _dy_targets: List[Dict[str, Any]] = [
        _norm_axis_target(
            y1_lay_meta,
            "x",
            invert=bool(panel.x_axis.invert),
            scale=("log10" if panel.x_axis.scale == "log10" else "linear"),
            limits=panel.x_axis.limits,
        ),
        _norm_axis_target(
            y1_lay_meta,
            "y",
            invert=bool(panel.y1_axis.invert),
            scale=("log10" if panel.y1_axis.scale == "log10" else "linear"),
            limits=_dy_y1_meta_lim,
            auto_padded=_dy_auto_pad,
        ),
        _norm_axis_target(
            y2_lay_meta,
            "y",
            invert=bool(panel.y2_axis.invert),
            scale=("log10" if panel.y2_axis.scale == "log10" else "linear"),
            limits=_dy_y2_meta_lim,
            auto_padded=_dy_auto_pad,
        ),
    ]
    _record_graph_render_meta(
        gp.name,
        {panel.panel_id: {"primary": y1_lay_meta, "y2": y2_lay_meta, "geometry_target_in": None}},
        _dy_targets,
    )
    return gp


def _upsample_2d_linear(z_np: np.ndarray, target_min_ny: int = 260, target_min_nx: int = 260) -> np.ndarray:
    """Linearly interpolate sparse 2D matrices along Y/X using integer knot subdivisions so peaks never attenuate."""
    ny, nx = z_np.shape
    out = z_np.astype(float)
    if ny >= 2 and ny < target_min_ny:
        sub_ky = max(1, math.ceil(float(target_min_ny - 1) / float(ny - 1)))
        eff_ny = sub_ky * (ny - 1) + 1
        y_old = np.linspace(0.0, 1.0, ny)
        y_new = np.linspace(0.0, 1.0, eff_ny)
        out_y = np.empty((eff_ny, nx), dtype=float)
        for j in range(nx):
            out_y[:, j] = np.interp(y_new, y_old, out[:, j])
        out = out_y
    cur_ny, cur_nx = out.shape
    if cur_nx >= 2 and cur_nx < target_min_nx:
        sub_kx = max(1, math.ceil(float(target_min_nx - 1) / float(cur_nx - 1)))
        eff_nx = sub_kx * (cur_nx - 1) + 1
        x_old = np.linspace(0.0, 1.0, cur_nx)
        x_new = np.linspace(0.0, 1.0, eff_nx)
        out_x = np.empty((cur_ny, eff_nx), dtype=float)
        for i in range(cur_ny):
            out_x[i, :] = np.interp(x_new, x_old, out[i, :])
        out = out_x
    return out


def _prepare_contour_2d_render_matrix(
    z_clipped: np.ndarray,
    *,
    has_y_lbls: bool,
    hide_contour_lines: bool,
    y1: float,
    y2: float,
) -> Tuple[np.ndarray, float, float]:
    """
    Build knot-aligned 2D render matrix `(z_render, y_map_lo, y_map_hi)` for `_render_contour_2d_page`:
      - When `has_y_lbls and ny >= 2`, pads half-bands `[0.5, ny + 0.5]` and samples at
        `target_ny = 2 * m_sub * ny + 1 >= 261` (`step = 1 / (2 * m_sub)`), landing strictly on every
        integer row center `1.0 .. ny` with zero peak attenuation across all `ny` (including `ny > 160`).
      - Otherwise upsamples sparse grids to `>= 260` along Y/X while never downsampling `ny > 260` or `nx > 260`.
    """
    ny, nx = z_clipped.shape
    if has_y_lbls and ny >= 2:
        y_map_lo, y_map_hi = 0.5, float(ny) + 0.5
        m_sub = max(1, math.ceil(130.0 / float(max(1, ny))))
        target_ny = 2 * m_sub * ny + 1
        y_knots = np.concatenate(([0.5], np.arange(1, ny + 1, dtype=float), [float(ny) + 0.5]))
        z_knots = np.vstack([z_clipped[0:1, :], z_clipped, z_clipped[-1:, :]])
        y_dense = np.linspace(0.5, float(ny) + 0.5, target_ny)
        z_up_y = np.empty((target_ny, nx), dtype=float)
        for j_col in range(nx):
            z_up_y[:, j_col] = np.interp(y_dense, y_knots, z_knots[:, j_col])
        z_render = _upsample_2d_linear(z_up_y, target_min_ny=target_ny, target_min_nx=max(260, nx))
    else:
        y_map_lo, y_map_hi = float(y1), float(y2)
        z_render = (
            _upsample_2d_linear(z_clipped, target_min_ny=max(260, ny), target_min_nx=max(260, nx))
            if hide_contour_lines
            else z_clipped
        )
    return z_render, y_map_lo, y_map_hi


def _resolve_contour_2d_z_range(
    z_np: np.ndarray,
    contour_panel: cg.PanelSpec,
    contour_layer: cg.LayerSpec,
) -> Tuple[float, float]:
    """
    Canonical SSOT Z-range resolver shared across standalone `_render_contour_2d_page`
    and multi-panel `_render_multi_panel_composite_page`: honors explicit `panel.z_axis.limits`,
    diverging zero-centered symmetry, and positive 96th-percentile DRT ridge outlier capping.
    """
    is_heatmap = contour_layer.mark == "matrix_heatmap"
    mat_s = contour_layer.series[0]
    z_ax = contour_panel.z_axis
    is_center_zero = bool(
        mat_s.meta.get("center_zero")
        or (isinstance(contour_layer.style_overrides, dict) and contour_layer.style_overrides.get("center_zero"))
        or contour_layer.color_scheme == "diverging_blue_white_red"
    )
    if z_ax is not None and z_ax.limits is not None:
        z_lo, z_hi = float(z_ax.limits[0]), float(z_ax.limits[1])
    elif is_heatmap and is_center_zero and float(np.min(z_np)) >= -1.05 and float(np.max(z_np)) <= 1.05:
        z_lo, z_hi = -1.0, 1.0
    elif is_center_zero:
        z_abs = max(abs(float(np.min(z_np))), abs(float(np.max(z_np))))
        z_lo, z_hi = (-z_abs, z_abs) if z_abs > 0.0 else (-1.0, 1.0)
    else:
        z_lo, z_hi = float(np.min(z_np)), float(np.max(z_np))
        if not is_heatmap and z_lo >= 0.0:
            p96 = float(np.percentile(z_np, 96.0))
            if p96 > 0.0 and z_hi > 2.8 * p96:
                raw_cap = 1.25 * p96
                step_z = 50.0 if raw_cap >= 150.0 else (10.0 if raw_cap >= 30.0 else 1.0)
                z_hi = math.ceil(raw_cap / step_z) * step_z
                z_lo = 0.0
    if z_hi <= z_lo:
        z_hi = z_lo + 1.0
    return z_lo, z_hi


def _apply_2d_mplot_colormap_and_zlevels(
    p_c: Any,
    contour_layer: cg.LayerSpec,
    pal_file: Path,
    z_lo: float,
    z_hi: float,
) -> List[float]:
    """Bind continuous 256-entry RIFF `.pal`, `BelowColor`/`AboveColor`, and `[z_lo..z_hi]` `zlevels` onto `p_c`."""
    is_heatmap = contour_layer.mark == "matrix_heatmap"
    z_span = z_hi - z_lo
    n_maj_lvls = 5 if (is_heatmap and abs(z_lo + z_hi) < 1e-6) else 6
    maj_levels = [0.0 if abs(float(v)) < 1e-6 else float(v) for v in np.linspace(z_lo, z_hi, n_maj_lvls)]

    if contour_layer.palette_colors:
        stops = list(contour_layer.palette_colors)
    elif contour_layer.color_scheme and contour_layer.color_scheme in (
        "vik",
        "magma",
        "viridis",
        "diverging_blue_red",
        "diverging_blue_white_red",
        "sequential_blue_red",
    ):
        stops = list(ot.get_scheme_color_stops(contour_layer.color_scheme))
    elif is_heatmap and ("diverging" in str(contour_layer.color_scheme or "") or z_lo < -1e-6):
        stops = list(ot.DIVERGING_BLUE_WHITE_RED_STOPS)
    else:
        stops = list(ot.PSEUDOCOLOR_ZERO_WHITE_STOPS)
    ot.write_continuous_riff_pal(pal_file, stops, n_colors=256)
    p_c.colormap = str(pal_file)
    try:
        tr_cm = p_c.obj.Theme
        if tr_cm.ColorMap is not None:
            if not is_heatmap and contour_layer.hide_contour_lines:
                tr_cm.ColorMap.SetIntValue(0, "MajorLines")
                tr_cm.ColorMap.SetIntValue(0, "MinorLines")
                tr_cm.ColorMap.SetIntValue(1, "ColorFillControl")
            if tr_cm.ColorMap.Details is not None:
                tr_cm.ColorMap.Details.SetIntValue(ot.hex_to_origin_rgb_int(stops[0]), "BelowColor")
                tr_cm.ColorMap.Details.SetIntValue(ot.hex_to_origin_rgb_int(stops[-1]), "AboveColor")
        p_c.obj.Theme = tr_cm
    except Exception:
        pass
    try:
        zd = p_c.zlevels
        zd["minors"] = 16
        lvls_adj = list(maj_levels)
        lvls_adj[0] = 0.0 if abs(z_lo) < 1e-12 else (z_lo - 1e-5 * z_span)
        lvls_adj[-1] = z_hi + 1e-5 * z_span
        zd["levels"] = lvls_adj
        p_c.zlevels = zd
    except Exception:
        pass
    return maj_levels


def _render_contour_2d_page(
    op: Any,
    fig_spec: cg.FigureSpec,
    contour_panel: cg.PanelSpec,
    side_panel: Optional[cg.PanelSpec],
    page_lname: str,
    pal_tmp_dir: Path,
    *,
    layout_plan: Optional[Any] = None,
) -> Any:
    contour_layer = next(ly for ly in contour_panel.layers if ly.mark in ("contour_pseudocolor", "matrix_heatmap"))
    mat_s = contour_layer.series[0]
    if mat_s.matrix_z is None:
        raise ValueError(f"Contour panel '{contour_panel.panel_id}' has no populated `matrix_z` array.")

    z_np = np.asarray(mat_s.matrix_z, dtype=float)
    ny, nx = z_np.shape
    x_arr = (
        np.asarray(mat_s.matrix_x, dtype=float)
        if mat_s.matrix_x is not None
        else np.arange(1, nx + 1, dtype=float)
    )
    if mat_s.matrix_y is not None:
        try:
            y_arr = np.asarray([float(v) for v in mat_s.matrix_y], dtype=float)
        except (TypeError, ValueError):
            y_arr = np.arange(1, ny + 1, dtype=float)
    else:
        y_arr = np.arange(1, ny + 1, dtype=float)

    is_heatmap = contour_layer.mark == "matrix_heatmap"
    x1, x2 = float(x_arr[0]), float(x_arr[-1])
    y1, y2 = float(y_arr[0]), float(y_arr[-1])
    x_desc = x1 > x2
    y_desc = y1 > y2
    xc_lo, xc_hi = min(x1, x2), max(x1, x2)
    yc_lo, yc_hi = min(y1, y2), max(y1, y2)
    if not is_heatmap:
        if contour_panel.x_axis.limits is not None:
            xc_lo = float(min(contour_panel.x_axis.limits))
            xc_hi = float(max(contour_panel.x_axis.limits))
        elif getattr(contour_panel.x_axis, "tick_positions", None):
            xtp_c = [float(v) for v in contour_panel.x_axis.tick_positions if v is not None and math.isfinite(float(v))]
            if xtp_c:
                xc_lo = min(xc_lo, min(xtp_c))
                xc_hi = max(xc_hi, max(xtp_c))
        if contour_panel.y1_axis.limits is not None:
            yc_lo = float(min(contour_panel.y1_axis.limits))
            yc_hi = float(max(contour_panel.y1_axis.limits))
        elif getattr(contour_panel.y1_axis, "tick_positions", None):
            ytp_c = [float(v) for v in contour_panel.y1_axis.tick_positions if v is not None and math.isfinite(float(v))]
            if ytp_c:
                yc_lo = min(yc_lo, min(ytp_c))
                yc_hi = max(yc_hi, max(ytp_c))
    # Preserve natural matrix_x / matrix_y orientation (e.g., descending matrix_y=[3,2,1]) identically for contour & side panel
    xc_start, xc_end = (xc_hi, xc_lo) if x_desc else (xc_lo, xc_hi)
    yc_start, yc_end = (yc_hi, yc_lo) if y_desc else (yc_lo, yc_hi)

    state_labels = (
        mat_s.meta.get("state_labels")
        or mat_s.meta.get("matrix_y_labels")
        or contour_panel.y1_axis.categories
    )
    x_mat_labels = mat_s.meta.get("matrix_x_labels") or contour_panel.x_axis.categories
    has_y_lbls = bool(state_labels and len(state_labels) == ny and np.allclose(y_arr, np.arange(1, ny + 1, dtype=float)))
    has_x_lbls = bool(is_heatmap and x_mat_labels and len(x_mat_labels) == nx)

    z_ax = contour_panel.z_axis
    z_lo, z_hi = _resolve_contour_2d_z_range(z_np, contour_panel, contour_layer)

    mb = op.new_book("m", lname=f"{page_lname}_Matrix")
    ms = mb[0]
    ms.name = ob.sanitize_origin_short_name(mat_s.name, "Field2D")

    if not is_heatmap:
        # Store exact raw unclipped matrix in companion sheet for Source Data inspectability
        ms_raw = mb.add_sheet("RawField")
        ms_raw.from_np(z_np)
        ms_raw.xymap = (x1, x2, y1, y2)
        z_clipped = np.clip(z_np, z_lo, z_hi)
        z_render, y_map_lo, y_map_hi = _prepare_contour_2d_render_matrix(
            z_clipped,
            has_y_lbls=has_y_lbls,
            hide_contour_lines=bool(contour_layer.hide_contour_lines),
            y1=y1,
            y2=y2,
        )
        ms.from_np(z_render)
        ms.xymap = (x1, x2, y_map_lo, y_map_hi)
        if contour_layer.hide_contour_lines:
            tpl_name = "Heat_Map_With_Labels"
            plot_code = 105
        else:
            tpl_name = "CONTOUR"
            plot_code = 226
    else:
        y_map_lo, y_map_hi = y1, y2
        ms_raw = mb.add_sheet("RawMatrix")
        ms_raw.from_np(z_np)
        ms_raw.xymap = (x1, x2, y1, y2)
        ms.from_np(np.round(z_np, 2))
        ms.xymap = (x1, x2, y1, y2)
        tpl_name = "Heat_Map_With_Labels"
        plot_code = 105

    if z_ax and z_ax.label:
        z_raw = z_ax.label
    elif is_heatmap:
        z_raw = "Pearson \\i(r)" if z_lo < 0 else ""
    else:
        z_raw = "Intensity (a.u.)"
    z_rich = _format_origin_guide_text(z_raw).replace("Pearson r", "Pearson \\i(r)") if z_raw else ""
    try:
        ms.obj.MatrixObjects(0).SetLongName(z_rich if z_raw else "\xa0")
    except Exception:
        pass

    gp = oc.safe_new_graph(op, lname=page_lname, template=tpl_name)
    ob.activate_layer(op, gp, 1)
    gl_c = gp[0]
    p_c = gl_c.add_mplot(ms, 0, type=plot_code)
    gl_c.lt_exec("if (exist(3DCOLOR, 16)) { label -r 3DCOLOR; }; layer.speed.mode=0;")
    if (not is_heatmap) and contour_layer.hide_contour_lines and plot_code == 105:
        try:
            tr_sc = p_c.obj.Theme
            if tr_sc is not None:
                tr_sc.SetDoubleValue(0.0, "SeparatorWidth")
                if tr_sc.DataPlot is not None:
                    tr_sc.DataPlot.SetDoubleValue(0.0, "MeshLineWidth")
                if getattr(tr_sc, "Pattern", None) is not None and tr_sc.Pattern.Border is not None:
                    tr_sc.Pattern.Border.SetDoubleValue(0.0, "Width")
                if getattr(tr_sc, "Label", None) is not None:
                    tr_sc.Label.SetIntValue(0, "Enable")
                p_c.obj.Theme = tr_sc
        except Exception:
            pass
        gl_c.lt_exec("range rhm = !1; set rhm -Z 0;")
        try:
            tr_lsp = gl_c.obj.Theme
            if getattr(tr_lsp, "Speed", None) is not None:
                tr_lsp.Speed.SetIntValue(0, "Matrix")
                tr_lsp.Speed.SetIntValue(0, "Worksheet")
                tr_lsp.Speed.SetIntValue(500, "XMax")
                tr_lsp.Speed.SetIntValue(500, "YMax")
                gl_c.obj.Theme = tr_lsp
        except Exception:
            pass

    want_hm_labels = bool(is_heatmap and (contour_layer.show_value_labels or mat_s.show_value_labels))
    if is_heatmap:
        white_int = ot.hex_to_origin_rgb_int("#FFFFFF")
        try:
            tr_hm = p_c.obj.Theme
            if tr_hm is not None:
                tr_hm.SetIntValue(white_int, "SeparatorColor")
                tr_hm.SetDoubleValue(0.8, "SeparatorWidth")
                if tr_hm.DataPlot is not None:
                    tr_hm.DataPlot.SetDoubleValue(0.8, "MeshLineWidth")
                    tr_hm.DataPlot.SetIntValue(white_int, "MeshLineColor")
                if getattr(tr_hm, "Pattern", None) is not None and tr_hm.Pattern.Border is not None:
                    tr_hm.Pattern.Border.SetDoubleValue(0.8, "Width")
                    tr_hm.Pattern.Border.SetIntValue(white_int, "Color")
                if not want_hm_labels and getattr(tr_hm, "Label", None) is not None:
                    tr_hm.Label.SetIntValue(0, "Enable")
                p_c.obj.Theme = tr_hm
        except Exception:
            pass
        if not want_hm_labels:
            gl_c.lt_exec("range rhm = !1; set rhm -Z 0;")

    z_span = z_hi - z_lo
    pal_file = pal_tmp_dir / f"{gp.name}_2d.pal"
    maj_levels = _apply_2d_mplot_colormap_and_zlevels(p_c, contour_layer, pal_file, z_lo, z_hi)

    spec = ob.get_active_spec()
    wb_aux = op.new_book("w", lname=f"{page_lname}_Aux")
    used_sheets: set[str] = set()
    has_long_state_y = bool(state_labels and max((_visible_origin_label_len(str(s)) for s in state_labels), default=0) >= 4)
    ink_int = ot.hex_to_origin_rgb_int("#111111")
    white_txt_int = ot.hex_to_origin_rgb_int("#FFFFFF")
    layout_spec = getattr(fig_spec, "layout", None)
    s_font_2d = max(0.22, float(spec.get("axis_title_pt", 28.0)) / 28.0)
    cbar_tick_fs = round(20.0 * min(1.0, s_font_2d), 2)
    cbar_title_fs = round(25.0 * min(1.0, s_font_2d), 2)
    c_box_in_fixed: Optional[Tuple[float, float, float, float]] = None
    s_box_in_fixed: Optional[Tuple[float, float, float, float]] = None

    if layout_plan is not None:
        page_w = float(layout_plan.page_w_in)
        page_h = float(layout_plan.page_h_in)
        ob.set_graph_page_inches(gp, page_w, page_h)
        ax_pt_lp, tk_pt_lp, _leg_pt_lp, tag_pt_lp = _resolve_layout_font_pts(
            spec, fig_spec.nrows, fig_spec.ncols, layout_plan.placements
        )
        cbar_tick_fs = tk_pt_lp
        cbar_title_fs = ax_pt_lp

        pl_c = layout_plan.placement_by_id(contour_panel.panel_id)
        snapped_2d = _snap_layout_rects_for_origin(layout_plan)
        c_box_in, c_rect_pct = snapped_2d.get(contour_panel.panel_id, (tuple(float(v) for v in pl_c.rect_in), tuple(float(v) for v in pl_c.rect_pct)))
        c_box_in_fixed = c_box_in

        _apply_single_axis_layer_style(
            op,
            gp,
            gl_c,
            1,
            contour_panel,
            rect_in=c_box_in,
            axis_title_pt=ax_pt_lp,
            tick_label_pt=tk_pt_lp,
            x_plan=pl_c.x_plan,
            y1_plan=pl_c.y1_plan,
            yl_align_group=pl_c.yl_align_group,
            use_fixed_layer_scale=True,
            wb=wb_aux,
            used_sheets=used_sheets,
        )
        ob.activate_layer(op, gp, 1)
        gl_c.lt_exec(
            f"layer.unit=2; layer.left={c_box_in[0]}; layer.top={c_box_in[1]}; "
            f"layer.width={c_box_in[2]}; layer.height={c_box_in[3]};"
        )
        if is_heatmap:
            gl_c.set_xlim(x1 - 0.5, x2 + 0.5)
            gl_c.set_ylim(y2 + 0.5, y1 - 0.5)
            gl_c.lt_exec(
                "layer.x.inc=1; layer.x.ticks=0; layer.x2.ticks=0; layer.x.minorTicks=0; layer.x.showMinorTicks=0; layer.x.label.rotate=0; "
                "layer.y.inc=-1; layer.y.ticks=0; layer.y2.ticks=0; layer.y.minorTicks=0; layer.y.showMinorTicks=0;"
            )
        elif has_y_lbls:
            gl_c.set_xlim(xc_end if contour_panel.x_axis.invert else xc_start, xc_start if contour_panel.x_axis.invert else xc_end)
            gl_c.set_ylim(y_map_hi, y_map_lo)
            gl_c.lt_exec("layer.y.inc=-1;")
        else:
            xf_c0, xf_c1 = (xc_end, xc_start) if contour_panel.x_axis.invert else (xc_start, xc_end)
            yf_c0, yf_c1 = (yc_end, yc_start) if contour_panel.y1_axis.invert else (yc_start, yc_end)
            gl_c.set_xlim(xf_c0, xf_c1)
            gl_c.set_ylim(yf_c0, yf_c1)
        gl_c.lt_exec("label -r Legend;")

        rightmost_edge_in = c_box_in[0] + c_box_in[2]
        y_lbl_rect_pct = c_rect_pct
        if side_panel is not None:
            pl_s = layout_plan.placement_by_id(side_panel.panel_id)
            s_box_in, s_rect_pct = snapped_2d.get(side_panel.panel_id, (tuple(float(v) for v in pl_s.rect_in), tuple(float(v) for v in pl_s.rect_pct)))
            s_box_in_fixed = s_box_in
            gl_side = gp.add_layer(0)
            for s_ly in side_panel.layers:
                _plot_layer_into_glayer(op, gp, gl_side, 2, s_ly, side_panel, wb_aux, used_sheets, pal_tmp_dir)
            _apply_single_axis_layer_style(
                op,
                gp,
                gl_side,
                2,
                side_panel,
                rect_in=s_box_in,
                axis_title_pt=ax_pt_lp,
                tick_label_pt=tk_pt_lp,
                x_plan=pl_s.x_plan,
                y1_plan=pl_s.y1_plan,
                yl_align_group=pl_s.yl_align_group,
                use_fixed_layer_scale=True,
                wb=wb_aux,
                used_sheets=used_sheets,
            )
            if has_y_lbls:
                gl_side.set_ylim(y_map_hi, y_map_lo)
                gl_side.lt_exec("layer.y.inc=-1;")
            else:
                yf_s0, yf_s1 = (yc_end, yc_start) if side_panel.y1_axis.invert else (yc_start, yc_end)
                gl_side.set_ylim(yf_s0, yf_s1)
            ob.activate_layer(op, gp, 2)
            gl_side.lt_exec(
                f"layer.unit=2; layer.left={s_box_in[0]}; layer.top={s_box_in[1]}; "
                f"layer.width={s_box_in[2]}; layer.height={s_box_in[3]}; label -r Legend;"
            )
            rightmost_edge_in = max(rightmost_edge_in, s_box_in[0] + s_box_in[2])
            side_on_left = side_panel.col <= contour_panel.col
            y_lbl_rect_pct = s_rect_pct if side_on_left else c_rect_pct

            panel_tags_mode = str(getattr(layout_spec, "panel_tags", "top_left") or "top_left").strip().lower()
            if panel_tags_mode != "none":
                tag_case = str(spec.get("panel_tag_case", "paren_lower"))
                for t_idx, (tpnl, tpl) in enumerate(((contour_panel, pl_c), (side_panel, pl_s))):
                    t_txt = _format_panel_tag_text(tpnl.tag or chr(ord("a") + t_idx), tag_case)
                    if t_txt and tpl.tag_anchor_in is not None:
                        ob.add_page_text_label(
                            op, gp, gl_c, 1, f"Tag2D_{t_idx+1}", t_txt,
                            (float(tpl.tag_anchor_in[0]) / page_w) * 100.0,
                            (float(tpl.tag_anchor_in[1]) / page_h) * 100.0,
                            fontsize=tag_pt_lp, pos_scatter=0, format_math=False,
                        )

        cb_gap = 0.012 * page_w
        cb_w = max(0.09, 0.22 * s_font_2d)
        cb_left = min(page_w - cb_w - max(0.16, 0.36 * s_font_2d), rightmost_edge_in + cb_gap)
        cb_left = max(rightmost_edge_in + 0.008 * page_w, cb_left)
        cb_box_in: Optional[Tuple[float, float, float, float]] = (cb_left, c_box_in[1], cb_w, c_box_in[3])
        spec_x_pct, spec_top_pct, bar_w_pct, spec_h_pct = ot.rect_in_to_page_pct(*cb_box_in, page_w, page_h)
    elif side_panel is None:
        # Exact unified `10.40 x 7.80 in` (`3120 x 2339 px`) 4:3 page canvas:
        # Keep 1:1 `4.80 x 4.80 in` square box for matrix heatmaps or explicit `equal_aspect=True` spatial fields;
        # use clean wider `5.55 x 4.80 in` box when `equal_aspect=False` (e.g., DRT log10(tau) vs Sample 1..N).
        page_w, page_h = float(spec["page_sq_w_in"]), float(spec["page_sq_h_in"])
        sq_h = float(spec["box_sq_side_in"])
        sq_w = sq_h if (is_heatmap or bool(contour_panel.equal_aspect)) else min(float(spec["box_rect_w_in"]) - 0.85, sq_h * 1.18)
        sq_top = float(spec["box_sq_top_in"])
        sq_left = max(
            float(spec["box_rect_left_in"]) * 0.85,
            (float(spec["box_sq_left_in"]) - 0.40) if abs(sq_w - sq_h) < 1e-3 else float(spec["box_rect_left_in"]),
        )
        # Reserve explicit right margin for `SPECTRUM1` + tick labels + 90-deg rotated colorbar title
        has_cb_tit_2d = bool(contour_panel.z_axis is not None and str(contour_panel.z_axis.label or "").strip())
        cb_bar_w_2d = max(0.09, 0.24 * max(0.22, float(spec["axis_title_pt"]) / 28.0))
        cb_right_need_2d = _compute_colorbar_right_margin_in(
            has_title=has_cb_tit_2d,
            tick_pt=float(spec["tick_label_pt"]) * 0.88,
            title_pt=float(spec["axis_title_pt"]) * 0.88,
            max_tick_chars=4,
            bar_w_in=cb_bar_w_2d,
        )
        if sq_left + sq_w + cb_right_need_2d > page_w:
            overflow_2d = (sq_left + sq_w + cb_right_need_2d) - page_w
            shift_left_2d = min(overflow_2d * 0.45, max(0.0, sq_left - max(0.45, float(spec["box_rect_left_in"]) * 0.72)))
            sq_left = round(sq_left - shift_left_2d, 4)
            rem_ov_2d = max(0.0, (sq_left + sq_w + cb_right_need_2d) - page_w)
            if rem_ov_2d > 0.0:
                sq_w = round(max(1.2, sq_w - rem_ov_2d), 4)
                if is_heatmap or bool(contour_panel.equal_aspect):
                    sq_h = min(sq_h, sq_w)
        sq_box_in = (sq_left, sq_top, sq_w, sq_h)
        c_box_in_fixed = sq_box_in
        ob.set_graph_page_inches(gp, page_w, page_h)
        _apply_single_axis_layer_style(
            op,
            gp,
            gl_c,
            1,
            contour_panel,
            rect_in=sq_box_in,
            axis_title_pt=float(spec["axis_title_pt"]),
            tick_label_pt=float(spec["tick_label_pt"]),
            wb=wb_aux,
            used_sheets=used_sheets,
        )
        ob.activate_layer(op, gp, 1)
        gl_c.lt_exec(f"layer.unit=2; layer.left={sq_left}; layer.top={sq_top}; layer.width={sq_w}; layer.height={sq_h};")
        if is_heatmap:
            gl_c.set_xlim(x1 - 0.5, x2 + 0.5)
            gl_c.set_ylim(y2 + 0.5, y1 - 0.5)
            gl_c.lt_exec(
                "layer.x.inc=1; layer.x.ticks=0; layer.x2.ticks=0; layer.x.minorTicks=0; layer.x.showMinorTicks=0; layer.x.label.rotate=0; "
                "layer.y.inc=-1; layer.y.ticks=0; layer.y2.ticks=0; layer.y.minorTicks=0; layer.y.showMinorTicks=0;"
            )
        elif has_y_lbls:
            gl_c.set_xlim(xc_end if contour_panel.x_axis.invert else xc_start, xc_start if contour_panel.x_axis.invert else xc_end)
            gl_c.set_ylim(y_map_hi, y_map_lo)
            gl_c.lt_exec("layer.x.label.rotate=0; layer.y.inc=-1; layer.y.ticks=1;")
        else:
            gl_c.set_xlim(xc_end if contour_panel.x_axis.invert else xc_start, xc_start if contour_panel.x_axis.invert else xc_end)
            gl_c.set_ylim(yc_end if contour_panel.y1_axis.invert else yc_start, yc_start if contour_panel.y1_axis.invert else yc_end)
            gl_c.lt_exec("layer.x.label.rotate=0;")
        gl_c.lt_exec("label -r Legend;")
        c_rect_pct = ot.rect_in_to_page_pct(*sq_box_in, page_w, page_h)
        y_lbl_rect_pct = c_rect_pct
        cb_gap_sq_in = max(0.05, 0.012 * page_w)
        cb_box_in = (sq_left + sq_w + cb_gap_sq_in, sq_top, cb_bar_w_2d, sq_h)
        spec_x_pct, spec_top_pct, bar_w_pct, spec_h_pct = ot.rect_in_to_page_pct(*cb_box_in, page_w, page_h)
    else:
        page_w, page_h = 11.4, 6.9
        ob.set_graph_page_inches(gp, page_w, page_h)
        side_on_left = side_panel.col <= contour_panel.col
        _c_w2d = 40.0
        _s_w2d = 18.5
        if side_on_left:
            _s_left2d = 14.0 if has_long_state_y else 10.5
            s_rect = (_s_left2d, 10.5, _s_w2d, 68.0)
            c_rect = (_s_left2d + _s_w2d + 4.8, 10.5, _c_w2d, 68.0)
            spec_x_pct = c_rect[0] + _c_w2d + 0.7
        else:
            _c_left2d = 15.5 if has_long_state_y else 11.5
            c_rect = (_c_left2d, 10.5, _c_w2d, 68.0)
            s_rect = (_c_left2d + _c_w2d + 3.8, 10.5, _s_w2d, 68.0)
            spec_x_pct = s_rect[0] + _s_w2d + 1.0
        spec_top_pct = 10.5
        spec_h_pct = 68.0
        bar_w_pct = 2.2
        cb_box_in = None

        _apply_single_axis_layer_style(
            op,
            gp,
            gl_c,
            1,
            contour_panel,
            rect_pct=c_rect,
            axis_title_pt=26.0,
            tick_label_pt=21.0,
            hide_y_override=side_on_left,
            wb=wb_aux,
            used_sheets=used_sheets,
        )
        if is_heatmap:
            gl_c.set_xlim(x1 - 0.5, x2 + 0.5)
            gl_c.set_ylim(y2 + 0.5, y1 - 0.5)
            gl_c.lt_exec("layer.x.inc=1; layer.x.label.rotate=0; layer.y.inc=-1;")
        elif has_y_lbls:
            gl_c.set_xlim(xc_end if contour_panel.x_axis.invert else xc_start, xc_start if contour_panel.x_axis.invert else xc_end)
            gl_c.set_ylim(y_map_hi, y_map_lo)
            gl_c.lt_exec("layer.y.inc=-1;")
        else:
            gl_c.set_xlim(xc_end if contour_panel.x_axis.invert else xc_start, xc_start if contour_panel.x_axis.invert else xc_end)
            gl_c.set_ylim(yc_end if contour_panel.y1_axis.invert else yc_start, yc_start if contour_panel.y1_axis.invert else yc_end)
        gl_c.lt_exec("label -r Legend;")

        gl_side = gp.add_layer(0)
        for s_ly in side_panel.layers:
            _plot_layer_into_glayer(op, gp, gl_side, 2, s_ly, side_panel, wb_aux, used_sheets, pal_tmp_dir)
        _apply_single_axis_layer_style(
            op,
            gp,
            gl_side,
            2,
            side_panel,
            rect_pct=s_rect,
            axis_title_pt=26.0,
            tick_label_pt=21.0,
            hide_y_override=(not side_on_left),
            wb=wb_aux,
            used_sheets=used_sheets,
        )
        if has_y_lbls:
            gl_side.set_ylim(y_map_hi, y_map_lo)
            gl_side.lt_exec("layer.y.inc=-1;")
        else:
            yf_s2_0, yf_s2_1 = (yc_end, yc_start) if side_panel.y1_axis.invert else (yc_start, yc_end)
            gl_side.set_ylim(yf_s2_0, yf_s2_1)
        ob.activate_layer(op, gp, 2)
        gl_side.lt_exec("label -r Legend;")

        c_rect_pct = c_rect
        y_lbl_rect_pct = s_rect if side_on_left else c_rect
        left_r, right_r = (s_rect, c_rect) if side_on_left else (c_rect, s_rect)
        panel_tags_mode_fb = str(getattr(layout_spec, "panel_tags", "top_left") or "top_left").strip().lower()
        if panel_tags_mode_fb != "none" and not bool(fig_spec.meta.get("hide_panel_tags", False)):
            ob.add_page_text_label(
                op, gp, gl_c, 1, "TagA", "a", max(2.0, left_r[0] - 4.2), max(2.5, left_r[1] - 4.8), fontsize=23.0, pos_scatter=0, format_math=False
            )
            ob.add_page_text_label(
                op, gp, gl_c, 1, "TagB", "b", max(2.0, right_r[0] - 2.8), max(2.5, right_r[1] - 4.8), fontsize=23.0, pos_scatter=0, format_math=False
            )

    # Bind genuine native Origin categorical Y/X tick labels (`layer.*.label.type=2; dataset$=...`)
    f_id_2d = ob.get_font_id(op)
    bold_2d = int(spec["bold_int"])
    face_dw_2d = int(ob.get_font_face_dword(op, str(spec.get("font_family") or "Times New Roman")))
    wks_st: Optional[Any] = None
    if (has_y_lbls and state_labels) or (has_x_lbls and x_mat_labels):
        st_sh = ob.unique_origin_short_name("StateTicks", used_sheets, default="States")
        wks_st = wb_aux[0] if (len(used_sheets) == 1 and int(wb_aux.obj.Layers.Count) == 1 and int(wb_aux[0].cols) == 0) else wb_aux.add_sheet(st_sh)
        wks_st.name = st_sh
        wks_st.cols = 2

    if has_y_lbls and state_labels and wks_st is not None:
        rich_y_lbls = [_format_origin_cat_tick_text(str(s)) for s in state_labels]
        wks_st.from_list(0, rich_y_lbls, lname="StateY", axis="N")
        rng_st_y = f"[{wb_aux.name}]{wks_st.name}!A"
        yl_fs = 19.5 if ny >= 11 else (20.5 if ny >= 8 else float(cbar_tick_fs if layout_plan is not None else spec["tick_label_pt"]))
        if side_panel is not None and side_panel.col <= contour_panel.col:
            y_lay_2d = 2
            gl_y_2d = gl_side
            ob.activate_layer(op, gp, 1)
            gl_c.lt_exec("layer.y.showLabels=0;")
        else:
            y_lay_2d = 1
            gl_y_2d = gl_c
        ob.register_custom_y_label_layer(gp, y_lay_2d, extra_gap=(3.2 if has_long_state_y else 1.2))
        comp_yl_2d = ob._compute_compensated_layer_pt(op, gp, y_lay_2d, yl_fs)
        f_yl_cl = f"layer.y.label.font={f_id_2d}; " if f_id_2d > 0 else ""
        ob.activate_layer(op, gp, y_lay_2d)
        gl_y_2d.lt_exec(
            f"layer.y.showLabels=1; layer.y.ticks={0 if is_heatmap else 1}; layer.y2.ticks=0; "
            f"layer.y.minorTicks=0; layer.y.showMinorTicks=0; layer.y.inc=-1; "
            f'layer.y.label.type=2; layer.y.label.dataset$="{rng_st_y}"; '
            f"{f_yl_cl}layer.y.label.pt={comp_yl_2d:.4f}; layer.y.label.bold={bold_2d}; layer.y.label.color={ink_int};"
        )

    if has_x_lbls and x_mat_labels and wks_st is not None:
        rich_x_lbls = [_format_origin_cat_tick_text(str(s)) for s in x_mat_labels]
        wks_st.from_list(1, rich_x_lbls, lname="StateX", axis="N")
        rng_st_x = f"[{wb_aux.name}]{wks_st.name}!B"
        rot_deg = 45 if max((_visible_origin_label_len(s) for s in rich_x_lbls), default=0) >= 4 else 0
        xl_fs = 18.0 if nx >= 9 else (19.5 if nx >= 8 else float(cbar_tick_fs if layout_plan is not None else spec["tick_label_pt"]))
        comp_xl_2d = ob._compute_compensated_layer_pt(op, gp, 1, xl_fs)
        f_xl_cl = f"layer.x.label.font={f_id_2d}; " if f_id_2d > 0 else ""
        ob.activate_layer(op, gp, 1)
        gl_c.lt_exec(
            f"layer.x.showLabels=1; layer.x.ticks=0; layer.x2.ticks=0; "
            f"layer.x.minorTicks=0; layer.x.showMinorTicks=0; layer.x.inc=1; "
            f'layer.x.label.type=2; layer.x.label.dataset$="{rng_st_x}"; '
            f"{f_xl_cl}layer.x.label.pt={comp_xl_2d:.4f}; layer.x.label.bold={bold_2d}; "
            f"layer.x.label.color={ink_int}; layer.x.label.rotate={rot_deg};"
        )
        ob.register_categorical_x_layer(gp, 1, tilted=(rot_deg > 0))

    # Bind custom quantitative tick positions/labels on non-heatmap 2D contour axes
    c2d_tk_pt_base = float(cbar_tick_fs if layout_plan is not None else spec["tick_label_pt"])
    if (
        not is_heatmap
        and not has_x_lbls
        and contour_panel.x_axis.scale != "log10"
        and getattr(contour_panel.x_axis, "tick_positions", None)
    ):
        comp_xtk_2d = c2d_tk_pt_base if (layout_plan is not None) else ob._compute_compensated_layer_pt(op, gp, 1, c2d_tk_pt_base)
        x_tp_rot_2d = (contour_panel.x_axis.tick_policy or {}).get("rotation") if isinstance(contour_panel.x_axis.tick_policy, dict) else None
        wb_aux, used_sheets = _apply_custom_quantitative_ticks(
            op,
            gp,
            gl_c,
            1,
            axis="x",
            tick_positions=contour_panel.x_axis.tick_positions,
            tick_labels=contour_panel.x_axis.tick_labels,
            wb=wb_aux,
            used_sheets=used_sheets,
            comp_tick_pt=comp_xtk_2d,
            font_id=f_id_2d,
            bold_i=bold_2d,
            ink_int=ink_int,
            show_labels=True,
            show_ticks=(getattr(contour_panel.x_axis, "show_ticks", None) is not False),
            rotation_deg=(float(x_tp_rot_2d) if x_tp_rot_2d is not None else None),
        )
    if (
        not is_heatmap
        and not has_y_lbls
        and contour_panel.y1_axis.scale != "log10"
        and getattr(contour_panel.y1_axis, "tick_positions", None)
    ):
        y_lay_q2d = 2 if (side_panel is not None and side_panel.col <= contour_panel.col) else 1
        gl_y_q2d = gl_side if y_lay_q2d == 2 else gl_c
        comp_ytk_2d = c2d_tk_pt_base if (layout_plan is not None) else ob._compute_compensated_layer_pt(op, gp, y_lay_q2d, c2d_tk_pt_base)
        y_tp_rot_2d = (contour_panel.y1_axis.tick_policy or {}).get("rotation") if isinstance(contour_panel.y1_axis.tick_policy, dict) else None
        wb_aux, used_sheets = _apply_custom_quantitative_ticks(
            op,
            gp,
            gl_y_q2d,
            y_lay_q2d,
            axis="y",
            tick_positions=contour_panel.y1_axis.tick_positions,
            tick_labels=contour_panel.y1_axis.tick_labels,
            wb=wb_aux,
            used_sheets=used_sheets,
            comp_tick_pt=comp_ytk_2d,
            font_id=f_id_2d,
            bold_i=bold_2d,
            ink_int=ink_int,
            show_labels=True,
            show_ticks=(getattr(contour_panel.y1_axis, "show_ticks", None) is not False),
            rotation_deg=(float(y_tp_rot_2d) if y_tp_rot_2d is not None else None),
        )

    # Native `Heat_Map_With_Labels` (`type=105`) cell labels via two-pass `oc.apply_dataplot_label_twopass` (`Color=-9` auto-contrast!)
    if want_hm_labels:
        req_hm_fs = mat_s.label_fontsize_pt or contour_layer.label_fontsize_pt
        if req_hm_fs is not None:
            cell_fs = float(req_hm_fs)
        elif max(nx, ny) >= 9:
            cell_fs = 12.5
        elif max(nx, ny) >= 7:
            cell_fs = 15.0
        elif max(nx, ny) >= 5 and is_heatmap:
            cell_fs = round(max(11.5, min(15.2, 16.2 * min(1.0, s_font_2d))), 2)
        else:
            base_hm_target = max(16.0, min(20.5, float(contour_layer.value_label_size_pt or 19.5) * min(1.0, s_font_2d)))
            cell_fs = min(base_hm_target, float(spec["callout_pt"])) if page_w < 5.5 else base_hm_target
        comp_cell_fs = ob._compute_compensated_layer_pt(op, gp, 1, cell_fs)
        v_fmt = mat_s.label_format or contour_layer.label_format or mat_s.value_format or "{:.2f}"
        raw_hm_col = mat_s.label_color or contour_layer.label_color or "auto_contrast"
        if raw_hm_col == "auto_contrast":
            hm_col_int = -9
        elif raw_hm_col == "series":
            hm_col_int = ot.hex_to_origin_rgb_int(mat_s.color or "#3E86DE")
        else:
            hm_col_int = ot.hex_to_origin_rgb_int(raw_hm_col)
        ob.activate_layer(op, gp, 1)
        oc.apply_dataplot_label_twopass(
            p_c,
            form=1,
            format_string=_python_fmt_to_origin_fmt(v_fmt),
            font_face_dword=face_dw_2d,
            size_pt=float(comp_cell_fs),
            bold=bold_2d,
            color_int=hm_col_int,
            op=op,
            graph_name=gp.name,
            layer_idx_0based=0,
            plot_idx_0based=0,
        )

    # Re-apply exact `zlevels` + `colormap` AFTER `gl_c.rescale()` inside `_apply_single_axis_layer_style`
    # so `gl_c.rescale()` never resets `SPECTRUM1` levels back to raw `[matrix_min .. matrix_max]`.
    ob.activate_layer(op, gp, 1)
    try:
        zd2 = p_c.zlevels
        zd2["minors"] = 16
        lvls_adj2 = list(maj_levels)
        if not is_heatmap:
            lvls_adj2[0] = 0.0 if abs(z_lo) < 1e-12 else (z_lo - 1e-5 * z_span)
            lvls_adj2[-1] = z_hi + 1e-5 * z_span
        zd2["levels"] = lvls_adj2
        p_c.zlevels = zd2
        p_c.colormap = str(pal_file)
    except Exception:
        pass

    # Style genuine native `SPECTRUM1` (`ColorScale`) on Layer 1 (`Units=6` % of Linked Layer, tight `+1.2%` gap)
    cb_bt = float(spec["inset_box_lw_pt"])
    c_w_pct_use = max(float(c_rect_pct[2]), 1e-6)
    c_h_pct_use = max(float(c_rect_pct[3]), 1e-6)
    min_tight_left_pct = 100.0 + (1.2 / c_w_pct_use) * 100.0
    cs_left_pct = max(min_tight_left_pct, ((float(spec_x_pct) - float(c_rect_pct[0])) / c_w_pct_use) * 100.0)
    cs_top_pct = ((float(spec_top_pct) - float(c_rect_pct[1])) / c_h_pct_use) * 100.0
    cs_h_pct = (float(spec_h_pct) / c_h_pct_use) * 100.0
    if abs(z_span) >= 10.0 and all(abs(lv - round(lv)) < 1e-4 for lv in maj_levels):
        cs_dec = 0
    elif all(abs(lv * 10.0 - round(lv * 10.0)) < 1e-3 for lv in maj_levels):
        cs_dec = 1
    else:
        cs_dec = 2
    comp_cb_tk = ob._compute_compensated_layer_pt(op, gp, 1, cbar_tick_fs)
    comp_cb_tit = ob._compute_compensated_layer_pt(op, gp, 1, cbar_title_fs)
    cs_thick_pct = max(42.0, min(115.0, 92.0 * (float(cbar_tick_fs) / max(comp_cb_tk, 1.0))))
    cbar_has_sup = "\\+(" in (z_rich or "")
    cbar_native_title = "" if (cbar_has_sup and z_rich) else (ob.prepare_plot_label_rich_text(z_rich, format_math=True) if z_rich else "")
    oc.style_native_colorscale(
        op,
        gp.name,
        0,
        left_pct_of_layer=cs_left_pct,
        top_pct_of_layer=cs_top_pct,
        height_pct_of_layer=cs_h_pct,
        bar_thickness_pct=cs_thick_pct,
        tick_pt=comp_cb_tk,
        title_pt=comp_cb_tit,
        face_dword=face_dw_2d,
        font_id=f_id_2d,
        bold_int=bold_2d,
        ink_int=ink_int,
        border_width=cb_bt,
        title_rich=cbar_native_title,
        dec_places=cs_dec,
        gl_fallback=gl_c,
    )
    if cbar_has_sup and z_rich:
        max_cb_chars = max((len(f"{lv:.{cs_dec}f}") for lv in maj_levels), default=3)
        eff_spec_x_pct = float(c_rect_pct[0]) + (cs_left_pct / 100.0) * c_w_pct_use
        cb_tit_x_pct = ls.compute_colorbar_title_x_pct(
            eff_spec_x_pct,
            float(bar_w_pct),
            max_cb_chars=max_cb_chars,
            cbar_tick_fs=float(cbar_tick_fs),
            cbar_title_fs=float(cbar_title_fs),
            page_w_in=float(page_w),
            upi=float(ob._origin_units_per_inch(spec)),
            n_lines=max(1, str(z_rich).count("\n") + 1),
        )
        cb_tit_y_pct = float(spec_top_pct) + 0.50 * float(spec_h_pct)
        ob.add_page_text_label(
            op,
            gp,
            gl_c,
            1,
            "CBarTitle",
            ob.prepare_plot_label_rich_text(z_rich, format_math=True),
            cb_tit_x_pct,
            cb_tit_y_pct,
            fontsize=cbar_title_fs,
            color_int=ink_int,
            rotate=90,
            pos_scatter=0,
            format_math=False,
        )

    # Render any non-contour overlay layers on `contour_panel` (e.g. `vector_quiver` velocity arrows or streamlines)
    ov_layers_2d = [ly for ly in contour_panel.layers if ly.mark not in ("contour_pseudocolor", "matrix_heatmap")]
    if ov_layers_2d:
        for ov_ly in ov_layers_2d:
            _plot_layer_into_glayer(op, gp, gl_c, 1, ov_ly, contour_panel, wb_aux, used_sheets, pal_tmp_dir)
        ob.activate_layer(op, gp, 1)
        if c_box_in_fixed is not None:
            gl_c.lt_exec(
                f"layer.unit=2; layer.left={c_box_in_fixed[0]}; layer.top={c_box_in_fixed[1]}; "
                f"layer.width={c_box_in_fixed[2]}; layer.height={c_box_in_fixed[3]};"
            )
        if is_heatmap:
            gl_c.set_xlim(x1 - 0.5, x2 + 0.5)
            gl_c.set_ylim(y2 + 0.5, y1 - 0.5)
        elif has_y_lbls:
            gl_c.set_xlim(xc_end if contour_panel.x_axis.invert else xc_start, xc_start if contour_panel.x_axis.invert else xc_end)
            gl_c.set_ylim(y_map_hi, y_map_lo)
            gl_c.lt_exec("layer.y.inc=-1;")
        else:
            xf_c0, xf_c1 = (xc_end, xc_start) if contour_panel.x_axis.invert else (xc_start, xc_end)
            yf_c0, yf_c1 = (yc_end, yc_start) if contour_panel.y1_axis.invert else (yc_start, yc_end)
            gl_c.set_xlim(xf_c0, xf_c1)
            gl_c.set_ylim(yf_c0, yf_c1)
            gl_c.lt_exec(f"layer.x.from={xf_c0}; layer.x.to={xf_c1}; layer.y.from={yf_c0}; layer.y.to={yf_c1};")
        gl_c.lt_exec("label -r Legend;")

    if contour_panel.guides:
        _render_guides_into_glayer(
            op,
            gp,
            gl_c,
            1,
            contour_panel.guides,
            wb_aux,
            used_sheets,
            (xc_lo, xc_hi),
            (yc_lo, yc_hi),
            invert_x=contour_panel.x_axis.invert,
        )

    _rebind_custom_quantitative_ticks(op, gp, gl_c, 1)
    if side_panel is not None:
        _rebind_custom_quantitative_ticks(op, gp, gl_side, 2)

    _c2d_panel_layers: Dict[str, Dict[str, Any]] = {
        contour_panel.panel_id: {
            "primary": 1,
            "y2": None,
            "geometry_target_in": (list(c_box_in_fixed) if (layout_plan is not None and c_box_in_fixed is not None) else None),
        }
    }
    _c2d_x_inv = False if is_heatmap else (bool(contour_panel.x_axis.invert) ^ bool(x_desc))
    _c2d_y_inv = True if (is_heatmap or has_y_lbls) else (bool(contour_panel.y1_axis.invert) ^ bool(y_desc))
    _c2d_targets: List[Dict[str, Any]] = [
        _norm_axis_target(
            1,
            "x",
            invert=_c2d_x_inv,
            scale=("log10" if contour_panel.x_axis.scale == "log10" else "linear"),
            limits=None,
        ),
        _norm_axis_target(
            1,
            "y",
            invert=_c2d_y_inv,
            scale=("log10" if contour_panel.y1_axis.scale == "log10" else "linear"),
            limits=None,
        ),
    ]
    if side_panel is not None:
        _c2d_panel_layers[side_panel.panel_id] = {
            "primary": 2,
            "y2": None,
            "geometry_target_in": (list(s_box_in_fixed) if (layout_plan is not None and s_box_in_fixed is not None) else None),
        }
        _c2d_targets.extend(
            [
                _norm_axis_target(
                    2,
                    "x",
                    invert=bool(side_panel.x_axis.invert),
                    scale=("log10" if side_panel.x_axis.scale == "log10" else "linear"),
                    limits=side_panel.x_axis.limits,
                ),
                _norm_axis_target(
                    2,
                    "y",
                    invert=(True if has_y_lbls else (bool(side_panel.y1_axis.invert) ^ bool(y_desc))),
                    scale=("log10" if side_panel.y1_axis.scale == "log10" else "linear"),
                    limits=None,
                ),
            ]
        )
    _record_graph_render_meta(gp.name, _c2d_panel_layers, _c2d_targets)
    return gp


def _render_ternary_page(
    op: Any,
    panel: cg.PanelSpec,
    page_lname: str,
    pal_tmp_dir: Path,
) -> Any:
    _ = pal_tmp_dir
    spec = ob.get_active_spec()
    pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
    gp = oc.safe_new_graph(op, lname=page_lname, template="Ternary")
    ob.set_graph_page_inches(gp, pw, ph)
    gl = gp[0]
    ob.activate_layer(op, gp, 1)

    scale_min = min(pw / 10.4, ph / 7.8)
    side_in = round(4.75 * scale_min, 4)
    left_in = round(0.5 * (pw - side_in) - 0.85 * (pw / 10.4), 4)
    top_in = round(0.92 * (ph / 7.8), 4)
    gl.lt_exec(f"layer.unit=2; layer.left={left_in}; layer.top={top_in}; layer.width={side_in}; layer.height={side_in};")

    wb = op.new_book("w", lname=f"{page_lname}_Ternary")
    used_sheets: set[str] = set()
    all_series_pairs: List[Tuple[str, cg.SeriesSpec]] = [
        (ly.mark, s) for ly in panel.layers for s in ly.series
    ]
    all_series: List[cg.SeriesSpec] = [s for _, s in all_series_pairs]
    fb_cols = ot.resolve_series_colors(
        max(1, len(all_series)),
        scheme=(panel.layers[0].color_scheme if panel.layers else "okabe_ito"),
    )
    comp_labels = ["Component A (%)", "Component B (%)", "Component C (%)"]
    if all_series and all_series[0].meta.get("component_labels"):
        cl_raw = list(all_series[0].meta["component_labels"])
        if len(cl_raw) >= 3:
            comp_labels = [str(cl_raw[0]), str(cl_raw[1]), str(cl_raw[2])]
    elif panel.meta.get("component_labels") and len(panel.meta["component_labels"]) >= 3:
        cl_raw = list(panel.meta["component_labels"])
        comp_labels = [str(cl_raw[0]), str(cl_raw[1]), str(cl_raw[2])]
    def _format_ternary_chem_label(lbl: str) -> str:
        # Format multi-atom chemical formulas (`Li2O`, `La2O3`, `ZrO2`, `CO2`, `H2O`) without subscripting sample IDs (`S1`, `P2`)
        return re.sub(
            r"\b(?=[A-Za-z0-9]*[A-Z][a-z]?[A-Za-z0-9]*[A-Z])([A-Za-z0-9]+)\b",
            lambda m: re.sub(r"([A-Z][a-z]?)(\d+)", r"\1\\-(\2)", m.group(1)),
            lbl,
        )

    comp_labels_rich = [_format_ternary_chem_label(lbl) for lbl in comp_labels]

    plotted_info: List[Tuple[int, Any, cg.SeriesSpec, str, str]] = []
    for s_idx, (ly_mark_t, s) in enumerate(all_series_pairs):
        a_vals = [float(v) for v in (s.x or [])]
        b_vals = [float(v) for v in (s.y or [])]
        c_raw = s.meta.get("ternary_c") or s.meta.get("c") or s.meta.get("z")
        if c_raw is not None and len(c_raw) == len(a_vals):
            c_vals = [float(v) for v in c_raw]
        else:
            tot_sc = 100.0 if max(a_vals + b_vals, default=1.0) > 1.5 else 1.0
            c_vals = [max(0.0, tot_sc - av - bv) for av, bv in zip(a_vals, b_vals)]
        if not a_vals or len(a_vals) != len(b_vals):
            continue

        sh_nm = ob.unique_origin_short_name(f"Tern_{s_idx+1}", used_sheets, default="Tern")
        wks = wb[0] if len(used_sheets) == 1 else wb.add_sheet(sh_nm)
        if len(used_sheets) == 1:
            wks.name = sh_nm
        wks.cols = 3
        wks.from_list(0, a_vals, lname=comp_labels[0], axis="X")
        wks.from_list(1, b_vals, lname=comp_labels[1], axis="Y")
        wks.from_list(2, c_vals, lname=comp_labels[2], axis="Z")
        wks.cols_axis("XYZ")

        ob.activate_layer(op, gp, 1)
        p_t = gl.add_plot(wks, coly=1, colx=0, colz=2, type=245)
        p_idx_1 = len(gl.plot_list())
        c_hex = ot.normalize_hex(s.color or fb_cols[s_idx % len(fb_cols)])
        plotted_info.append((p_idx_1, p_t, s, c_hex, ly_mark_t))

    ob.activate_layer(op, gp, 1)
    try:
        gl.group(False)
    except Exception:
        pass

    leg_entries: List[Tuple[Any, ...]] = []
    for p_idx_1, _p_t, s, c_hex, ly_mark_t in plotted_info:
        c_lt = ot.hex_to_origin_rgb_int(c_hex)
        ls_raw = str(s.line_style or "none").strip().lower()
        if ly_mark_t == "ternary_scatter":
            has_ln = bool(s.meta.get("connect_line")) and ls_raw not in ("none", "", "false")
        else:
            has_ln = ls_raw not in ("none", "", "false")
        d_c = _line_style_code(ls_raw)
        raw_lw = float(s.line_width_pt or spec["curve_lw_pt"])
        cw_u = int(spec["curve_w_units"]) if abs(raw_lw - 2.8) < 0.4 else max(300, int(round(raw_lw * 500.0)))
        ms_raw = str(s.marker_style or ("circle" if not has_ln else "none")).strip().lower()
        m_sh, m_in = _marker_cmd_and_interior(ms_raw)
        if not has_ln and m_sh is None:
            m_sh, m_in = 2, 1
        ln_cmd = f"set rt -l 1; set rt -d {d_c}; set rt -w {cw_u};" if has_ln else "set rt -l 0;"
        if m_sh is not None:
            def_mk_sz = max(11.0, float(spec["marker_size_pt"]) * 1.25) if not has_ln else float(spec["marker_size_pt"])
            mk_sz = float(s.marker_size_pt or def_mk_sz)
            kf_code = 1 if int(m_in) == 2 else 0
            sym_cmd = f"set rt -k {int(m_sh)}; set rt -kf {kf_code}; set rt -z {mk_sz};"
        else:
            sym_cmd = "set rt -z 0;"
        gl.lt_exec(f"range rt = !{p_idx_1}; set rt -c {c_lt}; set rt -cl {c_lt}; {ln_cmd} {sym_cmd}")

        if not s.meta.get("skip_legend"):
            if has_ln and m_sh is not None:
                sw_k = "open_circle" if m_in == 2 else "line_sphere"
            elif has_ln:
                sw_k = "line_dashed" if d_c == 1 else "line"
            else:
                sw_k = "scatter_open" if m_in == 2 else "scatter"
            leg_entries.append((p_idx_1, s.name, c_hex, sw_k))

    ob.set_graph_page_inches(gp, pw, ph)
    ob.activate_layer(op, gp, 1)
    gl.lt_exec(f"layer.unit=2; layer.left={left_in}; layer.top={top_in}; layer.width={side_in}; layer.height={side_in};")

    bt = float(spec["box_lw_pt"])
    ink_int = ot.hex_to_origin_rgb_int("#111111")
    f_id = ob.get_font_id(op)
    bold_i = int(spec["bold_int"])
    tk_base = min(float(spec["tick_label_pt"]), 21.0 * (ph / 7.8))
    comp_tk = ot.compensate_origin_layer_pt(tk_base, side_in, side_in, pw, ph)
    # Scientific consistency: ternary data is compiled as `0..100` percentages carrying `(%)`
    # component labels, so force Origin's ternary axes onto a matching `0..100` scale. This
    # guarantees the tick numbers (20/40/.../100) never contradict the `(%)` axis titles.
    # Fall back to a normalized `0..1` scale only when the data is genuinely fractional.
    pct_scale = any("%" in str(lbl) for lbl in comp_labels)
    if not pct_scale:
        for _pi, _pt, _s, _ch, _lm in plotted_info:
            _vals = [float(v) for v in (_s.x or [])] + [float(v) for v in (_s.y or [])]
            if _vals and max(_vals) > 1.5:
                pct_scale = True
                break
    # Origin's Ternary template normalizes `(A, B, C)` internally onto `[0, 1]` (`inc=0.2`).
    # When `pct_scale` is active (`(%)` labels or `0..100` data), set `label.divideBy=0.01` on all
    # ternary sub-axes so `0.2, 0.4, 0.6, 0.8` display natively as `20, 40, 60, 80`!
    tern_inc = 0.2
    tern_div = 0.01 if pct_scale else 1.0
    gl.lt_exec("layer.x.from=0; layer.x.to=1; layer.y.from=0; layer.y.to=1; layer.z.from=0; layer.z.to=1;")

    sub_ax_cmds: List[str] = ["layer.x.grid.show=0; layer.y.grid.show=0; layer.z.grid.show=0;"]
    for sax in ("x", "x2", "y", "y2", "z", "z2"):
        sub_ax_cmds.append(
            f"layer.{sax}.thickness={bt}; layer.{sax}.color={ink_int}; "
            f"layer.{sax}.ticks=1; layer.{sax}.showMinorTicks=0; "
            f"layer.{sax}.label.divideBy={tern_div:g}; "
            f"layer.{sax}.label.pt={comp_tk}; layer.{sax}.label.bold={bold_i}; layer.{sax}.label.color={ink_int};"
        )
        if f_id > 0:
            sub_ax_cmds.append(f"layer.{sax}.label.font={f_id};")
    sub_ax_cmds.append(
        f"layer.x.inc={tern_inc:g}; layer.y.inc={tern_inc:g}; layer.z.inc={tern_inc:g}; "
        f"layer.x.firstTick={tern_inc:g}; layer.y.firstTick={tern_inc:g}; layer.z.firstTick={tern_inc:g};"
    )
    sub_ax_cmds.append(
        "if (exist(YL, 16)) { label -r YL; }; if (exist(ZB, 16)) { label -r ZB; }; "
        "if (exist(XT, 16)) { label -r XT; }; Legend.show=0;"
    )
    gl.lt_exec(" ".join(sub_ax_cmds))
    for go in list(gl.obj.GraphObjects):
        if getattr(go, "Name", "") in ("BBUTN1", "YL", "ZB", "XT"):
            try:
                go.Destroy()
            except Exception:
                pass
    for side_t in ("x", "y2", "z"):
        oc.hide_axis_end_tick_labels(op, gp.name, 0, axis=side_t, hide_begin=True, hide_end=True)

    try:
        u_t = int(round(float(op.po.LT_evaluate("layer.unit"))))
        ll_v = float(op.po.LT_evaluate("layer.left"))
        lt_v = float(op.po.LT_evaluate("layer.top"))
        lw_v = float(op.po.LT_evaluate("layer.width"))
        lh_v = float(op.po.LT_evaluate("layer.height"))
        if u_t == 2:
            ll_in, lt_in, lw_in, lh_in = ll_v, lt_v, lw_v, lh_v
        else:
            ll_in, lt_in, lw_in, lh_in = pw * ll_v / 100.0, ph * lt_v / 100.0, pw * lw_v / 100.0, ph * lh_v / 100.0
    except Exception:
        ll_in, lt_in, lw_in, lh_in = left_in, top_in, side_in, side_in

    tri_bot_in = lt_in + lh_in
    tri_top_in = tri_bot_in - 0.866025 * lw_in
    tri_mid_y_in = 0.50 * (tri_top_in + tri_bot_in)

    ax_fs = min(float(spec["axis_title_pt"]) * 1.18, 26.0 * (ph / 7.8))
    d_edge = 0.90 * (ph / 7.8)
    d_bot = 0.88 * (ph / 7.8)
    # Native TERNARY (`XYZ`) axes: Bottom (`XB` = X = comp_labels[0]), Right (`YR` = Y = comp_labels[1]), Left (`ZF` = Z = comp_labels[2])
    lx_in = ll_in + 0.25 * lw_in - 0.866025 * d_edge
    ly_in = tri_mid_y_in - 0.500000 * d_edge
    rx_in = ll_in + 0.75 * lw_in + 0.866025 * d_edge
    ry_in = tri_mid_y_in - 0.500000 * d_edge
    bx_in = ll_in + 0.50 * lw_in
    by_in = min(ph - 0.36 * (ph / 7.8), tri_bot_in + d_bot)

    ob.style_origin_native_axis_title(
        gl, "XB", comp_labels_rich[0], fontsize=ax_fs, color_int=ink_int, rotate=0,
        pos_page_pct=((bx_in / pw) * 100.0, (by_in / ph) * 100.0), op=op, gp=gp, layer_num_1based=1,
    )
    ob.style_origin_native_axis_title(
        gl, "YR", comp_labels_rich[1], fontsize=ax_fs, color_int=ink_int, rotate=300,
        pos_page_pct=((rx_in / pw) * 100.0, (ry_in / ph) * 100.0), op=op, gp=gp, layer_num_1based=1,
    )
    ob.style_origin_native_axis_title(
        gl, "ZF", comp_labels_rich[2], fontsize=ax_fs, color_int=ink_int, rotate=60,
        pos_page_pct=((lx_in / pw) * 100.0, (ly_in / ph) * 100.0), op=op, gp=gp, layer_num_1based=1,
    )

    if panel.legend_style != "none" and leg_entries:
        ob.configure_custom_legend(
            gl,
            leg_entries,
            fontsize=min(float(spec["legend_pt"]) * 1.05, 20.0 * (ph / 7.8)),
            horizontal=False,
            pos_mode="page_upper_right",
            layer_rect_pct=(68.5, 6.0, 30.0, 24.0),
            op=op,
            gp=gp,
            layer_num_1based=1,
        )
    _record_graph_render_meta(
        gp.name,
        {panel.panel_id: {"primary": 1, "y2": None, "geometry_target_in": None}},
        [
            _norm_axis_target(1, "x", scale="linear", limits=(0.0, 1.0)),
            _norm_axis_target(1, "y", scale="linear", limits=(0.0, 1.0)),
        ],
    )
    return gp


def _compute_polygon_vertical_band(
    poly_x: Sequence[float],
    poly_y: Sequence[float],
    n_grid: int = 160,
) -> Tuple[List[float], List[float], List[float]]:
    px = [float(v) for v in poly_x]
    py = [float(v) for v in poly_y]
    if len(px) < 3:
        return [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]
    if abs(px[0] - px[-1]) > 1e-9 or abs(py[0] - py[-1]) > 1e-9:
        px.append(px[0])
        py.append(py[0])
    xmin, xmax = min(px), max(px)
    if xmax - xmin <= 1e-9:
        return [xmin, xmax], [min(py), min(py)], [max(py), max(py)]
    xg = np.linspace(xmin + 1e-6, xmax - 1e-6, n_grid)
    y_up: List[float] = []
    y_lo: List[float] = []
    n_seg = len(px) - 1
    for xv in xg:
        hits: List[float] = []
        for i in range(n_seg):
            x0, y0, x1, y1 = px[i], py[i], px[i + 1], py[i + 1]
            if (x0 <= xv <= x1) or (x1 <= xv <= x0):
                if abs(x1 - x0) < 1e-12:
                    hits.extend([y0, y1])
                else:
                    t = (xv - x0) / (x1 - x0)
                    hits.append(y0 + t * (y1 - y0))
        if hits:
            y_lo.append(float(min(hits)))
            y_up.append(float(max(hits)))
        else:
            y_lo.append(0.0)
            y_up.append(0.0)
    return xg.tolist(), y_up, y_lo


def _render_polar_radar_page(
    op: Any,
    panel: cg.PanelSpec,
    page_lname: str,
    pal_tmp_dir: Path,
) -> Any:
    _ = pal_tmp_dir
    spec = ob.get_active_spec()
    pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
    coord_mode = str(getattr(panel, "coord", "polar") or "polar").strip().lower()
    if coord_mode not in ("polar", "radar"):
        has_cats = bool(panel.x_axis.categories or any(ly.categories for ly in panel.layers))
        coord_mode = "radar" if has_cats else "polar"

    all_series: List[cg.SeriesSpec] = [s for ly in panel.layers for s in ly.series]
    fb_cols = ot.resolve_series_colors(
        max(1, len(all_series)),
        scheme=(panel.layers[0].color_scheme if panel.layers else "okabe_ito"),
    )
    ink_int = ot.hex_to_origin_rgb_int("#111111")
    bt = float(spec["box_lw_pt"])
    bold_i = int(spec["bold_int"])
    f_id = ob.get_font_id(op)

    if coord_mode == "polar":
        gp = oc.safe_new_graph(op, lname=page_lname, template="Polar")
        ob.set_graph_page_inches(gp, pw, ph)
        gl = gp[0]
        ob.activate_layer(op, gp, 1)
        for go in list(gl.obj.GraphObjects):
            gnm = getattr(go, "Name", "")
            if gnm in ("BBUTN1", "XB", "XT", "YR", "label") or "BUTN" in gnm.upper():
                try:
                    go.Destroy()
                except Exception:
                    pass

        wb = op.new_book("w", lname=f"{page_lname}_Polar")
        used_sheets: set[str] = set()
        plotted_pol: List[Tuple[int, Any, cg.SeriesSpec, str]] = []
        all_r_vals: List[float] = []

        for s_idx, s in enumerate(all_series):
            th_vals = [float(v) for v in (s.x or s.meta.get("theta") or [])]
            r_vals = [float(v) for v in (s.y or s.meta.get("r") or [])]
            if not th_vals or len(th_vals) != len(r_vals):
                continue
            all_r_vals.extend(r_vals)
            sh_nm = ob.unique_origin_short_name(f"Pol_{s_idx+1}", used_sheets, default="Pol")
            wks = wb[0] if len(used_sheets) == 1 else wb.add_sheet(sh_nm)
            if len(used_sheets) == 1:
                wks.name = sh_nm
            wks.cols = 2
            wks.from_list(0, th_vals, lname="Theta_deg", axis="X")
            wks.from_list(1, r_vals, lname=s.name, axis="Y")
            wks.cols_axis("XY")

            ob.activate_layer(op, gp, 1)
            p_p = gl.add_plot(wks, coly=1, colx=0, type=192)
            p_idx_1 = len(gl.plot_list())
            c_hex = ot.normalize_hex(s.color or fb_cols[s_idx % len(fb_cols)])
            plotted_pol.append((p_idx_1, p_p, s, c_hex))

        ob.activate_layer(op, gp, 1)
        try:
            gl.group(False)
        except Exception:
            pass

        leg_entries: List[Tuple[Any, ...]] = []
        for p_idx_1, _p_p, s, c_hex in plotted_pol:
            c_lt = ot.hex_to_origin_rgb_int(c_hex)
            ls_raw = str(s.line_style or "solid").strip().lower()
            has_ln = ls_raw not in ("none", "", "false")
            d_c = _line_style_code(ls_raw)
            raw_lw = float(s.line_width_pt or spec["curve_lw_pt"])
            cw_u = int(spec["curve_w_units"]) if abs(raw_lw - 2.8) < 0.4 else max(300, int(round(raw_lw * 500.0)))
            m_sh, m_in = _marker_cmd_and_interior(s.marker_style)
            if not has_ln and m_sh is None:
                m_sh, m_in = 2, 1
            ln_cmd = f"set rp -l 1; set rp -d {d_c}; set rp -w {cw_u};" if has_ln else "set rp -l 0;"
            if m_sh is not None:
                mk_sz = float(s.marker_size_pt or spec["marker_size_pt"])
                kf_code = 1 if int(m_in) == 2 else 0
                sym_cmd = f"set rp -k {int(m_sh)}; set rp -kf {kf_code}; set rp -z {mk_sz};"
            else:
                sym_cmd = "set rp -z 0;"
            gl.lt_exec(f"range rp = !{p_idx_1}; set rp -c {c_lt}; set rp -cl {c_lt}; {ln_cmd} {sym_cmd}")

            if not s.meta.get("skip_legend"):
                sw_k = (
                    ("open_circle" if m_in == 2 else "line_sphere")
                    if (has_ln and m_sh is not None)
                    else (("line_dashed" if d_c == 1 else "line") if has_ln else "scatter")
                )
                leg_entries.append((p_idx_1, s.name, c_hex, sw_k))

        scale_min = min(pw / 10.4, ph / 7.8)
        side_in = round(5.25 * scale_min, 4)
        left_in = round(0.5 * (pw - side_in) - 0.75 * (pw / 10.4), 4)
        top_in = round(0.95 * (ph / 7.8), 4)
        ob.set_graph_page_inches(gp, pw, ph)
        ob.activate_layer(op, gp, 1)

        if panel.y1_axis.limits is not None:
            r_lo, r_max = float(panel.y1_axis.limits[0]), float(panel.y1_axis.limits[1])
            r_step = panel.y1_axis.major_step or ob.compute_nice_linear_step(r_lo, r_max, max_ticks=4) or ((r_max - r_lo) / 3.0)
        else:
            r_lo = min(0.0, min(all_r_vals, default=0.0))
            raw_hi = max(all_r_vals, default=1.0)
            if raw_hi <= r_lo:
                raw_hi = r_lo + 1.0
            r_step = panel.y1_axis.major_step or ob.compute_nice_linear_step(r_lo, raw_hi * 1.08, max_ticks=4) or ((raw_hi - r_lo) / 3.0)
            r_max = math.ceil((raw_hi * 1.06) / r_step) * r_step if r_lo == 0.0 else (raw_hi + 0.08 * (raw_hi - r_lo))

        tk_base = min(float(spec["tick_label_pt"]), 20.5 * (ph / 7.8))
        comp_tk = ot.compensate_origin_layer_pt(tk_base, side_in, side_in, pw, ph)
        f_cmd = (
            f"layer.x.label.font={f_id}; layer.x2.label.font={f_id}; "
            f"layer.y.label.font={f_id}; layer.y2.label.font={f_id}; "
            if f_id > 0
            else ""
        )

        comp_rad_tk = comp_tk * 0.86
        rad_ax_lw = max(1.0, bt * 0.72)
        # Note: Do NOT include `layer.x.label.suffix$="°"` in this block — on Origin POLAR layers that
        # invalid LabTalk property aborts the remainder of the statement, leaving radial `layer.y` at 0.5..5.5!
        gl.lt_exec(
            f"layer.unit=2; layer.left={left_in}; layer.top={top_in}; layer.width={side_in}; layer.height={side_in}; "
            f"layer.x.from=0; layer.x.to=360; layer.x.inc=45; layer.x2.inc=45; "
            f"layer.x.thickness={bt}; layer.x2.thickness={bt}; layer.x.color={ink_int}; layer.x2.color={ink_int}; "
            f"layer.x.label.pt={comp_tk}; layer.x2.label.pt={comp_tk}; "
            f"layer.x.label.bold={bold_i}; layer.x2.label.bold={bold_i}; "
            f"layer.x.label.color={ink_int}; layer.x2.label.color={ink_int}; "
            f"layer.y.from={r_lo}; layer.y.to={r_max}; layer.y.inc={r_step}; "
            f"layer.y.showAxes=1; layer.y.ticks=1; layer.y.showLabels=1; "
            f"layer.y.thickness={rad_ax_lw}; layer.y.color={ink_int}; "
            f"layer.y.label.pt={comp_rad_tk}; layer.y.label.bold={bold_i}; layer.y.label.color={ink_int}; "
            f"layer.y2.showAxes=0; layer.y2.ticks=0; layer.y2.showLabels=0; "
            f"layer.y.grid.show=1; layer.x.grid.show=1; "
            f"{f_cmd}"
            f"if (exist(XB, 16)) {{ label -r XB; }}; if (exist(XT, 16)) {{ label -r XT; }}; "
            f"if (exist(YR, 16)) {{ label -r YR; }}; Legend.show=0;"
        )
        for go in list(gl.obj.GraphObjects):
            gnm = getattr(go, "Name", "")
            if gnm in ("BBUTN1", "XB", "XT", "YR", "label") or "BUTN" in gnm.upper():
                try:
                    go.Destroy()
                except Exception:
                    pass
        oc.style_polar_radial_axis(
            op,
            gp.name,
            0,
            tick_pt=comp_rad_tk,
            font_id=f_id,
            bold_int=bold_i,
            ink_int=ink_int,
            line_width=rad_ax_lw,
        )
        ob.activate_layer(op, gp, 1)
        first_r_tick = (r_lo + r_step) if (abs(r_lo) < 1e-12 and r_step > 0 and (r_lo + r_step) < r_max) else r_lo
        gl.lt_exec(
            f"layer.unit=2; layer.left={left_in}; layer.top={top_in}; layer.width={side_in}; layer.height={side_in}; "
            f"layer.y.from={r_lo}; layer.y.to={r_max}; layer.y.inc={r_step}; layer.y.firstTick={first_r_tick};"
        )

        ob.style_origin_native_axis_title(
            gl,
            "YL",
            panel.y1_axis.label or "",
            fontsize=min(float(spec["axis_title_pt"]), 24.0 * (ph / 7.8)),
            color_int=ink_int,
            rotate=0,
            pos_page_pct=(50.0, 90.0),
            op=op,
            gp=gp,
            layer_num_1based=1,
        )

        if panel.legend_style != "none" and leg_entries:
            ob.configure_custom_legend(
                gl,
                leg_entries,
                fontsize=min(float(spec["legend_pt"]), 21.0 * (ph / 7.8)),
                horizontal=False,
                pos_mode="page_upper_right",
                layer_rect_pct=(69.0, 6.0, 29.5, 22.0),
                op=op,
                gp=gp,
                layer_num_1based=1,
            )
        _record_graph_render_meta(
            gp.name,
            {panel.panel_id: {"primary": 1, "y2": None, "geometry_target_in": None}},
            [
                _norm_axis_target(1, "x", scale="linear", limits=(0.0, 360.0)),
                _norm_axis_target(1, "y", scale="linear", limits=(float(r_lo), float(r_max))),
            ],
        )
        return gp

    # Cartesian Equal-Aspect Radar Web (`panel.coord == "radar"`)
    gp = op.new_graph(lname=page_lname)
    ob.set_graph_page_inches(gp, pw, ph)
    gl = gp[0]
    ob.activate_layer(op, gp, 1)

    scale_min = min(pw / 10.4, ph / 7.8)
    side_in = round(5.55 * scale_min, 4)
    left_in = round(0.5 * (pw - side_in) + 0.05 * (pw / 10.4), 4)
    top_in = round(1.10 * (ph / 7.8), 4)
    rect_rad_pct = ot.rect_in_to_page_pct(left_in, top_in, side_in, side_in, pw, ph)

    cats = list(
        panel.x_axis.categories
        or next((ly.categories for ly in panel.layers if ly.categories), None)
        or ([str(v) for v in all_series[0].x] if (all_series and all_series[0].x) else ["Dim 1", "Dim 2", "Dim 3", "Dim 4", "Dim 5"])
    )
    n_spokes = max(3, len(cats))
    thetas = [math.pi / 2.0 - 2.0 * math.pi * k / float(n_spokes) for k in range(n_spokes)]

    all_y_rad = [float(v) for s in all_series for v in (s.y or []) if isinstance(v, (int, float))]
    if panel.y1_axis.limits is not None:
        r_min_v, r_max_v = float(panel.y1_axis.limits[0]), float(panel.y1_axis.limits[1])
    elif all_y_rad and max(all_y_rad) > 1.05:
        r_min_v = 0.0
        r_max_v = 100.0 if max(all_y_rad) <= 100.0 else math.ceil(max(all_y_rad) / 10.0) * 10.0
    else:
        r_min_v, r_max_v = 0.0, 1.0
    r_span_v = max(r_max_v - r_min_v, 1e-9)

    wb = op.new_book("w", lname=f"{page_lname}_Radar")
    wks_web = wb[0]
    wks_web.name = "RadarWeb"
    web_cols: List[Tuple[str, str, List[float]]] = []
    ring_fracs = (0.25, 0.50, 0.75, 1.00)
    for rf_i, rf in enumerate(ring_fracs, start=1):
        rx_l = [rf * math.cos(th) for th in thetas] + [rf * math.cos(thetas[0])]
        ry_l = [rf * math.sin(th) for th in thetas] + [rf * math.sin(thetas[0])]
        web_cols.append(("X", f"Ring{rf_i}_X", rx_l))
        web_cols.append(("Y", f"Ring{rf_i}_Y", ry_l))
    for sp_k, th in enumerate(thetas, start=1):
        web_cols.append(("X", f"Spoke{sp_k}_X", [0.0, math.cos(th)]))
        web_cols.append(("Y", f"Spoke{sp_k}_Y", [0.0, math.sin(th)]))

    wks_web.cols = len(web_cols)
    for ci, (ax_r, c_nm, c_vs) in enumerate(web_cols):
        wks_web.from_list(ci, c_vs, lname=c_nm, axis=ax_r)
    wks_web.cols_axis("".join(c[0] for c in web_cols))

    grid_oc = ob._hex_to_origin_color(op, "#CBD5E1")
    outer_oc = ob._hex_to_origin_color(op, "#94A3B8")
    grid_w = max(350, int(round(0.65 * float(spec["sub_w_units"]))))
    outer_w = max(550, int(spec["sub_w_units"]))
    for seg_i in range(len(web_cols) // 2):
        p_w = gl.add_plot(wks_web, coly=2 * seg_i + 1, colx=2 * seg_i, type="l")
        is_outer = seg_i == 3
        p_w.color = outer_oc if is_outer else grid_oc
        p_idx_w = len(gl.plot_list())
        gl.lt_exec(f"range rw = !{p_idx_w}; set rw -w {outer_w if is_outer else grid_w}; set rw -d 0;")

    # Model polygons: subtle translucent interior fill + crisp closed stroke & 2D circle vertices
    wks_mod = wb.add_sheet("Models")
    mod_cols: List[Tuple[str, str, List[float]]] = []
    mod_plan: List[Dict[str, Any]] = []
    for s_idx, s in enumerate(all_series):
        yv_s = [float(v) for v in (s.y or [])]
        if len(yv_s) < n_spokes:
            continue
        r_norms = [max(0.0, min(1.05, (yv_s[k] - r_min_v) / r_span_v)) for k in range(n_spokes)]
        px_l = [r_norms[k] * math.cos(thetas[k]) for k in range(n_spokes)] + [r_norms[0] * math.cos(thetas[0])]
        py_l = [r_norms[k] * math.sin(thetas[k]) for k in range(n_spokes)] + [r_norms[0] * math.sin(thetas[0])]
        xg_b, yup_b, ylo_b = _compute_polygon_vertical_band(px_l, py_l, n_grid=140)
        c_hex = ot.normalize_hex(s.color or fb_cols[s_idx % len(fb_cols)])
        c_bx = len(mod_cols)
        mod_cols.append(("X", f"M{s_idx+1}_BX", xg_b))
        mod_cols.append(("Y", f"M{s_idx+1}_BUp", yup_b))
        mod_cols.append(("Y", f"M{s_idx+1}_BLo", ylo_b))
        c_px = len(mod_cols)
        mod_cols.append(("X", f"M{s_idx+1}_PX", px_l))
        mod_cols.append(("Y", s.name, py_l))
        mod_plan.append({"name": s.name, "c_hex": c_hex, "bx": c_bx, "bup": c_bx + 1, "blo": c_bx + 2, "px": c_px, "py": c_px + 1, "s": s})

    if mod_cols:
        wks_mod.cols = len(mod_cols)
        for ci, (ax_r, c_nm, c_vs) in enumerate(mod_cols):
            wks_mod.from_list(ci, c_vs, lname=c_nm, axis=ax_r)
        wks_mod.cols_axis("".join(c[0] for c in mod_cols))

    for mp in mod_plan:
        fill_oc = ob._hex_to_origin_color(op, mp["c_hex"])
        s_mp: cg.SeriesSpec = mp["s"]
        eff_rad_alpha = float(s_mp.fill_alpha if s_mp.fill_alpha is not None else 0.24)
        eff_rad_trans = int(round((1.0 - max(0.06, min(0.75, eff_rad_alpha))) * 100.0))
        p_up = gl.add_plot(wks_mod, coly=int(mp["bup"]), colx=int(mp["bx"]), type="l")
        up_i = len(gl.plot_list())
        p_lo = gl.add_plot(wks_mod, coly=int(mp["blo"]), colx=int(mp["bx"]), type="l")
        lo_i = len(gl.plot_list())
        p_up.color = fill_oc
        p_lo.color = fill_oc
        p_up.set_fill_area(above=fill_oc, type=9, below=fill_oc)
        p_up.transparency = eff_rad_trans
        p_lo.transparency = 100
        gl.lt_exec(f"range rup = !{up_i}; set rup -w 0; range rlo = !{lo_i}; set rlo -w 0;")

    leg_entries_rad: List[Tuple[Any, ...]] = []
    cw_rad = int(spec["curve_w_units"])
    mk_sz_rad = float(spec["marker_size_pt"]) * 0.92
    for mp in mod_plan:
        s_m: cg.SeriesSpec = mp["s"]
        c_oc = ob._hex_to_origin_color(op, mp["c_hex"])
        p_poly = gl.add_plot(wks_mod, coly=int(mp["py"]), colx=int(mp["px"]), type="y")
        m_i = len(gl.plot_list())
        p_poly.color = c_oc
        d_c = _line_style_code(s_m.line_style)
        gl.lt_exec(f"range rmp = !{m_i}; set rmp -w {cw_rad}; set rmp -d {d_c};")
        p_poly.symbol_kind = 2
        p_poly.symbol_interior = 0
        p_poly.symbol_size = mk_sz_rad
        if not s_m.meta.get("skip_legend"):
            leg_entries_rad.append((m_i, mp["name"], mp["c_hex"], "line_sphere"))

    ob.activate_layer(op, gp, 1)
    gl.lt_exec(
        f"layer.unit=2; layer.left={left_in}; layer.top={top_in}; layer.width={side_in}; layer.height={side_in}; "
        "layer.x.showAxes=0; layer.y.showAxes=0; layer.x.showLabels=0; layer.y.showLabels=0; "
        "layer.x.ticks=0; layer.y.ticks=0; layer.x2.ticks=0; layer.y2.ticks=0; "
        "layer.x.grid.show=0; layer.y.grid.show=0; "
        "XB.show=0; YL.show=0; YR.show=0; XT.show=0; label -r Legend;"
    )
    gl.set_xlim(-1.35, 1.35)
    gl.set_ylim(-1.35, 1.35)
    gl.lt_exec("layer.x.from=-1.35; layer.x.to=1.35; layer.y.from=-1.35; layer.y.to=1.35;")

    # Subtle radial scale labels along top spoke + crisp spoke category labels around radius 1.18
    slate_int = ot.hex_to_origin_rgb_int("#64748B")
    ring_fs = max(5.5, float(spec["tick_label_pt"]) * 0.64)
    for rf in (0.50, 1.00):
        rv_val = r_min_v + rf * r_span_v
        rv_txt = f"{int(round(rv_val))}" if r_max_v >= 10.0 else f"{rv_val:.2g}"
        if rf < 0.75:
            # Center inner ring scale (`0.5`) on the vertical 90° spoke just below the 0.5 ring (`r=0.41`),
            # safely inside all polygons and away from sloped edges.
            xf_r = 0.50
            yf_r = (1.35 - 0.41) / 2.70
            pos_sc_r = 0
        else:
            # Place outer ring scale (`1` / `1.0`) outside the 1.0 ring to the right of the top spoke label.
            xf_r = ((+0.24) - (-1.35)) / 2.70
            yf_r = (1.35 - 1.02) / 2.70
            pos_sc_r = 2
        ob.add_page_text_label(
            op, gp, gl, 1, f"RadTick_{rf}", rv_txt,
            rect_rad_pct[0] + xf_r * rect_rad_pct[2],
            rect_rad_pct[1] + yf_r * rect_rad_pct[3],
            fontsize=ring_fs, color_int=slate_int, pos_scatter=pos_sc_r, format_math=False,
        )

    spoke_fs = min(float(spec["tick_label_pt"]) * 0.90, 21.0 * (ph / 7.8))
    r_lbl = 1.16
    for k_sp, (cat_nm, th) in enumerate(zip(cats, thetas)):
        cx_sp = r_lbl * math.cos(th)
        cy_sp = r_lbl * math.sin(th)
        xf_s = (cx_sp - (-1.35)) / 2.70
        yf_s = (1.35 - cy_sp) / 2.70
        xp_s = rect_rad_pct[0] + xf_s * rect_rad_pct[2]
        yp_s = rect_rad_pct[1] + yf_s * rect_rad_pct[3]
        if math.cos(th) > 0.22:
            pos_sc_s = 2
        elif math.cos(th) < -0.22:
            pos_sc_s = 1
        else:
            pos_sc_s = 0
            yp_s += -1.0 if math.sin(th) > 0 else 1.2
        ob.add_page_text_label(
            op, gp, gl, 1, f"RadarSpoke_{k_sp+1}", str(cat_nm),
            xp_s, yp_s, fontsize=spoke_fs, color_int=ink_int, pos_scatter=pos_sc_s, format_math=False,
        )

    if panel.legend_style != "none" and leg_entries_rad:
        ob.configure_custom_legend(
            gl,
            leg_entries_rad,
            fontsize=min(float(spec["legend_pt"]), 19.5 * (ph / 7.8)),
            horizontal=False,
            pos_mode="page_upper_right",
            layer_rect_pct=(72.0, 4.5, 26.5, 22.0),
            op=op,
            gp=gp,
            layer_num_1based=1,
        )
    _record_graph_render_meta(
        gp.name,
        {panel.panel_id: {"primary": 1, "y2": None, "geometry_target_in": None}},
        [
            _norm_axis_target(1, "x", scale="linear", limits=(-1.35, 1.35)),
            _norm_axis_target(1, "y", scale="linear", limits=(-1.35, 1.35)),
        ],
    )
    return gp


def _render_multi_track_page(
    op: Any,
    fig_spec: cg.FigureSpec,
    page_lname: str,
    pal_tmp_dir: Path,
    *,
    layout_plan: Optional[Any] = None,
) -> Any:
    spec = ob.get_active_spec()
    if layout_plan is not None:
        pw, ph = float(layout_plan.page_w_in), float(layout_plan.page_h_in)
    else:
        pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
    sx, sy = pw / 10.40, ph / 7.80
    s_font_mt = max(0.22, float(spec.get("axis_title_pt", 28.0)) / 28.0)

    gp = op.new_graph(lname=page_lname)
    ob.set_graph_page_inches(gp, pw, ph)
    wb = op.new_book("w", lname=f"{page_lname}_Tracks")
    used_sheets: set[str] = set()

    tracks = fig_spec.panels
    K = max(1, len(tracks))
    total_left = 1.90 * sx
    total_right = 9.85 * sx
    gap_in = (0.26 if K >= 5 else 0.34) * sx
    top_in = 1.05 * sy
    h_in = 4.85 * sy
    track_w_in = max(0.35 * sx, ((total_right - total_left) - gap_in * max(0, K - 1)) / float(K))

    # Resolve shared depth/vertical `(y_lo, y_hi)` across all K tracks
    all_ys_t: List[float] = []
    for p_t in tracks:
        if p_t.y1_axis.limits is not None:
            all_ys_t.extend([float(p_t.y1_axis.limits[0]), float(p_t.y1_axis.limits[1])])
        for ly_t in p_t.layers:
            for s_t in ly_t.series:
                all_ys_t.extend([float(v) for v in (s_t.y or []) if isinstance(v, (int, float))])
    y_lo_sh = min(all_ys_t) if all_ys_t else 0.0
    y_hi_sh = max(all_ys_t) if all_ys_t else 100.0
    if y_hi_sh <= y_lo_sh:
        y_hi_sh = y_lo_sh + 1.0

    horizons = tracks[0].meta.get("horizons") or fig_spec.meta.get("horizons") or []
    upi_mt = ob._origin_units_per_inch(spec)
    if layout_plan is not None:
        ax_pt_lp, tk_pt_mt, _leg_pt_lp, tag_pt_lp = _resolve_layout_font_pts(
            spec, fig_spec.nrows, fig_spec.ncols, layout_plan.placements
        )
        yl_pt_mt = ax_pt_lp
    else:
        tk_pt_mt = min(float(spec["tick_label_pt"]), 18.5 * sy)
        yl_pt_mt = float(spec["axis_title_pt"])
        tag_pt_lp = yl_pt_mt
    track_layout_records: List[Tuple[int, Any, cg.PanelSpec, Tuple[float, float, float, float], Tuple[float, float]]] = []
    snapped_mt = _snap_layout_rects_for_origin(layout_plan) if layout_plan is not None else {}
    mt_panel_layers: Dict[str, Dict[str, Any]] = {}
    mt_axis_targets: List[Dict[str, Any]] = []

    for idx_t, pnl in enumerate(tracks):
        cur_lay = idx_t + 1
        gl_t = gp[0] if idx_t == 0 else gp.add_layer(0)
        ob.activate_layer(op, gp, cur_lay)
        pl_t = layout_plan.placement_by_id(pnl.panel_id) if layout_plan is not None else None
        if pl_t is not None:
            box_t_in, rect_t_pct = snapped_mt.get(pnl.panel_id, (tuple(float(v) for v in pl_t.rect_in), tuple(float(v) for v in pl_t.rect_pct)))
            cur_track_w = box_t_in[2]
            cur_top_in = box_t_in[1]
            y_lo_use, y_hi_use = float(pl_t.y1_plan.limits[0]), float(pl_t.y1_plan.limits[1])
            if idx_t == 0:
                y_lo_sh, y_hi_sh = y_lo_use, y_hi_use
        else:
            left_i = round(total_left + idx_t * (track_w_in + gap_in), 4)
            box_t_in = (left_i, round(top_in, 4), round(track_w_in, 4), round(h_in, 4))
            rect_t_pct = ot.rect_in_to_page_pct(*box_t_in, pw, ph)
            cur_track_w = track_w_in
            cur_top_in = top_in
            y_lo_use, y_hi_use = y_lo_sh, y_hi_sh
            pnl.y1_axis.limits = (y_lo_sh, y_hi_sh)

        mt_panel_layers[pnl.panel_id] = {
            "primary": cur_lay,
            "y2": None,
            "geometry_target_in": (list(box_t_in) if layout_plan is not None else None),
        }
        mt_axis_targets.extend(
            [
                _norm_axis_target(
                    cur_lay,
                    "x",
                    invert=bool(pl_t.x_plan.invert) if pl_t is not None else bool(pnl.x_axis.invert),
                    scale=("log10" if ((pl_t.x_plan.scale if pl_t is not None else pnl.x_axis.scale) == "log10") else "linear"),
                    limits=(pl_t.x_plan.limits if (pl_t is not None and pl_t.x_plan.limits is not None) else pnl.x_axis.limits),
                ),
                _norm_axis_target(
                    cur_lay,
                    "y",
                    invert=bool(pl_t.y1_plan.invert) if pl_t is not None else bool(pnl.y1_axis.invert),
                    scale=("log10" if ((pl_t.y1_plan.scale if pl_t is not None else pnl.y1_axis.scale) == "log10") else "linear"),
                    limits=(pl_t.y1_plan.limits if (pl_t is not None and pl_t.y1_plan.limits is not None) else pnl.y1_axis.limits),
                ),
            ]
        )

        # Infer X bounds ahead so cross-track horizon bands span the full track width cleanly beneath data!
        xb_pre, _ = _infer_panel_xy_bounds(pnl, y_axis_filter="y1")
        if pl_t is not None and pl_t.x_plan.limits is not None:
            xb_pre = (float(pl_t.x_plan.limits[0]), float(pl_t.x_plan.limits[1]))
        if horizons:
            hz_sh = ob.unique_origin_short_name(f"HzT{cur_lay}", used_sheets, default="Hz")
            wks_hz = wb[0] if len(used_sheets) == 1 else wb.add_sheet(hz_sh)
            if len(used_sheets) == 1:
                wks_hz.name = hz_sh
            hz_cols: List[Tuple[str, str, List[float]]] = []
            hz_colors: List[str] = []
            for h_i, hz in enumerate(horizons):
                if not isinstance(hz, dict):
                    continue
                d0 = float(hz.get("depth_start", hz.get("start", y_lo_use)))
                d1 = float(hz.get("depth_end", hz.get("end", y_hi_use)))
                hz_cols.append(("X", f"HX{h_i+1}", [xb_pre[0] - 0.5 * (xb_pre[1] - xb_pre[0]), xb_pre[1] + 0.5 * (xb_pre[1] - xb_pre[0])]))
                hz_cols.append(("Y", f"HU{h_i+1}", [d0, d0]))
                hz_cols.append(("Y", f"HL{h_i+1}", [d1, d1]))
                hz_colors.append(str(hz.get("color") or "#DCEAFB"))
            if hz_cols:
                wks_hz.cols = len(hz_cols)
                for ci, (ax_r, c_nm, c_vs) in enumerate(hz_cols):
                    wks_hz.from_list(ci, c_vs, lname=c_nm, axis=ax_r)
                wks_hz.cols_axis("".join(c[0] for c in hz_cols))
                for h_i, hc_hex in enumerate(hz_colors):
                    hz_oc = ob._hex_to_origin_color(op, ot.normalize_hex(hc_hex))
                    p_hu = gl_t.add_plot(wks_hz, coly=3 * h_i + 1, colx=3 * h_i, type="l")
                    hu_idx = len(gl_t.plot_list())
                    p_hl = gl_t.add_plot(wks_hz, coly=3 * h_i + 2, colx=3 * h_i, type="l")
                    hl_idx = len(gl_t.plot_list())
                    p_hu.color = hz_oc
                    p_hl.color = hz_oc
                    p_hu.set_fill_area(above=hz_oc, type=9, below=hz_oc)
                    p_hu.transparency = 48
                    p_hl.transparency = 100
                    bdr_hz_oc = ot.hex_to_origin_rgb_int("#94A3B8")
                    gl_t.lt_exec(
                        f"range rhu = !{hu_idx}; set rhu -c {bdr_hz_oc}; set rhu -w 400; set rhu -d 1; "
                        f"range rhl = !{hl_idx}; set rhl -c {bdr_hz_oc}; set rhl -w 400; set rhl -d 1;"
                    )

        for ly_t in pnl.layers:
            _plot_layer_into_glayer(op, gp, gl_t, cur_lay, ly_t, pnl, wb, used_sheets, pal_tmp_dir)

        vis_xb = re.sub(r"\\[A-Za-z+-]+\(([^()]*)\)", r"\1", str(pnl.x_axis.label or ""))
        # Multi-line X titles (e.g. `Dissolved O_2\n(mmol kg^-1)`) are sized by their longest
        # single line so Track 3 keeps the full uniform point size instead of collapsing.
        _xb_lines = [ln for ln in re.split(r"\r\n|\r|\n", vis_xb) if ln]
        vis_xb_fit = max(_xb_lines, key=len) if len(_xb_lines) > 1 else vis_xb
        if pl_t is not None:
            max_xb_fit = ((cur_track_w + 0.16 * s_font_mt) * upi_mt) / (0.55 * max(len(vis_xb_fit), 4))
            xb_pt_track = min(yl_pt_mt, max(5.5 if yl_pt_mt < 14.0 else 14.5, max_xb_fit))
            x_b, y_b = _apply_single_axis_layer_style(
                op,
                gp,
                gl_t,
                cur_lay,
                pnl,
                rect_pct=rect_t_pct,
                rect_in=box_t_in,
                axis_title_pt=(yl_pt_mt if idx_t == 0 else xb_pt_track),
                tick_label_pt=tk_pt_mt,
                x_plan=pl_t.x_plan,
                y1_plan=pl_t.y1_plan,
                yl_align_group=pl_t.yl_align_group,
                max_x_ticks_override=3,
                use_fixed_layer_scale=True,
                wb=wb,
                used_sheets=used_sheets,
            )
            if idx_t == 0 and xb_pt_track < yl_pt_mt and pl_t.x_plan.show_title and pl_t.x_plan.label_mode == "show":
                ob.style_origin_native_axis_title(
                    gl_t, "XB", pnl.x_axis.label, fontsize=xb_pt_track,
                    color_int=ot.hex_to_origin_rgb_int(pnl.y1_axis.color or "#111111"),
                    op=op, gp=gp, layer_num_1based=1,
                )
        else:
            max_xb_fit = ((track_w_in + 0.24 * sx) * upi_mt) / (0.55 * max(len(vis_xb_fit), 4))
            xb_pt_track = min(float(spec["axis_title_pt"]), 20.5 * sy, max(6.0 if ph < 4.8 else 14.5, max_xb_fit))

            x_b, y_b = _apply_single_axis_layer_style(
                op,
                gp,
                gl_t,
                cur_lay,
                pnl,
                rect_pct=rect_t_pct,
                rect_in=box_t_in,
                axis_title_pt=(yl_pt_mt if idx_t == 0 else xb_pt_track),
                tick_label_pt=tk_pt_mt,
                hide_y_override=(idx_t > 0),
                max_x_ticks_override=3,
                wb=wb,
                used_sheets=used_sheets,
            )
            if idx_t == 0 and xb_pt_track < yl_pt_mt:
                ob.style_origin_native_axis_title(
                    gl_t, "XB", pnl.x_axis.label, fontsize=xb_pt_track,
                    color_int=ot.hex_to_origin_rgb_int(pnl.y1_axis.color or "#111111"),
                    op=op, gp=gp, layer_num_1based=1,
                )
            if idx_t > 0:
                ob.activate_layer(op, gp, cur_lay)
                gl_t.lt_exec("layer.y.ticks=1; layer.y.showLabels=0;")

        # Re-lock shared Y & track X bounds after horizon bands
        ob.activate_layer(op, gp, cur_lay)
        xf0_t, xf1_t = (x_b[1], x_b[0]) if pnl.x_axis.invert else (x_b[0], x_b[1])
        yf0_t, yf1_t = (y_lo_use, y_hi_use) if not pnl.y1_axis.invert else (y_hi_use, y_lo_use)
        gl_t.set_xlim(xf0_t, xf1_t)
        gl_t.set_ylim(yf0_t, yf1_t)
        gl_t.lt_exec(
            f"layer.unit=2; layer.left={box_t_in[0]}; layer.top={box_t_in[1]}; "
            f"layer.width={box_t_in[2]}; layer.height={box_t_in[3]}; "
            f"layer.x.from={xf0_t}; layer.x.to={xf1_t}; layer.y.from={yf0_t}; layer.y.to={yf1_t}; label -r Legend;"
        )
        if layout_plan is not None and pl_t is not None:
            _suppress_touching_seam_end_ticks(op, gp, cur_lay, pl_t, layout_plan)

        if pnl.guides:
            _render_guides_into_glayer(
                op, gp, gl_t, cur_lay, pnl.guides, wb, used_sheets, x_b, y_b,
                rect_pct=rect_t_pct, invert_x=pnl.x_axis.invert, invert_y=pnl.y1_axis.invert,
                log_x=(pnl.x_axis.scale == "log10"), log_y=(pnl.y1_axis.scale == "log10"),
            )

        # Track header label above top spine
        hdr_txt = str(pnl.meta.get("track_name") or pnl.tag or "")
        if hdr_txt:
            hdr_off = (0.28 * s_font_mt) if pl_t is not None else (0.36 * sy)
            y_hdr_t = ((cur_top_in - hdr_off) / ph) * 100.0
            c_hdr_hex = pnl.layers[0].series[0].color if (pnl.layers and pnl.layers[0].series and pnl.layers[0].series[0].color) else "#111111"
            hdr_fs = min(xb_pt_track, tag_pt_lp) if pl_t is not None else min(xb_pt_track, 19.5 * sy)
            ob.add_page_text_label(
                op, gp, gl_t, cur_lay, f"TrackHdr_{cur_lay}", hdr_txt,
                rect_t_pct[0] + 0.5 * rect_t_pct[2], max(2.2, y_hdr_t),
                fontsize=hdr_fs,
                color_int=ot.hex_to_origin_rgb_int(c_hdr_hex),
                pos_scatter=0, format_math=True,
            )

        track_layout_records.append((cur_lay, gl_t, pnl, rect_t_pct, x_b))

    # Render cross-track horizon labels on whichever track & side (`left`/`right`) maximizes curve clearance!
    if horizons and track_layout_records:
        hz_fs = min(float(spec["callout_pt"]), 15.0 * sy)
        hz_ink = ot.hex_to_origin_rgb_int("#334155")
        for h_i, hz in enumerate(horizons):
            if not isinstance(hz, dict) or not hz.get("label"):
                continue
            d_s = float(hz.get("depth_start", hz.get("start", y_lo_sh)))
            d_e = float(hz.get("depth_end", hz.get("end", y_hi_sh)))
            d_lo_h, d_hi_h = min(d_s, d_e), max(d_s, d_e)
            d_mid = 0.5 * (d_lo_h + d_hi_h)
            d_pad = 0.04 * (y_hi_sh - y_lo_sh)

            best_cand: Optional[Tuple[float, int, Any, Tuple[float, float, float, float], str, cg.PanelSpec]] = None
            for t_idx_0, (c_lay, gl_cand, pnl_cand, r_pct_cand, xb_cand) in enumerate(track_layout_records):
                xfs_band: List[float] = []
                for ly_c in pnl_cand.layers:
                    for s_c in ly_c.series:
                        xs_c = list(s_c.x or [])
                        ys_c = list(s_c.y or [])
                        for k_pt in range(len(ys_c)):
                            xv_c, yv_c = xs_c[k_pt], ys_c[k_pt]
                            if isinstance(xv_c, (int, float)) and isinstance(yv_c, (int, float)):
                                if (d_lo_h - d_pad) <= float(yv_c) <= (d_hi_h + d_pad):
                                    xfs_band.append(
                                        ob._map_data_to_frac(float(xv_c), xb_cand[0], xb_cand[1], pnl_cand.x_axis.invert, pnl_cand.x_axis.scale == "log10")
                                    )
                        # Also interpolate segment crossings at d_mid so sparse profiles are accurately scored
                        for k_pt in range(len(ys_c) - 1):
                            y0_c, y1_c = float(ys_c[k_pt]), float(ys_c[k_pt + 1])
                            if (y0_c <= d_mid <= y1_c) or (y1_c <= d_mid <= y0_c):
                                t_int = 0.5 if abs(y1_c - y0_c) < 1e-9 else (d_mid - y0_c) / (y1_c - y0_c)
                                x_int = float(xs_c[k_pt]) + t_int * (float(xs_c[k_pt + 1]) - float(xs_c[k_pt]))
                                xfs_band.append(
                                    ob._map_data_to_frac(x_int, xb_cand[0], xb_cand[1], pnl_cand.x_axis.invert, pnl_cand.x_axis.scale == "log10")
                                )
                left_clear = min(xfs_band) if xfs_band else 0.85
                right_clear = min(1.0 - v for v in xfs_band) if xfs_band else 0.85
                tie_bonus = 0.03 * (t_idx_0 / max(1, K - 1))
                for side_nm, clr_v in (("right", right_clear), ("left", left_clear)):
                    score_c = clr_v + tie_bonus
                    if best_cand is None or score_c > best_cand[0]:
                        best_cand = (score_c, c_lay, gl_cand, r_pct_cand, side_nm, pnl_cand)

            if best_cand is not None:
                _sc, chosen_lay, chosen_gl, chosen_rpct, chosen_side, chosen_pnl = best_cand
                frac_top_h = (
                    (d_mid - y_lo_sh) / max(y_hi_sh - y_lo_sh, 1e-6)
                    if chosen_pnl.y1_axis.invert
                    else (y_hi_sh - d_mid) / max(y_hi_sh - y_lo_sh, 1e-6)
                )
                yp_hz = chosen_rpct[1] + frac_top_h * chosen_rpct[3]
                if chosen_side == "right":
                    xp_hz = chosen_rpct[0] + chosen_rpct[2] - 0.75
                    pos_hz = 1
                else:
                    xp_hz = chosen_rpct[0] + 0.75
                    pos_hz = 2
                ob.add_page_text_label(
                    op, gp, chosen_gl, chosen_lay, f"HzLbl_{h_i+1}", str(hz["label"]),
                    xp_hz, yp_hz, fontsize=hz_fs, color_int=hz_ink, pos_scatter=pos_hz, format_math=False,
                )

    _record_graph_render_meta(gp.name, mt_panel_layers, mt_axis_targets)
    return gp


def _render_pie_page(
    op: Any,
    panel: cg.PanelSpec,
    page_lname: str,
    pal_tmp_dir: Path,
) -> Any:
    """
    Render native single-layer 2D/3D Color Pie (`plotxy iy:=[Book]1!2 plot:=225 ogl:=<new template:=PIE>`)
    with discrete RIFF `.pal` + `0x20000000` color-index mode, repulsive bent leader callouts,
    and optional `corner_note` (e.g. `'F/C = 1.23'`).
    """
    spec = ob.get_active_spec()
    pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
    upi = float(ob._origin_units_per_inch(spec))
    unit_w_pct = 100.0 / max(pw * upi, 1.0)
    unit_h_pct = 100.0 / max(ph * upi, 1.0)
    s_stroke = max(0.35, min(1.15, float(spec.get("axis_title_pt", 26.0)) / 26.0))

    ly = panel.layers[0]
    s0 = ly.series[0]
    cats = [str(c) for c in (ly.categories or s0.x or [])]
    vals = [float(v) for v in (s0.y or [])]
    if not cats:
        cats = [f"Slice {i + 1}" for i in range(len(vals))]
    is_3d = bool(
        ly.style_overrides.get(
            "pie_3d",
            panel.meta.get("pie_3d", (ly.origin_plot_type == 225) or (ly.mark == "pie_3d")),
        )
    )
    raw_scols = s0.meta.get("slice_colors") or ly.palette_colors or ot.resolve_series_colors(
        max(1, len(vals)), scheme=ly.color_scheme
    )
    slice_colors = [ot.normalize_hex(raw_scols[i % len(raw_scols)]) for i in range(len(vals))]

    wb = op.new_book("w", lname=f"{page_lname}_Book")
    wks = wb[0]
    wks.name = "PieData"
    wks.cols = 2
    wks.from_list(0, cats, lname="Species", axis="X")
    wks.from_list(1, vals, lname=str(s0.name or "Content (%)"), units=str(s0.y_unit or "%"), axis="Y")
    wks.cols_axis("XY")

    plot_code = 225 if is_3d else 196
    existing_g = {g_it.name for g_it in op.pages("g")}
    op.lt_exec(f"plotxy iy:=[{wb.name}]1!2 plot:={plot_code} ogl:=<new template:=PIE>;")
    gp = None
    for g_cand in op.pages("g"):
        if g_cand.name not in existing_g:
            gp = g_cand
            break
    if gp is None:
        gp = op.find_graph()
    gp.lname = page_lname
    ob.set_graph_page_inches(gp, pw, ph)
    gl = gp[0]
    ob.activate_layer(op, gp, 1)

    l_in = round(0.10 * pw, 4)
    t_in = round(0.11 * ph, 4)
    w_in = round(0.80 * pw, 4)
    h_in = round(0.78 * ph, 4)
    gl.lt_exec(f"layer.unit=2; layer.left={l_in}; layer.top={t_in}; layer.width={w_in}; layer.height={h_in};")
    box_pct = ot.rect_in_to_page_pct(l_in, t_in, w_in, h_in, pw, ph)
    bl, bt, bw, bh = box_pct

    # Suppress built-in overlapping template labels (`tr_p.Labels`) & compact pie radius so leader callouts have crisp white margin
    def _scrub_builtin_pie_labels() -> None:
        try:
            dp0 = gl.obj.DataPlots[0]
            tr_p = dp0.Theme
            lbs_p = getattr(tr_p, "Labels", None)
            if lbs_p is not None:
                for lb_k, lb_v in (
                    ("HideLabels", 1),
                    ("Percentages", 0),
                    ("Values", 0),
                    ("Categories", 0),
                    ("Connect", 0),
                    ("DrawArrows", 0),
                ):
                    try:
                        lbs_p.SetIntValue(lb_v, lb_k)
                    except Exception:
                        pass
            if getattr(tr_p, "Label", None) is not None:
                try:
                    tr_p.Label.SetIntValue(0, "Enable")
                except Exception:
                    pass
            for geo_attr in ("Geometry", "Pie"):
                geo_node = getattr(tr_p, geo_attr, None)
                if geo_node is not None:
                    for pk_k, pk_v in (("ShowLabels", 0), ("Radius", 52)):
                        try:
                            geo_node.SetIntValue(pk_v, pk_k)
                        except Exception:
                            pass
            dp0.Theme = tr_p
        except Exception:
            pass
        oc.destroy_layer_graph_objects(
            gl,
            names=("Legend", "XB", "YL", "YR", "XT"),
            prefixes=("PIE_",),
            keep_names=("3D", "__FRAMESRCDATAINFOS", "__BCO2"),
        )

    _scrub_builtin_pie_labels()

    pal_p = pal_tmp_dir / f"{gp.name}_pie.pal"
    ot.write_discrete_riff_pal(pal_p, slice_colors)
    gl.set_str("plot1.colorlist", str(pal_p))
    gl.set_int("plot1.cmap.stretchpal", 0)
    gl.set_int("plot1.colorinc", 1)
    gl.set_int("plot1.color", 0x20000000)

    ink_int = ot.hex_to_origin_rgb_int("#141A22")
    title_fs = min(20.5, float(spec["axis_title_pt"]) * 0.88)
    call_fs = min(18.5, float(spec["callout_pt"]) * 0.90)
    note_fs = min(15.5, float(spec["callout_pt"]) * 0.78)
    ldr_lw = max(0.65, round(1.65 * s_stroke, 2))

    obs_boxes: List[Tuple[float, float, float, float]] = []
    pie_title_txt = str(panel.meta.get("pie_title") or "").strip()
    if pie_title_txt:
        rich_pt = f"\\b({pie_title_txt})" if "\\b(" not in pie_title_txt else pie_title_txt
        pt_w = (ls.estimate_origin_rich_text_em(rich_pt) + 0.6) * title_fs * unit_w_pct
        pt_h = 1.38 * title_fs * unit_h_pct
        pt_x = max(3.0, bl - 3.0)
        pt_y = max(3.0, bt - 4.0)
        ob.add_page_text_label(
            op, gp, gl, 1, "PnlTitle_Pie", rich_pt, pt_x, pt_y,
            fontsize=title_fs, color_int=ink_int, pos_scatter=2, format_math=False,
        )
        obs_boxes.append((pt_x - 1.0, pt_y - 1.0, pt_x + pt_w + 1.5, pt_y + pt_h + 1.5))

    corner_note_raw = str(panel.meta.get("corner_note") or "").strip()
    if corner_note_raw:
        note_lines = [ln.strip() for ln in corner_note_raw.replace("\r\n", "\n").split("\n") if ln.strip()]
        rich_note = "\r\n".join((f"\\b({ln})" if "\\b(" not in ln else ln) for ln in note_lines)
        max_n_em = max((ls.estimate_origin_rich_text_em(ln) for ln in note_lines), default=4.0)
        nt_w = (max_n_em + 0.6) * note_fs * unit_w_pct
        nt_h = len(note_lines) * 1.36 * note_fs * unit_h_pct
        nt_x = min(96.0, bl + bw + 3.0)
        nt_y = min(96.0 - nt_h, bt + bh - nt_h + 3.0)
        ob.add_page_text_label(
            op, gp, gl, 1, "Note_PieCorner", rich_note, nt_x, nt_y,
            fontsize=note_fs, color_int=ink_int, pos_scatter=1, format_math=False,
        )
        obs_boxes.append((nt_x - nt_w - 1.5, nt_y - 1.0, nt_x + 1.0, nt_y + nt_h + 1.0))

    # Build repulsive bent leader callouts around the pie ellipse (default ON unless explicitly disabled)
    want_callouts = not (
        ly.style_overrides.get("show_slice_callouts") is False
        or panel.meta.get("show_slice_callouts") is False
    )
    tot_val = max(sum(vals), 1e-12)
    if want_callouts and vals:
        _lx0_r = float(oc.lt_float_safe(op, "layer.x.from"))
        _lx1_r = float(oc.lt_float_safe(op, "layer.x.to"))
        _ly0_r = float(oc.lt_float_safe(op, "layer.y.from"))
        _ly1_r = float(oc.lt_float_safe(op, "layer.y.to"))
        lx0 = _lx0_r if math.isfinite(_lx0_r) else 0.0
        lx1 = _lx1_r if math.isfinite(_lx1_r) else 1.0
        ly0 = _ly0_r if math.isfinite(_ly0_r) else 0.0
        ly1 = _ly1_r if math.isfinite(_ly1_r) else 1.0
        if abs(lx1 - lx0) < 1e-9:
            lx0, lx1 = 0.0, 1.0
        if abs(ly1 - ly0) < 1e-9:
            ly0, ly1 = 0.0, 1.0

        def _emit_pie_polyline(nm_base: str, pts_page_pct: Sequence[Tuple[float, float]], hcol: str) -> None:
            rc, gc, bc = int(hcol[1:3], 16), int(hcol[3:5], 16), int(hcol[5:7], 16)
            lt_c = f"color({rc},{gc},{bc})"
            for k_seg in range(len(pts_page_pct) - 1):
                px1, py1 = pts_page_pct[k_seg]
                px2, py2 = pts_page_pct[k_seg + 1]
                fx1 = (px1 - bl) / max(bw, 1e-6)
                fx2 = (px2 - bl) / max(bw, 1e-6)
                fy1 = (py1 - bt) / max(bh, 1e-6)
                fy2 = (py2 - bt) / max(bh, 1e-6)
                x1d = lx0 + fx1 * (lx1 - lx0)
                x2d = lx0 + fx2 * (lx1 - lx0)
                y1d = ly1 - fy1 * (ly1 - ly0)
                y2d = ly1 - fy2 * (ly1 - ly0)
                snm = f"{nm_base}_{k_seg + 1}"
                gl.lt_exec(
                    f"draw -n {snm} -l {{{x1d:.6f},{y1d:.6f},{x2d:.6f},{y2d:.6f}}}; "
                    f"{snm}.color={lt_c}; {snm}.linewidth={ldr_lw:.2f};"
                )

        # Origin PIE template (`plot:=196/225`) starts at 12 o'clock (+pi/2) and sweeps clockwise (-2*pi*mid_f)
        cx_p = bl + 0.50 * bw
        cy_p = bt + (0.48 if is_3d else 0.50) * bh
        rx_rim = 0.25 * bw
        ry_rim = (0.18 if is_3d else 0.25) * bh
        rx_lbl = 0.37 * bw
        ry_lbl = (0.31 if is_3d else 0.36) * bh

        cum_frac = 0.0
        call_nodes: List[Dict[str, Any]] = []
        for idx_s, (cat_s, val_s, col_s) in enumerate(zip(cats, vals, slice_colors)):
            frac_s = val_s / tot_val
            mid_f = cum_frac + 0.5 * frac_s
            cum_frac += frac_s
            # Skip trace slice callout ONLY if < 1.5% AND already explicitly reported in corner_note
            if frac_s < 0.015 and corner_note_raw and cat_s in corner_note_raw:
                continue
            ang = 0.5 * math.pi - 2.0 * math.pi * mid_f
            rim_x = cx_p + rx_rim * math.cos(ang)
            rim_y = cy_p - ry_rim * math.sin(ang)
            pct_val = frac_s * 100.0
            cat_rich = _odb._format_peak_callout_rich_text(cat_s)
            txt_1line = f"{cat_rich} ({pct_val:.1f}%)"
            em_c = max(2.2, ls.estimate_origin_rich_text_em(txt_1line))
            w_c = (em_c + 0.65) * call_fs * unit_w_pct
            h_c = 1.40 * call_fs * unit_h_pct
            on_right = math.cos(ang) >= 0.0
            raw_lx = cx_p + rx_lbl * math.cos(ang) + (0.5 * w_c if on_right else -0.5 * w_c)
            raw_ly = cy_p - ry_lbl * math.sin(ang) - 0.5 * h_c
            cx_clamped = max(3.5 + 0.5 * w_c, min(96.5 - 0.5 * w_c, raw_lx))
            ty_clamped = max(4.0, min(95.0 - h_c, raw_ly))
            call_nodes.append(
                {
                    "idx": idx_s + 1,
                    "rich": txt_1line,
                    "color": ot.compute_gradient_pair_and_label_color(col_s).label_hex,
                    "rim_x": rim_x,
                    "rim_y": rim_y,
                    "cx": cx_clamped,
                    "ty": ty_clamped,
                    "w": w_c,
                    "h": h_c,
                    "on_right": on_right,
                }
            )

        # Repel pie callout labels from each other and from PnlTitle_Pie / Note_PieCorner
        for _it in range(36):
            for i_a in range(len(call_nodes)):
                na = call_nodes[i_a]
                hwa = 0.5 * na["w"]
                for i_b in range(i_a + 1, len(call_nodes)):
                    nb = call_nodes[i_b]
                    hwb = 0.5 * nb["w"]
                    ovx = (hwa + hwb + 1.8) - abs(nb["cx"] - na["cx"])
                    ovy = (0.5 * (na["h"] + nb["h"]) + 1.8) - abs((nb["ty"] + 0.5 * nb["h"]) - (na["ty"] + 0.5 * na["h"]))
                    if ovx > 0.0 and ovy > 0.0:
                        sgn_y = 1.0 if nb["ty"] >= na["ty"] else -1.0
                        na["ty"] = max(4.0, min(95.0 - na["h"], na["ty"] - 0.55 * ovy * sgn_y))
                        nb["ty"] = max(4.0, min(95.0 - nb["h"], nb["ty"] + 0.55 * ovy * sgn_y))
                for ox0, oy0, ox1, oy1 in obs_boxes:
                    if min(na["cx"] + hwa, ox1 + 1.2) > max(na["cx"] - hwa, ox0 - 1.2) and min(
                        na["ty"] + na["h"], oy1 + 1.2
                    ) > max(na["ty"], oy0 - 1.2):
                        if oy0 < 40.0:
                            na["ty"] = min(95.0 - na["h"], oy1 + 1.6)
                        else:
                            na["ty"] = max(4.0, oy0 - na["h"] - 1.6)

        for cn in call_nodes:
            c_int_s = ot.hex_to_origin_rgb_int(cn["color"])
            ty_mid = cn["ty"] + 0.5 * cn["h"]
            edge_x = (cn["cx"] - 0.5 * cn["w"] - 0.8) if cn["cx"] >= cx_p else (cn["cx"] + 0.5 * cn["w"] + 0.8)
            knee_x = edge_x - 2.2 if cn["cx"] >= cx_p else edge_x + 2.2
            _emit_pie_polyline(
                f"CalloutLine_{cn['idx']}",
                [(cn["rim_x"], cn["rim_y"]), (knee_x, ty_mid), (edge_x, ty_mid)],
                cn["color"],
            )
            ob.add_page_text_label(
                op,
                gp,
                gl,
                1,
                f"CalloutText_{cn['idx']}",
                cn["rich"],
                cn["cx"],
                cn["ty"],
                fontsize=call_fs,
                color_int=c_int_s,
                pos_scatter=0,
                format_math=False,
            )

    op.lt_exec("doc -uw;")
    _scrub_builtin_pie_labels()
    _record_graph_render_meta(gp.name, {panel.panel_id: {"primary": 1, "y2": None, "geometry_target_in": None}}, [])
    return gp


def _render_single_panel_page(
    op: Any,
    panel: cg.PanelSpec,
    page_lname: str,
    pal_tmp_dir: Path,
) -> Any:
    coord_mode = str(getattr(panel, "coord", "cartesian") or "cartesian").strip().lower()
    if coord_mode == "pie" or any(ly.mark in ("pie", "pie_2d", "pie_3d") for ly in panel.layers):
        return _render_pie_page(op, panel, page_lname, pal_tmp_dir)
    if coord_mode == "ternary" or any(ly.mark == "ternary_scatter" for ly in panel.layers):
        return _render_ternary_page(op, panel, page_lname, pal_tmp_dir)
    if coord_mode in ("polar", "radar") or any(ly.mark == "polar_line" for ly in panel.layers):
        return _render_polar_radar_page(op, panel, page_lname, pal_tmp_dir)

    if panel.y2_axis is not None and any(ly.y_axis == "y2" for ly in panel.layers):
        return _render_dual_y_panel_page(op, panel, page_lname, pal_tmp_dir)

    if any(ly.mark in ("contour_pseudocolor", "matrix_heatmap") for ly in panel.layers):
        dummy_fig = cg.FigureSpec(title=page_lname, mode="contour_pseudocolor_2d", panels=[panel])
        return _render_contour_2d_page(op, dummy_fig, panel, None, page_lname, pal_tmp_dir)

    spec = ob.get_active_spec()
    has_bub_cb = bool(panel.meta.get("has_bubble_colorbar"))
    tpl = "Heat_Map_With_Labels" if has_bub_cb else _resolve_clean_origin_template(panel.layers)
    gp = oc.safe_new_graph(op, lname=page_lname, template=tpl)
    for _ck_k in [k for k in _CUSTOM_TICK_BINDINGS if k[0] == str(gp.name)]:
        _CUSTOM_TICK_BINDINGS.pop(_ck_k, None)

    pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
    sy_pg = ph / 7.80
    at_risk_tbl = panel.meta.get("at_risk_table") if isinstance(panel.meta.get("at_risk_table"), dict) else None
    has_at_risk = bool(at_risk_tbl and at_risk_tbl.get("times") and at_risk_tbl.get("rows"))
    linked_top = getattr(panel.x_axis, "linked_top", None)
    has_linked_top = isinstance(linked_top, dict) and bool(linked_top.get("formula"))

    if has_at_risk and at_risk_tbl is not None:
        t_ar_list = [float(v) for v in at_risk_tbl["times"]]
        if len(t_ar_list) >= 2 and panel.x_axis.major_step is None:
            dt_ar = round(t_ar_list[1] - t_ar_list[0], 8)
            if dt_ar > 0:
                panel.x_axis.major_step = dt_ar
        if panel.x_axis.limits is None and t_ar_list:
            max_data_t = max(
                (max((float(v) for v in (s.x or [0.0])), default=0.0) for ly in panel.layers for s in ly.series),
                default=t_ar_list[-1],
            )
            x_lo_ar = min(0.0, min(t_ar_list))
            x_hi_ar = max(max(t_ar_list), max_data_t)
            panel.x_axis.limits = (x_lo_ar, x_hi_ar + 0.025 * max(x_hi_ar - x_lo_ar, 1.0))

    forest_max_y_len = max(
        (
            max((len(str(c)) for c in (panel.y1_axis.categories or ly.categories or [])), default=0)
            for ly in panel.layers
            if ly.mark in ("forest_ci", "dumbbell_slope", "ridge_joyplot", "bubble_4d")
        ),
        default=0,
    )
    has_bub_cb = bool(panel.meta.get("has_bubble_colorbar"))
    if has_at_risk and at_risk_tbl is not None:
        max_arm_ch_pre = max((len(str(r.get("name", ""))) for r in at_risk_tbl.get("rows", [])), default=8)
        sx_pg = pw / 10.40
        base_l = float(spec["box_rect_left_in"])
        base_w = float(spec["box_rect_w_in"])
        left_ar = max(base_l, min(2.68 * sx_pg, (0.62 + 0.125 * max_arm_ch_pre) * sx_pg))
        w_ar = max(4.20 * sx_pg, base_l + base_w - left_ar)
        box_in = (
            round(left_ar, 4),
            round(0.72 * sy_pg, 4),
            round(w_ar, 4),
            round(4.05 * sy_pg, 4),
        )
    elif has_linked_top:
        box_in = (
            float(spec["box_rect_left_in"]),
            round(1.52 * sy_pg, 4),
            float(spec["box_rect_w_in"]),
            round(4.28 * sy_pg, 4),
        )
    elif forest_max_y_len >= 12 and pw >= 6.0:
        sx_pg_f = pw / 10.40
        base_right_f = float(spec["box_rect_left_in"]) + float(spec["box_rect_w_in"])
        left_f = min(3.15 * sx_pg_f, max(float(spec["box_rect_left_in"]), (0.55 + 0.13 * forest_max_y_len) * sx_pg_f))
        has_bub_tit = bool(panel.z_axis is not None and str(panel.z_axis.label or "").strip())
        right_cb_res = (
            max(
                1.35 * sx_pg_f,
                _compute_colorbar_right_margin_in(
                    has_title=has_bub_tit,
                    tick_pt=float(spec["tick_label_pt"]) * 0.85,
                    title_pt=float(spec["axis_title_pt"]) * 0.85,
                    max_tick_chars=5,
                ),
            )
            if has_bub_cb
            else 0.0
        )
        w_f = max(1.60, min(float(spec["box_rect_w_in"]), pw - left_f - right_cb_res if has_bub_cb else (base_right_f - left_f)))
        box_in = (
            round(left_f, 3),
            float(spec["box_rect_top_in"]),
            round(w_f, 3),
            float(spec["box_rect_h_in"]),
        )
    elif has_bub_cb:
        has_bub_tit = bool(panel.z_axis is not None and str(panel.z_axis.label or "").strip())
        cb_res_in = max(
            1.35 * (pw / 10.40),
            _compute_colorbar_right_margin_in(
                has_title=has_bub_tit,
                tick_pt=float(spec["tick_label_pt"]) * 0.85,
                title_pt=float(spec["axis_title_pt"]) * 0.85,
                max_tick_chars=5,
            ),
        )
        left_b = float(spec["box_rect_left_in"])
        max_w_b = max(1.5, pw - left_b - cb_res_in)
        box_in = (
            left_b,
            float(spec["box_rect_top_in"]),
            round(min(float(spec["box_rect_w_in"]), max_w_b), 4),
            float(spec["box_rect_h_in"]),
        )
    else:
        box_in = (
            float(spec["box_rect_left_in"]),
            float(spec["box_rect_top_in"]),
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
        )
    if str(panel.legend_style or "").strip().lower() in ("shared_band", "above_frame") and not has_linked_top:
        est_n_series = sum(len(ly.series) for ly in panel.layers)
        min_top_frac = 0.195 if (pw < 5.0 and est_n_series >= 3) else 0.155
        min_top_in = round(ph * min_top_frac, 4)
        if box_in[1] < min_top_in:
            delta_top = min_top_in - box_in[1]
            box_in = (
                box_in[0],
                min_top_in,
                box_in[2],
                round(max(ph * 0.45, box_in[3] - delta_top), 4),
            )
    ob.set_graph_page_inches(gp, pw, ph)
    rect_for_leg = ot.rect_in_to_page_pct(*box_in, pw, ph)

    wb = op.new_book("w", lname=f"{page_lname}_Book")
    used_sheets: set[str] = set()
    gl = gp[0]

    all_leg: List[Tuple[Any, ...]] = []
    for ly in panel.layers:
        all_leg.extend(_plot_layer_into_glayer(op, gp, gl, 1, ly, panel, wb, used_sheets, pal_tmp_dir))

    # Re-assert canvas inches after plotting (some Origin statistical templates reset page dimensions)
    ob.set_graph_page_inches(gp, pw, ph)

    has_stacked_100 = any(ly.mark == "bar_stacked_100pct" for ly in panel.layers if ly.y_axis == "y1")
    has_stat = any(ly.mark in ("stat_distribution", "stat_box_jitter", "violin_box") for ly in panel.layers)
    n_leg = len(all_leg)
    want_leg = (panel.legend_style != "none") and bool(all_leg)
    use_interior_top_leg = _should_use_interior_top_legend(panel, n_leg, allow_mark_auto=True) or (
        want_leg
        and _should_auto_promote_crowded_interior_top(
            panel,
            rect_pct=rect_for_leg,
            page_w_in=pw,
            page_h_in=ph,
            base_legend_pt=float(spec["legend_pt"]),
            all_leg=all_leg,
        )
    )

    x_bounds, y_bounds = _apply_single_axis_layer_style(
        op,
        gp,
        gl,
        1,
        panel,
        rect_pct=rect_for_leg,
        rect_in=box_in,
        axis_title_pt=float(spec["axis_title_pt"]),
        tick_label_pt=float(spec["tick_label_pt"]),
        reserve_top_legend_space=(use_interior_top_leg and not panel.equal_aspect),
        compose_unit_in_title=(panel.y2_axis is None and panel.x_axis.linked_top is None),
        wb=wb,
        used_sheets=used_sheets,
    )

    use_clamped_100_ticks = bool(
        has_stacked_100
        and not panel.y1_axis.invert
        and not bool(getattr(panel.y1_axis, "tick_positions", None))
    )
    if use_clamped_100_ticks:
        top_100 = (
            float(max(panel.y1_axis.limits))
            if panel.y1_axis.limits is not None
            else (138.0 if want_leg else 100.0)
        )
        eff_100 = ob.apply_clamped_0_100_y_ticks(
            op,
            gp,
            gl,
            1,
            wb,
            used_sheets,
            x_bounds[0],
            x_bounds[1],
            ylim_top=top_100,
            max_tick_val=100.0,
            step_val=20.0,
            tick_pt=float(spec["tick_label_pt"]),
        )
        y_bounds = (0.0, eff_100)

    top_leg_res_pct = 4.2
    if use_interior_top_leg and want_leg:
        est_top_sp = _estimate_panel_legend_block(
            panel,
            rect_pct=rect_for_leg,
            page_w_in=pw,
            page_h_in=ph,
            base_legend_pt=float(spec["legend_pt"]),
            horizontal=True,
            all_leg=all_leg,
        )
        top_leg_res_pct = max(9.5, float(est_top_sp.get("height_pct") or 8.0) + 3.6)

    if panel.guides:
        _render_guides_into_glayer(
            op,
            gp,
            gl,
            1,
            panel.guides,
            wb,
            used_sheets,
            x_bounds,
            y_bounds,
            rect_pct=rect_for_leg,
            invert_x=panel.x_axis.invert,
            invert_y=panel.y1_axis.invert,
            log_x=(panel.x_axis.scale == "log10"),
            log_y=(panel.y1_axis.scale == "log10"),
            top_reserved_pct=top_leg_res_pct,
        )

    pt_callouts = panel.meta.get("point_callouts")
    if isinstance(pt_callouts, list) and pt_callouts:
        _render_point_callouts_into_glayer(
            op,
            gp,
            gl,
            1,
            pt_callouts,
            wb,
            used_sheets,
            x_bounds,
            y_bounds,
            rect_for_leg,
            invert_x=panel.x_axis.invert,
            log_x=(panel.x_axis.scale == "log10"),
            log_y=(panel.y1_axis.scale == "log10"),
            top_reserved_pct=(8.5 if use_interior_top_leg else 4.2),
        )

    # Re-lock exact axis bounds after guide/leader `add_plot` calls (prevents ViolinBox / template auto-rescale drift!)
    if not use_clamped_100_ticks:
        ob.activate_layer(op, gp, 1)
        xf0, xf1 = (x_bounds[1], x_bounds[0]) if panel.x_axis.invert else (x_bounds[0], x_bounds[1])
        yf0, yf1 = (y_bounds[1], y_bounds[0]) if panel.y1_axis.invert else (y_bounds[0], y_bounds[1])
        gl.set_xlim(xf0, xf1)
        gl.set_ylim(yf0, yf1)
        has_forest_sp = any(ly.mark in ("forest_ci", "dumbbell_slope") for ly in panel.layers)
        is_cat_x_sp = ((panel.x_axis.axis_kind == "categorical") or has_stat or any(ly.mark == "bar_dot_error" for ly in panel.layers)) and not has_forest_sp
        is_cat_y_sp = (panel.y1_axis.axis_kind == "categorical") or has_forest_sp
        lt_relock: List[str] = []
        if is_cat_x_sp:
            lt_relock.append("layer.x.inc=1;")
        else:
            lt_relock.append(f"layer.x.from={xf0}; layer.x.to={xf1};")
        if is_cat_y_sp:
            lt_relock.append(f"layer.y.inc={-1 if panel.y1_axis.invert else 1};")
        else:
            lt_relock.append(f"layer.y.from={yf0}; layer.y.to={yf1};")
        gl.lt_exec(" ".join(lt_relock))
        _apply_axis_breaks_if_any(gl, panel, x_bounds, y_bounds)
        _rebind_custom_quantitative_ticks(op, gp, gl, 1, panel=panel)
        has_km_sp = any(ly.mark == "km_step" for ly in panel.layers)
        if has_km_sp and not panel.y1_axis.invert and panel.y1_axis.scale != "log10":
            km_cap = 100.0 if y_bounds[1] > 2.5 else 1.0
            if y_bounds[0] <= 0.0 < km_cap < y_bounds[1]:
                km_step = 20.0 if km_cap > 2.5 else 0.2
                km_tks = [round(i * km_step, 4) for i in range(int(round(km_cap / km_step)) + 1)]
                km_sh = ob.unique_origin_short_name("KMYTicks", used_sheets, default="KMTks")
                wks_kmt = wb.add_sheet(km_sh)
                wks_kmt.cols = 1
                wks_kmt.from_list(0, km_tks, lname="SurvivalTicks", axis="Y")
                oc.set_axis_ticks_dataset(
                    op, gp.name, 0, axis="y", dataset_range=f"[{wb.name}]{wks_kmt.name}!A"
                )

    # Nonlinear Formula-Linked Top X Axis (`panel.x_axis.linked_top`)
    if has_linked_top and isinstance(linked_top, dict):
        _attach_linked_top_x_axis(op, gp, gl, panel, x_bounds, box_in, pw, ph, spec)

    if panel.insets:
        _render_insets_for_panel(op, gp, gl, 1, panel, wb, used_sheets, pal_tmp_dir, x_bounds, y_bounds)
        if panel.equal_aspect and panel.insets:
            _draw_zoom_connectors(op, gp, gl, 1, panel, panel.insets, x_bounds, y_bounds, wb, used_sheets)

    # Configure main layer custom legend STRICTLY INSIDE plot box via unified policy!
    chosen_leg_corner = _configure_panel_main_legend(
        op,
        gp,
        gl,
        panel,
        all_leg,
        x_bounds,
        y_bounds,
        rect_for_leg,
        use_interior_top=use_interior_top_leg,
        page_h_in=ph,
        base_legend_pt=float(spec["legend_pt"]),
    )
    _ = chosen_leg_corner

    # Kaplan-Meier Aligned `Number at risk` Table + `Log-rank p / HR` Summary Block
    if has_at_risk and at_risk_tbl is not None:
        ink_ar = ot.hex_to_origin_rgb_int("#111111")
        times_ar = [float(t) for t in at_risk_tbl["times"]]
        rows_ar = list(at_risk_tbl["rows"])
        n_arms_ar = max(1, len(rows_ar))
        arm_color_lookup = {
            str(s.name): ot.normalize_hex(s.color or "#111111")
            for ly in panel.layers
            for s in ly.series
        }
        fb_ar_cols = [ot.normalize_hex(ent[2]) for ent in all_leg] if all_leg else ["#2B6CB0", "#D84B5C", "#2F855A"]
        hdr_fs = min(float(spec["callout_pt"]), 18.5 * sy_pg)
        cnt_fs = min(float(spec["tick_label_pt"]) * 0.80, 18.5 * sy_pg)
        max_arm_ch = max((len(str(r.get("name", ""))) for r in rows_ar), default=8)
        upi_ar = ob._origin_units_per_inch(spec)
        avail_arm_w_in = max(0.55 * (pw / 10.4), pw * ((rect_for_leg[0] - 5.4) / 100.0))
        fit_arm_fs = (avail_arm_w_in * upi_ar) / max(0.54 * max_arm_ch, 1.0)
        arm_lbl_fs = min(cnt_fs * 0.86, 15.0 * sy_pg, max(5.5 if ph < 4.8 else 12.0, fit_arm_fs))

        lx_hdr_pct = max(2.2, rect_for_leg[0] - min(rect_for_leg[0] - 2.2, (0.54 * max_arm_ch * arm_lbl_fs / upi_ar / pw) * 100.0 + 3.2))
        y_hdr_pct = ((5.72 * sy_pg) / ph) * 100.0
        ob.add_page_text_label(
            op, gp, gl, 1, "AtRiskHdr", "Number at risk",
            lx_hdr_pct, y_hdr_pct, fontsize=hdr_fs, color_int=ink_ar, pos_scatter=2, format_math=False,
        )
        row_dy_in = min(0.44, 1.24 / float(n_arms_ar))
        x_span_ar = max(x_bounds[1] - x_bounds[0], 1e-6)
        for r_idx, r_dict in enumerate(rows_ar):
            arm_nm = str(r_dict.get("name", f"Arm {r_idx+1}"))
            arm_hex = ot.normalize_hex(str(r_dict.get("color") or arm_color_lookup.get(arm_nm, fb_ar_cols[r_idx % len(fb_ar_cols)])))
            arm_int = ot.hex_to_origin_rgb_int(arm_hex)
            y_row_pct = (((6.18 + r_idx * row_dy_in) * sy_pg) / ph) * 100.0
            ob.add_page_text_label(
                op, gp, gl, 1, f"AtRiskArm_{r_idx+1}", arm_nm,
                rect_for_leg[0] - 3.2, y_row_pct, fontsize=arm_lbl_fs, color_int=arm_int, pos_scatter=1, format_math=False,
            )
            for t_idx, (t_val, c_val) in enumerate(zip(times_ar, r_dict.get("counts", []))):
                xf_t = (t_val - x_bounds[0]) / x_span_ar
                if -0.02 <= xf_t <= 1.02:
                    xp_cnt = rect_for_leg[0] + xf_t * rect_for_leg[2]
                    ob.add_page_text_label(
                        op, gp, gl, 1, f"AtRiskCnt_{r_idx+1}_{t_idx+1}", f"{int(c_val)}",
                        xp_cnt, y_row_pct, fontsize=cnt_fs, color_int=ink_ar, pos_scatter=0, format_math=False,
                    )

    km_sum_lines = panel.meta.get("km_summary_lines")
    if isinstance(km_sum_lines, list) and km_sum_lines:
        sum_fs = min(float(spec["callout_pt"]) * 0.80, 16.0 * sy_pg)
        sum_ink = ot.hex_to_origin_rgb_int("#1E293B")
        line_dy_pct = max(3.4, (0.33 * sy_pg / ph) * 100.0)
        # Check lower-left occupancy (`fx < 0.46, fy < 0.36`): KM curves start at `(0, 1.0)` top-left, so lower-left is almost always pristine!
        ll_hits = 0
        for ly_k in panel.layers:
            for s_k in ly_k.series:
                for xv_k, yv_k in zip(s_k.x or [], s_k.y or []):
                    if isinstance(xv_k, (int, float)) and isinstance(yv_k, (int, float)):
                        fx_k = ob._map_data_to_frac(float(xv_k), x_bounds[0], x_bounds[1], panel.x_axis.invert, False)
                        fy_k = ob._map_data_to_frac(float(yv_k), y_bounds[0], y_bounds[1], False, False)
                        if fx_k < 0.36 and fy_k < 0.24:
                            ll_hits += 1
        if ll_hits == 0 and chosen_leg_corner != "corner_lower_left":
            _h_leg = max(rect_for_leg[3], 1e-6)
            sx_pct = rect_for_leg[0] + 0.035 * rect_for_leg[2]
            sy0_pct = rect_for_leg[1] + _h_leg * (1.0 - (0.15 if len(km_sum_lines) <= 2 else 0.19))
            pos_km = 2
        else:
            sx_pct = rect_for_leg[0] + rect_for_leg[2] - 2.2
            leg_offset_pct = (
                (len(all_leg) * 4.8 + 5.5)
                if chosen_leg_corner == "corner_upper_right"
                else (11.5 if use_interior_top_leg else 4.5)
            )
            sy0_pct = rect_for_leg[1] + leg_offset_pct
            pos_km = 1
        for k_li, k_txt in enumerate(km_sum_lines):
            ob.add_page_text_label(
                op, gp, gl, 1, f"KMSum_{k_li+1}", _format_origin_guide_text(str(k_txt)),
                sx_pct, sy0_pct + k_li * line_dy_pct, fontsize=sum_fs, color_int=sum_ink, pos_scatter=pos_km, format_math=False,
            )

    if has_bub_cb and panel.z_axis is not None:
        ob.activate_layer(op, gp, 1)
        y_cap_cmd = " layer.y.maxTicks=6;" if panel.y1_axis.axis_kind != "categorical" else ""
        gl.lt_exec(f"layer.x.label.rotate=0; layer.x.maxTicks=6;{y_cap_cmd}")
        bub_c_lo, bub_c_hi = 0.0, 1.0
        for ly_b in panel.layers:
            if ly_b.mark == "bubble_4d" and ly_b.series:
                sb0 = ly_b.series[0]
                c_raw_b = sb0.meta.get("c_limits")
                c_v_b = [float(v) for v in (sb0.meta.get("color_values") or [])]
                if isinstance(c_raw_b, (list, tuple)) and len(c_raw_b) == 2:
                    bub_c_lo, bub_c_hi = float(min(c_raw_b)), float(max(c_raw_b))
                elif c_v_b:
                    bub_c_lo, bub_c_hi = min(c_v_b), max(c_v_b)
                break
        dec_bub = _clean_colorbar_decimals(bub_c_lo, bub_c_hi)
        face_dw_b = int(ob.get_font_face_dword(op, str(spec.get("font_family") or "Times New Roman")))
        f_id_b = ob.get_font_id(op)
        bold_b = int(spec["bold_int"])
        ink_b = ot.hex_to_origin_rgb_int("#111111")
        z_raw_b = str(panel.z_axis.label or "").strip()
        z_rich_b = ob.prepare_plot_label_rich_text(
            cg.compose_axis_title_unit(z_raw_b, panel.z_axis.unit), format_math=True
        ) if z_raw_b else ""
        comp_cb_tk = ob._compute_compensated_layer_pt(op, gp, 1, float(spec["tick_label_pt"]) * 0.85)
        comp_cb_tit = ob._compute_compensated_layer_pt(op, gp, 1, float(spec["axis_title_pt"]) * 0.85)
        oc.style_native_colorscale(
            op,
            gp.name,
            0,
            left_pct_of_layer=103.5,
            top_pct_of_layer=0.0,
            height_pct_of_layer=100.0,
            bar_thickness_pct=68.0,
            tick_pt=comp_cb_tk,
            title_pt=comp_cb_tit,
            face_dword=face_dw_b,
            font_id=f_id_b,
            bold_int=bold_b,
            ink_int=ink_b,
            border_width=float(spec["inset_box_lw_pt"]),
            title_rich=z_rich_b,
            dec_places=dec_bub,
            gl_fallback=gl,
        )

    _sp_auto_pad = bool((use_interior_top_leg and not panel.equal_aspect) or has_stacked_100 or panel.equal_aspect)
    _sp_targets: List[Dict[str, Any]] = [
        _norm_axis_target(
            1,
            "x",
            invert=bool(panel.x_axis.invert),
            scale=("log10" if panel.x_axis.scale == "log10" else "linear"),
            limits=(None if panel.equal_aspect else panel.x_axis.limits),
        ),
        _norm_axis_target(
            1,
            "y",
            invert=bool(panel.y1_axis.invert),
            scale=("log10" if panel.y1_axis.scale == "log10" else "linear"),
            limits=panel.y1_axis.limits,
            auto_padded=_sp_auto_pad,
        ),
    ]
    _record_graph_render_meta(
        gp.name,
        {panel.panel_id: {"primary": 1, "y2": None, "geometry_target_in": None}},
        _sp_targets,
    )
    return gp


def _compute_grid_cell_rect_pct(
    panel: cg.PanelSpec,
    nrows: int,
    ncols: int,
    width_ratios: Sequence[float],
    height_ratios: Sequence[float],
) -> Tuple[float, float, float, float]:
    tot_w = sum(width_ratios) or float(ncols)
    tot_h = sum(height_ratios) or float(nrows)
    usable_w = 90.0
    usable_h = 88.0
    margin_l = 6.0
    margin_t = 6.0

    col_starts = [margin_l]
    for r in width_ratios:
        col_starts.append(col_starts[-1] + usable_w * (float(r) / tot_w))
    row_starts = [margin_t]
    for r in height_ratios:
        row_starts.append(row_starts[-1] + usable_h * (float(r) / tot_h))

    c0, c1 = panel.col, min(ncols, panel.col + panel.col_span)
    r0, r1 = panel.row, min(nrows, panel.row + panel.row_span)
    cell_l = col_starts[c0]
    cell_w = col_starts[c1] - cell_l
    cell_t = row_starts[r0]
    cell_h = row_starts[r1] - cell_t

    has_y2 = panel.y2_axis is not None and any(ly.y_axis == "y2" for ly in panel.layers)
    pad_l = cell_w * 0.17
    pad_r = cell_w * (0.16 if has_y2 else 0.06)
    pad_t = cell_h * 0.14
    pad_b = cell_h * 0.18
    return (cell_l + pad_l, cell_t + pad_t, max(10.0, cell_w - pad_l - pad_r), max(10.0, cell_h - pad_t - pad_b))


def _render_multi_panel_composite_page(
    op: Any,
    fig_spec: cg.FigureSpec,
    page_lname: str,
    pal_tmp_dir: Path,
    *,
    layout_plan: Optional[Any] = None,
) -> Any:
    nr, nc = fig_spec.nrows, fig_spec.ncols
    gp = op.new_graph(lname=page_lname)
    for _ck_k in [k for k in _CUSTOM_TICK_BINDINGS if k[0] == str(gp.name)]:
        _CUSTOM_TICK_BINDINGS.pop(_ck_k, None)
    spec = ob.get_active_spec()
    layout_spec = getattr(fig_spec, "layout", None)

    if layout_plan is not None:
        page_w = float(layout_plan.page_w_in)
        page_h = float(layout_plan.page_h_in)
    else:
        page_w = max(8.6, 5.8 * nc)
        page_h = max(5.6, 4.8 * nr)
    ob.set_graph_page_inches(gp, page_w, page_h)

    wb = op.new_book("w", lname=f"{page_lname}_GridBook")
    used_sheets: set[str] = set()
    lay_counter = 0

    if layout_plan is not None:
        ax_pt_use, tk_pt_use, leg_pt_use, tag_pt_use = _resolve_layout_font_pts(
            spec, nr, nc, layout_plan.placements
        )
        legend_mode = str(getattr(layout_spec, "legend", "per_panel") or "per_panel").strip().lower()
        panel_tags_mode = str(getattr(layout_spec, "panel_tags", "top_left") or "top_left").strip().lower()
        shared_x_title = getattr(layout_spec, "shared_x_title", None)
        shared_y_title = getattr(layout_spec, "shared_y_title", None)
    else:
        ax_pt_use, tk_pt_use, leg_pt_use, tag_pt_use = 17.5, 14.0, 12.5, 19.0
        legend_mode = "per_panel"
        panel_tags_mode = "top_left"
        shared_x_title = None
        shared_y_title = None

    shared_leg_all: List[Tuple[Any, ...]] = []
    bold_i = int(spec["bold_int"])
    f_id = ob.get_font_id(op)
    minor_lin = max(0, int(spec.get("minor_ticks_linear", 1)))
    minor_log = max(0, int(spec.get("minor_ticks_log", 8)))
    tag_case = str(spec.get("panel_tag_case", "paren_lower"))
    snapped_comp = _snap_layout_rects_for_origin(layout_plan) if layout_plan is not None else {}
    dual_y_pids = {
        p.panel_id
        for p in fig_spec.panels
        if p.y2_axis is not None and any(ly.y_axis == "y2" for ly in p.layers)
    }
    comp_panel_layers: Dict[str, Dict[str, Any]] = {}
    comp_axis_targets: List[Dict[str, Any]] = []

    # Pre-solve shared-Y dual-Y zero alignment across ALL panels using exact renderer `_infer_panel_xy_bounds`
    # (so below-labels, negative bars, error bars, and shared-Y groups stay 100% consistent with zero divergence!).
    pre_aligned_y1: Dict[int, Tuple[float, float]] = {}
    pre_aligned_y2: Dict[int, Tuple[float, float]] = {}
    pre_aligned_y1_step: Dict[int, Optional[float]] = {}
    _mp_y_groups: Dict[str, List[int]] = {}
    for _pi, _pobj in enumerate(fig_spec.panels):
        _pl_i = layout_plan.placement_by_id(_pobj.panel_id) if layout_plan is not None else None
        _gk = (
            str(_pl_i.y1_plan.share_group)
            if (_pl_i is not None and _pl_i.y1_plan.share_group is not None)
            else f"__solo_{_pi}"
        )
        _mp_y_groups.setdefault(_gk, []).append(_pi)
    for _grp_pis in _mp_y_groups.values():
        _grp_panels_r = [fig_spec.panels[_pi] for _pi in _grp_pis]
        if any(_pg.y1_axis.scale == "log10" for _pg in _grp_panels_r):
            continue
        _y1_invs_r = {bool(_pg.y1_axis.invert) for _pg in _grp_panels_r}
        if len(_y1_invs_r) > 1:
            continue
        _y1_inv_r = next(iter(_y1_invs_r))
        _y2_pairs_r: List[Tuple[int, Tuple[float, float]]] = []
        for _pi in _grp_pis:
            _pg = fig_spec.panels[_pi]
            if (
                _pg.align_zero
                and _pg.y2_axis is not None
                and _pg.y2_axis.scale != "log10"
                and bool(_pg.y2_axis.invert) == _y1_inv_r
                and any(ly.y_axis == "y2" for ly in _pg.layers)
            ):
                if _pg.y2_axis.limits is not None:
                    _y2_bi = (float(min(_pg.y2_axis.limits)), float(max(_pg.y2_axis.limits)))
                else:
                    _, _y2_bi = _infer_panel_xy_bounds(_pg, y_axis_filter="y2", reserve_top_legend_space=False)
                _y2_pairs_r.append((_pi, _y2_bi))
        if not _y2_pairs_r:
            continue
        _pl0 = layout_plan.placement_by_id(_grp_panels_r[0].panel_id) if layout_plan is not None else None
        if _pl0 is not None and _pl0.y1_plan.limits is not None:
            _y1_start_r = (float(min(_pl0.y1_plan.limits)), float(max(_pl0.y1_plan.limits)))
        elif _grp_panels_r[0].y1_axis.limits is not None:
            _y1_start_r = (
                float(min(_grp_panels_r[0].y1_axis.limits)),
                float(max(_grp_panels_r[0].y1_axis.limits)),
            )
        else:
            _y1_infs = [_infer_panel_xy_bounds(_pg, y_axis_filter="y1", reserve_top_legend_space=False)[1] for _pg in _grp_panels_r]
            _y1_start_r = (min(b[0] for b in _y1_infs), max(b[1] for b in _y1_infs))
        _y1_fin_r, _y2_fins_r = ls.align_shared_y1_with_y2_zero_bounds(
            _y1_start_r, [b for _, b in _y2_pairs_r]
        )
        _grp_explicit_step = next(
            (float(_pg.y1_axis.major_step) for _pg in _grp_panels_r if _pg.y1_axis.major_step is not None),
            None,
        )
        if _grp_explicit_step is not None:
            _y1_step_fin = _grp_explicit_step
        elif _pl0 is not None and _pl0.y1_plan.limits is not None and ls.axis_limits_match(_pl0.y1_plan.limits, _y1_fin_r):
            _y1_step_fin = _pl0.y1_plan.major_step
        else:
            _y1_step_fin = abs(float(ot.compute_nice_axis_range(_y1_fin_r[0], _y1_fin_r[1], axis_kind="quantitative")["inc"]))
        for _pi in _grp_pis:
            pre_aligned_y1[_pi] = _y1_fin_r
            pre_aligned_y1_step[_pi] = _y1_step_fin
        for (_pi, _), _y2_fi in zip(_y2_pairs_r, _y2_fins_r):
            pre_aligned_y2[_pi] = _y2_fi

    for p_idx, panel in enumerate(fig_spec.panels):
        pl = layout_plan.placement_by_id(panel.panel_id) if layout_plan is not None else None
        if pl is not None:
            rect_in, rect = snapped_comp.get(
                panel.panel_id, (tuple(float(v) for v in pl.rect_in), tuple(float(v) for v in pl.rect_pct))
            )
        else:
            rect_in = None
            rect = _compute_grid_cell_rect_pct(panel, nr, nc, fig_spec.width_ratios, fig_spec.height_ratios)

        gl_p = gp[0] if lay_counter == 0 else gp.add_layer(0)
        lay_counter += 1
        cur_lay_num = lay_counter
        ob.activate_layer(op, gp, cur_lay_num)

        leg_p: List[Tuple[Any, ...]] = []
        y2_layers = [ly for ly in panel.layers if ly.y_axis == "y2"]
        y1_layers = [ly for ly in panel.layers if ly.y_axis == "y1"] or [ly for ly in panel.layers if ly.y_axis != "y2"] or panel.layers
        has_dual_y = bool(layout_plan is not None and panel.y2_axis is not None and y2_layers)

        mplot_2d_post: List[Tuple[Any, cg.LayerSpec, cg.SeriesSpec, Path, float, float, float, float, float, float]] = []
        for ly in y1_layers:
            if ly.mark in ("contour_pseudocolor", "matrix_heatmap"):
                mat_s = ly.series[0]
                z_np = np.asarray(mat_s.matrix_z, dtype=float)
                z_lo_mp, z_hi_mp = _resolve_contour_2d_z_range(z_np, panel, ly)
                mb = op.new_book("m", lname=f"{page_lname}_{panel.panel_id}_M")
                ms = mb[0]
                ms_raw = mb.add_sheet("RawMatrix" if ly.mark == "matrix_heatmap" else "RawField")
                ms_raw.from_np(z_np)
                xa = [float(v) for v in mat_s.matrix_x] if mat_s.matrix_x else [1.0, float(z_np.shape[1])]
                ya_num = (
                    [float(v) for v in mat_s.matrix_y]
                    if (mat_s.matrix_y and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in mat_s.matrix_y))
                    else [float(i + 1) for i in range(z_np.shape[0])]
                )
                x1_mp, x2_mp = float(xa[0]), float(xa[-1])
                y1_mp, y2_mp = float(ya_num[0]), float(ya_num[-1])
                ms_raw.xymap = (x1_mp, x2_mp, y1_mp, y2_mp)
                z_clip_mp = np.clip(z_np, z_lo_mp, z_hi_mp)
                st_lbls_mp = mat_s.meta.get("state_labels") or mat_s.meta.get("matrix_y_labels") or panel.y1_axis.categories
                has_y_lbls_mp = bool(
                    ly.mark != "matrix_heatmap"
                    and st_lbls_mp
                    and len(st_lbls_mp) == z_np.shape[0]
                    and np.allclose(ya_num, np.arange(1, z_np.shape[0] + 1, dtype=float))
                )
                if ly.mark == "matrix_heatmap":
                    z_use = np.round(z_clip_mp, 2)
                    y_lo_mp, y_hi_mp = y1_mp, y2_mp
                else:
                    z_use, y_lo_mp, y_hi_mp = _prepare_contour_2d_render_matrix(
                        z_clip_mp,
                        has_y_lbls=has_y_lbls_mp,
                        hide_contour_lines=bool(ly.hide_contour_lines),
                        y1=y1_mp,
                        y2=y2_mp,
                    )
                ms.from_np(z_use)
                ms.xymap = (x1_mp, x2_mp, y_lo_mp, y_hi_mp)
                ob.activate_layer(op, gp, cur_lay_num)
                pcode = 105 if ly.mark == "matrix_heatmap" else (220 if ly.hide_contour_lines else 226)
                pc = gl_p.add_mplot(ms, 0, type=pcode)
                pal_f = pal_tmp_dir / f"{gp.name}_p{p_idx}.pal"
                _apply_2d_mplot_colormap_and_zlevels(pc, ly, pal_f, z_lo_mp, z_hi_mp)
                mplot_2d_post.append((pc, ly, mat_s, pal_f, z_lo_mp, z_hi_mp, x1_mp, x2_mp, y1_mp, y2_mp))
            else:
                for e_y1 in _plot_layer_into_glayer(op, gp, gl_p, cur_lay_num, ly, panel, wb, used_sheets, pal_tmp_dir):
                    leg_p.append((f"{cur_lay_num}.{e_y1[0]}", *e_y1[1:]))

        can_auto_top_mp = (
            legend_mode not in ("shared_top", "shared_bottom", "none")
            and panel.legend_style != "none"
            and bool(leg_p)
            and (pl is None or pl.y1_plan.share_group is None)
        )
        auto_itop_mp = bool(
            can_auto_top_mp
            and (
                _should_use_interior_top_legend(
                    panel,
                    len(leg_p),
                    allow_mark_auto=bool(panel.y1_axis.limits is None),
                )
                or _should_auto_promote_crowded_interior_top(
                    panel,
                    rect_pct=rect,
                    page_w_in=page_w,
                    page_h_in=page_h,
                    base_legend_pt=leg_pt_use,
                    all_leg=leg_p,
                )
            )
        )
        y1_plan_eff = pl.y1_plan if pl is not None else None
        if auto_itop_mp and y1_plan_eff is not None and panel.y1_axis.limits is None:
            _, y_itop_b = _infer_panel_xy_bounds(
                panel,
                y_axis_filter="y1",
                reserve_top_legend_space=True,
                rect_pct=rect,
                page_w_in=page_w,
                page_h_in=page_h,
                base_legend_pt=leg_pt_use,
                all_leg=leg_p,
            )
            y1_plan_eff = ls.AxisPlan(
                share_group=y1_plan_eff.share_group,
                limits=y_itop_b,
                major_step=(None if getattr(y1_plan_eff, "tick_positions", None) else ob.compute_nice_linear_step(y_itop_b[0], y_itop_b[1], max_ticks=5)),
                invert=y1_plan_eff.invert,
                scale=y1_plan_eff.scale,
                label_mode=y1_plan_eff.label_mode,
                show_title=y1_plan_eff.show_title,
                tick_positions=getattr(y1_plan_eff, "tick_positions", None),
                tick_labels=getattr(y1_plan_eff, "tick_labels", None),
            )

        y2_aligned_pre: Optional[Tuple[float, float]] = pre_aligned_y2.get(p_idx)
        if p_idx in pre_aligned_y1:
            _y1_pa = pre_aligned_y1[p_idx]
            _y1_step_pa = pre_aligned_y1_step.get(p_idx)
            if y1_plan_eff is not None:
                if auto_itop_mp and y1_plan_eff.share_group is None and y1_plan_eff.limits is not None and y2_aligned_pre is not None:
                    _y1_pa, y2_aligned_pre = ls.align_dual_y_zero_bounds(y1_plan_eff.limits, y2_aligned_pre)
                    if panel.y1_axis.major_step is None:
                        _y1_step_pa = abs(float(ot.compute_nice_axis_range(_y1_pa[0], _y1_pa[1], axis_kind="quantitative")["inc"]))
                y1_plan_eff = ls.AxisPlan(
                    share_group=y1_plan_eff.share_group,
                    limits=_y1_pa,
                    major_step=(None if getattr(y1_plan_eff, "tick_positions", None) else (_y1_step_pa if _y1_step_pa is not None else y1_plan_eff.major_step)),
                    invert=y1_plan_eff.invert,
                    scale=y1_plan_eff.scale,
                    label_mode=y1_plan_eff.label_mode,
                    show_title=y1_plan_eff.show_title,
                    tick_positions=getattr(y1_plan_eff, "tick_positions", None),
                    tick_labels=getattr(y1_plan_eff, "tick_labels", None),
                )
            elif panel.y1_axis.limits is None or y2_aligned_pre is not None:
                y1_plan_eff = ls.AxisPlan(
                    share_group=None,
                    limits=_y1_pa,
                    major_step=_y1_step_pa,
                    invert=bool(panel.y1_axis.invert),
                    scale=str(panel.y1_axis.scale or "linear"),
                    label_mode="show",
                    show_title=True,
                )

        x_b, y_b = _apply_single_axis_layer_style(
            op,
            gp,
            gl_p,
            cur_lay_num,
            panel,
            rect_pct=rect,
            rect_in=rect_in,
            axis_title_pt=ax_pt_use,
            tick_label_pt=tk_pt_use,
            x_plan=(pl.x_plan if pl is not None else None),
            y1_plan=y1_plan_eff,
            reserve_top_legend_space=auto_itop_mp,
            show_x_title=(not bool(shared_x_title)),
            show_y_title=(not bool(shared_y_title)),
            yl_align_group=(pl.yl_align_group if pl is not None else None),
            use_fixed_layer_scale=bool((layout_plan is not None) or spec.get("fixed_layer_scale", False)),
            compose_unit_in_title=(
                panel.y2_axis is None
                and panel.x_axis.linked_top is None
                and fig_spec.mode not in ("multi_track_profile", "bode_dual_panel")
            ),
            wb=wb,
            used_sheets=used_sheets,
        )

        # Finalize multi-panel 2D heatmap / contour bounds, two-pass auto-contrast cell labels (`Color=-9`), & tight `SPECTRUM1`
        for pc_m, ly_m, mat_sm, pal_fm, zlo_m, zhi_m, x1m, x2m, y1m, y2m in mplot_2d_post:
            ob.activate_layer(op, gp, cur_lay_num)
            if ly_m.mark == "matrix_heatmap":
                gl_p.set_xlim(x1m - 0.5, x2m + 0.5)
                gl_p.set_ylim(y2m + 0.5, y1m - 0.5)
                gl_p.lt_exec(
                    "layer.x.inc=1; layer.x.ticks=0; layer.x2.ticks=0; layer.x.minorTicks=0; layer.x.showMinorTicks=0; "
                    "layer.y.inc=-1; layer.y.ticks=0; layer.y2.ticks=0; layer.y.minorTicks=0; layer.y.showMinorTicks=0; "
                    "label -r Legend;"
                )
            _apply_2d_mplot_colormap_and_zlevels(pc_m, ly_m, pal_fm, zlo_m, zhi_m)
            face_dw_mp = int(ob.get_font_face_dword(op, str(spec.get("font_family") or "Times New Roman")))
            if ly_m.mark == "matrix_heatmap" and (ly_m.show_value_labels or mat_sm.show_value_labels):
                raw_hm_c_mp = mat_sm.label_color or ly_m.label_color or "auto_contrast"
                if raw_hm_c_mp == "auto_contrast":
                    hm_c_int_mp = -9
                elif raw_hm_c_mp == "series":
                    hm_c_int_mp = ot.hex_to_origin_rgb_int(mat_sm.color or "#3E86DE")
                else:
                    hm_c_int_mp = ot.hex_to_origin_rgb_int(raw_hm_c_mp)
                req_hm_fs_mp = mat_sm.label_fontsize_pt or ly_m.label_fontsize_pt
                base_hm_fs_mp = float(req_hm_fs_mp) if req_hm_fs_mp is not None else min(20.5, max(6.5, tk_pt_use * 0.92))
                comp_hm_fs_mp = base_hm_fs_mp if (layout_plan is not None) else ob._compute_compensated_layer_pt(
                    op, gp, cur_lay_num, base_hm_fs_mp
                )
                v_fmt_mp = mat_sm.label_format or ly_m.label_format or mat_sm.value_format or "{:.2f}"
                oc.apply_dataplot_label_twopass(
                    pc_m,
                    form=1,
                    format_string=_python_fmt_to_origin_fmt(v_fmt_mp),
                    font_face_dword=face_dw_mp,
                    size_pt=float(comp_hm_fs_mp),
                    bold=bold_i,
                    color_int=hm_c_int_mp,
                    op=op,
                    graph_name=gp.name,
                    layer_idx_0based=cur_lay_num - 1,
                    plot_idx_0based=0,
                )
            avail_r_pct = 100.0 - (float(rect[0]) + float(rect[2]))
            if avail_r_pct >= 4.0:
                gap_mp_pct = min(1.2, max(0.5, 0.22 * avail_r_pct))
                cs_left_mp = 100.0 + (gap_mp_pct / max(float(rect[2]), 1e-6)) * 100.0
                cb_tk_mp = max(5.0, tk_pt_use * 0.82) if (layout_plan is not None) else ob._compute_compensated_layer_pt(
                    op, gp, cur_lay_num, max(6.0, tk_pt_use * 0.85)
                )
                cb_tit_mp = max(5.5, ax_pt_use * 0.82) if (layout_plan is not None) else ob._compute_compensated_layer_pt(
                    op, gp, cur_lay_num, max(6.5, ax_pt_use * 0.85)
                )
                z_rich_mp = (
                    ob.prepare_plot_label_rich_text(panel.z_axis.label, format_math=True)
                    if (panel.z_axis is not None and panel.z_axis.label and avail_r_pct >= 7.5)
                    else ""
                )
                oc.style_native_colorscale(
                    op,
                    gp.name,
                    cur_lay_num - 1,
                    left_pct_of_layer=cs_left_mp,
                    top_pct_of_layer=0.0,
                    height_pct_of_layer=100.0,
                    bar_thickness_pct=(46.0 if avail_r_pct < 7.5 else 68.0),
                    tick_pt=cb_tk_mp,
                    title_pt=cb_tit_mp,
                    face_dword=face_dw_mp,
                    font_id=f_id,
                    bold_int=bold_i,
                    ink_int=ot.hex_to_origin_rgb_int("#111111"),
                    border_width=float(spec["inset_box_lw_pt"]),
                    title_rich=z_rich_mp,
                    dec_places=2,
                    gl_fallback=gl_p,
                )
            else:
                oc.destroy_layer_graph_objects(gl_p, names=("SPECTRUM1", "COLORSCALE"), keep_names=())

        # Dual-Y twin layer inside a LayoutPlan cell at identical physical `rect_in` (`layer.unit=2`)
        y2_lay_num_opt: Optional[int] = None
        gl_y2_opt: Optional[Any] = None
        y2_inv_opt = False
        y2_b_rendered: Optional[Tuple[float, float]] = None
        if has_dual_y and rect_in is not None and panel.y2_axis is not None:
            ob.activate_layer(op, gp, cur_lay_num)
            gl_p.lt_exec("layer.y.showAxes=1; layer.y2.ticks=0;")

            gl_y2 = gp.add_layer(0)
            gl_y2_opt = gl_y2
            lay_counter += 1
            y2_lay_num = lay_counter
            y2_lay_num_opt = y2_lay_num
            y2_inv_opt = bool(panel.y2_axis.invert)
            ob.activate_layer(op, gp, y2_lay_num)
            for ly2 in y2_layers:
                for e_y2 in _plot_layer_into_glayer(op, gp, gl_y2, y2_lay_num, ly2, panel, wb, used_sheets, pal_tmp_dir):
                    leg_p.append((f"{y2_lay_num}.{e_y2[0]}", *e_y2[1:]))

            li2, ti2, wi2, hi2 = rect_in
            comp_tk_y2 = tk_pt_use
            raw_bt = float(panel.box_linewidth_pt or spec["box_lw_pt"])
            bt2 = float(spec["box_lw_pt"]) if abs(raw_bt - 3.0) < 0.05 else raw_bt
            y2_ax = panel.y2_axis
            c_y2_hex = y2_ax.color or "#A02333"
            c_y2_int = ot.hex_to_origin_rgb_int(c_y2_hex)
            x_is_log_p = (pl.x_plan.scale == "log10") if pl is not None else (panel.x_axis.scale == "log10")
            x_inv_p = bool(pl.x_plan.invert) if pl is not None else bool(panel.x_axis.invert)
            y2_is_log = y2_ax.scale == "log10"
            y2_inv = bool(y2_ax.invert)
            y2_font_clause = f"layer.y2.label.font={f_id}; " if f_id > 0 else ""

            y2_tk_cnt = minor_log if y2_is_log else minor_lin
            y2_tk_mask = ot.resolve_origin_tick_bitmask(spec.get("tick_direction", "in"), show_minor=(y2_tk_cnt > 0))
            ob.activate_layer(op, gp, y2_lay_num)
            gl_y2.lt_exec(
                f"layer.unit=2; layer.left={li2}; layer.top={ti2}; layer.width={wi2}; layer.height={hi2}; "
                f"layer.fixed=1; layer.factor=1; "
                f"layer.x.grid.show=0; layer.y.grid.show=0; "
                f"layer.x.type={2 if x_is_log_p else 1}; layer.x.showAxes=0; layer.x.showLabels=0; "
                f"layer.x.ticks=0; layer.x.minorTicks=0; layer.x.showMinorTicks=0; layer.x2.ticks=0; "
                f"layer.y.type={2 if y2_is_log else 1}; layer.y.showAxes=2; layer.y.showLabels=2; "
                f"layer.y.ticks=0; layer.y.minorTicks=0; layer.y.showMinorTicks=0; "
                f"layer.y2.ticks={y2_tk_mask}; layer.y2.minorTicks={y2_tk_cnt}; "
                f"layer.y2.thickness={bt2}; layer.y2.color={c_y2_int}; layer.y2.label.color={c_y2_int}; "
                f"{y2_font_clause}"
                f"layer.y2.label.pt={comp_tk_y2}; layer.y2.label.bold={bold_i};"
            )
            if y2_is_log:
                gl_y2.lt_exec("layer.y2.label.numFormat=2;")
            gl_y2.rescale()

            xf_y2, xt_y2 = (x_b[1], x_b[0]) if x_inv_p else (x_b[0], x_b[1])
            gl_y2.set_xlim(xf_y2, xt_y2)
            gl_y2.lt_exec(f"layer.x.from={xf_y2}; layer.x.to={xt_y2};")

            if y2_aligned_pre is not None:
                y2_b = y2_aligned_pre
            else:
                _, y2_b = _infer_panel_xy_bounds(panel, y_axis_filter="y2", reserve_top_legend_space=False)
                if y2_ax.limits is not None:
                    y2_b = (float(min(y2_ax.limits)), float(max(y2_ax.limits)))
            if (
                panel.align_zero
                and not y2_is_log
                and panel.y1_axis.scale != "log10"
                and bool(panel.y1_axis.invert) == bool(y2_inv)
            ):
                y1_chk_b, y2_b = ls.align_dual_y_zero_bounds(y_b, y2_b)
                if (
                    (y1_plan_eff is None or y1_plan_eff.share_group is None)
                    and not ls.axis_limits_match(y1_chk_b, y_b, scale=panel.y1_axis.scale)
                ):
                    y_b = y1_chk_b
                    ob.activate_layer(op, gp, cur_lay_num)
                    yf_y1_fix, yt_y1_fix = (y_b[1], y_b[0]) if panel.y1_axis.invert else (y_b[0], y_b[1])
                    step_y1_fix = (
                        abs(float(panel.y1_axis.major_step))
                        if (panel.y1_axis.major_step is not None and abs(float(panel.y1_axis.major_step)) > 0)
                        else abs(float(ob.compute_nice_linear_step(y_b[0], y_b[1], max_ticks=5) or 0.0))
                    )
                    inc_y1_cmd = (
                        f" layer.y.inc={(-step_y1_fix if panel.y1_axis.invert else step_y1_fix)};"
                        if step_y1_fix > 0.0
                        else ""
                    )
                    if panel.y1_axis.invert:
                        gl_p.lt_exec(f"layer.y.from={yf_y1_fix}; layer.y.to={yt_y1_fix};{inc_y1_cmd}")
                        gl_p.set_ylim(yf_y1_fix, yt_y1_fix)
                    else:
                        gl_p.set_ylim(yf_y1_fix, yt_y1_fix)
                        gl_p.lt_exec(f"layer.y.from={yf_y1_fix}; layer.y.to={yt_y1_fix};{inc_y1_cmd}")
                    ob.activate_layer(op, gp, y2_lay_num)
            y2_b_rendered = y2_b
            yf_y2, yt_y2 = (y2_b[1], y2_b[0]) if y2_inv else (y2_b[0], y2_b[1])
            has_custom_y2_comp = bool(getattr(y2_ax, "tick_positions", None)) and not y2_is_log
            if has_custom_y2_comp and y2_ax.tick_positions:
                gl_y2.set_ylim(yf_y2, yt_y2)
                gl_y2.lt_exec(f"layer.y.from={yf_y2}; layer.y.to={yt_y2};")
                wb, used_sheets = _apply_custom_quantitative_ticks(
                    op,
                    gp,
                    gl_y2,
                    y2_lay_num,
                    axis="y",
                    tick_positions=y2_ax.tick_positions,
                    tick_labels=y2_ax.tick_labels,
                    wb=wb,
                    used_sheets=used_sheets,
                    comp_tick_pt=comp_tk_y2,
                    font_id=f_id,
                    bold_i=bold_i,
                    ink_int=c_y2_int,
                    show_labels=True,
                    show_ticks=(getattr(y2_ax, "show_ticks", None) is not False),
                    label_show_code=2,
                )
            else:
                if y2_inv:
                    step_y2_pre = (
                        abs(float(y2_ax.major_step))
                        if (y2_ax.major_step is not None and abs(float(y2_ax.major_step)) > 0 and not y2_is_log)
                        else (abs(float(ob.compute_nice_linear_step(y2_b[0], y2_b[1], max_ticks=4) or 0.0)) if not y2_is_log else 0.0)
                    )
                    inc_pre_cmd = f" layer.y.inc={-step_y2_pre};" if step_y2_pre > 0.0 else ""
                    gl_y2.lt_exec(f"layer.y.from={yf_y2}; layer.y.to={yt_y2};{inc_pre_cmd}")
                    gl_y2.set_ylim(yf_y2, yt_y2)
                else:
                    gl_y2.set_ylim(yf_y2, yt_y2)
                    gl_y2.lt_exec(f"layer.y.from={yf_y2}; layer.y.to={yt_y2};")

                step_y2: Optional[float] = None
                if y2_ax.major_step is not None and abs(float(y2_ax.major_step)) > 0 and not y2_is_log:
                    step_y2 = abs(float(y2_ax.major_step))
                elif not y2_is_log:
                    auto_y2 = ob.compute_nice_linear_step(y2_b[0], y2_b[1], max_ticks=4)
                    if auto_y2:
                        step_y2 = abs(float(auto_y2))
                if step_y2 is not None and step_y2 > 0:
                    eff_y2_inc = -step_y2 if y2_inv else step_y2
                    gl_y2.lt_exec(f"layer.y.inc={eff_y2_inc};")

            gl_y2.lt_exec(
                f"layer.unit=2; layer.left={li2}; layer.top={ti2}; layer.width={wi2}; layer.height={hi2};"
            )
            ob.style_origin_native_axis_title(
                gl_y2,
                "YR",
                y2_ax.label or y2_ax.origin_rich_label,
                fontsize=ax_pt_use,
                color_int=c_y2_int,
                op=op,
                gp=gp,
                layer_num_1based=y2_lay_num,
            )
            ob.sanitize_layer_frames_and_grids(
                gl_y2, remove_default_legend=True, op=op, gp=gp, layer_num_1based=y2_lay_num
            )
            g_y2_cell = [g for g in (panel.guides or []) if g.axis == "y2"]
            if g_y2_cell:
                _render_guides_into_glayer(
                    op,
                    gp,
                    gl_y2,
                    y2_lay_num,
                    g_y2_cell,
                    wb,
                    used_sheets,
                    x_b,
                    y2_b,
                    rect_pct=rect,
                    invert_x=x_inv_p,
                    invert_y=y2_inv,
                    log_x=x_is_log_p,
                    log_y=y2_is_log,
                )

        if layout_plan is not None and pl is not None:
            _suppress_touching_seam_end_ticks(
                op,
                gp,
                cur_lay_num,
                pl,
                layout_plan,
                y2_lay_num_1based=y2_lay_num_opt,
                y2_invert=y2_inv_opt,
                dual_y_panel_ids=dual_y_pids,
            )

        comp_panel_layers[panel.panel_id] = {
            "primary": cur_lay_num,
            "y2": y2_lay_num_opt,
            "geometry_target_in": (list(rect_in) if (layout_plan is not None and rect_in is not None) else None),
        }
        _cx_inv = bool(pl.x_plan.invert) if pl is not None else bool(panel.x_axis.invert)
        _cy_inv = bool(pl.y1_plan.invert) if pl is not None else bool(panel.y1_axis.invert)
        _cx_sc = "log10" if ((pl.x_plan.scale if pl is not None else panel.x_axis.scale) == "log10") else "linear"
        _cy_sc = "log10" if ((pl.y1_plan.scale if pl is not None else panel.y1_axis.scale) == "log10") else "linear"
        _cx_lim = (
            pl.x_plan.limits
            if (pl is not None and pl.x_plan.limits is not None)
            else (None if panel.equal_aspect else panel.x_axis.limits)
        )
        _cy_lim = (
            y_b
            if (p_idx in pre_aligned_y1 and (y1_plan_eff is None or y1_plan_eff.share_group is None))
            else (
                y1_plan_eff.limits
                if (y1_plan_eff is not None and y1_plan_eff.limits is not None)
                else (None if panel.equal_aspect else panel.y1_axis.limits)
            )
        )
        comp_axis_targets.extend(
            [
                _norm_axis_target(cur_lay_num, "x", invert=_cx_inv, scale=_cx_sc, limits=_cx_lim),
                _norm_axis_target(cur_lay_num, "y", invert=_cy_inv, scale=_cy_sc, limits=_cy_lim),
            ]
        )
        if y2_lay_num_opt is not None and panel.y2_axis is not None:
            _cy2_lim = (
                y2_b_rendered
                if (
                    y2_b_rendered is not None
                    and panel.align_zero
                    and panel.y2_axis.scale != "log10"
                    and panel.y1_axis.scale != "log10"
                    and bool(panel.y1_axis.invert) == bool(panel.y2_axis.invert)
                )
                else panel.y2_axis.limits
            )
            comp_axis_targets.append(
                _norm_axis_target(
                    y2_lay_num_opt,
                    "y",
                    invert=bool(panel.y2_axis.invert),
                    scale=("log10" if panel.y2_axis.scale == "log10" else "linear"),
                    limits=_cy2_lim,
                )
            )

        g_y1_cell = [g for g in (panel.guides or []) if (not has_dual_y) or g.axis != "y2"]
        if g_y1_cell:
            _render_guides_into_glayer(
                op,
                gp,
                gl_p,
                cur_lay_num,
                g_y1_cell,
                wb,
                used_sheets,
                x_b,
                y_b,
                rect_pct=rect,
                invert_x=(bool(pl.x_plan.invert) if pl is not None else panel.x_axis.invert),
                invert_y=(bool(pl.y1_plan.invert) if pl is not None else panel.y1_axis.invert),
                log_x=((pl.x_plan.scale == "log10") if pl is not None else (panel.x_axis.scale == "log10")),
                log_y=((pl.y1_plan.scale == "log10") if pl is not None else (panel.y1_axis.scale == "log10")),
            )
        pt_call_sub = panel.meta.get("point_callouts")
        if isinstance(pt_call_sub, list) and pt_call_sub:
            _render_point_callouts_into_glayer(
                op,
                gp,
                gl_p,
                cur_lay_num,
                pt_call_sub,
                wb,
                used_sheets,
                x_b,
                y_b,
                rect,
                invert_x=(bool(pl.x_plan.invert) if pl is not None else panel.x_axis.invert),
                log_x=((pl.x_plan.scale == "log10") if pl is not None else (panel.x_axis.scale == "log10")),
                log_y=((pl.y1_plan.scale == "log10") if pl is not None else (panel.y1_axis.scale == "log10")),
            )

        if g_y1_cell or (isinstance(pt_call_sub, list) and pt_call_sub):
            ob.activate_layer(op, gp, cur_lay_num)
            _xf_m0, _xf_m1 = (x_b[1], x_b[0]) if _cx_inv else (x_b[0], x_b[1])
            _yf_m0, _yf_m1 = (y_b[1], y_b[0]) if _cy_inv else (y_b[0], y_b[1])
            gl_p.set_xlim(_xf_m0, _xf_m1)
            gl_p.set_ylim(_yf_m0, _yf_m1)
            gl_p.lt_exec(f"layer.x.from={_xf_m0}; layer.x.to={_xf_m1}; layer.y.from={_yf_m0}; layer.y.to={_yf_m1};")
            _rebind_custom_quantitative_ticks(op, gp, gl_p, cur_lay_num, panel=panel)
        else:
            _rebind_custom_quantitative_ticks(op, gp, gl_p, cur_lay_num, panel=panel)
        if y2_lay_num_opt is not None and gl_y2_opt is not None:
            if y2_b_rendered is not None:
                ob.activate_layer(op, gp, y2_lay_num_opt)
                _yf2_m0, _yf2_m1 = (y2_b_rendered[1], y2_b_rendered[0]) if y2_inv_opt else (y2_b_rendered[0], y2_b_rendered[1])
                gl_y2_opt.set_ylim(_yf2_m0, _yf2_m1)
                gl_y2_opt.lt_exec(f"layer.y.from={_yf2_m0}; layer.y.to={_yf2_m1};")
            _rebind_custom_quantitative_ticks(op, gp, gl_y2_opt, y2_lay_num_opt, panel=None)

        has_st = any(ly.mark in ("bar_stacked", "bar_stacked_100pct") for ly in y1_layers)
        if legend_mode in ("shared_top", "shared_bottom"):
            if panel.legend_style != "none" and leg_p:
                shared_leg_all.extend(leg_p)
            ob.activate_layer(op, gp, cur_lay_num)
            gl_p.lt_exec("label -r Legend;")
        elif legend_mode == "none" or panel.legend_style == "none" or not leg_p:
            ob.activate_layer(op, gp, cur_lay_num)
            gl_p.lt_exec("label -r Legend;")
        else:
            if auto_itop_mp:
                pos_m = "interior_top"
                horiz_mp = True
            elif has_st or str(panel.legend_style or "").strip().lower() in ("above_frame", "shared_band"):
                pos_m = "above_frame"
                horiz_mp = True
            else:
                pos_m = _pick_cleanest_legend_corner(
                    panel,
                    x_b,
                    y_b,
                    rect_pct=rect,
                    page_w_in=page_w,
                    page_h_in=page_h,
                    base_legend_pt=leg_pt_use,
                    all_leg=leg_p,
                )
                horiz_mp = False
            ob.configure_custom_legend(
                gl_p,
                leg_p,
                fontsize=leg_pt_use,
                horizontal=horiz_mp,
                pos_mode=pos_m,
                layer_rect_pct=rect,
                op=op,
                gp=gp,
                layer_num_1based=cur_lay_num,
            )

        if panel_tags_mode != "none":
            tag_raw = panel.tag or chr(ord("a") + p_idx)
            tag_txt = _format_panel_tag_text(tag_raw, tag_case)
            if pl is not None and rect_in is not None:
                s_f_tag = max(0.22, float(spec.get("axis_title_pt", 28.0)) / 28.0)
                tx_pct, ty_pct = _resolve_layout_tag_pct(pl, rect_in, layout_plan, s_f_tag)
            else:
                tx_pct = max(1.5, rect[0] - 5.0)
                ty_pct = max(1.8, rect[1] - 3.8)
            ob.add_page_text_label(
                op,
                gp,
                gl_p,
                cur_lay_num,
                f"GridTag{p_idx+1}",
                tag_txt,
                tx_pct,
                ty_pct,
                fontsize=tag_pt_use,
                pos_scatter=0,
                format_math=False,
            )

    if layout_plan is not None:
        if legend_mode in ("shared_top", "shared_bottom") and shared_leg_all:
            dedup_leg = _dedup_legend_entries(shared_leg_all)
            if dedup_leg:
                leg_rect_in = layout_plan.legend_rect_in
                if leg_rect_in is None:
                    ml, mr, mt, _mb = layout_plan.margins_in
                    leg_rect_in = (ml, max(0.04, mt * 0.25), max(0.5, page_w - ml - mr), max(0.16, 0.35 * (ax_pt_use / 28.0)))
                leg_rect_pct = ot.rect_in_to_page_pct(*leg_rect_in, page_w, page_h)
                ob.configure_custom_legend(
                    gp[0],
                    dedup_leg,
                    fontsize=leg_pt_use,
                    horizontal=True,
                    pos_mode="shared_band",
                    layer_rect_pct=leg_rect_pct,
                    use_explicit_rect=True,
                    op=op,
                    gp=gp,
                    layer_num_1based=1,
                )

        if layout_plan.placements and (shared_x_title or shared_y_title):
            env_l = min(float(p.rect_in[0]) for p in layout_plan.placements)
            env_t = min(float(p.rect_in[1]) for p in layout_plan.placements)
            env_r = max(float(p.rect_in[0] + p.rect_in[2]) for p in layout_plan.placements)
            env_b = max(float(p.rect_in[1] + p.rect_in[3]) for p in layout_plan.placements)
            env_w_p = ((env_r - env_l) / page_w) * 100.0
            env_h_p = ((env_b - env_t) / page_h) * 100.0
            ink_shared = ot.hex_to_origin_rgb_int(str(spec.get("ink_color") or "#111111"))
            active_ax_spec_pt = float(spec.get("axis_title_pt", 28.0))
            if shared_x_title:
                off_xb, pad_xb = ob.compute_axis_title_offset_in(
                    "XB",
                    pw_in=page_w,
                    ph_in=page_h,
                    w_p=env_w_p,
                    h_p=env_h_p,
                    axis_title_pt=active_ax_spec_pt,
                    orig_fs=ax_pt_use,
                )
                y_sx_in = min(page_h - max(0.06, pad_xb), env_b + off_xb)
                ob.style_origin_native_axis_title(
                    gp[0],
                    "XB",
                    str(shared_x_title),
                    fontsize=ax_pt_use,
                    color_int=ink_shared,
                    rotate=0,
                    pos_page_pct=(((0.5 * (env_l + env_r)) / page_w) * 100.0, (y_sx_in / page_h) * 100.0),
                    op=op,
                    gp=gp,
                    layer_num_1based=1,
                )
            if shared_y_title:
                off_yl, pad_yl = ob.compute_axis_title_offset_in(
                    "YL",
                    pw_in=page_w,
                    ph_in=page_h,
                    w_p=env_w_p,
                    h_p=env_h_p,
                    axis_title_pt=active_ax_spec_pt,
                    orig_fs=ax_pt_use,
                )
                x_sy_in = max(max(0.06, pad_yl), env_l - off_yl)
                ob.style_origin_native_axis_title(
                    gp[0],
                    "YL",
                    str(shared_y_title),
                    fontsize=ax_pt_use,
                    color_int=ink_shared,
                    rotate=90,
                    pos_page_pct=((x_sy_in / page_w) * 100.0, ((0.5 * (env_t + env_b)) / page_h) * 100.0),
                    op=op,
                    gp=gp,
                    layer_num_1based=1,
                )

    _record_graph_render_meta(gp.name, comp_panel_layers, comp_axis_targets)
    return gp


# ---------------------------------------------------------------------------
# 17_EIS Zoom-Box Connector Guide Lines
# ---------------------------------------------------------------------------


def _draw_zoom_connectors(
    op: Any,
    gp: Any,
    gl_main: Any,
    main_layer_num_1based: int,
    panel: cg.PanelSpec,
    insets: Sequence[cg.InsetSpec],
    main_x_bounds: Tuple[float, float],
    main_y_bounds: Tuple[float, float],
    wb: Any,
    used_sheets: set,
) -> None:
    """Draw 2 light dotted tangent connector lines from the Zoom Box right corners to the inset left corners."""
    if not insets:
        return
    ob.activate_layer(op, gp, main_layer_num_1based)
    x_lo, x_hi = min(main_x_bounds), max(main_x_bounds)
    y_lo, y_hi = min(main_y_bounds), max(main_y_bounds)
    x_span = max(x_hi - x_lo, 1e-6)
    y_span = max(y_hi - y_lo, 1e-6)

    spec = ob.get_active_spec()
    par_w_in = float(spec["box_rect_w_in"])
    par_h_in = float(spec["box_rect_h_in"])

    for ins in insets:
        ix_lim_res, iy_lim_res = _resolve_inset_xy_bounds(ins, panel, par_w_in, par_h_in)
        if ix_lim_res is None or iy_lim_res is None:
            continue
        zx0, zx1 = float(min(ix_lim_res)), float(max(ix_lim_res))
        zy0, zy1 = float(min(iy_lim_res)), float(max(iy_lim_res))
        il, it, iw, ih = _resolve_inset_bbox_pct(ins, panel)

        def _pct_to_data_x(p: float) -> float:
            return x_lo + (p / 100.0) * x_span

        def _pct_to_data_y_from_top(p: float) -> float:
            return y_hi - (p / 100.0) * y_span

        ins_x0 = _pct_to_data_x(il)
        ins_y1 = _pct_to_data_y_from_top(it)
        ins_y0 = _pct_to_data_y_from_top(it + ih)

        pairs = [
            (zx1, zy1, ins_x0, ins_y1),  # top-right of zoom box → exact top-left corner of inset
            (zx1, zy0, ins_x0, ins_y0),  # bottom-right of zoom box → exact bottom-left corner of inset
        ]

        con_sh = ob.unique_origin_short_name("ZoomCon", used_sheets, default="ZCon")
        wks_con = wb.add_sheet(con_sh)
        wks_con.cols = len(pairs) * 2
        wks_con.cols_axis("XY" * len(pairs))
        for ci, (xa, ya, xb, yb) in enumerate(pairs):
            wks_con.from_list(2 * ci, [xa, xb], lname=f"ConX{ci+1}", axis="X")
            wks_con.from_list(2 * ci + 1, [ya, yb], lname=f"ConY{ci+1}", axis="Y")
            p_con = gl_main.add_plot(wks_con, coly=2 * ci + 1, colx=2 * ci, type="l")
            p_con.color = ob._hex_to_origin_color(op, "#8C96A6")
            con_idx = len(gl_main.plot_list())
            gl_main.lt_exec(f"range rcon = !{con_idx}; set rcon -d 2; set rcon -w 650; label -r Legend;")


# ---------------------------------------------------------------------------
# 20. xy_fit_and_band — XY Scatter + Fit Line + Confidence Band
# ---------------------------------------------------------------------------


def _render_xy_fit_and_band_page(
    op: Any,
    panel: cg.PanelSpec,
    page_lname: str,
    pal_tmp_dir: Path,
) -> Any:
    """
    Mode 20+: `xy_fit_and_band` & `dose_response_4pl`
    Supports >= 1 series (including multi-compound 4PL sigmoid curves on `log10` X axis),
    rendering each series' pure 2D circle scatter (`symbol_kind=2, symbol_interior=0`),
    smooth fit curve (`type='l'`), `type=9` 95% CI band, `IC50` drop-line guides, and clean equation/`IC50`/`R²` callouts.
    """
    spec = ob.get_active_spec()
    pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
    sy_pg = ph / 7.80
    linked_top = getattr(panel.x_axis, "linked_top", None)
    has_linked_top = isinstance(linked_top, dict) and bool(linked_top)
    if has_linked_top:
        box_in = (
            float(spec["box_rect_left_in"]),
            round(1.52 * sy_pg, 4),
            float(spec["box_rect_w_in"]),
            round(4.28 * sy_pg, 4),
        )
    else:
        box_in = (
            float(spec["box_rect_left_in"]),
            float(spec["box_rect_top_in"]),
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
        )
    rect_use = ot.rect_in_to_page_pct(*box_in, pw, ph)

    gp = op.new_graph(lname=page_lname)
    ob.set_graph_page_inches(gp, pw, ph)

    wb = op.new_book("w", lname=f"{page_lname}_Book")
    used_sheets: set[str] = set()
    gl = gp[0]

    curve_fits = panel.meta.get("curve_fits") if isinstance(panel.meta.get("curve_fits"), list) else []
    n_fit_groups = len(curve_fits)
    eq_text = str(panel.meta.get("regression_equation") or panel.meta.get("equation_str") or "").strip()
    r2_val = panel.meta.get("r_squared", panel.meta.get("r2", ""))

    for ly in panel.layers:
        for s in ly.series:
            is_no_line = str(s.line_style or "solid").strip().lower() in ("none", "", "false")
            if is_no_line and str(s.marker_style or "none").strip().lower() in ("none", "", "false"):
                s.marker_style = "circle_solid"
                s.marker_size_pt = float(spec["marker_size_pt"])
            if s.name == "scatter":
                s.name = "Experimental"
            elif s.name == "fit_band":
                s.name = "Fit (95% CI)"
            if s.y_low is not None and s.y_high is not None:
                s.line_width_pt = float(spec["curve_lw_pt"])
            if not eq_text and s.meta.get("equation_str"):
                eq_text = str(s.meta["equation_str"]).strip()
            if r2_val == "" and s.meta.get("r2") is not None:
                r2_val = s.meta["r2"]

    raw_leg: List[Tuple[Any, ...]] = []
    for ly in panel.layers:
        raw_leg.extend(_plot_layer_into_glayer(op, gp, gl, 1, ly, panel, wb, used_sheets, pal_tmp_dir))

    # For multi-series curve comparison (>= 2 groups, e.g. Compound 1 vs Compound 2), merge scatter + fit into 1 crisp `line_sphere` swatch per group
    if n_fit_groups >= 2:
        all_leg: List[Tuple[Any, ...]] = []
        for cf in curve_fits:
            cf_nm = str(cf.get("name", "Series"))
            cf_col = ot.normalize_hex(str(cf.get("color", "#3E86DE")))
            match_idx = next((ent[0] for ent in raw_leg if cf_nm in str(ent[1])), raw_leg[0][0] if raw_leg else 1)
            all_leg.append((match_idx, cf_nm, cf_col, "line_sphere"))
    else:
        all_leg = raw_leg

    is_4pl = any(isinstance(cf, dict) and cf.get("model") == "dose_response_4pl" for cf in curve_fits)
    use_xyf_itop = _should_use_interior_top_legend(panel, len(all_leg), allow_mark_auto=False) or (
        bool(all_leg)
        and _should_auto_promote_crowded_interior_top(
            panel,
            rect_pct=rect_use,
            page_w_in=pw,
            page_h_in=ph,
            base_legend_pt=float(spec["legend_pt"]),
            all_leg=all_leg,
        )
    )
    x_bounds, y_bounds = _apply_single_axis_layer_style(
        op,
        gp,
        gl,
        1,
        panel,
        rect_pct=rect_use,
        rect_in=box_in,
        axis_title_pt=float(spec["axis_title_pt"]),
        tick_label_pt=float(spec["tick_label_pt"]),
        reserve_top_legend_space=bool((not is_4pl) or use_xyf_itop),
        compose_unit_in_title=(panel.y2_axis is None and panel.x_axis.linked_top is None),
        wb=wb,
        used_sheets=used_sheets,
    )
    if is_4pl and panel.y1_axis.limits is None and not use_xyf_itop:
        # Clean 0..115% (or min..max*1.12) bounds for 4PL sigmoid curves so upper 100% plateau has neat room without jumping to 140%
        y_hi_4pl = max(108.0, min(118.0, y_bounds[1])) if (y_bounds[1] >= 95.0 and y_bounds[0] >= -15.0) else y_bounds[1]
        y_lo_4pl = min(0.0, y_bounds[0]) if y_bounds[0] >= -5.0 else y_bounds[0]
        y_bounds = (y_lo_4pl, y_hi_4pl)
        gl.set_ylim(y_lo_4pl, y_hi_4pl)
        st_4pl = 20.0 if (y_hi_4pl - y_lo_4pl) >= 85.0 else (ob.compute_nice_linear_step(y_lo_4pl, y_hi_4pl, max_ticks=6) or 20.0)
        gl.lt_exec(f"layer.y.from={y_lo_4pl}; layer.y.to={y_hi_4pl}; layer.y.inc={st_4pl};")

    if panel.guides:
        _render_guides_into_glayer(
            op,
            gp,
            gl,
            1,
            panel.guides,
            wb,
            used_sheets,
            x_bounds,
            y_bounds,
            rect_pct=rect_use,
            invert_x=panel.x_axis.invert,
            invert_y=panel.y1_axis.invert,
            log_x=(panel.x_axis.scale == "log10"),
            log_y=(panel.y1_axis.scale == "log10"),
        )

    leg_corner = _configure_panel_main_legend(
        op,
        gp,
        gl,
        panel,
        all_leg,
        x_bounds,
        y_bounds,
        rect_use,
        use_interior_top=use_xyf_itop,
        page_h_in=float(spec["page_rect_h_in"]),
        base_legend_pt=float(spec["legend_pt"]),
    )

    # Build clean annotation lines (per-compound IC50 + R^2 for multi-series 4PL, or single equation + R^2)
    ann_lines: List[str] = []
    x_unit_match = re.search(r"\(([^()]+)\)\s*$", str(panel.x_axis.label or ""))
    x_unit_tok = (panel.x_axis.unit or (x_unit_match.group(1) if x_unit_match else "")).strip()

    if is_4pl and curve_fits:
        if n_fit_groups >= 2:
            ann_lines.append("4PL IC\\-(50):")
        for cf in curve_fits:
            km = cf.get("key_metrics") or {}
            if "IC50" not in km:
                continue
            ic_v = float(km["IC50"])
            ic_s = f"{ic_v:.3g}"
            u_sfx = f" {x_unit_tok}" if x_unit_tok and len(x_unit_tok) <= 6 else ""
            r2_c = float(cf.get("r2", 0.0))
            if n_fit_groups >= 2:
                ann_lines.append(f"{cf['name']}: {ic_s}{u_sfx}")
            else:
                ann_lines.append(f"IC\\-(50) = {ic_s}{u_sfx},  \\i(R)\\+(2) = {r2_c:.3f}")
    elif n_fit_groups >= 2:
        for cf in curve_fits[:3]:
            r2_c = float(cf.get("r2", 0.0))
            ann_lines.append(f"{cf['name']}: \\i(R)\\+(2) = {r2_c:.4f}")
    elif eq_text or r2_val != "":
        eq_clean = eq_text.replace("R²", "\\i(R)\\+(2)").replace("×", "\\g(\\xD7)")
        eq_clean = re.sub(r"\s*\*\s*(?=[xX]\b)", " ", eq_clean)
        eq_clean = re.sub(r"\s*\*\s*", lambda _: " \\g(\\xD7) ", eq_clean)
        eq_clean = re.sub(r"\^\{([^}]+)\}", lambda m: f"\\+({m.group(1)})", eq_clean)
        eq_clean = re.sub(r"\^(-?\d+(?:\.\d+)?)", lambda m: f"\\+({m.group(1)})", eq_clean)
        eq_clean = re.sub(r"\by\b", lambda _: "\\i(y)", eq_clean)
        eq_clean = re.sub(r"\bx\b", lambda _: "\\i(x)", eq_clean)
        r2_str = f"{float(r2_val):.4f}" if isinstance(r2_val, (int, float)) else str(r2_val)
        if eq_clean and ("R\\+(2)" in eq_clean or "R^2" in eq_clean):
            ann_lines.append(eq_clean)
        elif eq_clean and r2_str:
            ann_lines.append(f"{eq_clean},  \\i(R)\\+(2) = {r2_str}")
        else:
            ann_lines.append(eq_clean or f"\\i(R)\\+(2) = {r2_str}")

    if ann_lines:
        l_p, t_p, w_p, h_p = rect_use
        max_line_len = max(len(ln) for ln in ann_lines)
        eq_fs = min(float(spec["callout_pt"]), 18.0 if (len(ann_lines) >= 2 or max_line_len >= 26) else float(spec["callout_pt"]))
        n_leg_rows = len(all_leg) if (panel.legend_style != "none" and all_leg) else 0
        row_h_pct = max(5.2, float(spec["legend_pt"]) * 0.255)
        line_step_pct = max(4.5, eq_fs * 0.235)

        # For 4PL sigmoid curves with legend at upper-right, place multi-line IC50 readout in the open lower-left quadrant
        # below the 50% dashed line and left of the first IC50 drop-line so text NEVER crosses the sigmoid curves!
        ann_corner = leg_corner
        min_ic_xf = 0.5
        if is_4pl and leg_corner == "corner_upper_right" and len(ann_lines) >= 2:
            ic_xs = [
                float(g.value)
                for g in panel.guides
                if g.kind == "vline" and g.value is not None and g.meta.get("guide_role") == "ic50_drop"
            ]
            min_ic_xf = (
                min(ob._map_data_to_frac(xv, x_bounds[0], x_bounds[1], panel.x_axis.invert, panel.x_axis.scale == "log10") for xv in ic_xs)
                if ic_xs
                else 0.5
            )
            if min_ic_xf >= 0.34:
                ann_corner = "corner_lower_left_standalone"

        if ann_corner == "corner_lower_left_standalone":
            eq_x = l_p + 1.8
            avail_w_pct = max(8.0, min_ic_xf * w_p - 3.6)
            upi_ann = ob._origin_units_per_inch(spec)
            max_vis_ann = max(
                len(re.sub(r"\\[A-Za-z+-]+\(([^()]*)\)", r"\1", str(ln_s))) for ln_s in ann_lines
            )
            est_w_pct = ((0.57 * max_vis_ann + 0.35) * eq_fs / (pw * upi_ann)) * 100.0
            if est_w_pct > avail_w_pct:
                eq_fs = max(13.0, eq_fs * (avail_w_pct / est_w_pct))
                line_step_pct = max(3.6, eq_fs * 0.235)
            base_y = t_p + h_p - len(ann_lines) * line_step_pct - 2.2
            eq_align = 2
        elif leg_corner == "corner_upper_right":
            eq_x, base_y, eq_align = l_p + w_p - 2.3, t_p + 5.0 + n_leg_rows * row_h_pct + 1.3, 1
        elif leg_corner == "corner_lower_right":
            eq_x, base_y, eq_align = (
                l_p + w_p - 2.3,
                max(t_p + 5.0, t_p + h_p - n_leg_rows * row_h_pct - len(ann_lines) * line_step_pct - 2.2),
                1,
            )
        elif leg_corner == "corner_lower_left":
            eq_x, base_y, eq_align = (
                l_p + 2.6,
                max(t_p + 5.0, t_p + h_p - n_leg_rows * row_h_pct - len(ann_lines) * line_step_pct - 2.2),
                2,
            )
        else:
            eq_x, base_y, eq_align = l_p + 2.6, t_p + 5.0 + n_leg_rows * row_h_pct + 1.3, 2

        for ln_i, ln_txt in enumerate(ann_lines):
            ob.add_page_text_label(
                op,
                gp,
                gl,
                1,
                f"FitEqBox_{ln_i+1}",
                ln_txt,
                eq_x,
                base_y + ln_i * line_step_pct,
                fontsize=eq_fs,
                pos_scatter=eq_align,
                format_math=False,
            )

    # Re-lock exact axis bounds after guide plots
    ob.activate_layer(op, gp, 1)
    xf0, xf1 = (x_bounds[1], x_bounds[0]) if panel.x_axis.invert else (x_bounds[0], x_bounds[1])
    yf0, yf1 = (y_bounds[1], y_bounds[0]) if panel.y1_axis.invert else (y_bounds[0], y_bounds[1])
    gl.set_xlim(xf0, xf1)
    gl.set_ylim(yf0, yf1)
    gl.lt_exec(f"layer.x.from={xf0}; layer.x.to={xf1}; layer.y.from={yf0}; layer.y.to={yf1};")

    if has_linked_top:
        _attach_linked_top_x_axis(op, gp, gl, panel, x_bounds, box_in, pw, ph, spec)

    _xyf_targets: List[Dict[str, Any]] = [
        _norm_axis_target(
            1,
            "x",
            invert=bool(panel.x_axis.invert),
            scale=("log10" if panel.x_axis.scale == "log10" else "linear"),
            limits=panel.x_axis.limits,
        ),
        _norm_axis_target(
            1,
            "y",
            invert=bool(panel.y1_axis.invert),
            scale=("log10" if panel.y1_axis.scale == "log10" else "linear"),
            limits=panel.y1_axis.limits,
            auto_padded=(not is_4pl),
        ),
    ]
    _record_graph_render_meta(
        gp.name,
        {panel.panel_id: {"primary": 1, "y2": None, "geometry_target_in": None}},
        _xyf_targets,
    )
    return gp


# ---------------------------------------------------------------------------
# 21. bode_dual_panel — EIS Bode (|Z| over -Phase), top/bottom dual Layer
# ---------------------------------------------------------------------------


def _render_bode_dual_panel_page(
    op: Any,
    fig_spec: cg.FigureSpec,
    page_lname: str,
    pal_tmp_dir: Path,
    *,
    layout_plan: Optional[Any] = None,
) -> Any:
    """
    Mode 21: `bode_dual_panel`
    Exact Family A outer envelope (`9.20 x 6.90 in` canvas; Upper `(1.65, 0.58, 6.00, 2.10) in`,
    Lower `(1.65, 2.98, 6.00, 2.10) in` -> outer top `0.58 in` & bottom `5.08 in` match all single panels to 0 px!).
    When `layout_plan` is supplied (v8.6), honors exact solved `LayoutPlan` canvas, rects, shared axes, and typography.
    """
    spec = ob.get_active_spec()
    layout_spec = getattr(fig_spec, "layout", None)
    panels = fig_spec.panels
    p_top = panels[0]
    p_bot = panels[1] if len(panels) > 1 else panels[0]

    pl_top = layout_plan.placement_by_id(p_top.panel_id) if layout_plan is not None else None
    pl_bot = layout_plan.placement_by_id(p_bot.panel_id) if layout_plan is not None else None

    if layout_plan is not None and pl_top is not None and pl_bot is not None:
        page_w, page_h = float(layout_plan.page_w_in), float(layout_plan.page_h_in)
        snapped_bode = _snap_layout_rects_for_origin(layout_plan)
        r_in_top, r_top = snapped_bode.get(p_top.panel_id, (tuple(float(v) for v in pl_top.rect_in), tuple(float(v) for v in pl_top.rect_pct)))
        r_in_bot, r_bot = snapped_bode.get(p_bot.panel_id, (tuple(float(v) for v in pl_bot.rect_in), tuple(float(v) for v in pl_bot.rect_pct)))
        li1, top1_in, wi1, sub_h1_in = r_in_top
        li2, top2_in, wi2, sub_h2_in = r_in_bot
        ax_pt_use, tk_pt_use, leg_pt_use, tag_pt_use = _resolve_layout_font_pts(
            spec, fig_spec.nrows, fig_spec.ncols, layout_plan.placements
        )
        comp_bode_tk_top = tk_pt_use
        comp_bode_tk_bot = tk_pt_use
        bode_fixed_clause = "layer.fixed=1; layer.factor=1; "
        top_yl_fs = ax_pt_use
        bot_yl_fs = ax_pt_use
        bot_xb_fs = ax_pt_use
    else:
        page_w, page_h = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
        li1 = li2 = float(spec["box_rect_left_in"])
        wi1 = wi2 = float(spec["box_rect_w_in"])
        top1_in = float(spec["bode_top_in"])
        sub_h1_in = sub_h2_in = float(spec["bode_sub_h_in"])
        gap_in = float(spec["bode_gap_in"])
        top2_in = round(top1_in + sub_h1_in + gap_in, 4)
        r_top = ot.rect_in_to_page_pct(li1, top1_in, wi1, sub_h1_in, page_w, page_h)
        r_bot = ot.rect_in_to_page_pct(li2, top2_in, wi2, sub_h2_in, page_w, page_h)
        comp_bode_tk_top = comp_bode_tk_bot = ot.compensate_origin_layer_pt(
            float(spec["tick_label_pt"]), wi1, sub_h1_in, page_w, page_h
        )
        bode_fixed_clause = ""
        ax_pt_use = float(spec["axis_title_pt"])
        leg_pt_use = float(spec["legend_pt"])
        tag_pt_use = float(spec.get("panel_tag_pt", ax_pt_use))
        top_yl_fs = ax_pt_use
        bot_yl_fs = ax_pt_use
        bot_xb_fs = float(spec["axis_title_pt"])

    gp = op.new_graph(lname=page_lname)
    ob.set_graph_page_inches(gp, page_w, page_h)

    wb = op.new_book("w", lname=f"{page_lname}_Book")
    used_sheets: set[str] = set()
    f_id = ob.get_font_id(op)
    bold_i = int(spec["bold_int"])
    font_clause = f"layer.x.label.font={f_id}; layer.y.label.font={f_id}; " if f_id > 0 else ""
    ink_int = ot.hex_to_origin_rgb_int("#111111")

    freq_vals: List[float] = []
    zmag_vals: List[float] = []
    phase_vals: List[float] = []
    mk_sz_bode = (
        min(6.0, float(spec["marker_size_pt"])) if layout_plan is not None else 6.0
    )
    for pnl_i, pnl in enumerate((p_top, p_bot)):
        for ly in pnl.layers:
            for s in ly.series:
                s.marker_style = "circle_solid"
                s.marker_size_pt = mk_sz_bode
                s.line_width_pt = float(spec["curve_lw_pt"])
                if s.x:
                    freq_vals.extend([float(v) for v in s.x if isinstance(v, (int, float)) and float(v) > 0])
                if s.y:
                    if pnl_i == 0:
                        zmag_vals.extend([float(v) for v in s.y if isinstance(v, (int, float)) and float(v) > 0])
                    else:
                        phase_vals.extend([float(v) for v in s.y if isinstance(v, (int, float))])

    if freq_vals and max(freq_vals) > min(freq_vals):
        f_lo = 10.0 ** math.floor(math.log10(min(freq_vals)) + 1e-9)
        f_hi = 10.0 ** math.ceil(math.log10(max(freq_vals)) - 1e-9)
        if max(freq_vals) >= 0.88 * f_hi:
            f_hi *= 10.0
        if f_hi <= f_lo:
            f_hi = f_lo * 10.0
    else:
        f_lo, f_hi = 1e-2, 1e6

    # --- Upper Layer: |Z| ---
    gl_top = gp[0]
    top_leg: List[Tuple[Any, ...]] = []
    for ly in p_top.layers:
        for e_bt in _plot_layer_into_glayer(op, gp, gl_top, 1, ly, p_top, wb, used_sheets, pal_tmp_dir):
            top_leg.append((f"1.{e_bt[0]}", *e_bt[1:]))

    bt = float(spec["box_lw_pt"])
    bode_tk_dir = spec.get("tick_direction", "in")
    bode_tk_min = ot.resolve_origin_tick_bitmask(bode_tk_dir, show_minor=True)
    bode_tk_maj = ot.resolve_origin_tick_bitmask(bode_tk_dir, show_minor=False)
    y_is_log_top = p_top.y1_axis.scale == "log10"
    top_x_mode = _normalize_axis_label_mode(pl_top.x_plan.label_mode) if pl_top is not None else "ticks_only"
    top_x_ticks = 0 if top_x_mode == "hide" else bode_tk_min
    top_x_show_lbl = 1 if top_x_mode == "show" else 0
    top_x_minor = 0 if top_x_mode == "hide" else 8

    bode_is_open_l = str(spec.get("axis_frame", "box")).strip().lower() in ("open_l", "l_frame", "open")
    bode_show_axes = 1 if bode_is_open_l else 3

    ob.activate_layer(op, gp, 1)
    gl_top.lt_exec(
        f"layer.unit=2; layer.left={li1}; layer.top={top1_in}; layer.width={wi1}; layer.height={sub_h1_in}; "
        f"{bode_fixed_clause}"
        f"layer.x.grid.show=0; layer.y.grid.show=0; "
        f"layer.x.type=2; layer.y.type={2 if y_is_log_top else 1}; "
        f"layer.x.showAxes={bode_show_axes}; layer.y.showAxes={bode_show_axes}; "
        f"layer.x.thickness={bt}; layer.y.thickness={bt}; "
        f"layer.x2.thickness={bt}; layer.y2.thickness={bt}; "
        f"layer.x.color={ink_int}; layer.y.color={ink_int}; "
        f"layer.x2.color={ink_int}; layer.y2.color={ink_int}; "
        f"layer.x.label.color={ink_int}; layer.y.label.color={ink_int}; "
        f"layer.x.ticks={top_x_ticks}; layer.x2.ticks=0; "
        f"layer.y.ticks={bode_tk_min if y_is_log_top else bode_tk_maj}; layer.y2.ticks=0; "
        f"{font_clause}"
        f"layer.x.label.pt={comp_bode_tk_top}; layer.y.label.pt={comp_bode_tk_top}; "
        f"layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i}; "
        f"layer.x.showLabels={top_x_show_lbl};"
    )
    gl_top.rescale()
    if pl_top is not None and pl_top.x_plan.limits is not None:
        fx0, fx1 = float(pl_top.x_plan.limits[0]), float(pl_top.x_plan.limits[1])
    else:
        fx0 = float(p_top.x_axis.limits[0]) if p_top.x_axis.limits else f_lo
        fx1 = float(p_top.x_axis.limits[1]) if p_top.x_axis.limits else f_hi
    n_dec_fx = round(math.log10(max(fx1 / max(fx0, 1e-30), 10.0)))
    x_inc_bode = 2 if n_dec_fx >= 6 else 1
    gl_top.set_xlim(fx0, fx1)
    gl_top.lt_exec(
        f"layer.x.from={fx0}; layer.x.to={fx1}; layer.x.inc={x_inc_bode}; "
        f"layer.x.ticks={top_x_ticks}; layer.x.minorTicks={top_x_minor};"
    )
    if top_x_ticks == 0:
        gl_top.lt_exec("layer.x.showMinorTicks=0;")
    elif top_x_show_lbl:
        gl_top.lt_exec("layer.x.label.numFormat=2;")

    if p_top.y1_axis.limits is not None:
        gl_top.set_ylim(float(p_top.y1_axis.limits[0]), float(p_top.y1_axis.limits[1]))
    elif y_is_log_top and zmag_vals:
        z0 = 10.0 ** math.floor(math.log10(min(zmag_vals) * 0.85))
        # Extra decade headroom at top so in-box horizontal legend sits cleanly inside upper box!
        z1 = 10.0 ** math.ceil(math.log10(max(zmag_vals) * 5.5))
        if z1 <= z0:
            z1 = z0 * 10.0
        n_dec_z = round(math.log10(max(z1 / max(z0, 1e-12), 10.0)))
        inc_z = 2 if n_dec_z >= 4 else 1
        gl_top.set_ylim(z0, z1)
        gl_top.lt_exec(
            f"layer.y.from={z0}; layer.y.to={z1}; layer.y.inc={inc_z}; layer.y.ticks={bode_tk_min}; layer.y.minorTicks=8; "
            f"layer.y.label.numFormat=2;"
        )

    top_yl_lbl = (p_top.y1_axis.label or "|\\i(Z)| (\\g(W))").replace("Ω", "\\g(W)").replace("|Z|", "|\\i(Z)|")
    top_xb_lbl = (
        (p_top.x_axis.origin_rich_label or p_top.x_axis.label or "")
        if (pl_top is not None and pl_top.x_plan.show_title and top_x_mode == "show")
        else ""
    )
    ob.style_origin_native_axis_title(
        gl_top, "XB", top_xb_lbl, fontsize=top_yl_fs, color_int=ink_int, op=op, gp=gp, layer_num_1based=1
    )
    ob.style_origin_native_axis_title(
        gl_top,
        "YL",
        top_yl_lbl if (pl_top is None or pl_top.y1_plan.show_title) else "",
        fontsize=top_yl_fs,
        color_int=ink_int,
        align_group=(pl_top.yl_align_group if pl_top is not None else None),
        allow_oversize=True,
        op=op,
        gp=gp,
        layer_num_1based=1,
    )
    ob.sanitize_layer_frames_and_grids(gl_top, remove_default_legend=True, op=op, gp=gp, layer_num_1based=1)

    # --- Lower Layer: -Phase ---
    gl_bot = gp.add_layer(0)
    bot_leg: List[Tuple[Any, ...]] = []
    for ly in p_bot.layers:
        for e_bb in _plot_layer_into_glayer(op, gp, gl_bot, 2, ly, p_bot, wb, used_sheets, pal_tmp_dir):
            bot_leg.append((f"2.{e_bb[0]}", *e_bb[1:]))

    y_is_log_bot = p_bot.y1_axis.scale == "log10"
    bot_x_mode = _normalize_axis_label_mode(pl_bot.x_plan.label_mode) if pl_bot is not None else "show"
    bot_x_ticks = 0 if bot_x_mode == "hide" else bode_tk_min
    bot_x_show_lbl = 1 if bot_x_mode == "show" else 0
    bot_x_minor = 0 if bot_x_mode == "hide" else 8

    ob.activate_layer(op, gp, 2)
    gl_bot.lt_exec(
        f"layer.unit=2; layer.left={li2}; layer.top={top2_in}; layer.width={wi2}; layer.height={sub_h2_in}; "
        f"{bode_fixed_clause}"
        f"layer.x.grid.show=0; layer.y.grid.show=0; "
        f"layer.x.type=2; layer.y.type={2 if y_is_log_bot else 1}; "
        f"layer.x.showAxes={bode_show_axes}; layer.y.showAxes={bode_show_axes}; "
        f"layer.x.thickness={bt}; layer.y.thickness={bt}; "
        f"layer.x2.thickness={bt}; layer.y2.thickness={bt}; "
        f"layer.x.color={ink_int}; layer.y.color={ink_int}; "
        f"layer.x2.color={ink_int}; layer.y2.color={ink_int}; "
        f"layer.x.label.color={ink_int}; layer.y.label.color={ink_int}; "
        f"layer.x.ticks={bot_x_ticks}; layer.x2.ticks=0; layer.x.showLabels={bot_x_show_lbl}; "
        f"layer.y.ticks={bode_tk_min if y_is_log_bot else bode_tk_maj}; layer.y2.ticks=0; "
        f"{font_clause}"
        f"layer.x.label.pt={comp_bode_tk_bot}; layer.y.label.pt={comp_bode_tk_bot}; "
        f"layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i}; "
        f"layer.x.label.numFormat=2;"
    )
    gl_bot.rescale()
    if pl_bot is not None and pl_bot.x_plan.limits is not None:
        bx0, bx1 = float(pl_bot.x_plan.limits[0]), float(pl_bot.x_plan.limits[1])
    else:
        bx0 = float(p_bot.x_axis.limits[0]) if p_bot.x_axis.limits else fx0
        bx1 = float(p_bot.x_axis.limits[1]) if p_bot.x_axis.limits else fx1
    n_dec_bx = round(math.log10(max(bx1 / max(bx0, 1e-30), 10.0)))
    bx_inc_bode = 2 if n_dec_bx >= 6 else 1
    gl_bot.set_xlim(bx0, bx1)
    gl_bot.lt_exec(
        f"layer.x.from={bx0}; layer.x.to={bx1}; layer.x.inc={bx_inc_bode}; "
        f"layer.x.ticks={bot_x_ticks}; layer.x.minorTicks={bot_x_minor}; "
        f"layer.x.label.numFormat=2;"
    )
    if p_bot.y1_axis.limits is not None:
        gl_bot.set_ylim(float(p_bot.y1_axis.limits[0]), float(p_bot.y1_axis.limits[1]))
    elif not y_is_log_bot and phase_vals:
        ph_min = min(0.0, math.floor(min(phase_vals) / 10.0) * 10.0)
        ph_max = max(15.0, math.ceil((max(phase_vals) * 1.18) / 15.0) * 15.0)
        gl_bot.set_ylim(ph_min, ph_max)
        gl_bot.lt_exec(f"layer.y.from={ph_min}; layer.y.to={ph_max}; layer.y.maxTicks=4;")

    x_label = p_bot.x_axis.origin_rich_label or p_bot.x_axis.label or "Frequency (Hz)"
    ob.style_origin_native_axis_title(
        gl_bot,
        "XB",
        x_label if (pl_bot is None or (pl_bot.x_plan.show_title and bot_x_mode == "show")) else "",
        fontsize=bot_xb_fs,
        color_int=ink_int,
        op=op,
        gp=gp,
        layer_num_1based=2,
    )
    ob.style_origin_native_axis_title(
        gl_bot,
        "YL",
        (p_bot.y1_axis.label or "-Phase (deg.)") if (pl_bot is None or pl_bot.y1_plan.show_title) else "",
        fontsize=bot_yl_fs,
        color_int=ink_int,
        align_group=(pl_bot.yl_align_group if pl_bot is not None else None),
        allow_oversize=True,
        op=op,
        gp=gp,
        layer_num_1based=2,
    )
    ob.sanitize_layer_frames_and_grids(gl_bot, remove_default_legend=True, op=op, gp=gp, layer_num_1based=2)
    if layout_plan is not None and pl_bot is not None:
        _suppress_touching_seam_end_ticks(op, gp, 2, pl_bot, layout_plan)

    all_leg = _dedup_legend_entries(list(top_leg) + list(bot_leg)) if layout_plan is not None else (top_leg or bot_leg)
    legend_mode = str(getattr(layout_spec, "legend", "per_panel") or "per_panel").strip().lower() if layout_plan is not None else "per_panel"
    if all_leg and legend_mode != "none":
        if layout_plan is not None and legend_mode in ("shared_top", "shared_bottom") and layout_plan.legend_rect_in is not None:
            leg_rect_pct = ot.rect_in_to_page_pct(*layout_plan.legend_rect_in, page_w, page_h)
            ob.configure_custom_legend(
                gl_top,
                all_leg,
                fontsize=leg_pt_use,
                horizontal=True,
                pos_mode="shared_band",
                layer_rect_pct=leg_rect_pct,
                use_explicit_rect=True,
                op=op,
                gp=gp,
                layer_num_1based=1,
            )
        else:
            bode_leg_fs = leg_pt_use if layout_plan is not None else (18.5 if len(all_leg) >= 3 else float(spec["legend_pt"]))
            use_bode_ur = len(all_leg) >= 3
            ob.configure_custom_legend(
                gl_top,
                all_leg,
                fontsize=bode_leg_fs,
                horizontal=(not use_bode_ur),
                pos_mode=("corner_upper_right" if use_bode_ur else "interior_top"),
                layer_rect_pct=r_top,
                op=op,
                gp=gp,
                layer_num_1based=1,
            )

    if layout_plan is not None and pl_top is not None and pl_bot is not None:
        panel_tags_mode = str(getattr(layout_spec, "panel_tags", "top_left") or "top_left").strip().lower()
        if panel_tags_mode != "none":
            tag_case = str(spec.get("panel_tag_case", "paren_lower"))
            s_f_bode = max(0.22, float(spec.get("axis_title_pt", 28.0)) / 28.0)
            for t_idx, (tpnl, tpl, t_rin, tgl, tlay) in enumerate(
                ((p_top, pl_top, (li1, top1_in, wi1, sub_h1_in), gl_top, 1), (p_bot, pl_bot, (li2, top2_in, wi2, sub_h2_in), gl_bot, 2))
            ):
                t_txt = _format_panel_tag_text(tpnl.tag or chr(ord("a") + t_idx), tag_case)
                if t_txt:
                    tx_b, ty_b = _resolve_layout_tag_pct(tpl, t_rin, layout_plan, s_f_bode)
                    ob.add_page_text_label(
                        op, gp, tgl, tlay, f"BodeTag{t_idx+1}", t_txt,
                        tx_b, ty_b,
                        fontsize=tag_pt_use, pos_scatter=0, format_math=False,
                    )

    _bode_panel_layers: Dict[str, Dict[str, Any]] = {
        p_top.panel_id: {
            "primary": 1,
            "y2": None,
            "geometry_target_in": ([li1, top1_in, wi1, sub_h1_in] if layout_plan is not None else None),
        },
        p_bot.panel_id: {
            "primary": 2,
            "y2": None,
            "geometry_target_in": ([li2, top2_in, wi2, sub_h2_in] if layout_plan is not None else None),
        },
    }
    _bode_targets: List[Dict[str, Any]] = [
        _norm_axis_target(
            1,
            "x",
            invert=False,
            scale="log10",
            limits=(pl_top.x_plan.limits if (pl_top is not None and pl_top.x_plan.limits is not None) else p_top.x_axis.limits),
        ),
        _norm_axis_target(
            1,
            "y",
            invert=bool(p_top.y1_axis.invert),
            scale=("log10" if y_is_log_top else "linear"),
            limits=p_top.y1_axis.limits,
        ),
        _norm_axis_target(
            2,
            "x",
            invert=False,
            scale="log10",
            limits=(pl_bot.x_plan.limits if (pl_bot is not None and pl_bot.x_plan.limits is not None) else p_bot.x_axis.limits),
        ),
        _norm_axis_target(
            2,
            "y",
            invert=bool(p_bot.y1_axis.invert),
            scale=("log10" if y_is_log_bot else "linear"),
            limits=p_bot.y1_axis.limits,
        ),
    ]
    _record_graph_render_meta(gp.name, _bode_panel_layers, _bode_targets)
    return gp


def _clean_colorbar_decimals(lo: float, hi: float) -> int:
    """Choose clean non-cluttered decimal precision for native Origin SPECTRUM1 colorbars."""
    span = abs(float(hi) - float(lo))
    if span <= 1e-12:
        return 1
    if span >= 5.0 and abs(lo - round(lo)) < 1e-3 and abs(hi - round(hi)) < 1e-3:
        if span >= 10.0 or abs((span / 4.0) - round(span / 4.0)) < 1e-3 or abs((span / 5.0) - round(span / 5.0)) < 1e-3:
            return 0
    if span >= 2.0:
        return 1
    return 2


def _render_surface_4d_page(
    op: Any,
    fig_spec: cg.FigureSpec,
    panel: cg.PanelSpec,
    page_lname: str,
    pal_tmp_dir: Path,
) -> Any:
    """
    Render native 3D/4D OpenGL Surface (`glCMAPProject` / `glCMAP`) or 3D Waterfall (`glWater3D`)
    using the OriginPro 2024 verified LabTalk/SWIG pipeline.
    """
    spec = ob.get_active_spec()
    pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
    ly = panel.layers[0]
    s0 = ly.series[0]
    meta_s = dict(s0.meta or {})
    sub_kind = str(meta_s.get("surface_style") or fig_spec.subtype or "surface_projection").strip().lower()
    font_fam = str(spec.get("font_family") or "Times New Roman").strip()
    face_dw = int(ob.get_font_face_dword(op, font_fam))
    f_id = ob.get_font_id(op)
    bold_i = int(spec["bold_int"])
    ink_int = ot.hex_to_origin_rgb_int("#111111")
    ax_3d = min(28.0, max(16.0, float(spec["axis_title_pt"]) * 0.95))
    tk_3d = min(22.0, max(12.0, float(spec["tick_label_pt"]) * 0.88))
    cb_tk_3d = min(20.0, max(12.0, float(spec["tick_label_pt"]) * 0.82))
    cb_tit_3d = min(23.0, max(13.0, float(spec["axis_title_pt"]) * 0.82))

    x_arr = np.asarray(s0.matrix_x or list(range(len((s0.matrix_z or [[]])[0]))), dtype=float)
    y_arr = np.asarray(s0.matrix_y or list(range(len(s0.matrix_z or []))), dtype=float)
    z_np = np.asarray(s0.matrix_z, dtype=float)
    ny, nx = z_np.shape

    x_title = ob.prepare_plot_label_rich_text(cg.compose_axis_title_unit(panel.x_axis.label, panel.x_axis.unit), format_math=True)
    y_title = ob.prepare_plot_label_rich_text(cg.compose_axis_title_unit(panel.y1_axis.label, panel.y1_axis.unit), format_math=True)
    z_raw_lbl = panel.z_axis.label if panel.z_axis is not None else "Z"
    z_raw_u = panel.z_axis.unit if panel.z_axis is not None else None
    z_title = ob.prepare_plot_label_rich_text(cg.compose_axis_title_unit(z_raw_lbl, z_raw_u), format_math=True)
    c_lbl_raw = str(meta_s.get("c_label") or z_raw_lbl or "Value")
    c_title = ob.prepare_plot_label_rich_text(cg.compose_axis_title_unit(c_lbl_raw, meta_s.get("c_unit")), format_math=True)

    # Escape backslashes once for LabTalk double-quoted string literals
    def _lt_q(val: str) -> str:
        return str(val or "").replace('"', '\\"')

    if sub_kind == "waterfall_3d" or ly.mark == "waterfall_3d":
        gp = oc.safe_new_graph(op, lname=page_lname, template="glWater3D")
        ob.set_graph_page_inches(gp, pw, ph)
        gl = gp[0]
        wb = op.new_book("w", lname=f"{page_lname}_Water3D")
        ws = wb[0]
        ws.cols = 1 + ny
        ws.from_list(0, x_arr.tolist(), lname=panel.x_axis.label or "X", axis="X")
        slice_lbls = list(meta_s.get("slice_labels") or [f"{yv:g}" for yv in y_arr])
        for row_i in range(ny):
            sl_nm = str(slice_lbls[row_i]) if row_i < len(slice_lbls) else f"{y_arr[row_i]:g}"
            ws.from_list(1 + row_i, z_np[row_i].tolist(), lname=sl_nm, axis="Y")
        ws.cols_axis("X" + "Y" * ny)

        stops = list(ly.palette_colors or ot.get_scheme_color_stops(ly.color_scheme or "viridis"))
        row_cols = ot.interpolate_color_stops(stops, max(2, ny))
        ob.activate_layer(op, gp, 1)
        for row_i in range(ny):
            gl.add_plot(ws, coly=1 + row_i, colx=0, type="?")
            hx = ot.normalize_hex(row_cols[row_i % len(row_cols)])
            r_c, g_c, b_c = int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)
            gl.lt_exec(f"set plot{row_i + 1} -c color({r_c},{g_c},{b_c}); set plot{row_i + 1} -w 900;")
        gl.rescale()
        gl.lt_exec(
            f'xb.text$="{_lt_q(x_title)}"; yl.text$="{_lt_q(z_title)}"; '
            f'zf.text$="{_lt_q(y_title)}"; zb.text$="{_lt_q(y_title)}"; '
            f'xb.font=font("{font_fam}"); yl.font=font("{font_fam}"); zf.font=font("{font_fam}"); zb.font=font("{font_fam}"); '
            f"xb.fsize={ax_3d:.1f}; yl.fsize={ax_3d:.1f}; zf.fsize={ax_3d:.1f}; zb.fsize={ax_3d:.1f}; "
            f"xb.bold={bold_i}; yl.bold={bold_i}; zf.bold={bold_i}; zb.bold={bold_i}; "
            f'layer.x.label.font=font("{font_fam}"); layer.y.label.font=font("{font_fam}"); layer.z.label.font=font("{font_fam}"); '
            f"layer.x.label.pt={tk_3d:.1f}; layer.y.label.pt={tk_3d:.1f}; layer.z.label.pt={tk_3d:.1f}; "
            f"layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i}; layer.z.label.bold={bold_i}; "
            f"layer.x.maxTicks=5; layer.y.maxTicks=5; layer.z.maxTicks=6;"
        )
        _record_graph_render_meta(gp.name, {panel.panel_id: {"primary": 1, "y2": None, "geometry_target_in": None}}, [])
        return gp

    tpl_3d = "glCMAP" if sub_kind == "surface" else "glCMAPProject"
    gp = oc.safe_new_graph(op, lname=page_lname, template=tpl_3d)
    ob.set_graph_page_inches(gp, pw, ph)
    gl = gp[0]

    mc_raw = meta_s.get("matrix_c")
    has_4d_c = mc_raw is not None
    c_np = np.asarray(mc_raw, dtype=float) if has_4d_c else z_np

    mb = op.new_book("m", lname=f"{page_lname}_Mat4D")
    ms = mb[0]
    if has_4d_c:
        ms.from_np(np.stack([z_np, c_np], axis=0))
    else:
        ms.from_np2d(z_np)
    ms.lt_exec(f"mdim cols:={nx} rows:={ny} x1:={float(x_arr[0])} x2:={float(x_arr[-1])} y1:={float(y_arr[0])} y2:={float(y_arr[-1])};")

    ob.activate_layer(op, gp, 1)
    p1 = gl.add_plot(ms, colz=0, type="?")
    if has_4d_c:
        mo0 = ms.obj[0].DatasetName
        mo1 = ms.obj[1].DatasetName
        gl.lt_exec(f"set {mo0} -b3c {mo1};")

    gl.rescale()
    if panel.x_axis.limits is not None:
        gl.set_xlim(float(panel.x_axis.limits[0]), float(panel.x_axis.limits[1]))
    if panel.y1_axis.limits is not None:
        gl.set_ylim(float(panel.y1_axis.limits[0]), float(panel.y1_axis.limits[1]))
    if panel.z_axis is not None and panel.z_axis.limits is not None:
        gl.set_zlim(float(panel.z_axis.limits[0]), float(panel.z_axis.limits[1]))

    rotx = meta_s.get("rotx")
    roty = meta_s.get("roty")
    rotz = meta_s.get("rotz")
    if rotx is not None:
        gl.lt_exec(f"layer.gl.rotx={float(rotx)};")
    if roty is not None:
        gl.lt_exec(f"layer.gl.roty={float(roty)};")
    if rotz is not None:
        gl.lt_exec(f"layer.gl.rotz={float(rotz)};")

    c_lims_raw = meta_s.get("c_limits")
    if isinstance(c_lims_raw, (list, tuple)) and len(c_lims_raw) == 2:
        c_lo, c_hi = float(min(c_lims_raw)), float(max(c_lims_raw))
    else:
        c_lo, c_hi = float(np.nanmin(c_np)), float(np.nanmax(c_np))
    if abs(c_hi - c_lo) < 1e-12:
        c_hi = c_lo + 1.0
    pal_3d_f = pal_tmp_dir / f"{gp.name}_3d.pal"
    _apply_2d_mplot_colormap_and_zlevels(p1, ly, pal_3d_f, c_lo, c_hi)

    gl.lt_exec(f'xb.text$="{_lt_q(x_title)}"; yl.text$="{_lt_q(y_title)}";')
    for znm in ("zb", "zf", "zl", "zr"):
        gl.lt_exec(f'{znm}.text$="{_lt_q(z_title)}"; {znm}.font=font("{font_fam}"); {znm}.fsize={ax_3d:.1f}; {znm}.bold={bold_i};')
    gl.lt_exec(
        f'xb.font=font("{font_fam}"); yl.font=font("{font_fam}"); xb.fsize={ax_3d:.1f}; yl.fsize={ax_3d:.1f}; '
        f"xb.bold={bold_i}; yl.bold={bold_i}; "
        f'layer.x.label.font=font("{font_fam}"); layer.y.label.font=font("{font_fam}"); layer.z.label.font=font("{font_fam}"); '
        f"layer.x.label.pt={tk_3d:.1f}; layer.y.label.pt={tk_3d:.1f}; layer.z.label.pt={tk_3d:.1f}; "
        f"layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i}; layer.z.label.bold={bold_i}; "
        f"layer.x.maxTicks=5; layer.y.maxTicks=5; layer.z.maxTicks=6;"
    )
    if meta_s.get("show_mesh") is False:
        gl.lt_exec("range rs3 = !1; set rs3 -m 0;")

    dec_c = _clean_colorbar_decimals(c_lo, c_hi)
    oc.style_native_colorscale(
        op,
        gp.name,
        0,
        left_pct_of_layer=91.0,
        top_pct_of_layer=8.0,
        height_pct_of_layer=72.0,
        bar_thickness_pct=70.0,
        tick_pt=cb_tk_3d,
        title_pt=cb_tit_3d,
        face_dword=face_dw,
        font_id=f_id,
        bold_int=bold_i,
        ink_int=ink_int,
        border_width=max(1.2, float(spec["inset_box_lw_pt"])),
        title_rich=c_title,
        dec_places=dec_c,
        gl_fallback=gl,
    )
    _record_graph_render_meta(gp.name, {panel.panel_id: {"primary": 1, "y2": None, "geometry_target_in": None}}, [])
    return gp


def _render_lshape_triple_page(
    op: Any,
    fig_spec: cg.FigureSpec,
    page_lname: str,
    pal_tmp_dir: Path,
) -> Any:
    """Render 3-layer L-shaped figure (`marginal_joint_lshape` or `lshape_operando_triple`) with aligned frames."""
    spec = ob.get_active_spec()
    pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
    p_by_role = {str(p.meta.get("lshape_role") or ""): p for p in fig_spec.panels}
    p_main = p_by_role.get("main") or fig_spec.panels[0]
    p_top = p_by_role.get("top") or fig_spec.panels[1]
    p_right = p_by_role.get("right") or fig_spec.panels[2]

    has_2d_main = any(ly.mark in ("contour_pseudocolor", "matrix_heatmap") for ly in p_main.layers)
    has_ls_cb_tit = bool(has_2d_main and p_main.z_axis is not None and str(p_main.z_axis.label or "").strip())
    def_main = (17.0, 30.5, 44.5 if has_ls_cb_tit else 47.0, 52.5) if has_2d_main else (18.5, 30.5, 52.0, 52.5)
    r_main = tuple(float(v) for v in (p_main.meta.get("explicit_rect_pct") or def_main))
    r_top = tuple(float(v) for v in (p_top.meta.get("explicit_rect_pct") or (r_main[0], 8.5, r_main[2], 19.5)))
    def_rw = (15.5 if has_ls_cb_tit else 16.0) if has_2d_main else 19.5
    def_gap = 3.2 if has_2d_main else 2.5
    r_right = tuple(float(v) for v in (p_right.meta.get("explicit_rect_pct") or (r_main[0] + r_main[2] + def_gap, r_main[1], def_rw, r_main[3])))

    tpl_main = "Heat_Map_With_Labels" if has_2d_main else None
    gp = oc.safe_new_graph(op, lname=page_lname, template=tpl_main)
    ob.set_graph_page_inches(gp, pw, ph)
    wb = op.new_book("w", lname=f"{page_lname}_LShape")
    used_sheets: set[str] = set()

    ax_pt = min(25.0, float(spec["axis_title_pt"]) * 0.90)
    tk_pt = min(20.5, float(spec["tick_label_pt"]) * 0.88)
    leg_pt = min(18.5, float(spec["legend_pt"]) * 0.85)
    bold_i = int(spec["bold_int"])
    f_id = ob.get_font_id(op)
    ink_int = ot.hex_to_origin_rgb_int("#111111")

    # Layer 1: Main panel (Cartesian scatter/ellipses OR 2D contour pseudocolor)
    gl_main = gp[0]
    ob.activate_layer(op, gp, 1)
    main_leg: List[Tuple[Any, ...]] = []
    pc_main = None
    z_lo_m, z_hi_m = 0.0, 1.0
    if has_2d_main:
        c_ly = next(ly for ly in p_main.layers if ly.mark in ("contour_pseudocolor", "matrix_heatmap"))
        mat_s = c_ly.series[0]
        z_np = np.asarray(mat_s.matrix_z, dtype=float)
        xa = [float(v) for v in (mat_s.matrix_x or list(range(1, z_np.shape[1] + 1)))]
        ya = [float(v) for v in (mat_s.matrix_y or list(range(1, z_np.shape[0] + 1)))]
        z_lo_m, z_hi_m = _resolve_contour_2d_z_range(z_np, p_main, c_ly)
        z_clip = np.clip(z_np, z_lo_m, z_hi_m)
        z_rnd, y_lo_m, y_hi_m = _prepare_contour_2d_render_matrix(
            z_clip, has_y_lbls=False, hide_contour_lines=bool(c_ly.hide_contour_lines), y1=ya[0], y2=ya[-1]
        )
        mb = op.new_book("m", lname=f"{page_lname}_Mat")
        ms = mb[0]
        ms.from_np(z_rnd)
        ms.xymap = (xa[0], xa[-1], y_lo_m, y_hi_m)
        pcode = 105 if c_ly.hide_contour_lines else 226
        pc_main = gl_main.add_mplot(ms, 0, type=pcode)
        gl_main.lt_exec("if (exist(3DCOLOR, 16)) { label -r 3DCOLOR; }; layer.speed.mode=0;")
        pal_f = pal_tmp_dir / f"{gp.name}_ls2d.pal"
        _apply_2d_mplot_colormap_and_zlevels(pc_main, c_ly, pal_f, z_lo_m, z_hi_m)
        try:
            tr_hm_l = pc_main.obj.Theme
            if tr_hm_l is not None and pcode == 105:
                tr_hm_l.SetDoubleValue(0.0, "SeparatorWidth")
                if tr_hm_l.DataPlot is not None:
                    tr_hm_l.DataPlot.SetDoubleValue(0.0, "MeshLineWidth")
                if getattr(tr_hm_l, "Label", None) is not None:
                    tr_hm_l.Label.SetIntValue(0, "Enable")
                pc_main.obj.Theme = tr_hm_l
        except Exception:
            pass
    else:
        for ly in p_main.layers:
            main_leg.extend(_plot_layer_into_glayer(op, gp, gl_main, 1, ly, p_main, wb, used_sheets, pal_tmp_dir))

    xb_m, yb_m = _apply_single_axis_layer_style(
        op, gp, gl_main, 1, p_main, rect_pct=r_main, axis_title_pt=ax_pt, tick_label_pt=tk_pt,
        use_fixed_layer_scale=True, wb=wb, used_sheets=used_sheets,
    )
    if has_2d_main and pc_main is not None:
        pal_f = pal_tmp_dir / f"{gp.name}_ls2d.pal"
        _apply_2d_mplot_colormap_and_zlevels(pc_main, p_main.layers[0], pal_f, z_lo_m, z_hi_m)
        gl_main.lt_exec("range rcm = !1; set rcm -Z 0;")
    if p_main.guides:
        _render_guides_into_glayer(op, gp, gl_main, 1, p_main.guides, wb, used_sheets, xb_m, yb_m, rect_pct=r_main)
        gl_main.set_xlim(xb_m[0], xb_m[1])
        gl_main.set_ylim(yb_m[0], yb_m[1])
    ls_inc_x = ob.compute_nice_linear_step(xb_m[0], xb_m[1], max_ticks=5) if p_main.x_axis.axis_kind != "categorical" else None
    ls_inc_y = ob.compute_nice_linear_step(yb_m[0], yb_m[1], max_ticks=6) if p_main.y1_axis.axis_kind != "categorical" else None
    ls_inc_cmd = ""
    if ls_inc_x:
        ls_inc_cmd += f" layer.x.inc={ls_inc_x};"
    if ls_inc_y:
        ls_inc_cmd += f" layer.y.inc={ls_inc_y};"
    gl_main.lt_exec(f"layer.x.label.rotate=0; layer.x.maxTicks=5; layer.y.maxTicks=6;{ls_inc_cmd}")
    ob.sanitize_layer_frames_and_grids(gl_main, remove_default_legend=True, op=op, gp=gp, layer_num_1based=1)

    # Layer 2: Top marginal / slice panel sharing exact X rect and limits
    gl_top = gp.add_layer(0)
    top_leg: List[Tuple[Any, ...]] = []
    for ly in p_top.layers:
        top_leg.extend(_plot_layer_into_glayer(op, gp, gl_top, 2, ly, p_top, wb, used_sheets, pal_tmp_dir))
    _apply_single_axis_layer_style(
        op, gp, gl_top, 2, p_top, rect_pct=r_top, axis_title_pt=ax_pt, tick_label_pt=tk_pt,
        x_label_mode="hide", use_fixed_layer_scale=True, wb=wb, used_sheets=used_sheets,
    )
    gl_top.set_xlim(xb_m[0], xb_m[1])
    gl_top.lt_exec(f"layer.x.from={xb_m[0]}; layer.x.to={xb_m[1]}; layer.y.maxTicks=3;")
    ob.sanitize_layer_frames_and_grids(gl_top, remove_default_legend=True, op=op, gp=gp, layer_num_1based=2)

    # Layer 3: Right marginal / profile panel sharing exact Y rect and limits
    gl_right = gp.add_layer(0)
    for ly in p_right.layers:
        _plot_layer_into_glayer(op, gp, gl_right, 3, ly, p_right, wb, used_sheets, pal_tmp_dir)
    _apply_single_axis_layer_style(
        op, gp, gl_right, 3, p_right, rect_pct=r_right, axis_title_pt=ax_pt, tick_label_pt=tk_pt,
        hide_y_override=True, y_label_mode="hide", use_fixed_layer_scale=True, wb=wb, used_sheets=used_sheets,
    )
    gl_right.set_ylim(yb_m[0], yb_m[1])
    gl_right.lt_exec(f"layer.y.from={yb_m[0]}; layer.y.to={yb_m[1]}; layer.x.maxTicks=3;")
    ob.sanitize_layer_frames_and_grids(gl_right, remove_default_legend=True, op=op, gp=gp, layer_num_1based=3)

    # Place legend neatly inside the top-right empty L-quadrant!
    if main_leg or top_leg:
        ur_box = (r_right[0], r_top[1], max(16.0, r_right[2]), max(14.0, r_top[3]))
        if main_leg:
            leg_entries_ls = [(f"1.{e[0]}", *e[1:]) for e in main_leg]
            leg_gl, leg_lay_n = gl_main, 1
        else:
            leg_entries_ls = [(f"2.{e[0]}", *e[1:]) for e in top_leg]
            leg_gl, leg_lay_n = gl_top, 2
        ob.configure_custom_legend(
            leg_gl,
            leg_entries_ls,
            fontsize=leg_pt,
            horizontal=False,
            pos_mode="corner_upper_left",
            layer_rect_pct=ur_box,
            use_explicit_rect=True,
            op=op,
            gp=gp,
            layer_num_1based=leg_lay_n,
        )

    # For operando triple, style SPECTRUM1 strictly to the right of panel_right!
    if has_2d_main and p_main.z_axis is not None:
        face_dw_ls = int(ob.get_font_face_dword(op, str(spec.get("font_family") or "Times New Roman")))
        cb_x_page = r_right[0] + r_right[2] + 1.8
        cs_left_rel = ((cb_x_page - r_main[0]) / max(r_main[2], 1e-6)) * 100.0
        z_rich_ls = ob.prepare_plot_label_rich_text(
            cg.compose_axis_title_unit(p_main.z_axis.label, p_main.z_axis.unit), format_math=True
        )
        cs_dec_ls = _clean_colorbar_decimals(z_lo_m, z_hi_m)
        oc.style_native_colorscale(
            op,
            gp.name,
            0,
            left_pct_of_layer=cs_left_rel,
            top_pct_of_layer=0.0,
            height_pct_of_layer=100.0,
            bar_thickness_pct=88.0,
            tick_pt=tk_pt * 0.85,
            title_pt=ax_pt * 0.85,
            face_dword=face_dw_ls,
            font_id=f_id,
            bold_int=bold_i,
            ink_int=ink_int,
            border_width=float(spec["inset_box_lw_pt"]),
            title_rich=z_rich_ls,
            dec_places=cs_dec_ls,
            gl_fallback=gl_main,
        )

    _ls_panels = {
        p_main.panel_id: {"primary": 1, "y2": None, "geometry_target_in": None},
        p_top.panel_id: {"primary": 2, "y2": None, "geometry_target_in": None},
        p_right.panel_id: {"primary": 3, "y2": None, "geometry_target_in": None},
    }
    _ls_targets = [
        _norm_axis_target(1, "x", scale=p_main.x_axis.scale, limits=p_main.x_axis.limits),
        _norm_axis_target(1, "y", scale=p_main.y1_axis.scale, limits=p_main.y1_axis.limits),
        _norm_axis_target(2, "x", scale=p_top.x_axis.scale, limits=p_main.x_axis.limits),
        _norm_axis_target(3, "y", scale=p_right.y1_axis.scale, limits=p_main.y1_axis.limits),
    ]
    _record_graph_render_meta(gp.name, _ls_panels, _ls_targets)
    return gp


def _render_parity_residual_page(
    op: Any,
    fig_spec: cg.FigureSpec,
    page_lname: str,
    pal_tmp_dir: Path,
) -> Any:
    """Render 2-layer stacked fit/parity + bottom residual panel sharing identical X frame and limits."""
    spec = ob.get_active_spec()
    pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
    p_top, p_bot = fig_spec.panels[0], fig_spec.panels[1]
    r_top = tuple(float(v) for v in (p_top.meta.get("explicit_rect_pct") or (19.5, 8.5, 72.5, 49.0)))
    r_bot = tuple(float(v) for v in (p_bot.meta.get("explicit_rect_pct") or (19.5, 62.5, 72.5, 22.0)))

    gp = oc.safe_new_graph(op, lname=page_lname, template=None)
    ob.set_graph_page_inches(gp, pw, ph)
    wb = op.new_book("w", lname=f"{page_lname}_ParRes")
    used_sheets: set[str] = set()

    ax_pt = min(25.5, float(spec["axis_title_pt"]) * 0.94)
    tk_pt = min(21.5, float(spec["tick_label_pt"]) * 0.94)

    gl_top = gp[0]
    top_leg: List[Tuple[Any, ...]] = []
    for ly in p_top.layers:
        top_leg.extend(_plot_layer_into_glayer(op, gp, gl_top, 1, ly, p_top, wb, used_sheets, pal_tmp_dir))
    xb, yb_top = _apply_single_axis_layer_style(
        op, gp, gl_top, 1, p_top, rect_pct=r_top, axis_title_pt=ax_pt, tick_label_pt=tk_pt,
        x_label_mode="hide", use_fixed_layer_scale=True, wb=wb, used_sheets=used_sheets,
    )
    if p_top.guides:
        _render_guides_into_glayer(op, gp, gl_top, 1, p_top.guides, wb, used_sheets, xb, yb_top, rect_pct=r_top)
        gl_top.set_xlim(xb[0], xb[1])
        gl_top.set_ylim(yb_top[0], yb_top[1])
    if top_leg and p_top.legend_style != "none":
        _configure_panel_main_legend(
            op, gp, gl_top, p_top, top_leg, xb, yb_top, r_top,
            use_interior_top=(p_top.legend_style == "interior_top"),
            page_h_in=ph, base_legend_pt=min(20.0, float(spec["legend_pt"]) * 0.92),
        )
    gl_top.lt_exec("layer.y.maxTicks=5;")

    gl_bot = gp.add_layer(0)
    band_half = p_bot.meta.get("band_half")
    if band_half is not None and float(band_half) > 0.0:
        bh = float(band_half)
        sh_b = ob.unique_origin_short_name("ResBand", used_sheets, default="ResBand")
        wks_rb = wb.add_sheet(sh_b)
        wks_rb.cols = 3
        wks_rb.from_list(0, [xb[0], xb[1]], lname="BX", axis="X")
        wks_rb.from_list(1, [bh, bh], lname="BUp", axis="Y")
        wks_rb.from_list(2, [-bh, -bh], lname="BLo", axis="Y")
        wks_rb.cols_axis("XYY")
        ob.activate_layer(op, gp, 2)
        band_oc = ob._hex_to_origin_color(op, "#DBEAFE")
        p_bu = gl_bot.add_plot(wks_rb, coly=1, colx=0, type="l")
        bu_idx = len(gl_bot.plot_list())
        p_bl = gl_bot.add_plot(wks_rb, coly=2, colx=0, type="l")
        bl_idx = len(gl_bot.plot_list())
        p_bu.color = band_oc
        p_bl.color = band_oc
        p_bu.set_fill_area(above=band_oc, type=9, below=band_oc)
        p_bu.transparency = 35
        p_bl.transparency = 100
        gl_bot.lt_exec(f"range rbu = !{bu_idx}; set rbu -w 1; range rbl = !{bl_idx}; set rbl -w 1;")

    for ly in p_bot.layers:
        _plot_layer_into_glayer(op, gp, gl_bot, 2, ly, p_bot, wb, used_sheets, pal_tmp_dir)
    xb_b, yb_bot = _apply_single_axis_layer_style(
        op, gp, gl_bot, 2, p_bot, rect_pct=r_bot, axis_title_pt=ax_pt, tick_label_pt=tk_pt,
        use_fixed_layer_scale=True, wb=wb, used_sheets=used_sheets,
    )
    if p_bot.guides:
        _render_guides_into_glayer(op, gp, gl_bot, 2, p_bot.guides, wb, used_sheets, xb, yb_bot, rect_pct=r_bot)
        gl_bot.set_xlim(xb[0], xb[1])
        gl_bot.set_ylim(yb_bot[0], yb_bot[1])
    gl_bot.lt_exec("layer.x.maxTicks=6; layer.y.maxTicks=4; label -r Legend;")

    _record_graph_render_meta(
        gp.name,
        {
            p_top.panel_id: {"primary": 1, "y2": None, "geometry_target_in": None},
            p_bot.panel_id: {"primary": 2, "y2": None, "geometry_target_in": None},
        },
        [
            _norm_axis_target(1, "x", scale=p_top.x_axis.scale, limits=p_top.x_axis.limits),
            _norm_axis_target(1, "y", scale=p_top.y1_axis.scale, limits=p_top.y1_axis.limits),
            _norm_axis_target(2, "x", scale=p_bot.x_axis.scale, limits=p_bot.x_axis.limits),
            _norm_axis_target(2, "y", scale=p_bot.y1_axis.scale, limits=p_bot.y1_axis.limits),
        ],
    )
    return gp


def render_figure_spec_origin(
    fig_spec: cg.FigureSpec | Dict[str, Any],
    out_dir: str | Path,
    out_opju: Optional[str | Path] = None,
    export_images: bool = True,
    export_pdf: Optional[bool] = None,
    *,
    origin_extension: Optional[Dict[str, Any]] = None,
    draft_gate: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Render a validated `FigureSpec` natively in OriginPro (2018-2026+ native & <2018 `.opj` fallback):
    - Applies optional validated L3 `origin_extension` strictly at stage `'before_export'`
    - Exports 300/600 DPI lossless LZW `.tif` + optional `.png` / vector `.pdf` + `<=960 px` `_qa_previews/*_preview.jpg`
      via `export_origin_publication_figures` strictly AFTER all styling/Theme/Overlay commits finish
    - Saves full editable `.opju` (or `.opj` on Origin < 9.5) project (`out_opju` when `fig_spec.build_opju` is True)
    - Captures uniform post-render `opju_snapshot` inside the same COM session (zero extra COM cost).
    """
    spec = fig_spec if isinstance(fig_spec, cg.FigureSpec) else cg.FigureSpec.from_dict(fig_spec)
    style_ov = (spec.theme or {}).get("style_overrides") if isinstance(spec.theme, dict) else None
    ob.set_active_style(
        spec.theme if spec.theme else spec.style_preset,
        style_overrides=style_ov,
        journal_spec=spec.journal_spec,
    )
    layout_spec = getattr(spec, "layout", None)
    layout_plan: Optional[Any] = None
    if layout_spec is not None:
        _validate_layout_coord_compatibility(spec)
        layout_plan = cg.solve_figure_layout_inches(spec, ob.get_active_spec())

    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    exp_spec = ot.resolve_export_spec(
        spec.meta.get("export_spec") or spec.meta,
        journal_spec=spec.journal_spec,
    )
    want_pdf = bool(export_pdf) if export_pdf is not None else bool(exp_spec["export_pdf"])
    auto_page_w_in = float(exp_spec["target_width_in"])
    if layout_plan is not None:
        auto_page_w_in = float(layout_plan.page_w_in)
    elif (
        auto_page_w_in <= 0.0
        and int(exp_spec["margin_mode"]) == 2
        and spec.journal_spec
        and str(spec.journal_spec).strip().lower() != "presentation_4_3"
    ):
        act_sp = ob.get_active_spec()
        is_sq_single = bool(len(spec.panels) == 1 and spec.panels[0].equal_aspect)
        auto_page_w_in = float(act_sp.get("page_sq_w_in" if is_sq_single else "page_rect_w_in", 0.0))
    exp_kw: Dict[str, Any] = {
        "width_in": auto_page_w_in,
        "make_qa_preview": bool(exp_spec["make_qa_preview"]),
        "export_pdf": want_pdf,
        "tif_dpi": int(exp_spec["dpi"]),
        "margin_mode": int(exp_spec["margin_mode"]),
        "trim_pad_px": exp_spec.get("trim_pad_px"),
        "export_tif": bool(exp_spec["export_tif"]),
        "tif_compression": str(exp_spec["compression"]),
        "export_png": bool(exp_spec["export_png"]),
    }

    stem = _sanitize_file_stem(spec.title, default=f"SciOrigin_{spec.mode}")
    opju_target = Path(out_opju).resolve() if out_opju is not None else (out_p / f"{stem}.opju")

    panel_figures: Dict[str, Dict[str, str]] = {}
    all_exported_files: List[str] = []
    graph_names: List[str] = []
    primary_figures: Dict[str, str] = {}
    ext_receipt: Optional[Dict[str, Any]] = None
    opju_snapshot: Optional[Dict[str, Any]] = None
    session_diags: List[Dict[str, Any]] = []

    is_bode_dual = (
        spec.mode == "bode_dual_panel"
        or (len(spec.panels) == 2 and any(p.meta.get("bode_panel") for p in spec.panels))
    )
    is_multi_track = (
        spec.mode == "multi_track_profile"
        or any(p.meta.get("multi_track") for p in spec.panels)
    )
    is_xy_fit_band = (
        spec.mode in ("xy_fit_and_band", "dose_response_4pl")
        or (
            len(spec.panels) == 1
            and any(ly.mark == "line_band" or ly.layer_id == "xy_fit_main" for ly in spec.panels[0].layers)
        )
    )

    _clear_graph_render_meta()
    with tempfile.TemporaryDirectory(prefix="sciorigin_pal_") as tmp_dir_str:
        pal_tmp_dir = Path(tmp_dir_str)
        with _tracked_origin_session({"entered": False}) as op:
            oc.clear_session_export_receipts()
            root_pe = op.pe.cd()
            standalone_pages: List[Tuple[str, str, Any]] = []

            if (
                spec.mode == "surface_4d_colormap"
                or (len(spec.panels) == 1 and str(getattr(spec.panels[0], "coord", "") or "").lower() == "3d_surface")
            ):
                exp_kw["margin_mode"] = 2
                gp_main = _render_surface_4d_page(op, spec, spec.panels[0], stem, pal_tmp_dir)
                graph_names.append(gp_main.name)

            elif spec.mode in ("marginal_joint_lshape", "lshape_operando_triple") and len(spec.panels) >= 3:
                gp_main = _render_lshape_triple_page(op, spec, stem, pal_tmp_dir)
                graph_names.append(gp_main.name)

            elif spec.mode == "parity_residual_plot" and len(spec.panels) >= 2:
                gp_main = _render_parity_residual_page(op, spec, stem, pal_tmp_dir)
                graph_names.append(gp_main.name)

            elif (
                spec.mode == "contour_pseudocolor_2d"
                and len(spec.panels) == 2
                and any(
                    any(ly.mark in ("contour_pseudocolor", "matrix_heatmap") for ly in p.layers)
                    for p in spec.panels
                )
            ):
                p_contour = next(
                    p for p in spec.panels if any(ly.mark in ("contour_pseudocolor", "matrix_heatmap") for ly in p.layers)
                )
                p_side = next(p for p in spec.panels if p.panel_id != p_contour.panel_id)
                gp_main = _render_contour_2d_page(
                    op, spec, p_contour, p_side, stem, pal_tmp_dir, layout_plan=layout_plan
                )
                graph_names.append(gp_main.name)

            elif is_xy_fit_band and len(spec.panels) >= 1 and (layout_plan is None or len(spec.panels) == 1):
                gp_main = _render_xy_fit_and_band_page(op, spec.panels[0], stem, pal_tmp_dir)
                graph_names.append(gp_main.name)

            elif is_bode_dual and len(spec.panels) >= 2:
                gp_main = _render_bode_dual_panel_page(op, spec, stem, pal_tmp_dir, layout_plan=layout_plan)
                graph_names.append(gp_main.name)

            elif is_multi_track and len(spec.panels) >= 1:
                gp_main = _render_multi_track_page(op, spec, stem, pal_tmp_dir, layout_plan=layout_plan)
                graph_names.append(gp_main.name)

            elif len(spec.panels) == 1:
                p0 = spec.panels[0]
                is_non_cart_1 = str(getattr(p0, "coord", "cartesian") or "cartesian").strip().lower() in (
                    "ternary",
                    "polar",
                    "radar",
                    "pie",
                ) or any(ly.mark in ("pie", "pie_2d", "pie_3d") for ly in p0.layers)
                has_2d_1 = any(ly.mark in ("contour_pseudocolor", "matrix_heatmap") for ly in p0.layers)
                if layout_plan is not None and has_2d_1:
                    gp_main = _render_contour_2d_page(
                        op, spec, p0, None, stem, pal_tmp_dir, layout_plan=layout_plan
                    )
                elif layout_plan is not None and not is_non_cart_1:
                    gp_main = _render_multi_panel_composite_page(
                        op, spec, stem, pal_tmp_dir, layout_plan=layout_plan
                    )
                else:
                    gp_main = _render_single_panel_page(op, p0, stem, pal_tmp_dir)
                graph_names.append(gp_main.name)

            else:
                export_standalone = True if layout_spec is None else bool(getattr(layout_spec, "export_standalone_panels", False))
                if export_standalone:
                    for idx, pnl in enumerate(spec.panels):
                        op.pe.cd(root_pe)
                        letter = pnl.tag or chr(ord("a") + idx)
                        safe_pid = ob.sanitize_origin_short_name(pnl.panel_id, f"P{idx+1}", max_len=16)
                        sub_f = op.pe.mkdir(f"Panel_{letter}_{safe_pid}", True)
                        op.pe.cd(sub_f)
                        gp_sub = _render_single_panel_page(op, pnl, f"{stem}_{pnl.panel_id}", pal_tmp_dir)
                        graph_names.append(gp_sub.name)
                        sub_stem = (
                            f"{stem}_QV"
                            if (spec.subtype == "galvanostatic_dqdv" and idx == 0)
                            else (
                                f"{stem}_dQdV"
                                if (spec.subtype == "galvanostatic_dqdv" and idx == 1)
                                else f"{stem}_{pnl.panel_id}"
                            )
                        )
                        standalone_pages.append((pnl.panel_id, sub_stem, gp_sub))

                op.pe.cd(root_pe)
                gp_main = _render_multi_panel_composite_page(
                    op, spec, stem, pal_tmp_dir, layout_plan=layout_plan
                )
                graph_names.append(gp_main.name)

            # Controlled L3 extension strictly at stage='before_export' (fail-fast before export on error)
            ext_failed = False
            if origin_extension is not None:
                ext_gps = [gp_main, *(gp_sub for _, _, gp_sub in standalone_pages)]
                ext_receipt = apply_origin_extension_plan(op, ext_gps, origin_extension)
                ext_failed = ext_receipt.get("status") in ("rejected", "failed")

            def _capture_live_snapshot(project_path_val: Optional[str]) -> Dict[str, Any]:
                snap_entries: List[Dict[str, Any]] = []
                ordered_snap_targets: List[Tuple[str, str]] = [(gp_main.name, "primary")]
                for _pid, _sub_stem, gp_sub in standalone_pages:
                    ordered_snap_targets.append((gp_sub.name, "standalone"))
                for gname_s, grole in ordered_snap_targets:
                    gp_live = op.find_graph(gname_s)
                    if gp_live is None:
                        continue
                    g_bind = ob.snapshot_graph_bindings(op, gp_live, visual_qa=True)
                    meta_g = _GRAPH_RENDER_META.get(gname_s) or {}
                    snap_entries.append(
                        {
                            **g_bind,
                            "role": grole,
                            "panel_layers": dict(meta_g.get("panel_layers") or {}),
                            "axis_targets": list(meta_g.get("axis_targets") or []),
                        }
                    )
                return _build_opju_snapshot(
                    capture="live_post_render",
                    project_path=project_path_val,
                    reopen_verified=None,
                    primary_graph=gp_main.name,
                    graph_entries=snap_entries,
                    exports=oc.get_session_export_receipts(),
                )

            draft_audit_res: Optional[Dict[str, Any]] = None
            draft_only_exit = False
            finalized_in_place = False
            if ext_failed:
                saved_opju = None
                opju_snapshot = None
            else:
                if draft_gate is not None:
                    d_dir = Path(draft_gate["draft_dir"]).resolve()
                    d_dir.mkdir(parents=True, exist_ok=True)
                    d_spec = dict(draft_gate["draft_export_spec"])
                    d_exp_kw = {
                        **exp_kw,
                        "make_qa_preview": bool(d_spec.get("make_qa_preview", False)),
                        "export_pdf": bool(d_spec.get("export_pdf", False)),
                        "tif_dpi": int(d_spec.get("dpi", 120)),
                        "margin_mode": int(d_spec.get("margin_mode", exp_kw["margin_mode"])),
                        "trim_pad_px": d_spec.get("trim_pad_px", exp_kw.get("trim_pad_px")),
                        "export_tif": bool(d_spec.get("export_tif", False)),
                        "tif_compression": str(d_spec.get("compression", exp_kw["tif_compression"])),
                        "export_png": bool(d_spec.get("export_png", True)),
                    }
                    draft_files: List[str] = []
                    if not standalone_pages:
                        # Share ONE COM text-shield lifecycle and ONE snapshot across draft + in-place final export
                        # to avoid repeated shield layer add/destroy churn on the same GraphPage.
                        ob.flush_page_overlays(op, gp_main)
                        ob._strip_hidden_offcanvas_axis_titles(gp_main)
                        tgt_wh_dg = ob._PAGE_TARGET_INCHES.get(str(getattr(gp_main, "name", "") or ""))
                        if tgt_wh_dg is not None:
                            oc.safe_set_page_inches(gp_main, float(tgt_wh_dg[0]), float(tgt_wh_dg[1]))
                        draft_snapshot = _capture_live_snapshot(None)
                        shared_shield_cm = (
                            ob._shield_native_grobj_texts_for_com_export(op, gp_main)
                            if ob._needs_com_text_shield(oc.get_session_capabilities())
                            else contextlib.nullcontext()
                        )
                        with shared_shield_cm:
                            d_primary = ob.export_origin_publication_figures(
                                op, gp_main, d_dir, stem, skip_text_shield=True, **d_exp_kw
                            )
                            draft_files.extend(d_primary.values())
                            draft_audit_res, finalize_now = draft_gate["audit_and_decide"](draft_files, draft_snapshot)
                            if finalize_now:
                                finalized_in_place = True
                                oc.clear_session_export_receipts()
                                if export_images:
                                    primary_figures = ob.export_origin_publication_figures(
                                        op, gp_main, out_p, stem, skip_text_shield=True, **exp_kw
                                    )
                                    all_exported_files.extend(primary_figures.values())
                            else:
                                draft_only_exit = True
                                saved_opju = None
                                all_exported_files = draft_files
                                opju_snapshot = draft_snapshot
                        if finalized_in_place:
                            op.pe.cd(root_pe)
                            saved_opju = ob._safe_save_opju(op, opju_target) if spec.build_opju else None
                            opju_snapshot = dict(draft_snapshot)
                            opju_snapshot["project_path"] = saved_opju
                            opju_snapshot["exports"] = oc.get_session_export_receipts()
                    else:
                        d_primary = ob.export_origin_publication_figures(op, gp_main, d_dir, stem, **d_exp_kw)
                        draft_files.extend(d_primary.values())
                        for _pid, sub_stem, gp_sub in standalone_pages:
                            d_sub = ob.export_origin_publication_figures(op, gp_sub, d_dir, sub_stem, **d_exp_kw)
                            draft_files.extend(d_sub.values())
                        draft_snapshot = _capture_live_snapshot(None)
                        draft_audit_res, finalize_now = draft_gate["audit_and_decide"](draft_files, draft_snapshot)
                        if not finalize_now:
                            draft_only_exit = True
                            saved_opju = None
                            all_exported_files = draft_files
                            opju_snapshot = draft_snapshot
                        else:
                            finalized_in_place = True
                            oc.clear_session_export_receipts()

                if not draft_only_exit and not (finalized_in_place and not standalone_pages):
                    if export_images:
                        primary_figures = ob.export_origin_publication_figures(op, gp_main, out_p, stem, **exp_kw)
                        all_exported_files.extend(primary_figures.values())
                        for pid, sub_stem, gp_sub in standalone_pages:
                            p_figs = ob.export_origin_publication_figures(op, gp_sub, out_p, sub_stem, **exp_kw)
                            panel_figures[pid] = p_figs
                            all_exported_files.extend(p_figs.values())

                    op.pe.cd(root_pe)
                    saved_opju = ob._safe_save_opju(op, opju_target) if spec.build_opju else None
                    opju_snapshot = _capture_live_snapshot(saved_opju)

            caps_final = oc.get_session_capabilities()
            compat_warns = list(oc.get_session_compat_warnings())
            session_diags = list(oc.get_session_diagnostics())

    for _pw in oc.get_session_compat_warnings():
        if _pw not in compat_warns:
            compat_warns.append(_pw)
    for _pd in oc.get_session_diagnostics():
        if _pd not in session_diags:
            session_diags.append(_pd)
    uff_guard_rep = oc.get_last_uff_guard_report()

    result_out: Dict[str, Any] = {
        "opju": saved_opju,
        "primary_figures": primary_figures,
        "panel_figures": panel_figures,
        "all_exported_files": all_exported_files,
        "graph_pages": graph_names,
        "opju_snapshot": opju_snapshot,
        "style_provenance": ob.get_active_spec().get("_provenance", {}),
        "export_spec": exp_spec,
        "origin_compat": {
            **caps_final.to_dict(),
            "warnings": compat_warns,
            "diagnostics": session_diags,
            "uff_hygiene_guard": uff_guard_rep,
        },
    }
    if draft_gate is not None:
        result_out["draft_only"] = draft_only_exit
        result_out["draft_audit"] = draft_audit_res
        result_out["finalized_in_place"] = finalized_in_place
    if ext_receipt is not None:
        result_out["origin_extension"] = ext_receipt
        if ext_failed:
            result_out["status"] = "error"
            result_out["error_code"] = str(ext_receipt.get("error_code") or "ERR_EXTENSION_EXECUTION")
    if layout_plan is not None:
        result_out["layout_plan"] = layout_plan.to_dict()
    return result_out


_onops.bind_renderer_namespace(sys.modules[__name__])
