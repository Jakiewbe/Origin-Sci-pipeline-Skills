"""
origin_domain_builders.py - Procedural Domain Characterization `.opju` Builders for SciOrigin.

Contains the procedural spectroscopy, deconvolution, diffraction, impedance, porosity, sizing,
EPR, powder-compaction, XY-trend, raw-preview, and multi-modal composite `.opju` builders
extracted from `origin_builder.py`.

Layering invariants:
- Layer 2 module (0/6 optional discipline-pack imports; 0 matplotlib imports).
- Accesses core `origin_builder` session/layer/export primitives through `_ob` (bound via
  `bind_builder_namespace` at `origin_builder` import time, ADR-3) so zero reverse import edge
  exists and `mock.patch.object(origin_builder, ...)` / monkeypatch hooks remain 100% live.
"""
from __future__ import annotations

import math
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import layout_solver as ls
import origin_compat as oc
import origin_theme as ot


class _BuilderNamespaceProxy:
    """Live attribute proxy bound to `origin_builder` without creating a cyclic AST import."""

    def __init__(self) -> None:
        self._mod: Any = None

    def bind(self, mod: Any) -> None:
        self._mod = mod

    def __getattr__(self, name: str) -> Any:
        mod = self._mod or sys.modules.get("origin_builder")
        if mod is None:
            raise RuntimeError(
                f"origin_domain_builders requires origin_builder to be imported before accessing {name!r}."
            )
        return getattr(mod, name)


_ob = _BuilderNamespaceProxy()


def bind_builder_namespace(mod: Any) -> None:
    """Bind the live `origin_builder` module namespace (ADR-3 downward callback injection)."""
    _ob.bind(mod)


def _format_peak_callout_rich_text(raw_text: str) -> str:
    txt = str(raw_text or "").strip()
    if not txt:
        return ""
    txt = _ob._unwrap_any_origin_font_override(txt)
    # Convert plain chemical/subscript tokens like `C-F_2` or `CF_x` to Origin `\-(...)` before escaping
    txt = re.sub(r"_\{([^{}]+)\}", r"\\-(\1)", txt)
    txt = re.sub(r"_([A-Za-z0-9+-]+)", r"\\-(\1)", txt)
    bold_i = int(_ob.get_active_spec().get("bold_int", 1))
    if not bold_i or "\\b(" in txt or "\\i(" in txt:
        return txt
    return f"\\b({txt})"


def solve_and_render_repulsive_peak_arrows(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    peak_items: Sequence[Dict[str, Any]],
    x_bounds: Tuple[float, float],
    y_bounds: Tuple[float, float],
    rect_pct: Tuple[float, float, float, float],
    *,
    invert_x: bool = False,
    invert_y: bool = False,
    log_x: bool = False,
    log_y: bool = False,
    top_reserved_pct: float = 10.5,
    obstacle_boxes_pct: Sequence[Tuple[float, float, float, float]] = (),
    envelope_xy: Optional[Tuple[Sequence[float], Sequence[float]]] = None,
    fontsize_pt: Optional[float] = None,
    arrow_lw_pt: Optional[float] = None,
    id_prefix: str = "Peak",
) -> List[Dict[str, Any]]:
    """
    Solve 1D/2D label repulsion in Page-% coordinates and render component-colored bent polyline
    peak-pointing leader arrows (`PeakArr_*` via native LabTalk `draw -n ... -l {x1,y1,x2,y2}`)
    paired with non-overlapping text labels (`PeakLbl_*`).
    """
    if not peak_items:
        return []

    spec = _ob.get_active_spec()
    _ob.activate_layer(op, gp, layer_num_1based)
    pw_in, ph_in = _ob._PAGE_TARGET_INCHES.get(
        gp.name,
        (float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])),
    )
    upi = _ob._origin_units_per_inch(spec)
    unit_w_pct = 100.0 / max(pw_in * upi, 1.0)
    unit_h_pct = 100.0 / max(ph_in * upi, 1.0)

    l_p, t_p, w_p, h_p = [float(v) for v in rect_pct]
    x_lo, x_hi = float(min(x_bounds)), float(max(x_bounds))
    y_lo, y_hi = float(min(y_bounds)), float(max(y_bounds))

    base_fs = float(fontsize_pt) if fontsize_pt is not None else min(float(spec["callout_pt"]), 18.0)
    if len(peak_items) >= 4:
        base_fs *= 0.90
    elif len(peak_items) == 3 and pw_in < 4.5:
        base_fs *= 0.92
    fs_use = max(5.2 if pw_in < 4.5 else 11.5, base_fs)
    s_stroke = max(0.35, min(1.15, float(spec.get("axis_title_pt", 26.0)) / 26.0))
    eff_arr_lw = float(arrow_lw_pt) if arrow_lw_pt is not None else max(0.65, round(1.55 * s_stroke, 2))

    nodes: List[Dict[str, Any]] = []
    for idx_in, item in enumerate(peak_items):
        if item.get("x") is None:
            continue
        raw_lbl = str(item.get("label") or "").strip()
        if not raw_lbl:
            continue
        xv = float(item["x"])
        yv = float(item["y"]) if item.get("y") is not None else (y_lo + 0.62 * max(y_hi - y_lo, 1e-6))
        c_hex = ot.normalize_hex(str(item.get("color") or "#3E86DE"))
        rich_lbl = _format_peak_callout_rich_text(raw_lbl)
        em = max(1.8, ls.estimate_origin_rich_text_em(rich_lbl))
        w_lbl = min(w_p * 0.72, (em + 0.65) * fs_use * unit_w_pct)
        h_lbl = max(3.2, 1.38 * fs_use * unit_h_pct)

        xf = max(0.02, min(0.98, ls.axis_data_to_frac(xv, x_lo, x_hi, invert=invert_x, is_log=log_x)))
        yf_raw = max(0.02, min(0.98, ls.axis_data_to_frac(yv, y_lo, y_hi, invert=False, is_log=log_y)))
        yf = (1.0 - yf_raw) if invert_y else yf_raw
        px = l_p + xf * w_p
        py = t_p + (1.0 - yf) * h_p
        nodes.append(
            {
                "orig_idx": idx_in,
                "xv": xv,
                "yv": yv,
                "color": c_hex,
                "rich_lbl": rich_lbl,
                "px": px,
                "py": py,
                "w": w_lbl,
                "h": h_lbl,
            }
        )

    if not nodes:
        return []

    nodes.sort(key=lambda d: d["px"])
    x_min_box = l_p + 1.8
    x_max_box = l_p + w_p - 1.8
    y_min_box = t_p + max(3.6, float(top_reserved_pct))
    max_h_lbl = max(nd["h"] for nd in nodes)
    y_max_box = max(y_min_box + max_h_lbl + 1.0, t_p + h_p - max(6.5, max_h_lbl + 2.5))

    env_pts_pct: List[Tuple[float, float]] = []
    if envelope_xy is not None and len(envelope_xy) == 2:
        ex_arr = np.asarray(envelope_xy[0], dtype=float)
        ey_arr = np.asarray(envelope_xy[1], dtype=float)
        if ex_arr.size >= 2 and ex_arr.size == ey_arr.size:
            step_e = max(1, int(ex_arr.size // 180))
            for ex_v, ey_v in zip(ex_arr[::step_e], ey_arr[::step_e]):
                if not (math.isfinite(float(ex_v)) and math.isfinite(float(ey_v))):
                    continue
                xf_e = max(0.0, min(1.0, ls.axis_data_to_frac(float(ex_v), x_lo, x_hi, invert=invert_x, is_log=log_x)))
                yf_e_raw = max(0.0, min(1.0, ls.axis_data_to_frac(float(ey_v), y_lo, y_hi, invert=False, is_log=log_y)))
                yf_e = (1.0 - yf_e_raw) if invert_y else yf_e_raw
                env_pts_pct.append((l_p + xf_e * w_p, t_p + (1.0 - yf_e) * h_p))
            env_pts_pct.sort(key=lambda pt: pt[0])

    def _envelope_top_py_in_span(x_left_p: float, x_right_p: float) -> Optional[float]:
        if not env_pts_pct:
            return None
        ys_in = [py_e for px_e, py_e in env_pts_pct if (x_left_p - 1.0) <= px_e <= (x_right_p + 1.0)]
        return min(ys_in) if ys_in else None

    n_nd = len(nodes)
    for rank, nd in enumerate(nodes):
        half_w = 0.5 * nd["w"]
        lo_cx = min(x_min_box + half_w, 0.5 * (x_min_box + x_max_box))
        hi_cx = max(x_max_box - half_w, lo_cx)
        nudge_x = 0.0
        if n_nd >= 2:
            if rank == 0 and (nodes[1]["px"] - nd["px"]) < 0.75 * (nd["w"] + nodes[1]["w"]):
                nudge_x = -0.28 * nd["w"]
            elif rank == n_nd - 1 and (nd["px"] - nodes[-2]["px"]) < 0.75 * (nd["w"] + nodes[-2]["w"]):
                nudge_x = +0.28 * nd["w"]
        nd["cx"] = max(lo_cx, min(hi_cx, nd["px"] + nudge_x))
        desired_ty = nd["py"] - max(7.2, 1.75 * nd["h"]) - (rank % 2) * (0.45 * nd["h"])
        if desired_ty < y_min_box:
            # Peak apex reaches near top headroom: place label in an adjacent open horizontal wing
            go_right = (nd["px"] - l_p) < 0.52 * w_p
            side_shift = (0.62 * nd["w"] + 4.2) if go_right else -(0.62 * nd["w"] + 4.2)
            alt_cx = nd["px"] + side_shift
            if not (lo_cx <= alt_cx <= hi_cx):
                alt_cx = nd["px"] - side_shift
            nd["cx"] = max(lo_cx, min(hi_cx, alt_cx))
            desired_ty = max(y_min_box, min(y_max_box - nd["h"], nd["py"] - 0.35 * nd["h"]))
        nd["ty"] = max(y_min_box, min(y_max_box - nd["h"], desired_ty))

    pad_x = 1.1 if pw_in < 5.0 else 1.6
    pad_y = 1.2 if ph_in < 4.0 else 1.6
    for _it in range(40):
        moved = False
        for i in range(n_nd):
            ni = nodes[i]
            hwi = 0.5 * ni["w"]
            lo_cxi = min(x_min_box + hwi, 0.5 * (x_min_box + x_max_box))
            hi_cxi = max(x_max_box - hwi, lo_cxi)
            for j in range(i + 1, n_nd):
                nj = nodes[j]
                hwj = 0.5 * nj["w"]
                lo_cxj = min(x_min_box + hwj, 0.5 * (x_min_box + x_max_box))
                hi_cxj = max(x_max_box - hwj, lo_cxj)
                ov_x = (hwi + hwj + pad_x) - abs(nj["cx"] - ni["cx"])
                y_ci = ni["ty"] + 0.5 * ni["h"]
                y_cj = nj["ty"] + 0.5 * nj["h"]
                ov_y = (0.5 * (ni["h"] + nj["h"]) + pad_y) - abs(y_cj - y_ci)
                if ov_x > 0.0 and ov_y > 0.0:
                    moved = True
                    dx_sgn = 1.0 if nj["cx"] >= ni["cx"] else -1.0
                    ni["cx"] = max(lo_cxi, min(hi_cxi, ni["cx"] - 0.35 * ov_x * dx_sgn))
                    nj["cx"] = max(lo_cxj, min(hi_cxj, nj["cx"] + 0.35 * ov_x * dx_sgn))
                    dy_sgn = 1.0 if (y_cj > y_ci or (abs(y_cj - y_ci) < 0.2 and j > i)) else -1.0
                    ni["ty"] = max(y_min_box, min(y_max_box - ni["h"], ni["ty"] - 0.55 * ov_y * dy_sgn))
                    nj["ty"] = max(y_min_box, min(y_max_box - nj["h"], nj["ty"] + 0.55 * ov_y * dy_sgn))

            # Repel away from explicit obstacle boxes (e.g. Legend / PnlTitle)
            for obs in obstacle_boxes_pct:
                if len(obs) < 4:
                    continue
                ol0, ot0, or0, ob0 = float(obs[0]), float(obs[1]), float(obs[2]), float(obs[3])
                bl0, bt0, br0, bb0 = ni["cx"] - hwi, ni["ty"], ni["cx"] + hwi, ni["ty"] + ni["h"]
                if min(br0, or0 + 1.0) > max(bl0, ol0 - 1.0) and min(bb0, ob0 + 1.0) > max(bt0, ot0 - 1.0):
                    ni["ty"] = max(y_min_box, min(y_max_box - ni["h"], ob0 + 1.4))
                    moved = True

            # Repel away from spectrum envelope shoulders (e.g. small C-O peak adjacent to tall C-C main peak)
            env_top_i = _envelope_top_py_in_span(ni["cx"] - hwi, ni["cx"] + hwi)
            if env_top_i is not None and (ni["ty"] + ni["h"] + 1.4) > env_top_i:
                cand_up_ty = env_top_i - ni["h"] - 1.6
                if cand_up_ty >= y_min_box:
                    ni["ty"] = cand_up_ty
                else:
                    env_l = _envelope_top_py_in_span(max(x_min_box, ni["cx"] - ni["w"] - 3.0), ni["cx"] - 1.0) or env_top_i
                    env_r = _envelope_top_py_in_span(ni["cx"] + 1.0, min(x_max_box, ni["cx"] + ni["w"] + 3.0)) or env_top_i
                    dir_s = -1.0 if env_l > env_r else 1.0
                    ni["cx"] = max(lo_cxi, min(hi_cxi, ni["cx"] + dir_s * 2.2))
                    ni["ty"] = y_min_box
                moved = True

            # Repel away from peak apices so text never covers a peak tip
            for pk in nodes:
                if (ni["cx"] - hwi - 1.0) <= pk["px"] <= (ni["cx"] + hwi + 1.0) and (
                    ni["ty"] - 1.0
                ) <= pk["py"] <= (ni["ty"] + ni["h"] + 1.0):
                    if ni["ty"] - 2.2 >= y_min_box:
                        ni["ty"] = max(y_min_box, pk["py"] - ni["h"] - 2.2)
                    else:
                        shift_s = (hwi + 2.5) if (pk["px"] - l_p) < 0.55 * w_p else -(hwi + 2.5)
                        ni["cx"] = max(lo_cxi, min(hi_cxi, pk["px"] + shift_s))
                    moved = True
        if not moved:
            break

    # Deterministic post-pass: guarantee strict vertical separation for any pair still sharing X span
    by_y = sorted(range(n_nd), key=lambda k: (nodes[k]["ty"], k))
    for pos_a in range(len(by_y)):
        ia = by_y[pos_a]
        na = nodes[ia]
        for pos_b in range(pos_a + 1, len(by_y)):
            ib = by_y[pos_b]
            nb = nodes[ib]
            if abs(nb["cx"] - na["cx"]) < (0.5 * (na["w"] + nb["w"]) + 0.8):
                min_ty_b = na["ty"] + na["h"] + 1.5
                if nb["ty"] < min_ty_b:
                    nb["ty"] = min(y_max_box - nb["h"], min_ty_b)

    def _page_pct_to_data(xp: float, yp: float) -> Tuple[float, float]:
        fx = (xp - l_p) / max(w_p, 1e-6)
        fy_scr = 1.0 - (yp - t_p) / max(h_p, 1e-6)
        fy_dat = (1.0 - fy_scr) if invert_y else fy_scr
        dx_d = ls.frac_to_axis_data(fx, x_lo, x_hi, invert=invert_x, is_log=log_x)
        dy_d = ls.frac_to_axis_data(fy_dat, y_lo, y_hi, invert=False, is_log=log_y)
        return dx_d, dy_d

    def _emit_line_seg(seg_name: str, x1p: float, y1p: float, x2p: float, y2p: float, lt_col: str) -> None:
        d_x1, d_y1 = _page_pct_to_data(x1p, y1p)
        d_x2, d_y2 = _page_pct_to_data(x2p, y2p)
        gl.lt_exec(
            f"draw -n {seg_name} -l {{{d_x1:.12g},{d_y1:.12g},{d_x2:.12g},{d_y2:.12g}}}; "
            f"{seg_name}.color={lt_col}; {seg_name}.linewidth={eff_arr_lw:.2f};"
        )

    placed_records: List[Dict[str, Any]] = []
    for k_out, nd in enumerate(sorted(nodes, key=lambda d: d["orig_idx"]), start=1):
        c_hex = nd["color"]
        r_c, g_c, b_c = int(c_hex[1:3], 16), int(c_hex[3:5], 16), int(c_hex[5:7], 16)
        lt_col = f"color({r_c},{g_c},{b_c})"
        c_int = ot.hex_to_origin_rgb_int(c_hex)

        cx_l = nd["cx"]
        ty_l = nd["ty"]
        h_l = nd["h"]
        w_l = nd["w"]
        px_t = nd["px"]
        py_t = nd["py"]

        if ty_l + h_l <= py_t - 0.9:
            ax_p = max(cx_l - 0.32 * w_l, min(cx_l + 0.32 * w_l, px_t + 0.35 * (cx_l - px_t)))
            ay_p = ty_l + h_l + 0.45
            tx_p = px_t
            ty_p = max(ay_p + 1.0, py_t - 0.65)
        elif cx_l >= px_t:
            ax_p = cx_l - 0.5 * w_l - 0.55
            ay_p = ty_l + 0.52 * h_l
            tx_p = min(ax_p - 0.9, px_t + 0.45)
            ty_p = py_t
        else:
            ax_p = cx_l + 0.5 * w_l + 0.55
            ay_p = ty_l + 0.52 * h_l
            tx_p = max(ax_p + 0.9, px_t - 0.45)
            ty_p = py_t

        arr_base = f"{id_prefix}Arr_{layer_num_1based}_{k_out}"
        seg_names: List[str] = []
        if abs(ax_p - tx_p) >= 1.3 and abs(ty_p - ay_p) >= 1.6:
            kx_p = tx_p + 0.28 * (ax_p - tx_p)
            ky_p = ay_p + 0.34 * (ty_p - ay_p)
            _emit_line_seg(f"{arr_base}_1", ax_p, ay_p, kx_p, ky_p, lt_col)
            _emit_line_seg(f"{arr_base}_2", kx_p, ky_p, tx_p, ty_p, lt_col)
            seg_names.extend([f"{arr_base}_1", f"{arr_base}_2"])
            vx_from, vy_from = kx_p, ky_p
        else:
            _emit_line_seg(f"{arr_base}_1", ax_p, ay_p, tx_p, ty_p, lt_col)
            seg_names.append(f"{arr_base}_1")
            vx_from, vy_from = ax_p, ay_p

        dx_v = tx_p - vx_from
        dy_v = ty_p - vy_from
        seg_len = math.hypot(dx_v, dy_v)
        if seg_len >= 0.8:
            ux, uy = dx_v / seg_len, dy_v / seg_len
            wing_len = min(1.35, 0.42 * seg_len)
            ca, sa = math.cos(0.46), math.sin(0.46)
            wx1 = tx_p - wing_len * (ux * ca - uy * sa)
            wy1 = ty_p - wing_len * (ux * sa + uy * ca)
            wx2 = tx_p - wing_len * (ux * ca + uy * sa)
            wy2 = ty_p - wing_len * (-ux * sa + uy * ca)
            _emit_line_seg(f"{arr_base}_3", wx1, wy1, tx_p, ty_p, lt_col)
            _emit_line_seg(f"{arr_base}_4", wx2, wy2, tx_p, ty_p, lt_col)
            seg_names.extend([f"{arr_base}_3", f"{arr_base}_4"])

        lbl_name = f"{id_prefix}Lbl_{layer_num_1based}_{k_out}"
        _ob.add_page_text_label(
            op,
            gp,
            gl,
            layer_num_1based,
            lbl_name,
            nd["rich_lbl"],
            cx_l,
            ty_l,
            fontsize=fs_use,
            color_int=c_int,
            pos_scatter=0,
            format_math=False,
        )
        rec_pk = {
            "layer_num": int(layer_num_1based),
            "arrow_prefix": arr_base,
            "segment_names": seg_names,
            "label_name": lbl_name,
            "text": ot.strip_origin_rich_text(nd["rich_lbl"]),
            "color": c_hex,
            "peak_xy": [round(float(nd["xv"]), 6), round(float(nd["yv"]), 6)],
            "peak_page_pct": [round(float(px_t), 3), round(float(py_t), 3)],
            "bbox_page_pct": [
                round(float(cx_l - 0.5 * w_l), 3),
                round(float(ty_l), 3),
                round(float(cx_l + 0.5 * w_l), 3),
                round(float(ty_l + h_l), 3),
            ],
        }
        placed_records.append(rec_pk)
    if gp is not None and getattr(gp, "name", None) and placed_records:
        g_meta = _ob._GRAPH_RENDER_META.setdefault(str(gp.name), {})
        g_meta.setdefault("peak_callouts", []).extend(placed_records)
    return placed_records


def _populate_deconv_layer(
    op: Any,
    gp: Any,
    wks: Any,
    gl: Any,
    layer_num_1based: int,
    res: Dict[str, Any],
    *,
    minimal_ticks: bool = True,
    box_thickness: Optional[float] = None,
    layer_rect_pct: Optional[Tuple[float, float, float, float]] = None,
    layer_rect_in: Optional[Tuple[float, float, float, float]] = None,
    axis_title_pt: Optional[float] = None,
    tick_label_pt: Optional[float] = None,
    panel_title: str = "",
) -> List[Tuple[Any, ...]]:
    spec = _ob.get_active_spec()
    _ob.activate_layer(op, gp, layer_num_1based)
    x = np.asarray(res["x"], dtype=float)
    invert_x = bool(res.get("invert_x", False))
    bg_col_int = _ob._hex_to_origin_color(op, "#222222")
    theme_deconv = ot.load_theme().get("deconv_colors", {})
    comp_pal = theme_deconv.get(
        "components", ["#3E86DE", "#D84B5C", "#6579BE", "#E88B9C", "#A8C4E8", "#2B6CB0"]
    )
    is_small_cell = bool((layer_rect_in and layer_rect_in[2] < 4.3) or (layer_rect_pct and layer_rect_pct[2] < 48.0))
    comp_w = int(round(spec["sub_w_units"] * (0.85 if is_small_cell else 1.0)))
    fit_w = int(round(spec["curve_w_units"] * (0.82 if is_small_cell else 1.0)))

    leg_entries: List[Tuple[Any, ...]] = []
    comp_resolved_colors: List[str] = []
    for i, m in enumerate(res["components"]):
        raw_c_hex = ot.normalize_hex(m.get("color") or comp_pal[i % len(comp_pal)])
        comp_resolved_colors.append(raw_c_hex)
        pb = ot.compute_pastel_fill_and_border(raw_c_hex)
        bdr_int = _ob._hex_to_origin_color(op, pb["border_hex"])
        want_base_fill = bool(m.get("fill_to_baseline", res.get("fill_to_baseline", True)))
        eff_alpha = float(m.get("fill_alpha", res.get("fill_alpha", 0.28)))
        eff_alpha = max(0.0, min(1.0, eff_alpha))
        fill_hex_use = raw_c_hex if eff_alpha <= 0.50 else pb["fill_hex"]
        fill_int = _ob._hex_to_origin_color(op, fill_hex_use)
        area_pct_v = float(m.get("area_pct", 100.0))
        p_c = gl.add_plot(wks, coly=4 + i, colx=0, type="l")
        p_c.color = bdr_int
        c_idx_1 = len(gl.plot_list())
        gl.lt_exec(f"range rc = !{c_idx_1}; set rc -w {comp_w};")

        p_bg_anchor = gl.add_plot(wks, coly=2, colx=0, type="l")
        p_bg_anchor.color = bg_col_int
        bg_idx_1 = len(gl.plot_list())
        gl.lt_exec(f"range rb = !{bg_idx_1}; set rb -w {max(500, comp_w - 80)};")

        if want_base_fill and eff_alpha > 0.0:
            p_c.set_fill_area(above=fill_int, type=9, below=fill_int)
            p_c.transparency = int(round((1.0 - eff_alpha) * 100.0))
        if area_pct_v >= 0.35 or len(res["components"]) <= 2:
            leg_entries.append((c_idx_1, m.get("label") or m["name"], pb["border_hex"], "bar"))

    raw_hex = "#111111"
    raw_x_col, raw_y_col = 0, 1
    try:
        if wks.cols >= 6 + len(res["components"]):
            raw_x_col = 5 + len(res["components"])
            raw_y_col = 6 + len(res["components"])
    except Exception:
        pass
    p_raw = gl.add_plot(wks, coly=raw_y_col, colx=raw_x_col, type="s")
    raw_idx_1 = len(gl.plot_list())
    p_raw.color = _ob._hex_to_origin_color(op, raw_hex)
    p_raw.symbol_size = 4.4 if is_small_cell else 6.2
    p_raw.symbol_kind = 2
    p_raw.symbol_interior = 0

    fit_hex = ot.normalize_hex(theme_deconv.get("envelope_fit", "#A02333"))
    p_fit = gl.add_plot(wks, coly=3, colx=0, type="l")
    fit_idx_1 = len(gl.plot_list())
    p_fit.color = _ob._hex_to_origin_color(op, fit_hex)
    gl.lt_exec(f"range rfit = !{fit_idx_1}; set rfit -w {fit_w};")

    leg_final: List[Tuple[Any, ...]] = [
        (raw_idx_1, "Experimental", raw_hex, "scatter"),
        (fit_idx_1, "Fitted", fit_hex, "line"),
    ] + leg_entries

    gl.rescale()
    ymin = float(np.min(np.minimum(res["y_raw"], res["baseline"])))
    ymax = float(np.max(np.maximum(res["y_raw"], res["y_fit"])))
    yspan = max(ymax - ymin, 1e-6)
    n_comp_vis = len(leg_final)
    if res.get("top_headroom_override") is not None:
        top_headroom = float(res["top_headroom_override"])
    else:
        top_headroom = 0.32 if is_small_cell else (1.14 if n_comp_vis >= 6 else (0.76 if n_comp_vis >= 4 else 0.58))
    gl.set_ylim(ymin - 0.08 * yspan, ymax + top_headroom * yspan)
    x_min_v, x_max_v = float(np.min(x)), float(np.max(x))
    rx_dec = ot.compute_nice_axis_range(x_min_v, x_max_v, axis_kind="quantitative", reversed_axis=invert_x, zero_anchor=False, zero_breath_frac=0.0)
    x_from_exact = x_max_v if invert_x else x_min_v
    x_to_exact = x_min_v if invert_x else x_max_v
    gl.set_xlim(x_from_exact, x_to_exact)

    _ob._style_origin_layer_boxed(
        gl,
        res.get("x_label", "X").replace("$", ""),
        "Intensity (a.u.)",
        hide_y_labels=True,
        minimal_ticks=minimal_ticks,
        box_thickness=box_thickness,
        x_tick_mode="minimal" if minimal_ticks else "auto",
        tick_label_pt=tick_label_pt,
        axis_title_pt=axis_title_pt,
        layer_rect_pct=layer_rect_pct,
        layer_rect_in=layer_rect_in,
        remove_legend=True,
        op=op,
        gp=gp,
        layer_num_1based=layer_num_1based,
    )
    if not is_small_cell:
        x_step_dec = float(rx_dec["inc"])
        if x_step_dec:
            gl.lt_exec(f"layer.x.inc={x_step_dec};")

    tgt_wh = _ob._PAGE_TARGET_INCHES.get(gp.name, (float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])))
    if layer_rect_in is not None:
        l_p, t_p, w_p, h_p_use = ot.rect_in_to_page_pct(*layer_rect_in, tgt_wh[0], tgt_wh[1])
    elif layer_rect_pct is not None:
        l_p, t_p, w_p, h_p_use = layer_rect_pct
    else:
        l_p, t_p, w_p, h_p_use = 20.7, 12.2, 61.5, 61.5
    title_obs_boxes: List[Tuple[float, float, float, float]] = []

    if panel_title:
        t_clean = ot.clean_semantic_sample_name(panel_title, True)
        if is_small_cell:
            s_ax_cell = max(0.28, float(axis_title_pt or spec["axis_title_pt"]) / 28.0)
            _ob.add_page_text_label(
                op,
                gp,
                gl,
                layer_num_1based,
                f"PnlTitle{layer_num_1based}",
                t_clean,
                l_p + 0.5 * w_p,
                max(1.8, t_p - 2.6),
                fontsize=max(round(15.0 * s_ax_cell, 2), float(axis_title_pt or spec["axis_title_pt"]) * 0.86),
                pos_scatter=0,
                format_math=False,
            )
        else:
            # Place sample/region label below the horizontal legend on whichever outer X-wing has lower spectrum height
            y_fit_arr = np.asarray(res["y_fit"], dtype=float)
            x_sp_v = max(x_max_v - x_min_v, 1e-6)
            if invert_x:
                left_mask = x >= (x_max_v - 0.28 * x_sp_v)
                right_mask = x <= (x_min_v + 0.28 * x_sp_v)
            else:
                left_mask = x <= (x_min_v + 0.28 * x_sp_v)
                right_mask = x >= (x_max_v - 0.28 * x_sp_v)
            l_pk = float(np.max(y_fit_arr[left_mask])) if np.any(left_mask) else ymax
            r_pk = float(np.max(y_fit_arr[right_mask])) if np.any(right_mask) else ymax
            y_title_off = 21.8 if n_comp_vis >= 6 else 17.2
            if r_pk <= l_pk + 0.05 * yspan:
                tx_p, p_sc = l_p + w_p - 2.6, 1
                title_obs_boxes.append((max(l_p, tx_p - 24.0), t_p + y_title_off - 1.0, l_p + w_p, t_p + y_title_off + 6.0))
            else:
                tx_p, p_sc = l_p + 2.6, 2
                title_obs_boxes.append((l_p, t_p + y_title_off - 1.0, min(l_p + w_p, tx_p + 24.0), t_p + y_title_off + 6.0))
            _ob.add_page_text_label(
                op,
                gp,
                gl,
                layer_num_1based,
                f"PnlTitle{layer_num_1based}",
                t_clean,
                tx_p,
                t_p + y_title_off,
                fontsize=float(spec["callout_pt"]),
                pos_scatter=p_sc,
                format_math=False,
            )

    want_peak_arrows = bool(
        res.get("show_peak_arrows", bool(res.get("peak_callouts")) or (not is_small_cell and bool(res.get("components"))))
    )
    if want_peak_arrows:
        raw_callouts = res.get("peak_callouts")
        pk_items: List[Dict[str, Any]] = []
        comp_curves = res.get("comp_curves_with_bg") or []
        if isinstance(raw_callouts, list) and raw_callouts:
            for pc in raw_callouts:
                if isinstance(pc, dict) and pc.get("x") is not None:
                    pk_items.append(dict(pc))
        else:
            for i_m, m_pk in enumerate(res.get("components", [])):
                if float(m_pk.get("area_pct", 100.0)) < 1.5 and len(res.get("components", [])) > 3:
                    continue
                c_arr = (
                    np.asarray(comp_curves[i_m], dtype=float)
                    if i_m < len(comp_curves)
                    else np.asarray(m_pk.get("y", res["y_fit"]), dtype=float)
                )
                if m_pk.get("center") is not None or m_pk.get("x0") is not None:
                    cx_pk = float(m_pk.get("center", m_pk.get("x0")))
                    idx_near = int(np.argmin(np.abs(x - cx_pk)))
                    cy_pk = float(c_arr[idx_near]) if len(c_arr) == len(x) else float(m_pk.get("peak_y", ymax))
                elif len(c_arr) == len(x) and len(x) > 0:
                    idx_near = int(np.argmax(c_arr))
                    cx_pk = float(x[idx_near])
                    cy_pk = float(c_arr[idx_near])
                else:
                    continue
                pk_lbl = str(m_pk.get("callout_label") or m_pk.get("label") or m_pk.get("name") or f"Peak {i_m + 1}")
                pk_items.append(
                    {
                        "x": cx_pk,
                        "y": cy_pk,
                        "label": pk_lbl,
                        "color": comp_resolved_colors[i_m] if i_m < len(comp_resolved_colors) else "#3E86DE",
                    }
                )
        if pk_items:
            x_lim_sorted = (min(x_min_v, x_max_v), max(x_min_v, x_max_v))
            y_lim_sorted = (ymin - 0.08 * yspan, ymax + top_headroom * yspan)
            top_res_pct = 18.5 if n_comp_vis >= 6 else (14.5 if n_comp_vis >= 3 else 10.5)
            all_obs_boxes = list(title_obs_boxes) + [
                tuple(float(v) for v in ob_b[:4])
                for ob_b in (res.get("obstacle_boxes_pct") or [])
                if isinstance(ob_b, (list, tuple)) and len(ob_b) >= 4
            ]
            env_y_arr = np.maximum(np.asarray(res["y_raw"], dtype=float), np.asarray(res["y_fit"], dtype=float))
            solve_and_render_repulsive_peak_arrows(
                op,
                gp,
                gl,
                layer_num_1based,
                pk_items,
                x_lim_sorted,
                y_lim_sorted,
                (l_p, t_p, w_p, h_p_use),
                invert_x=invert_x,
                top_reserved_pct=top_res_pct,
                obstacle_boxes_pct=all_obs_boxes,
                envelope_xy=(x, env_y_arr),
            )

    return leg_final


def _create_deconv_sheet(
    op: Any,
    sample_name: str,
    reg_name: str,
    res: Dict[str, Any],
    wb: Optional[Any] = None,
    used_names: Optional[set[str]] = None,
    use_first_sheet: bool = False,
) -> Any:
    x = np.asarray(res["x"], dtype=float)
    invert_x = bool(res.get("invert_x", False))
    order = np.argsort(-x) if invert_x else np.argsort(x)

    base_arr = (
        np.asarray(res["baseline"], dtype=float)
        if res.get("baseline") is not None
        else np.zeros_like(x, dtype=float)
    )
    comp_bg_list = res.get("comp_curves_with_bg")
    if not comp_bg_list:
        comp_bg_list = []
        for m_c in res.get("components", []):
            cy_raw = np.asarray(m_c.get("y", base_arr), dtype=float)
            if bool(m_c.get("above_baseline_only", False)):
                cy_raw = base_arr + cy_raw
            comp_bg_list.append(cy_raw)
    if res.get("y_fit") is not None:
        y_fit_full = np.asarray(res["y_fit"], dtype=float)
    elif comp_bg_list:
        y_fit_full = base_arr + sum((np.asarray(cb, dtype=float) - base_arr) for cb in comp_bg_list)
    else:
        y_fit_full = base_arr.copy()
    y_raw_full = np.asarray(res["y_raw"], dtype=float) if res.get("y_raw") is not None else y_fit_full.copy()
    resid_full = (
        np.asarray(res["residuals"], dtype=float)
        if res.get("residuals") is not None
        else (y_raw_full - y_fit_full)
    )
    res["baseline"] = base_arr
    res["y_fit"] = y_fit_full
    res["y_raw"] = y_raw_full
    res["comp_curves_with_bg"] = comp_bg_list

    cols_dict: Dict[str, Any] = {
        "X": x[order],
        "Raw": y_raw_full[order],
        "Backgnd.": base_arr[order],
        "Fitting": y_fit_full[order],
    }
    for m, c_bg in zip(res["components"], comp_bg_list):
        cols_dict[m["name"]] = np.asarray(c_bg, dtype=float)[order]
    cols_dict["Residuals"] = resid_full[order]

    x_ord = x[order]
    y_raw_ord = np.asarray(res["y_raw"], dtype=float)[order]
    n_tot = len(x_ord)
    step_sub = max(1, int(math.ceil(n_tot / 135.0)))
    sub_x = [float(x_ord[k]) if k % step_sub == 0 else np.nan for k in range(n_tot)]
    sub_y = [float(y_raw_ord[k]) if k % step_sub == 0 else np.nan for k in range(n_tot)]
    cols_dict["RawSub_X"] = sub_x
    cols_dict["RawSub_Y"] = sub_y

    df = pd.DataFrame(cols_dict)
    if wb is None:
        wb = op.new_book("w", lname=f"{sample_name}_{reg_name}_Book")
        wks = wb[0]
        wks.name = _ob.sanitize_origin_short_name(reg_name, "Spec")
    elif use_first_sheet:
        sh_name = _ob.unique_origin_short_name(
            f"{sample_name}{reg_name}", used_names if used_names is not None else set(), default="Spec"
        )
        wks = wb[0]
        wks.name = sh_name
    else:
        sh_name = _ob.unique_origin_short_name(
            f"{sample_name}{reg_name}", used_names if used_names is not None else set(), default="Spec"
        )
        wks = wb.add_sheet(sh_name)

    wks.from_df(df)
    n_base_y = 4 + len(res["components"])
    wks.cols_axis("X" + "Y" * n_base_y + "XY")
    x_unit = "eV" if "eV" in res.get("x_label", "") else "cm^-1"
    y_unit = "Counts / s" if x_unit == "eV" else "Counts"
    wks.set_label(0, res.get("x_label", "X").replace("$", ""), "L")
    wks.set_label(0, x_unit, "U")
    for c_idx in range(1, 1 + n_base_y):
        wks.set_label(c_idx, y_unit, "U")
        if 4 <= c_idx < 4 + len(res["components"]):
            wks.set_label(c_idx, "Baseline-anchored component", "C")
    return wks


def _populate_deconv_book_and_graph(
    op: Any,
    sample_name: str,
    reg_name: str,
    res: Dict[str, Any],
    minimal_ticks: bool = True,
    box_thickness: Optional[float] = None,
    region_title: str = "",
) -> Any:
    spec = _ob.get_active_spec()
    wks = _create_deconv_sheet(op, sample_name, reg_name, res)
    gp = op.new_graph(lname=f"{sample_name}_{reg_name}")
    pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
    _ob.set_graph_page_inches(gp, pw, ph)
    gl = gp[0]
    box_in = (
        float(spec["box_rect_left_in"]),
        float(spec["box_rect_top_in"]),
        float(spec["box_rect_w_in"]),
        float(spec["box_rect_h_in"]),
    )
    rect_pct = ot.rect_in_to_page_pct(*box_in, pw, ph)
    leg = _populate_deconv_layer(
        op,
        gp,
        wks,
        gl,
        1,
        res,
        minimal_ticks=minimal_ticks,
        box_thickness=box_thickness,
        layer_rect_pct=rect_pct,
        layer_rect_in=box_in,
        panel_title=region_title or reg_name,
    )
    leg_fs = 20.0 if len(leg) >= 3 else float(spec["legend_pt"])
    _ob.configure_custom_legend(
        gl,
        leg,
        fontsize=leg_fs,
        horizontal=True,
        pos_mode="interior_top",
        layer_rect_pct=rect_pct,
        op=op,
        gp=gp,
        layer_num_1based=1,
    )
    return gp


def build_deconv_opju(
    regions_results: Dict[str, Dict[str, Any]],
    out_opju: str | Path,
    sample_name: str = "Sample",
    minimal_ticks: bool = True,
    box_thickness: float = 3.0,
    export_dir: Optional[str | Path] = None,
    stem_template: str = "{sample}_{reg}",
    region_titles: Optional[Dict[str, str]] = None,
    exported_figures_out: Optional[Dict[str, Dict[str, str]]] = None,
) -> str:
    out_p = Path(out_opju).resolve()
    with _ob.origin_session() as op:
        built_pages: List[Tuple[str, Any]] = []
        for reg_name, res in regions_results.items():
            r_title = (region_titles or {}).get(reg_name, f"{sample_name} {reg_name}")
            gp = _populate_deconv_book_and_graph(
                op,
                sample_name,
                reg_name,
                res,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                region_title=r_title,
            )
            built_pages.append((reg_name, gp))

        if export_dir is not None:
            for reg_name, gp in built_pages:
                stem = stem_template.format(sample=sample_name, reg=reg_name)
                figs = _ob.export_origin_publication_figures(op, gp, export_dir, stem)
                if exported_figures_out is not None:
                    exported_figures_out[reg_name] = figs

        return _ob._safe_save_opju(op, out_p)


def build_deconv_grid_opju(
    panel_items: List[Dict[str, Any]],
    out_opju: str | Path,
    *,
    ncols: int = 2,
    project_title: str = "Deconv_Grid",
    minimal_ticks: bool = True,
    box_thickness: float = 2.2,
    export_dir: Optional[str | Path] = None,
    export_stem: Optional[str] = None,
    exported_figures_out: Optional[Dict[str, str]] = None,
) -> str:
    out_p = Path(out_opju).resolve()
    n_panels = max(1, len(panel_items))
    ncols_eff = max(1, min(int(ncols), n_panels))
    nrows_eff = int(math.ceil(n_panels / ncols_eff))

    with _ob.origin_session() as op:
        wb = op.new_book("w", lname=f"{project_title}_Book")
        used_sh: set[str] = set()
        gp = op.new_graph(lname=f"{project_title}_Grid")
        _ob.set_graph_page_inches(gp, 4.8 * ncols_eff, 4.1 * nrows_eff)

        cell_w = 88.0 / ncols_eff
        cell_h = 79.0 / nrows_eff
        top_grid_pct = 14.0

        first_cell_leg: List[Tuple[Any, ...]] = []
        for idx, item in enumerate(panel_items):
            r_i = idx // ncols_eff
            c_i = idx % ncols_eff
            rect = (
                8.0 + c_i * cell_w + cell_w * 0.08,
                top_grid_pct + r_i * cell_h + cell_h * 0.11,
                cell_w * 0.89,
                cell_h * 0.79,
            )
            sh_wks = _create_deconv_sheet(
                op,
                item["name"],
                f"P{idx+1}",
                item["fit"],
                wb=wb,
                used_names=used_sh,
                use_first_sheet=(idx == 0),
            )
            gl = gp[0] if idx == 0 else gp.add_layer(0)
            lay_num = idx + 1
            # For Raman panels: enforce X axis increment of 500 cm-1
            _fit_meta = item.get("fit", {})
            _xlbl = (_fit_meta.get("x_label") or "").lower()
            if "raman" in _xlbl or "cm" in _xlbl or _fit_meta.get("region", "").lower() in ("firstorder", "first_order", "g_band", "d_band"):
                gl.lt_exec("layer.x.inc=500;")
            leg = _populate_deconv_layer(
                op,
                gp,
                sh_wks,
                gl,
                lay_num,
                item["fit"],
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                layer_rect_pct=rect,
                axis_title_pt=18.0,
                tick_label_pt=15.0,
                panel_title=("Component Fraction (%)" if item["name"].lower().replace(" ", "_") in ("firstorder", "first_order") else item["name"]),
            )
            if idx == 0:
                first_cell_leg = list(leg)
            # Shared axes: hide redundant inner titles (Y on right columns, X on upper rows)
            if c_i > 0:
                _ob.style_origin_native_axis_title(
                    gl, "YL", "", op=op, gp=gp, layer_num_1based=lay_num
                )
            if r_i < nrows_eff - 1:
                _ob.style_origin_native_axis_title(
                    gl, "XB", "", op=op, gp=gp, layer_num_1based=lay_num
                )
            # No per-cell legend: shared legend added after all cells
            gl.lt_exec("label -r Legend;")
            # Bold no-paren corner label (a, b, c...)
            cell_letter = chr(ord("a") + idx)
            _ob.add_page_text_label(
                op, gp, gl, lay_num,
                f"CellLbl{lay_num}",
                cell_letter,
                max(3.0, rect[0] - 3.2),
                max(3.0, rect[1] - 2.4),
                fontsize=14.0,
                pos_scatter=0,
                format_math=False,
            )

        # Shared legend above the grid top frame, live-linked to Layer 1 plots (`\l(1.k)`)
        if panel_items and first_cell_leg:
            gl_first = gp[0]
            first_rect = (
                8.0 + (88.0 / ncols_eff) * 0.08,
                top_grid_pct + (79.0 / nrows_eff) * 0.11,
                (88.0 / ncols_eff) * 0.89,
                (79.0 / nrows_eff) * 0.79,
            )
            _ob.configure_custom_legend(
                gl_first,
                first_cell_leg,
                fontsize=12.6,
                horizontal=True,
                pos_mode="above_frame_grid",
                layer_rect_pct=(11.5, first_rect[1], 79.5, first_rect[3]),
                op=op,
                gp=gp,
                layer_num_1based=1,
            )

        if export_dir is not None:
            figs = _ob.export_origin_publication_figures(op, gp, export_dir, export_stem or f"{project_title}_Grid")
            if exported_figures_out is not None:
                exported_figures_out.update(figs)

        return _ob._safe_save_opju(op, out_p)


def build_batch_deconv_opju(
    cohort_aggregates: List[Dict[str, Any]],
    reg_name: str,
    comp_labels: List[str],
    comp_colors: List[str],
    pct_matrix: np.ndarray,
    out_opju: str | Path,
    project_title: str = "Batch_Cohort",
    minimal_ticks: bool = True,
    box_thickness: float = 3.0,
    grid_ncols: int = 3,
    export_dir: Optional[str | Path] = None,
    exported_figures_out: Optional[Dict[str, Dict[str, str]]] = None,
) -> str:
    spec = _ob.get_active_spec()
    out_p = Path(out_opju).resolve()
    with tempfile.TemporaryDirectory(prefix="sciorigin_pal_") as tmp_pal_dir:
        with _ob.origin_session() as op:
            root_path = op.pe.cd()
            sub_sum = op.pe.mkdir("00_Cohort_Summary", True)
            op.pe.cd(sub_sum)

            wb_sum = op.new_book("w", lname=f"{project_title}_Summary")
            wks_sum = wb_sum[0]
            wks_sum.name = "AreaFractionPct"
            used_sum_sh: set[str] = {"AreaFractionPct"}
            sample_ids = [
                ot.clean_semantic_sample_name(str(e.get("name") or e["id"]), True) for e in cohort_aggregates
            ]
            sum_dict: Dict[str, Any] = {"Sample": sample_ids}
            K = len(comp_labels)
            for c_i, cl in enumerate(comp_labels):
                sum_dict[cl] = pct_matrix[:, c_i].tolist()
            wks_sum.from_df(pd.DataFrame(sum_dict))
            wks_sum.set_label(0, "Sample", "L")
            for c_i, cl in enumerate(comp_labels):
                wks_sum.set_label(1 + c_i, str(cl), "L")
                wks_sum.set_label(1 + c_i, "%", "U")
            wks_sum.cols_axis("X" + "Y" * K)

            pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
            box_in = (
                float(spec["box_rect_left_in"]),
                float(spec["box_rect_top_in"]),
                float(spec["box_rect_w_in"]),
                float(spec["box_rect_h_in"]),
            )
            bar_rect = ot.rect_in_to_page_pct(*box_in, pw, ph)

            gp_bar = oc.safe_new_graph(op, lname=f"{project_title}_StackedColumn", template="STACKCOLUMN")
            _ob.set_graph_page_inches(gp_bar, pw, ph)
            op.lt_exec(f"plotxy iy:={wks_sum.lt_range(False)}!(1,2:{1 + K}) plot:=213 ogl:=[{gp_bar.name}]1!;")
            gl_bar = gp_bar[0]

            resolved_cols = (
                [ot.normalize_hex(c) for c in comp_colors]
                if comp_colors
                else ot.resolve_series_colors(K, scheme="sandwich_stack")
            )
            pastel_fills = [ot.compute_pastel_fill_and_border(c)["fill_hex"] for c in resolved_cols]
            pal_path = ot.write_discrete_riff_pal(Path(tmp_pal_dir) / "batch_stack.pal", pastel_fills)
            gl_bar.set_str("plot1.colorlist", pal_path)
            gl_bar.set_int("plot1.cmap.stretchpal", 0)
            gl_bar.set_int("plot1.colorinc", 1)

            bdr_int = ot.hex_to_origin_rgb_int("#2B3440")
            bdr_lw = float(spec["bar_border_lw_pt"])
            for k_i in range(1, K + 1):
                gl_bar.lt_exec(f"range rr = !{k_i}; set rr -pbc {bdr_int}; set rr -pbw {bdr_lw};")
            try:
                dp0 = gl_bar.obj.DataPlots[0]
                tr0 = dp0.Theme
                if tr0.Pattern.Border is not None:
                    tr0.Pattern.Border.SetIntValue(bdr_int, "Color")
                    tr0.Pattern.Border.SetDoubleValue(bdr_lw, "Width")
                if tr0.Spacing is not None:
                    tr0.Spacing.SetIntValue(26, "Gap")
                if tr0.Label is not None:
                    tr0.Label.SetIntValue(0, "Enable")
                dp0.Theme = tr0
            except Exception:
                pass

            n_bars = len(sample_ids)
            x_lo_b, x_hi_b = 0.4, float(n_bars) + 0.6
            gl_bar.rescale()
            gl_bar.set_xlim(x_lo_b, x_hi_b)
            y_bar_lbl = "Component Fraction (%)" if reg_name.lower() in ("firstorder", "first_order") else f"{reg_name} Fraction (%)"
            _ob._style_origin_layer_boxed(
                gl_bar,
                "",
                y_bar_lbl,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                x_tick_mode="none",
                layer_rect_pct=bar_rect,
                layer_rect_in=box_in,
                remove_legend=True,
                op=op,
                gp=gp_bar,
                layer_num_1based=1,
            )
            _ob.apply_clamped_0_100_y_ticks(
                op,
                gp_bar,
                gl_bar,
                1,
                wb_sum,
                used_sum_sh,
                x_lo_b,
                x_hi_b,
                ylim_top=126.0,
                max_tick_val=100.0,
                step_val=20.0,
                tick_pt=float(spec["tick_label_pt"]),
            )
            _ob.render_categorical_x_labels_clean(
                op,
                gp_bar,
                gl_bar,
                1,
                sample_ids,
                xlim_lo=x_lo_b,
                xlim_hi=x_hi_b,
                tick_label_pt=float(spec["tick_label_pt"]),
                dataset_range=f"[{wb_sum.name}]{wks_sum.name}!A",
            )
            leg_bar = [
                (k_i, str(comp_labels[k_i - 1]), resolved_cols[(k_i - 1) % len(resolved_cols)], "bar")
                for k_i in range(1, K + 1)
            ]
            _ob.configure_custom_legend(
                gl_bar,
                leg_bar,
                fontsize=float(spec["legend_pt"]),
                horizontal=True,
                pos_mode="interior_top",
                layer_rect_pct=bar_rect,
                op=op,
                gp=gp_bar,
                layer_num_1based=1,
            )

            # Cohort Representative 2x3 Grid (exact 4:3 physical cells `3.60 x 2.70 in` with dedicated header band)
            n_samp = max(1, len(cohort_aggregates))
            nc = max(1, min(int(grid_ncols), n_samp))
            nr = int(math.ceil(n_samp / nc))
            grid_pw = 1.05 + 4.55 * nc
            grid_ph = 1.50 + 4.25 * nr
            gp_grid = op.new_graph(lname=f"{project_title}_PanelGrid")
            _ob.set_graph_page_inches(gp_grid, grid_pw, grid_ph)
            wb_grid = op.new_book("w", lname=f"{project_title}_GridBook")
            used_gsh: set[str] = set()
            cell_bt = round(max(1.2, float(spec["box_lw_pt"]) * 0.80), 2)

            first_grid_leg: List[Tuple[Any, ...]] = []
            for s_i, entry in enumerate(cohort_aggregates):
                r_i, c_i = s_i // nc, s_i % nc
                c_left_in = 1.25 + c_i * 4.55
                c_top_in = 1.68 + r_i * 4.25
                c_box_in = (c_left_in, c_top_in, 3.60, 2.70)
                rect_g = ot.rect_in_to_page_pct(*c_box_in, grid_pw, grid_ph)

                fit_r = entry["agg"]["representative_fit"]
                wks_g = _create_deconv_sheet(
                    op,
                    entry["id"],
                    reg_name,
                    fit_r,
                    wb=wb_grid,
                    used_names=used_gsh,
                    use_first_sheet=(s_i == 0),
                )
                gl_g = gp_grid[0] if s_i == 0 else gp_grid.add_layer(0)
                lay_num = s_i + 1
                leg_g_cell = _populate_deconv_layer(
                    op,
                    gp_grid,
                    wks_g,
                    gl_g,
                    lay_num,
                    fit_r,
                    minimal_ticks=minimal_ticks,
                    box_thickness=cell_bt,
                    layer_rect_pct=rect_g,
                    layer_rect_in=c_box_in,
                    axis_title_pt=20.0,
                    tick_label_pt=16.5,
                    panel_title=entry.get("name", entry["id"]),
                )
                if s_i == 0:
                    first_grid_leg = list(leg_g_cell)
                _ob.activate_layer(op, gp_grid, lay_num)
                gl_g.lt_exec("layer.x.maxTicks=4; label -r Legend;")
                cell_letter_g = chr(ord("a") + s_i)
                _ob.add_page_text_label(
                    op, gp_grid, gl_g, lay_num,
                    f"GCell{lay_num}",
                    cell_letter_g,
                    max(1.2, rect_g[0] - 3.6),
                    max(1.5, rect_g[1] - 2.6),
                    fontsize=22.0,
                    pos_scatter=0,
                    format_math=False,
                )

            if cohort_aggregates and first_grid_leg:
                gl_grid0 = gp_grid[0]
                top_row_pct = (1.68 / grid_ph) * 100.0
                full_grid_span = (8.0, top_row_pct, 84.0, (2.70 / grid_ph) * 100.0)
                _ob.configure_custom_legend(
                    gl_grid0,
                    first_grid_leg,
                    fontsize=20.0,
                    horizontal=True,
                    pos_mode="above_frame_grid",
                    layer_rect_pct=full_grid_span,
                    op=op,
                    gp=gp_grid,
                    layer_num_1based=1,
                )

            for idx, entry in enumerate(cohort_aggregates, start=1):
                op.pe.cd(root_path)
                safe_folder = f"{idx:02d}_Sample_{_ob.sanitize_origin_short_name(entry['id'], f'S{idx}')}"
                sub_p = op.pe.mkdir(safe_folder, True)
                op.pe.cd(sub_p)
                _populate_deconv_book_and_graph(
                    op,
                    entry["id"],
                    reg_name,
                    entry["agg"]["representative_fit"],
                    minimal_ticks=minimal_ticks,
                    box_thickness=box_thickness,
                )

            op.pe.cd(root_path)
            if export_dir is not None:
                bar_figs = _ob.export_origin_publication_figures(op, gp_bar, export_dir, f"{project_title}_StackedBar")
                grid_figs = _ob.export_origin_publication_figures(op, gp_grid, export_dir, f"{project_title}_PanelGrid")
                if exported_figures_out is not None:
                    exported_figures_out["stacked_bar"] = bar_figs
                    exported_figures_out["panel_grid"] = grid_figs

            return _ob._safe_save_opju(op, out_p)


def build_waterfall_opju(
    processed_curves: List[Dict[str, Any]],
    out_opju: str | Path,
    x_label: str,
    y_label: str = "Intensity (a.u.)",
    invert_x: bool = False,
    project_title: str = "Waterfall",
    minimal_ticks: bool = True,
    box_thickness: float = 3.0,
    markers: Optional[List[Dict[str, Any]]] = None,
    reference_sticks: Optional[List[Dict[str, Any]]] = None,
    export_spec: Optional[Dict[str, Any]] = None,
    export_dir: Optional[str | Path] = None,
    export_stem: Optional[str] = None,
    exported_figures_out: Optional[Dict[str, str]] = None,
) -> str:
    spec = _ob.get_active_spec()
    out_p = Path(out_opju).resolve()
    with _ob.origin_session() as op:
        wb = op.new_book("w", lname=f"{project_title}_Data")
        wks = wb[0]
        wks.name = "StackedOffset"
        n_curves = len(processed_curves)
        n_markers = len(markers or [])
        wks.cols = n_curves * 2 + n_markers * 2

        pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
        box_in = (
            float(spec["box_rect_left_in"]),
            float(spec["box_rect_top_in"]),
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
        )
        rect = ot.rect_in_to_page_pct(*box_in, pw, ph)

        gp = op.new_graph(lname=f"{project_title}_Graph")
        _ob.set_graph_page_inches(gp, pw, ph)
        gl = gp[0]

        pal = ot.resolve_series_colors(n_curves, scheme="sequential_blue_red" if n_curves >= 5 else "paired_semantic")
        xmin_all, xmax_all, ymin_all, ymax_all = [], [], [], []
        leg_entries: List[Tuple[Any, ...]] = []
        col_idx = 0
        marker_col_start = n_curves * 2

        for idx, item in enumerate(processed_curves):
            nm = ot.clean_semantic_sample_name(str(item["name"]), True)
            xv = np.asarray(item["x"], dtype=float)
            yv = np.asarray(item["y_offset"], dtype=float)
            wks.from_list(col_idx, xv.tolist(), lname=f"{nm}_X", axis="X")
            wks.from_list(col_idx + 1, yv.tolist(), lname=nm, axis="Y")
            xmin_all.append(float(np.min(xv)))
            xmax_all.append(float(np.max(xv)))
            ymin_all.append(float(np.min(yv)))
            ymax_all.append(float(np.max(yv)))
            col_idx += 2

        x_lo_all = min(xmin_all) if xmin_all else 0.0
        x_hi_all = max(xmax_all) if xmax_all else 1.0
        ymin_g = min(ymin_all) if ymin_all else 0.0
        ymax_g = max(ymax_all) if ymax_all else 1.0
        yspan_g = max(ymax_g - ymin_g, 1e-6)

        # Parse optional native XRD/spectroscopy reference stick cards (JCPDS/PDF standards)
        valid_ref_cards: List[Dict[str, Any]] = []
        ref_pal = ["#2B6CB0", "#D84B5C", "#4A5568", "#2E7D32", "#8E44AD"]
        for r_i, rc in enumerate(reference_sticks or []):
            if not isinstance(rc, dict):
                continue
            raw_peaks = rc.get("peaks", rc.get("positions", []))
            raw_ints = rc.get("intensities")
            peaks_in: List[Tuple[float, float]] = []
            for p_k, pv in enumerate(raw_peaks or []):
                try:
                    px = float(pv)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(px) or px < x_lo_all or px > x_hi_all:
                    continue
                if isinstance(raw_ints, (list, tuple)) and p_k < len(raw_ints):
                    try:
                        ri_val = float(raw_ints[p_k])
                    except (TypeError, ValueError):
                        continue
                    if not math.isfinite(ri_val) or ri_val <= 0.0:
                        continue
                    rel_i = ri_val
                else:
                    rel_i = 1.0
                peaks_in.append((px, rel_i))
            if not peaks_in:
                continue
            max_ri = max(ri for _, ri in peaks_in) or 1.0
            norm_peaks = [(px, max(0.28, min(1.0, ri / max_ri))) for px, ri in peaks_in]
            valid_ref_cards.append(
                {
                    "name": str(rc.get("name") or rc.get("label") or f"Ref. {r_i + 1}").strip(),
                    "peaks": norm_peaks,
                    "color": ot.normalize_hex(rc.get("color") or ref_pal[r_i % len(ref_pal)]),
                }
            )

        y_lo_curve = ymin_g - 0.05 * yspan_g
        ref_band_h = max(0.22, 0.095 * yspan_g)
        ref_band_gap = max(0.08, 0.035 * yspan_g)
        if valid_ref_cards:
            # Extra bottom clearance so inward major X-axis ticks never poke into the lowest reference label
            ref_bottom_tick_pad = max(0.20, 0.085 * yspan_g)
            ref_total_h = len(valid_ref_cards) * ref_band_h + (len(valid_ref_cards) + 1) * ref_band_gap
            y_lo = y_lo_curve - ref_total_h - ref_bottom_tick_pad
        else:
            y_lo = ymin_g - 0.06 * yspan_g

        # Balanced interior headroom for peak tags + 2-row horizontal in-box legend (zero overlap with peak labels)
        if n_curves >= 5:
            y_hi = ymax_g + max((1.15 if markers else 0.34) * yspan_g, 1.15 if markers else 0.52)
        else:
            y_hi = ymax_g + max((0.82 if markers else 0.26) * yspan_g, 0.88 if markers else 0.46)
        x_span_wf = max(x_hi_all - x_lo_all, 1e-6)

        def _local_top_curve_y(pos_x: float) -> float:
            loc_hi = ymin_g
            win = 0.035 * x_span_wf
            for it_c in processed_curves:
                xc = np.asarray(it_c["x"], dtype=float)
                yc = np.asarray(it_c["y_offset"], dtype=float)
                msk = np.abs(xc - pos_x) <= win
                if np.any(msk):
                    loc_hi = max(loc_hi, float(np.max(yc[msk])))
            return loc_hi if loc_hi > ymin_g else ymax_g

        mk_col_pool = ["#D84B5C", "#2B6CB0", "#6579BE", "#A02333", "#3E86DE"]
        col_m = marker_col_start
        sub_w = int(spec["sub_w_units"])
        if markers:
            for m_i, mk in enumerate(markers):
                m_pos = float(mk["pos"])
                m_col_hex = mk.get("color") or mk_col_pool[m_i % len(mk_col_pool)]
                loc_top = _local_top_curve_y(m_pos) + 0.042 * yspan_g
                wks.from_list(col_m, [m_pos, m_pos], lname=f"Guide_{m_i+1}_X", axis="X")
                wks.from_list(col_m + 1, [y_lo_curve, loc_top], lname=f"Guide_{m_i+1}_Y", axis="Y")
                p_mk = gl.add_plot(wks, coly=col_m + 1, colx=col_m, type="l")
                p_mk.color = _ob._hex_to_origin_color(op, m_col_hex)
                mk_idx_1 = len(gl.plot_list())
                gl.lt_exec(f"range rmk = !{mk_idx_1}; set rmk -d 1; set rmk -w {sub_w};")
                col_m += 2

        ref_label_specs: List[Tuple[str, float, str]] = []
        if valid_ref_cards:
            wks_ref = wb.add_sheet("ReferenceSticks")
            wks_ref.cols = len(valid_ref_cards) * 2
            stick_w_u = max(450, int(round(sub_w * 0.95)))
            for rc_i, rc in enumerate(valid_ref_cards):
                # Stack cards top-to-bottom below y_lo_curve inside dedicated bottom band
                y_top_band = y_lo_curve - ref_band_gap - rc_i * (ref_band_h + ref_band_gap)
                y_bot_band = y_top_band - ref_band_h
                sx_pts: List[float] = []
                sy_pts: List[float] = []
                for px, rel_h in rc["peaks"]:
                    sx_pts.extend([px, px, float("nan")])
                    sy_pts.extend([y_bot_band, y_bot_band + rel_h * ref_band_h, float("nan")])
                wks_ref.from_list(rc_i * 2, sx_pts, lname=f"{rc['name']}_2theta", axis="X")
                wks_ref.from_list(rc_i * 2 + 1, sy_pts, lname=rc["name"], axis="Y")
                p_rf = gl.add_plot(wks_ref, coly=rc_i * 2 + 1, colx=rc_i * 2, type="l")
                p_rf.color = _ob._hex_to_origin_color(op, rc["color"])
                rf_idx_1 = len(gl.plot_list())
                gl.lt_exec(f"range rrf = !{rf_idx_1}; set rrf -w {stick_w_u};")
                ref_label_specs.append((rc["name"], 0.5 * (y_bot_band + y_top_band), rc["color"]))

        col_idx = 0
        cw_u = int(spec["curve_w_units"])
        for idx, item in enumerate(processed_curves):
            nm = ot.clean_semantic_sample_name(str(item["name"]), True)
            plt_obj = gl.add_plot(wks, coly=col_idx + 1, colx=col_idx, type="l")
            c_hex = ot.normalize_hex(item.get("color") or pal[idx % len(pal)])
            plt_obj.color = _ob._hex_to_origin_color(op, c_hex)
            p_idx_1 = len(gl.plot_list())
            gl.lt_exec(f"range rr = !{p_idx_1}; set rr -w {cw_u};")
            leg_entries.append((p_idx_1, nm, c_hex, "line"))
            col_idx += 2

        wks_raw = wb.add_sheet("RawUnshifted")
        wks_raw.cols = n_curves * 2
        r_col = 0
        for item in processed_curves:
            nm = str(item["name"])
            wks_raw.from_list(r_col, np.asarray(item["x"], dtype=float).tolist(), lname=f"{nm}_X", axis="X")
            wks_raw.from_list(r_col + 1, np.asarray(item["y_raw"], dtype=float).tolist(), lname=f"{nm}_Raw", axis="Y")
            r_col += 2

        gl.rescale()
        gl.set_ylim(y_lo, y_hi)
        if invert_x:
            gl.set_xlim(x_hi_all, x_lo_all)
        else:
            gl.set_xlim(x_lo_all, x_hi_all)

        _ob._style_origin_layer_boxed(
            gl,
            x_label,
            y_label,
            hide_y_labels=True,
            minimal_ticks=minimal_ticks,
            box_thickness=box_thickness,
            layer_rect_pct=rect,
            layer_rect_in=box_in,
            remove_legend=True,
            op=op,
            gp=gp,
            layer_num_1based=1,
        )
        x_inc_wf = _ob.compute_nice_linear_step(x_lo_all, x_hi_all, max_ticks=6)
        if x_inc_wf:
            eff_wf_inc = -abs(float(x_inc_wf)) if invert_x else abs(float(x_inc_wf))
            gl.lt_exec(f"layer.x.inc={eff_wf_inc};")

        if markers:
            x_span_all = max(x_hi_all - x_lo_all, 1e-6)
            vis_markers = []
            for m_i, mk in enumerate(markers):
                raw_x = float(mk["pos"])
                vis_fx = (x_hi_all - raw_x) / x_span_all if invert_x else (raw_x - x_lo_all) / x_span_all
                vis_markers.append((vis_fx, m_i, mk))
            vis_markers.sort(key=lambda t: t[0])

            prev_fx = -1.0
            tier = 0
            for vis_fx, m_i, mk in vis_markers:
                m_lbl = str(mk.get("label", "")).strip()
                if not m_lbl:
                    continue
                if vis_fx - prev_fx < 0.25:
                    tier = 1 - tier
                else:
                    tier = 0
                prev_fx = vis_fx

                loc_pk = _local_top_curve_y(float(mk["pos"]))
                if n_curves >= 5:
                    tier0_y = max(ymax_g + 0.16 * yspan_g, loc_pk + 0.17 * yspan_g)
                    y_sh = (ymax_g + 0.33 * yspan_g) if tier == 1 else min(ymax_g + 0.26 * yspan_g, tier0_y)
                else:
                    tier0_y = max(ymax_g + 0.13 * yspan_g, loc_pk + 0.14 * yspan_g)
                    y_sh = (ymax_g + 0.26 * yspan_g) if tier == 1 else min(ymax_g + 0.20 * yspan_g, tier0_y)
                est_half_fx = min(0.22, 0.0115 * max(len(m_lbl), 4))
                clamped_fx = max(est_half_fx + 0.02, min(1.0 - est_half_fx - 0.02, vis_fx))
                pos_sc_m = 0
                dx_m = (clamped_fx - vis_fx) * x_span_all * (-1.0 if invert_x else 1.0)
                c_int = ot.hex_to_origin_rgb_int(mk.get("color") or mk_col_pool[m_i % len(mk_col_pool)])
                _ob.queue_overlay_data_text(
                    op,
                    gp,
                    1,
                    float(mk["pos"]) + dx_m,
                    y_sh,
                    (x_lo_all, x_hi_all),
                    (y_lo, y_hi),
                    rich_text=m_lbl,
                    fontsize=min(float(spec["callout_pt"]), 19.5 if len(vis_markers) >= 3 else 21.0),
                    color_int=c_int,
                    invert_x=invert_x,
                    pos_scatter=pos_sc_m,
                    no_repel=True,
                )

        if ref_label_specs:
            # Place unified-typography labels on left inside bottom reference band (data-coordinate mapped, zero attach=0 drift)
            x_ref_lbl = (x_hi_all - 0.025 * x_span_wf) if invert_x else (x_lo_all + 0.025 * x_span_wf)
            ref_fs = max(5.5, min(float(spec["callout_pt"]) * 0.82, float(spec["tick_label_pt"]) * 0.90))
            for r_nm, r_ymid, r_col in ref_label_specs:
                _ob.queue_overlay_data_text(
                    op,
                    gp,
                    1,
                    x_ref_lbl,
                    r_ymid,
                    (x_lo_all, x_hi_all),
                    (y_lo, y_hi),
                    rich_text=r_nm,
                    fontsize=ref_fs,
                    color_int=ot.hex_to_origin_rgb_int(r_col),
                    invert_x=invert_x,
                    pos_scatter=2,  # Right of anchor -> left-aligned cleanly inside left margin
                    no_repel=True,
                )

        _ob.configure_custom_legend(
            gl,
            list(reversed(leg_entries)),
            fontsize=float(spec["legend_pt"]),
            horizontal=True,
            pos_mode="interior_top",
            layer_rect_pct=rect,
            op=op,
            gp=gp,
            layer_num_1based=1,
        )

        if export_dir is not None:
            es = (
                export_spec
                if isinstance(export_spec, dict)
                else (_ob._ACTIVE_EXPORT_SPEC if isinstance(_ob._ACTIVE_EXPORT_SPEC, dict) else {})
            )
            exp_stem = export_stem or project_title
            req_w_in = float(es.get("target_width_in") or 0.0)
            req_margin = int(es.get("margin_mode", 3))
            if req_w_in <= 0.0 and req_margin == 2 and pw < 10.0:
                req_w_in = pw
            figs = _ob.export_origin_publication_figures(
                op,
                gp,
                export_dir,
                exp_stem,
                width_in=req_w_in,
                export_spec=es,
            )
            if exported_figures_out is not None:
                exported_figures_out.update(figs)

        return _ob._safe_save_opju(op, out_p)


def build_nyquist_opju(
    eis_series: List[Dict[str, Any]],
    out_opju: str | Path,
    project_title: str = "EIS_Nyquist",
    add_hf_inset: bool = True,
    minimal_ticks: bool = True,
    box_thickness: float = 3.0,
    export_dir: Optional[str | Path] = None,
    export_stem: Optional[str] = None,
    exported_figures_out: Optional[Dict[str, str]] = None,
) -> str:
    spec = _ob.get_active_spec()
    out_p = Path(out_opju).resolve()
    with _ob.origin_session() as op:
        f_id = _ob.get_font_id(op)
        bold_i = int(spec["bold_int"])
        cw_u = int(spec["curve_w_units"])
        sub_w = int(spec["sub_w_units"])
        mk_sz = float(spec["marker_size_pt"])

        pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
        rect_w, rect_h = float(spec["box_rect_w_in"]), float(spec["box_rect_h_in"])
        rect_box_in = (float(spec["box_rect_left_in"]), float(spec["box_rect_top_in"]), rect_w, rect_h)
        rect_pct = ot.rect_in_to_page_pct(*rect_box_in, pw, ph)

        wb = op.new_book("w", lname=f"{project_title}_Book")
        gp = op.new_graph(lname=f"{project_title}_Graph")
        _ob.set_graph_page_inches(gp, pw, ph)
        gl = gp[0]

        pal = ot.resolve_series_colors(len(eis_series), scheme="paired_semantic")
        max_zr = 0.0
        max_nzi = 0.0
        hf_zr_max = 0.0
        hf_nzi_max = 0.0
        sheets_created = []
        leg_entries: List[Tuple[Any, ...]] = []
        used_sheets: set[str] = set()

        for idx, item in enumerate(eis_series):
            nm = ot.clean_semantic_sample_name(str(item["name"]), True)
            sh_short = _ob.unique_origin_short_name(nm, used_sheets, default=f"EIS{idx + 1}")
            wks = wb[0] if idx == 0 else wb.add_sheet(sh_short)
            if idx == 0:
                wks.name = sh_short
            df = pd.DataFrame(
                {
                    "Freq": item["freq_Hz"],
                    "Z_real": item["z_real"],
                    "Neg_Z_imag": item["neg_z_imag"],
                    "Z_mod": item["z_mod"],
                    "Phase": item["phase_deg"],
                }
            )
            wks.from_df(df)
            wks.set_label(0, "Frequency", "L")
            wks.set_label(0, "Hz", "U")
            wks.set_label(1, "Z'", "L")
            wks.set_label(1, "Ohm", "U")
            wks.set_label(2, "-Z''", "L")
            wks.set_label(2, "Ohm", "U")
            wks.cols_axis("NXYyy")
            c_hex = ot.normalize_hex(item.get("color") or pal[idx % len(pal)])
            sheets_created.append((wks, item, c_hex))

            p_eis = gl.add_plot(wks, coly=2, colx=1, type="y")
            p_eis.color = _ob._hex_to_origin_color(op, c_hex)
            p_eis.symbol_size = mk_sz
            p_idx_1 = len(gl.plot_list())
            gl.lt_exec(f"range rr = !{p_idx_1}; set rr -w {cw_u};")
            p_eis.symbol_kind = 2
            p_eis.symbol_interior = 0
            leg_entries.append((p_idx_1, nm, c_hex, "line_sphere"))

            zr, nzi = np.asarray(item["z_real"], dtype=float), np.asarray(item["neg_z_imag"], dtype=float)
            max_zr = max(max_zr, float(np.max(zr)))
            max_nzi = max(max_nzi, float(np.max(nzi)))
            n_hf = max(6, len(zr) // 3)
            hf_zr_max = max(hf_zr_max, float(np.max(zr[:n_hf])))
            hf_nzi_max = max(hf_nzi_max, float(np.max(nzi[:n_hf])))

        x_lim_43, y_lim_43, step_cand = _ob._compute_nyquist_4_3_bounds(max_zr, max_nzi)
        xlim_top = x_lim_43[1]
        ylim_top = y_lim_43[1]

        gl.set_xlim(0.0, xlim_top)
        gl.set_ylim(0.0, ylim_top)
        _ob._style_origin_layer_boxed(
            gl,
            "\\i(Z') (\\g(W))",
            "-\\i(Z'') (\\g(W))",
            minimal_ticks=minimal_ticks,
            box_thickness=box_thickness,
            layer_rect_pct=rect_pct,
            layer_rect_in=rect_box_in,
            remove_legend=True,
            op=op,
            gp=gp,
            layer_num_1based=1,
        )
        gl.lt_exec(
            f"layer.x.from=0; layer.x.to={xlim_top}; layer.x.inc={step_cand}; "
            f"layer.y.from=0; layer.y.to={ylim_top}; layer.y.inc={step_cand};"
        )

        hf_max = max(hf_zr_max, hf_nzi_max)
        if add_hf_inset and 0.0 < hf_max < 0.45 * xlim_top:
            in_u_raw = max((hf_zr_max * 1.16) / 4.0, (hf_nzi_max * 1.16) / 3.0)
            in_u = math.ceil(in_u_raw / 5.0) * 5.0 if in_u_raw >= 15.0 else max(round(in_u_raw, 2), 0.5)
            in_xlim = 4.0 * in_u
            in_ylim = 3.0 * in_u
            zb_sh = _ob.unique_origin_short_name("HFZoomBox", used_sheets, default="ZBox")
            wks_zb = wb.add_sheet(zb_sh)
            wks_zb.cols = 2
            eps_x = 0.008 * xlim_top
            eps_y = 0.008 * ylim_top
            wks_zb.from_list(0, [eps_x, in_xlim, in_xlim, eps_x, eps_x], lname="ZBox_X", axis="X")
            wks_zb.from_list(1, [eps_y, eps_y, in_ylim, in_ylim, eps_y], lname="ZBox_Y", axis="Y")
            p_zb = gl.add_plot(wks_zb, coly=1, colx=0, type="l")
            p_zb.color = _ob._hex_to_origin_color(op, "#6579BE")
            zb_idx = len(gl.plot_list())
            gl.lt_exec(f"range rzb = !{zb_idx}; set rzb -d 1; set rzb -w {sub_w}; label -r Legend;")

            gl_in = gp.add_layer(6)
            _ob.activate_layer(op, gp, 2)
            gl_in.lt_exec("layer.fsize=1;")
            white_int = ot.hex_to_origin_rgb_int("#FFFFFF")
            white_oc = _ob._hex_to_origin_color(op, "#FFFFFF")
            ink_int = ot.hex_to_origin_rgb_int("#111111")
            font_in = f"layer.x.label.font={f_id}; layer.y.label.font={f_id}; " if f_id > 0 else ""
            wks_in_bg = op.new_book("w", lname="Nyquist_InBG")[0]
            wks_in_bg.cols = 3
            wks_in_bg.from_list(0, [0.0, in_xlim], axis="X")
            wks_in_bg.from_list(1, [in_ylim, in_ylim], axis="Y")
            wks_in_bg.from_list(2, [0.0, 0.0], axis="Y")
            p_bg_u = gl_in.add_plot(wks_in_bg, coly=1, colx=0, type="l")
            p_bg_l = gl_in.add_plot(wks_in_bg, coly=2, colx=0, type="l")
            p_bg_u.color = white_oc
            p_bg_l.color = white_oc
            p_bg_u.set_fill_area(above=white_oc, type=9, below=white_oc)
            p_bg_u.transparency = 0
            p_bg_l.transparency = 100
            gl_in.lt_exec("range rbu = !1; set rbu -w 0; range rbl = !2; set rbl -w 0;")
            ins_w_in = 0.42 * rect_w
            ins_h_in = 0.42 * rect_h
            ins_scale = ot.compute_origin_layer_scale(ins_w_in, ins_h_in, pw, ph)
            ins_w_u = int(round((cw_u * 0.72) / ins_scale))
            ins_mk_sz = round(4.8 / ins_scale, 1)
            for _idx, (wks, _item, c_hex) in enumerate(sheets_created):
                p_in = gl_in.add_plot(wks, coly=2, colx=1, type="y")
                p_in.color = _ob._hex_to_origin_color(op, c_hex)
                p_in.symbol_size = ins_mk_sz
                in_idx_1 = len(gl_in.plot_list())
                gl_in.lt_exec(f"range rin = !{in_idx_1}; set rin -w {ins_w_u};")
                p_in.symbol_kind = 2
                p_in.symbol_interior = 0
            gl_in.set_xlim(0.0, in_xlim)
            gl_in.set_ylim(0.0, in_ylim)
            ins_bt = float(spec["inset_box_lw_pt"])
            ins_comp_pt = ot.compensate_origin_layer_pt(float(spec["inset_tick_pt"]), ins_w_in, ins_h_in, pw, ph)
            inc_ix = _ob.compute_nice_linear_step(0.0, in_xlim, max_ticks=4) or in_u
            inc_iy = _ob.compute_nice_linear_step(0.0, in_ylim, max_ticks=4) or in_u
            gl_in.lt_exec(
                f"layer.fsize=1; "
                f"layer.unit=7; layer.left=51; layer.top=44; layer.width=42; layer.height=42; "
                f"layer.color={white_int}; "
                f"layer.x.grid.show=0; layer.y.grid.show=0; "
                f"layer.x.showAxes=3; layer.y.showAxes=3; "
                f"layer.x.thickness={ins_bt}; layer.y.thickness={ins_bt}; layer.x2.thickness={ins_bt}; layer.y2.thickness={ins_bt}; "
                f"layer.x.color={ink_int}; layer.y.color={ink_int}; "
                f"layer.x2.color={ink_int}; layer.y2.color={ink_int}; "
                f"layer.x.label.color={ink_int}; layer.y.label.color={ink_int}; "
                f"layer.x.ticks=1; layer.y.ticks=1; "
                f"layer.x2.ticks=0; layer.y2.ticks=0; "
                f"layer.x.from=0; layer.x.to={in_xlim}; layer.x.inc={inc_ix}; "
                f"layer.y.from=0; layer.y.to={in_ylim}; layer.y.inc={inc_iy}; "
                f"layer.x.maxTicks=4; layer.y.maxTicks=4; "
                f"{font_in}"
                f"layer.x.label.pt={ins_comp_pt}; layer.y.label.pt={ins_comp_pt}; layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i}; "
                f"XB.show=0; YL.show=0; label -r Legend;"
            )
            _ob.style_origin_native_axis_title(
                gl_in, "XB", "", fontsize=16.0, color_int=ink_int, op=op, gp=gp, layer_num_1based=2
            )
            _ob.style_origin_native_axis_title(
                gl_in, "YL", "", fontsize=16.0, color_int=ink_int, op=op, gp=gp, layer_num_1based=2
            )

        _ob.configure_custom_legend(
            gl,
            leg_entries,
            fontsize=float(spec["legend_pt"]),
            pos_mode="corner_upper_right",
            layer_rect_pct=rect_pct,
            op=op,
            gp=gp,
            layer_num_1based=1,
        )
        if export_dir is not None:
            figs = _ob.export_origin_publication_figures(op, gp, export_dir, export_stem or project_title)
            if exported_figures_out is not None:
                exported_figures_out.update(figs)

        return _ob._safe_save_opju(op, out_p)


def build_bet_opju(
    isotherm: Dict[str, Any],
    psd: Dict[str, Any],
    out_opju: str | Path,
    title: str = "BET",
    bet_surface_area_m2_g: Optional[float] = None,
    minimal_ticks: bool = True,
    box_thickness: float = 3.0,
    export_dir: Optional[str | Path] = None,
    export_stem: Optional[str] = None,
    exported_figures_out: Optional[Dict[str, str]] = None,
) -> str:
    spec = _ob.get_active_spec()
    out_p = Path(out_opju).resolve()
    with _ob.origin_session() as op:
        f_id = _ob.get_font_id(op)
        bold_i = int(spec["bold_int"])
        cw_u = int(spec["curve_w_units"])
        mk_sz = float(spec["marker_size_pt"])

        pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
        box_in = (
            float(spec["box_rect_left_in"]),
            float(spec["box_rect_top_in"]),
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
        )
        rect = ot.rect_in_to_page_pct(*box_in, pw, ph)

        wb_iso = op.new_book("w", lname=f"{title}_Isotherm_Book")
        wks_iso = wb_iso[0]
        wks_iso.name = "Isotherm"
        wks_iso.cols = 4
        wks_iso.from_list(0, np.asarray(isotherm["ads_p_p0"], dtype=float).tolist(), lname="Ads_P/P0", axis="X")
        wks_iso.from_list(
            1, np.asarray(isotherm["ads_vol"], dtype=float).tolist(), lname="Adsorption", units="cm^3/g STP", axis="Y"
        )
        wks_iso.from_list(2, np.asarray(isotherm["des_p_p0"], dtype=float).tolist(), lname="Des_P/P0", axis="X")
        wks_iso.from_list(
            3, np.asarray(isotherm["des_vol"], dtype=float).tolist(), lname="Desorption", units="cm^3/g STP", axis="Y"
        )

        wb_psd = op.new_book("w", lname=f"{title}_PSD_Book")
        wks_psd = wb_psd[0]
        wks_psd.name = "PoreSizeDist"
        wks_psd.from_df(
            pd.DataFrame(
                {
                    "Diameter_nm": psd["diameter_nm"],
                    "Diff_Pore_Vol": psd["diff_vol"],
                    "Cum_Pore_Vol": psd["cum_pore_vol"],
                }
            )
        )

        gp_iso = op.new_graph(lname=f"{title}_Isotherm")
        _ob.set_graph_page_inches(gp_iso, pw, ph)
        gl_iso = gp_iso[0]
        p1 = gl_iso.add_plot(wks_iso, coly=1, colx=0, type="y")
        p1.color = _ob._hex_to_origin_color(op, "#3E86DE")
        p1.symbol_size = mk_sz
        gl_iso.lt_exec(f"range r1 = !1; set r1 -w {cw_u};")
        p1.symbol_kind = 2
        p1.symbol_interior = 0

        p2 = gl_iso.add_plot(wks_iso, coly=3, colx=2, type="y")
        p2.color = _ob._hex_to_origin_color(op, "#D84B5C")
        p2.symbol_size = mk_sz
        gl_iso.lt_exec(f"range r2 = !2; set r2 -w {cw_u};")
        p2.symbol_kind = 2
        p2.symbol_interior = 1

        gl_iso.rescale()
        ymax_iso = float(max(np.max(isotherm["ads_vol"]), np.max(isotherm["des_vol"])))
        ymin_iso = float(min(np.min(isotherm["ads_vol"]), np.min(isotherm["des_vol"])))
        gl_iso.set_xlim(-0.04, 1.05)
        gl_iso.set_ylim(ymin_iso - 0.06 * max(ymax_iso, 1.0), ymax_iso * 1.96)

        _ob._style_origin_layer_boxed(
            gl_iso,
            "Relative Pressure (P/P_0)",
            "Quantity Adsorbed (cm^3 g^-1 STP)",
            minimal_ticks=minimal_ticks,
            box_thickness=box_thickness,
            layer_rect_pct=rect,
            layer_rect_in=box_in,
            remove_legend=True,
            op=op,
            gp=gp_iso,
            layer_num_1based=1,
        )

        if bet_surface_area_m2_g is not None:
            _ob.add_page_text_label(
                op,
                gp_iso,
                gl_iso,
                1,
                "BetSA",
                f"\\i(S)\\-(BET) = {float(bet_surface_area_m2_g):.1f} m\\+(2) g\\+(-1)",
                rect[0] + 3.0,
                rect[1] + 10.8,
                fontsize=float(spec["callout_pt"]),
                pos_scatter=2,
                format_math=False,
            )

        gl_in = gp_iso.add_layer(6)
        _ob.activate_layer(op, gp_iso, 2)
        gl_in.lt_exec("layer.fsize=1;")
        white_int = ot.hex_to_origin_rgb_int("#FFFFFF")
        white_oc = _ob._hex_to_origin_color(op, "#FFFFFF")
        ink_int = ot.hex_to_origin_rgb_int("#111111")
        font_in = f"layer.x.label.font={f_id}; layer.y.label.font={f_id}; " if f_id > 0 else ""

        d_nm = np.asarray(psd["diameter_nm"], dtype=float)
        dv_arr = np.asarray(psd["diff_vol"], dtype=float)
        in_win_mask = (d_nm >= 1.0) & (d_nm <= 52.0)
        psd_ymax = float(np.max(dv_arr[in_win_mask])) if np.any(in_win_mask) else float(np.max(dv_arr))
        psd_ytop = max(psd_ymax * 1.30, 1e-4)

        wks_bet_bg = op.new_book("w", lname=f"{title}_InBG")[0]
        wks_bet_bg.cols = 3
        wks_bet_bg.from_list(0, [1.0, 50.0], axis="X")
        wks_bet_bg.from_list(1, [psd_ytop, psd_ytop], axis="Y")
        wks_bet_bg.from_list(2, [0.0, 0.0], axis="Y")
        p_bbu = gl_in.add_plot(wks_bet_bg, coly=1, colx=0, type="l")
        p_bbl = gl_in.add_plot(wks_bet_bg, coly=2, colx=0, type="l")
        p_bbu.color = white_oc
        p_bbl.color = white_oc
        p_bbu.set_fill_area(above=white_oc, type=9, below=white_oc)
        p_bbu.transparency = 0
        p_bbl.transparency = 100
        gl_in.lt_exec("range rbu = !1; set rbu -w 0; range rbl = !2; set rbl -w 0;")

        c_fill_psd = _ob._hex_to_origin_color(op, "#9EC5F0")
        p_in_fill = gl_in.add_plot(wks_psd, coly=1, colx=0, type="l")
        p_in_fill.color = c_fill_psd
        p_in_fill.set_fill_area(above=c_fill_psd, type=1, below=c_fill_psd)
        p_in_fill.transparency = 42
        gl_in.lt_exec("range rinf = !3; set rinf -w 0;")

        bet_ins_scale = ot.compute_origin_layer_scale(box_in[2] * 0.45, box_in[3] * 0.36, pw, ph)
        c_line_psd = _ob._hex_to_origin_color(op, "#2B6CB0")
        p_in = gl_in.add_plot(wks_psd, coly=1, colx=0, type="y")
        p_in.color = c_line_psd
        p_in.symbol_size = round(4.6 / bet_ins_scale, 1)
        p_in.transparency = 0
        ins_w_u = int(round((cw_u * 0.72) / bet_ins_scale))
        gl_in.lt_exec(f"range rin = !4; set rin -w {ins_w_u};")
        p_in.symbol_kind = 2
        p_in.symbol_interior = 0
        gl_in.rescale()
        gl_in.set_xlim(1.0, 50.0)
        gl_in.set_ylim(0.0, psd_ytop)

        inset_pos = (28, 28, 45, 36)
        ins_bt = float(spec["inset_box_lw_pt"])
        ins_comp_pt = ot.compensate_origin_layer_pt(
            float(spec["inset_tick_pt"]),
            box_in[2] * (inset_pos[2] / 100.0),
            box_in[3] * (inset_pos[3] / 100.0),
            pw,
            ph,
        )
        gl_in.lt_exec(
            f"layer.fsize=1; "
            f"layer.unit=7; layer.left={inset_pos[0]}; layer.top={inset_pos[1]}; layer.width={inset_pos[2]}; layer.height={inset_pos[3]}; "
            f"layer.color={white_int}; layer.x.grid.show=0; layer.y.grid.show=0; "
            f"layer.x.showAxes=3; layer.y.showAxes=3; "
            f"layer.x.thickness={ins_bt}; layer.y.thickness={ins_bt}; layer.x2.thickness={ins_bt}; layer.y2.thickness={ins_bt}; "
            f"layer.x.color={ink_int}; layer.y.color={ink_int}; "
            f"layer.x2.color={ink_int}; layer.y2.color={ink_int}; "
            f"layer.x.label.color={ink_int}; layer.y.label.color={ink_int}; "
            f"layer.x.ticks=1; layer.y.ticks=1; "
            f"layer.x2.ticks=0; layer.y2.ticks=0; layer.x.maxTicks=4; layer.y.maxTicks=4; "
            f"{font_in}"
            f"layer.x.label.pt={ins_comp_pt}; layer.y.label.pt={ins_comp_pt}; layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i}; "
            f"XB.show=0; YL.show=0; label -r Legend;"
        )
        ins_ax_pt_bet = min(15.5, max(5.5, float(spec["axis_title_pt"]) * 0.72))
        _ob.style_origin_native_axis_title(
            gl_in, "XB", "Pore Width (nm)", fontsize=ins_ax_pt_bet, color_int=ink_int, op=op, gp=gp_iso, layer_num_1based=2
        )
        _ob.style_origin_native_axis_title(
            gl_in, "YL", "dV/dD", fontsize=ins_ax_pt_bet, color_int=ink_int, op=op, gp=gp_iso, layer_num_1based=2
        )

        _ob.configure_custom_legend(
            gl_iso,
            [(1, "Adsorption", "#3E86DE", "line_sphere"), (2, "Desorption", "#D84B5C", "open_circle")],
            fontsize=float(spec["legend_pt"]),
            horizontal=True,
            pos_mode="interior_top",
            layer_rect_pct=rect,
            op=op,
            gp=gp_iso,
            layer_num_1based=1,
        )

        gp_psd = op.new_graph(lname=f"{title}_PSD")
        _ob.set_graph_page_inches(gp_psd, pw, ph)
        gl_psd = gp_psd[0]
        p_psd = gl_psd.add_plot(wks_psd, coly=1, colx=0, type="y")
        c_psd_int = _ob._hex_to_origin_color(op, "#6579BE")
        p_psd.color = c_psd_int
        p_psd.symbol_size = mk_sz
        gl_psd.lt_exec(f"range rp = !1; set rp -w {cw_u};")
        p_psd.symbol_kind = 2
        p_psd.symbol_interior = 0
        p_psd.set_fill_area(above=c_psd_int, type=1, below=c_psd_int)
        p_psd.transparency = 60
        gl_psd.rescale()
        _ob._style_origin_layer_boxed(
            gl_psd,
            "Pore Diameter (nm)",
            "Differential Pore Volume",
            minimal_ticks=minimal_ticks,
            box_thickness=box_thickness,
            layer_rect_pct=rect,
            layer_rect_in=box_in,
            remove_legend=True,
            op=op,
            gp=gp_psd,
            layer_num_1based=1,
        )

        if export_dir is not None:
            figs = _ob.export_origin_publication_figures(op, gp_iso, export_dir, export_stem or title)
            if exported_figures_out is not None:
                exported_figures_out.update(figs)

        return _ob._safe_save_opju(op, out_p)


def build_particle_size_opju(
    ps_data: Dict[str, Any],
    out_opju: str | Path,
    title: str = "ParticleSize",
    x_limits: Optional[Tuple[float, float]] = None,
    minimal_ticks: bool = True,
    box_thickness: float = 3.0,
    export_dir: Optional[str | Path] = None,
    export_stem: Optional[str] = None,
    exported_figures_out: Optional[Dict[str, str]] = None,
) -> str:
    spec = _ob.get_active_spec()
    out_p = Path(out_opju).resolve()
    size_arr = np.asarray(ps_data["size_um"], dtype=float)
    pos_sizes = size_arr[size_arr > 0]
    if x_limits is not None and len(x_limits) == 2 and x_limits[0] > 0 and x_limits[1] > x_limits[0]:
        x_lo, x_hi = float(x_limits[0]), float(x_limits[1])
    elif len(pos_sizes) > 0:
        nz_mask = (np.asarray(ps_data["diff_vol_pct"], dtype=float) > 0.01) & (size_arr > 0)
        s_rel = size_arr[nz_mask] if np.any(nz_mask) else pos_sizes
        x_lo = max(1e-3, float(np.min(s_rel)) * 0.5)
        x_hi = float(np.max(s_rel)) * 2.0
    else:
        x_lo, x_hi = 0.1, 1000.0

    with _ob.origin_session() as op:
        f_id = _ob.get_font_id(op)
        bold_i = int(spec["bold_int"])
        cw_u = int(spec["curve_w_units"])
        bt = float(spec["box_lw_pt"]) if abs(float(box_thickness) - 3.0) < 0.05 else float(box_thickness)
        pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
        li, ti, wi, hi = (
            float(spec["box_rect_left_in"]),
            float(spec["box_rect_top_in"]),
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
        )
        rect = ot.rect_in_to_page_pct(li, ti, wi, hi, pw, ph)
        comp_tk_pt = ot.compensate_origin_layer_pt(float(spec["tick_label_pt"]), wi, hi, pw, ph)
        ax_t_pt = float(spec["axis_title_pt"])

        font_c1 = f"layer.x.label.font={f_id}; layer.y.label.font={f_id}; " if f_id > 0 else ""

        wb = op.new_book("w", lname=f"{title}_Book")
        wks = wb[0]
        wks.name = "Mastersizer"
        used_ps_sh: set[str] = {"Mastersizer"}
        wks.from_df(
            pd.DataFrame(
                {
                    "Size_um": ps_data["size_um"],
                    "Diff_Vol_Pct": ps_data["diff_vol_pct"],
                    "Cum_Vol_Pct": ps_data["cum_vol_pct"],
                }
            )
        )
        wks.set_label(0, "Particle Size", "L")
        wks.set_label(0, "um", "U")
        wks.set_label(1, "Volume Density", "L")
        wks.set_label(1, "%", "U")
        wks.set_label(2, "Cumulative Volume", "L")
        wks.set_label(2, "%", "U")

        gp = op.new_graph(lname=f"{title}_DualY_LogGraph")
        _ob.set_graph_page_inches(gp, pw, ph)
        c_left_hex = "#3E86DE"
        c_right_hex = "#A02333"
        c_left_int = ot.hex_to_origin_rgb_int(c_left_hex)
        c_right_int = ot.hex_to_origin_rgb_int(c_right_hex)
        ink_int = ot.hex_to_origin_rgb_int("#111111")

        gl1 = gp[0]
        c1 = _ob._hex_to_origin_color(op, c_left_hex)
        pb_left = ot.compute_pastel_fill_and_border(c_left_hex)
        c1_fill = _ob._hex_to_origin_color(op, pb_left["fill_hex"])
        p1 = gl1.add_plot(wks, coly=1, colx=0, type="l")
        p1.color = c1
        p1.set_fill_area(above=c1_fill, type=1, below=c1_fill)
        p1.transparency = 25
        gl1.lt_exec(f"range r1 = !1; set r1 -w {cw_u};")
        gl1.rescale()
        _ob.activate_layer(op, gp, 1)
        gl1.lt_exec(
            f"layer.unit=2; layer.left={li}; layer.top={ti}; layer.width={wi}; layer.height={hi}; "
            f"layer.x.grid.show=0; layer.y.grid.show=0; "
            f"layer.x.type=2; layer.x.showAxes=3; layer.y.showAxes=1; "
            f"layer.x.thickness={bt}; layer.x2.thickness={bt}; layer.y.thickness={bt}; "
            f"layer.x.color={ink_int}; layer.x2.color={ink_int}; layer.x.label.color={ink_int}; "
            f"layer.y.color={c_left_int}; layer.y.label.color={c_left_int}; "
            f"layer.x.ticks=5; layer.x.minorTicks=8; layer.x.label.numFormat=2; layer.x2.ticks=0; "
            f"layer.y.ticks=1; "
            f"{font_c1}"
            f"layer.x.label.pt={comp_tk_pt}; layer.y.label.pt={comp_tk_pt}; layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i}; "
            f"XB.show=0; YL.show=0; label -r Legend;"
        )
        gl1.set_xlim(x_lo, x_hi)
        gl1.set_ylim(0.0, float(np.max(ps_data["diff_vol_pct"])) * 1.38)
        _ob.style_origin_native_axis_title(
            gl1, "XB", "Particle Size (\\mu m)", fontsize=ax_t_pt, color_int=ink_int, op=op, gp=gp, layer_num_1based=1
        )
        _ob.style_origin_native_axis_title(
            gl1, "YL", "Volume Density (%)", fontsize=ax_t_pt, color_int=c_left_int, op=op, gp=gp, layer_num_1based=1
        )

        gl2 = gp.add_layer(2)
        _ob.activate_layer(op, gp, 2)
        p2 = gl2.add_plot(wks, coly=2, colx=0, type="l")
        p2.color = _ob._hex_to_origin_color(op, c_right_hex)
        gl2.lt_exec(f"range r2 = !1; set r2 -w {cw_u}; set r2 -d 1;")
        gl2.rescale()
        gl2.lt_exec(
            f"layer.unit=2; layer.left={li}; layer.top={ti}; layer.width={wi}; layer.height={hi}; "
            f"layer.x.grid.show=0; layer.y.grid.show=0; "
            f"layer.x.type=2; layer.x.link=1; layer.x.showAxes=0; layer.x.showLabels=0; "
            f"layer.y.showAxes=2; layer.y.showLabels=0; layer.y2.showAxes=2; layer.y2.showLabels=0; "
            f"layer.y.thickness={bt}; layer.y2.thickness={bt}; "
            f"layer.y.ticks=0; layer.y2.ticks=0; "
            f"layer.y.color={c_right_int}; layer.y2.color={c_right_int}; "
            f"XB.show=0; YL.show=0; YR.show=0; label -r Legend;"
        )
        gl2.set_xlim(x_lo, x_hi)
        _ob.apply_clamped_0_100_y_ticks(
            op,
            gp,
            gl2,
            2,
            wb,
            used_ps_sh,
            x_lo,
            x_hi,
            ylim_top=136.0,
            max_tick_val=100.0,
            step_val=20.0,
            side="right",
            color_hex=c_right_hex,
            tick_pt=float(spec["tick_label_pt"]),
        )
        gl2.lt_exec("label -r Legend;")

        _ob.style_origin_native_axis_title(
            gl2, "YR", "Cumulative Volume (%)", fontsize=ax_t_pt, color_int=c_right_int, op=op, gp=gp, layer_num_1based=2
        )

        _ob.configure_custom_legend(
            gl1,
            [("1.1", "Differential Vol.", c_left_hex, "bar"), ("2.1", "Cumulative Vol.", c_right_hex, "line_dashed")],
            fontsize=float(spec["legend_pt"]),
            horizontal=True,
            pos_mode="interior_top",
            layer_rect_pct=rect,
            op=op,
            gp=gp,
            layer_num_1based=1,
        )

        if export_dir is not None:
            figs = _ob.export_origin_publication_figures(op, gp, export_dir, export_stem or title)
            if exported_figures_out is not None:
                exported_figures_out.update(figs)

        return _ob._safe_save_opju(op, out_p)


def build_epr_opju(
    x: np.ndarray,
    epr_metrics: Dict[str, Any],
    out_opju: str | Path,
    x_label: str = "g-factor",
    title: str = "EPR",
    minimal_ticks: bool = True,
    box_thickness: float = 3.0,
    export_dir: Optional[str | Path] = None,
    export_stem: Optional[str] = None,
    exported_figures_out: Optional[Dict[str, str]] = None,
) -> str:
    spec = _ob.get_active_spec()
    out_p = Path(out_opju).resolve()
    with _ob.origin_session() as op:
        wb = op.new_book("w", lname=f"{title}_Book")
        wks = wb[0]
        wks.name = "EPRDeriv"
        y_corr = np.asarray(epr_metrics["y_corrected"], dtype=float)
        x_arr = np.asarray(x, dtype=float)
        g0 = float(epr_metrics["center_zero_crossing"])
        ymax_abs = max(abs(float(np.min(y_corr))), abs(float(np.max(y_corr))))
        ylo = -1.48 * ymax_abs
        yhi = +1.48 * ymax_abs
        xmin_v = float(np.min(x_arr))
        xmax_v = float(np.max(x_arr))

        wks.cols = 6
        wks.from_df(pd.DataFrame({"X": x_arr, "dI_dB": y_corr}))
        wks.from_list(2, [xmin_v, xmax_v], lname="Zero_X", axis="X")
        wks.from_list(3, [0.0, 0.0], lname="Zero_Y", axis="Y")
        wks.from_list(4, [g0, g0], lname="g0_X", axis="X")
        wks.from_list(5, [ylo, yhi], lname="g0_Y", axis="Y")

        pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
        box_in = (
            float(spec["box_rect_left_in"]),
            float(spec["box_rect_top_in"]),
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
        )
        rect = ot.rect_in_to_page_pct(*box_in, pw, ph)
        cw_u = int(spec["curve_w_units"])
        sub_w = int(spec["sub_w_units"])

        gp = op.new_graph(lname=f"{title}_Graph")
        _ob.set_graph_page_inches(gp, pw, ph)
        gl = gp[0]

        p_zero = gl.add_plot(wks, coly=3, colx=2, type="l")
        p_zero.color = _ob._hex_to_origin_color(op, "#8C96A6")
        zero_idx_1 = len(gl.plot_list())
        gl.lt_exec(f"range rzero = !{zero_idx_1}; set rzero -d 2; set rzero -w {max(550, sub_w - 100)};")

        p_g0 = gl.add_plot(wks, coly=5, colx=4, type="l")
        p_g0.color = _ob._hex_to_origin_color(op, "#A02333")
        g0_idx_1 = len(gl.plot_list())
        gl.lt_exec(f"range rg0 = !{g0_idx_1}; set rg0 -d 1; set rg0 -w {sub_w};")

        p = gl.add_plot(wks, coly=1, colx=0, type="l")
        p.color = _ob._hex_to_origin_color(op, "#3E86DE")
        sp_idx_1 = len(gl.plot_list())
        gl.lt_exec(f"range r1 = !{sp_idx_1}; set r1 -w {cw_u};")

        gl.rescale()
        gl.set_ylim(ylo, yhi)
        if "g" in x_label.lower():
            gl.set_xlim(float(np.max(x_arr)), float(np.min(x_arr)))
        _ob._style_origin_layer_boxed(
            gl,
            x_label.replace("$", ""),
            "dI / dB (a.u.)",
            hide_y_labels=True,
            minimal_ticks=minimal_ticks,
            box_thickness=box_thickness,
            layer_rect_pct=rect,
            layer_rect_in=box_in,
            remove_legend=True,
            op=op,
            gp=gp,
            layer_num_1based=1,
        )
        callout_fs = float(spec["callout_pt"])
        _ob.add_page_text_label(
            op,
            gp,
            gl,
            1,
            "G0Lbl",
            f"\\i(g) = {g0:.4f}",
            rect[0] + 2.8,
            rect[1] + 4.8,
            fontsize=callout_fs,
            color_int=ot.hex_to_origin_rgb_int("#A02333"),
            pos_scatter=2,
        )
        ptp_width = epr_metrics.get("peak_to_peak_width")
        if ptp_width is not None:
            is_g_axis = "g" in x_label.lower()
            ptp_str = (
                f"\\g(D)\\i(g)\\-(pp) = {float(ptp_width):.4f}"
                if is_g_axis
                else f"\\g(D)\\i(H)\\-(pp) = {float(ptp_width):.2f} G"
            )
            _ob.add_page_text_label(
                op,
                gp,
                gl,
                1,
                "PtPLbl",
                ptp_str,
                rect[0] + 2.8,
                rect[1] + 10.8,
                fontsize=callout_fs,
                color_int=ot.hex_to_origin_rgb_int("#D84B5C"),
                pos_scatter=2,
            )

        if export_dir is not None:
            figs = _ob.export_origin_publication_figures(op, gp, export_dir, export_stem or title)
            if exported_figures_out is not None:
                exported_figures_out.update(figs)

        return _ob._safe_save_opju(op, out_p)


def build_conductivity_opju(
    cond_data: Dict[str, Any],
    out_opju: str | Path,
    title: str = "Conductivity",
    log_conductivity: bool = True,
    minimal_ticks: bool = True,
    box_thickness: float = 3.0,
    export_dir: Optional[str | Path] = None,
    export_stem: Optional[str] = None,
    exported_figures_out: Optional[Dict[str, str]] = None,
) -> str:
    spec = _ob.get_active_spec()
    out_p = Path(out_opju).resolve()
    has_density = int(np.isfinite(cond_data["density_g_cm3"]).sum()) >= 3
    use_log_y = bool(log_conductivity) and bool(np.all(np.asarray(cond_data["conductivity"], dtype=float) > 0))

    with _ob.origin_session() as op:
        f_id = _ob.get_font_id(op)
        bold_i = int(spec["bold_int"])
        cw_u = int(spec["curve_w_units"])
        mk_sz = float(spec["marker_size_pt"])
        bt = float(spec["box_lw_pt"]) if abs(float(box_thickness) - 3.0) < 0.05 else float(box_thickness)
        pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
        li, ti, wi, hi = (
            float(spec["box_rect_left_in"]),
            float(spec["box_rect_top_in"]),
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
        )
        rect = ot.rect_in_to_page_pct(li, ti, wi, hi, pw, ph)
        comp_tk_pt = ot.compensate_origin_layer_pt(float(spec["tick_label_pt"]), wi, hi, pw, ph)
        ax_t_pt = float(spec["axis_title_pt"])

        font_c1 = f"layer.x.label.font={f_id}; layer.y.label.font={f_id}; " if f_id > 0 else ""
        font_c2 = f"layer.y.label.font={f_id}; layer.y2.label.font={f_id}; " if f_id > 0 else ""

        wb = op.new_book("w", lname=f"{title}_Book")
        wks = wb[0]
        wks.name = "PressureCond"
        wks.from_df(
            pd.DataFrame(
                {
                    "Pressure_MPa": cond_data["pressure_MPa"],
                    "Conductivity": cond_data["conductivity"],
                    "CompactDensity_g_cm3": cond_data["density_g_cm3"],
                    "Resistivity_GOhm_cm": cond_data["resistivity"],
                }
            )
        )
        gp = op.new_graph(lname=f"{title}_DualY_Graph")
        _ob.set_graph_page_inches(gp, pw, ph)
        c_left_int = ot.hex_to_origin_rgb_int("#3E86DE")
        c_right_int = ot.hex_to_origin_rgb_int("#A02333")
        ink_int = ot.hex_to_origin_rgb_int("#111111")

        p_arr = np.asarray(cond_data["pressure_MPa"], dtype=float)
        c_arr = np.asarray(cond_data["conductivity"], dtype=float)
        p_min_v, p_max_v = float(np.nanmin(p_arr)), float(np.nanmax(p_arr))
        p_pad = max(1.2, 0.06 * (p_max_v - p_min_v))
        x_lo_p = max(0.0, p_min_v - p_pad) if p_min_v > 1.5 else -0.8
        x_hi_p = p_max_v + p_pad
        x_inc_p = 5 if (x_hi_p - x_lo_p) >= 20.0 else 2

        gl1 = gp[0]
        p1 = gl1.add_plot(wks, coly=1, colx=0, type="y")
        p1.color = _ob._hex_to_origin_color(op, "#3E86DE")
        p1.symbol_size = mk_sz
        gl1.lt_exec(f"range r1 = !1; set r1 -w {cw_u};")
        p1.symbol_kind = 2
        p1.symbol_interior = 0

        if has_density:
            _ob.activate_layer(op, gp, 1)
            y_ticks_1 = 5 if use_log_y else 1
            y_type = 2 if use_log_y else 1
            log_clause_1 = "layer.y.minorTicks=8; layer.y.label.numFormat=2; " if use_log_y else ""
            gl1.lt_exec(
                f"layer.unit=2; layer.left={li}; layer.top={ti}; layer.width={wi}; layer.height={hi}; "
                f"layer.x.grid.show=0; layer.y.grid.show=0; "
                f"layer.y.type={y_type}; layer.x.showAxes=3; layer.y.showAxes=1; "
                f"layer.x.thickness={bt}; layer.x2.thickness={bt}; layer.y.thickness={bt}; "
                f"layer.x.color={ink_int}; layer.x2.color={ink_int}; layer.x.label.color={ink_int}; "
                f"layer.y.color={c_left_int}; layer.y.label.color={c_left_int}; "
                f"layer.x.ticks=1; layer.x2.ticks=0; "
                f"layer.y.ticks={y_ticks_1}; {log_clause_1}"
                f"{font_c1}"
                f"layer.x.label.pt={comp_tk_pt}; layer.y.label.pt={comp_tk_pt}; layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i}; "
                f"XB.show=0; YL.show=0; label -r Legend;"
            )
            gl1.set_xlim(x_lo_p, x_hi_p)
            gl1.lt_exec(f"layer.x.inc={x_inc_p};")
            if use_log_y:
                pos_c = c_arr[c_arr > 0]
                y0_c = 10.0 ** math.floor(math.log10(float(np.min(pos_c)) * 0.55))
                y1_c = 10.0 ** math.ceil(math.log10(float(np.max(pos_c)) * 2.5))
                n_dec_c = round(math.log10(max(y1_c / max(y0_c, 1e-30), 10.0)))
                inc_dec = 2 if n_dec_c >= 7 else 1
                gl1.set_ylim(y0_c, y1_c)
                gl1.lt_exec(f"layer.y.from={y0_c}; layer.y.to={y1_c}; layer.y.inc={inc_dec};")
            else:
                gl1.set_ylim(0.0, float(np.nanmax(c_arr)) * 1.24)

            _ob.style_origin_native_axis_title(
                gl1, "XB", "Compaction Pressure (MPa)", fontsize=ax_t_pt, color_int=ink_int, op=op, gp=gp, layer_num_1based=1
            )
            _ob.style_origin_native_axis_title(
                gl1,
                "YL",
                cond_data["conductivity_label"].replace("$", ""),
                fontsize=ax_t_pt,
                color_int=c_left_int,
                op=op,
                gp=gp,
                layer_num_1based=1,
            )

            gl2 = gp.add_layer(2)
            _ob.activate_layer(op, gp, 2)
            p2 = gl2.add_plot(wks, coly=2, colx=0, type="y")
            p2.color = _ob._hex_to_origin_color(op, "#A02333")
            p2.symbol_size = mk_sz
            gl2.lt_exec(f"range r2 = !1; set r2 -w {cw_u}; set r2 -d 1;")
            p2.symbol_kind = 2
            p2.symbol_interior = 1
            d_arr = np.asarray(cond_data["density_g_cm3"], dtype=float)
            d_fin = d_arr[np.isfinite(d_arr)]
            d_min_v, d_max_v = float(np.min(d_fin)), float(np.max(d_fin))
            d_span = max(d_max_v - d_min_v, 0.1)
            gl2.lt_exec(
                f"layer.unit=2; layer.left={li}; layer.top={ti}; layer.width={wi}; layer.height={hi}; "
                f"layer.x.grid.show=0; layer.y.grid.show=0; "
                f"layer.x.link=1; layer.x.showAxes=0; layer.x.showLabels=0; "
                f"layer.y.showAxes=2; layer.y.showLabels=2; layer.y2.showAxes=2; "
                f"layer.y.thickness={bt}; layer.y2.thickness={bt}; "
                f"layer.y.ticks=1; layer.y2.ticks=1; "
                f"layer.y.color={c_right_int}; layer.y2.color={c_right_int}; "
                f"layer.y.label.color={c_right_int}; layer.y2.label.color={c_right_int}; "
                f"{font_c2}"
                f"layer.y.label.pt={comp_tk_pt}; layer.y2.label.pt={comp_tk_pt}; layer.y.label.bold={bold_i}; layer.y2.label.bold={bold_i}; "
                f"XB.show=0; YL.show=0; YR.show=0; label -r Legend;"
            )
            gl2.set_xlim(x_lo_p, x_hi_p)
            gl2.set_ylim(max(0.0, d_min_v - 0.16 * d_span), d_max_v + 0.16 * d_span)
            _ob.style_origin_native_axis_title(
                gl2, "YR", "Compact Density (g cm^-3)", fontsize=ax_t_pt, color_int=c_right_int, op=op, gp=gp, layer_num_1based=2
            )

            _ob.configure_custom_legend(
                gl1,
                [("1.1", "Conductivity", "#3E86DE", "line_sphere"), ("2.1", "Compact Density", "#A02333", "open_circle")],
                fontsize=float(spec["legend_pt"]),
                pos_mode="corner_lower_right",
                layer_rect_pct=rect,
                op=op,
                gp=gp,
                layer_num_1based=1,
            )
        else:
            _ob._style_origin_layer_boxed(
                gl1,
                "Compaction Pressure (MPa)",
                cond_data["conductivity_label"].replace("$", ""),
                log_y=use_log_y,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                layer_rect_pct=rect,
                layer_rect_in=(li, ti, wi, hi),
                remove_legend=True,
                op=op,
                gp=gp,
                layer_num_1based=1,
            )

        if export_dir is not None:
            figs = _ob.export_origin_publication_figures(op, gp, export_dir, export_stem or title)
            if exported_figures_out is not None:
                exported_figures_out.update(figs)

        return _ob._safe_save_opju(op, out_p)


def build_xy_trend_opju(
    series_list: List[Dict[str, Any]],
    out_opju: str | Path,
    x_label: str,
    y_label: str,
    log_x: bool = False,
    log_y: bool = False,
    invert_x: bool = False,
    show_markers: Optional[bool] = None,
    title: str = "XY_Trend",
    minimal_ticks: bool = True,
    box_thickness: float = 3.0,
    export_dir: Optional[str | Path] = None,
    export_stem: Optional[str] = None,
    exported_figures_out: Optional[Dict[str, str]] = None,
) -> str:
    spec = _ob.get_active_spec()
    out_p = Path(out_opju).resolve()
    with _ob.origin_session() as op:
        pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
        box_in = (
            float(spec["box_rect_left_in"]),
            float(spec["box_rect_top_in"]),
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
        )
        rect = ot.rect_in_to_page_pct(*box_in, pw, ph)
        cw_u = int(spec["curve_w_units"])
        mk_sz = float(spec["marker_size_pt"])

        wb = op.new_book("w", lname=f"{title}_Book")
        wks = wb[0]
        wks.name = "XYXYSeries"
        wks.cols = len(series_list) * 2
        gp = op.new_graph(lname=f"{title}_Graph")
        _ob.set_graph_page_inches(gp, pw, ph)
        gl = gp[0]

        n_s = len(series_list)
        pal = ot.resolve_series_colors(n_s, scheme="sequential_blue_red" if n_s > 6 else "paired_semantic")
        xmin_all, xmax_all, ymin_all, ymax_all = [], [], [], []
        pos_y_all, pos_x_all = [], []
        leg_entries: List[Tuple[Any, ...]] = []
        series_for_corner: List[Dict[str, Any]] = []
        col_i = 0

        for idx, item in enumerate(series_list):
            nm = ot.clean_semantic_sample_name(str(item["name"]), True)
            xv = np.asarray(item["x"], dtype=float)
            yv = np.asarray(item["y"], dtype=float)
            wks.from_list(col_i, xv.tolist(), lname=f"{nm}_X", axis="X")
            wks.from_list(col_i + 1, yv.tolist(), lname=nm, axis="Y")
            if "plot_type" in item:
                plot_type = item["plot_type"]
            elif show_markers is not None:
                plot_type = "y" if (show_markers and len(xv) <= 120) else "l"
            else:
                plot_type = "y" if len(xv) <= 80 else "l"

            p_obj = gl.add_plot(wks, coly=col_i + 1, colx=col_i, type=plot_type)
            c_hex = ot.normalize_hex(item.get("color") or pal[idx % len(pal)])
            p_obj.color = _ob._hex_to_origin_color(op, c_hex)
            p_idx_1 = len(gl.plot_list())
            if plot_type == "y":
                p_obj.symbol_size = mk_sz
                gl.lt_exec(f"range rr = !{p_idx_1}; set rr -w {cw_u};")
                p_obj.symbol_kind = 2
                p_obj.symbol_interior = 0
                sw_k = "line_sphere"
            else:
                gl.lt_exec(f"range rr = !{p_idx_1}; set rr -w {cw_u};")
                sw_k = "line"
            leg_entries.append((p_idx_1, nm, c_hex, sw_k))
            xmin_all.append(float(np.min(xv)))
            xmax_all.append(float(np.max(xv)))
            ymin_all.append(float(np.min(yv)))
            ymax_all.append(float(np.max(yv)))
            pos_y_all.extend(yv[yv > 0].tolist())
            pos_x_all.extend(xv[xv > 0].tolist())
            series_for_corner.append({"x": xv, "y": yv})
            col_i += 2

        clean_xl = x_label.replace("$", "")
        _ob._style_origin_layer_boxed(
            gl,
            clean_xl,
            y_label.replace("$", ""),
            log_x=log_x,
            log_y=log_y,
            minimal_ticks=minimal_ticks,
            box_thickness=box_thickness,
            tick_label_pt=float(spec["tick_label_pt"]),
            axis_title_pt=float(spec["axis_title_pt"]),
            layer_rect_pct=rect,
            layer_rect_in=box_in,
            remove_legend=True,
            op=op,
            gp=gp,
            layer_num_1based=1,
        )

        _ob.activate_layer(op, gp, 1)
        x0_raw, x1_raw = min(xmin_all), max(xmax_all)
        x_sp = max(x1_raw - x0_raw, 1e-6)
        if log_x and pos_x_all:
            xl_lo = 10.0 ** math.floor(math.log10(min(pos_x_all) * 0.7))
            xl_hi = 10.0 ** math.ceil(math.log10(max(pos_x_all) * 1.5))
        elif not invert_x and x0_raw >= 0.0 and x0_raw <= 0.08 * x_sp:
            xl_lo, xl_hi = 0.0, x1_raw + 0.06 * x_sp
        else:
            xl_lo, xl_hi = x0_raw - 0.05 * x_sp, x1_raw + 0.05 * x_sp

        if invert_x:
            gl.set_xlim(xl_hi, xl_lo)
        else:
            gl.set_xlim(xl_lo, xl_hi)

        y0_raw, y1_raw = min(ymin_all), max(ymax_all)
        y_sp = max(y1_raw - y0_raw, 1e-6)
        if log_y and pos_y_all:
            yl_lo = 10.0 ** math.floor(math.log10(min(pos_y_all) * 0.65))
            yl_hi = 10.0 ** math.ceil(math.log10(max(pos_y_all) * 2.5))
            n_dec = round(math.log10(max(yl_hi / max(yl_lo, 1e-30), 10.0)))
            inc_y = 2 if n_dec >= 7 else 1
            gl.set_ylim(yl_lo, yl_hi)
            gl.lt_exec(f"layer.y.from={yl_lo}; layer.y.to={yl_hi}; layer.y.inc={inc_y};")
        else:
            yl_lo = y0_raw - 0.06 * y_sp
            yl_hi = y1_raw + (0.46 if n_s >= 5 else 0.26) * y_sp
            gl.set_ylim(yl_lo, yl_hi)
            if 1.1 <= (yl_hi - yl_lo) <= 4.8:
                gl.lt_exec("layer.y.inc=0.5;")

        if leg_entries:
            if n_s >= 5:
                _ob.configure_custom_legend(
                    gl,
                    leg_entries,
                    fontsize=min(20.0, float(spec["legend_pt"])),
                    horizontal=True,
                    pos_mode="interior_top",
                    layer_rect_pct=rect,
                    op=op,
                    gp=gp,
                    layer_num_1based=1,
                )
            else:
                corner_xy_s = [
                    {"x": s["x"], "y": np.log10(np.maximum(s["y"], 1e-30)) if log_y else s["y"]}
                    for s in series_for_corner
                ]
                c_ylim = (math.log10(yl_lo), math.log10(yl_hi)) if log_y else (yl_lo, yl_hi)
                c_xlim = (xl_hi, xl_lo) if invert_x else (xl_lo, xl_hi)
                best_c = _ob.pick_cleanest_box_corner(corner_xy_s, xlim=c_xlim, ylim=c_ylim, box_w_frac=0.38, box_h_frac=0.32)
                _ob.configure_custom_legend(
                    gl,
                    leg_entries,
                    fontsize=float(spec["legend_pt"]),
                    pos_mode=best_c,
                    layer_rect_pct=rect,
                    op=op,
                    gp=gp,
                    layer_num_1based=1,
                )

        if export_dir is not None:
            figs = _ob.export_origin_publication_figures(op, gp, export_dir, export_stem or title)
            if exported_figures_out is not None:
                exported_figures_out.update(figs)

        return _ob._safe_save_opju(op, out_p)


def build_raw_preview_opju(
    regions_raw: Dict[str, Dict[str, Any]],
    out_opju: str | Path,
    sample_name: str = "Sample",
    minimal_ticks: bool = True,
    box_thickness: float = 3.0,
    export_dir: Optional[str | Path] = None,
    exported_figures_out: Optional[Dict[str, Dict[str, str]]] = None,
) -> str:
    spec = _ob.get_active_spec()
    out_p = Path(out_opju).resolve()
    with _ob.origin_session() as op:
        pw, ph = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
        box_in = (
            float(spec["box_rect_left_in"]),
            float(spec["box_rect_top_in"]),
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
        )
        rect = ot.rect_in_to_page_pct(*box_in, pw, ph)
        cw_u = int(spec["curve_w_units"])

        wb = op.new_book("w", lname=f"{sample_name}_RawBook")
        used_sh: set[str] = set()
        pages: List[Tuple[str, Any]] = []

        for idx, (reg, d) in enumerate(regions_raw.items()):
            sh_short = _ob.unique_origin_short_name(reg, used_sh, default=f"Reg{idx+1}")
            wks = wb[0] if idx == 0 else wb.add_sheet(sh_short)
            if idx == 0:
                wks.name = sh_short
            xv = np.asarray(d["x"], dtype=float)
            yv = np.asarray(d["y"], dtype=float)
            wks.from_df(pd.DataFrame({"X": xv, "Intensity": yv}))

            gp = op.new_graph(lname=f"{sample_name}_{reg}_RawPreview")
            _ob.set_graph_page_inches(gp, pw, ph)
            gl = gp[0]
            p = gl.add_plot(wks, coly=1, colx=0, type="l")
            p.color = _ob._hex_to_origin_color(op, "#3E86DE")
            gl.lt_exec(f"range r1 = !1; set r1 -w {cw_u};")
            gl.rescale()
            if d.get("invert_x", False):
                gl.set_xlim(float(np.max(xv)), float(np.min(xv)))
            else:
                gl.set_xlim(float(np.min(xv)), float(np.max(xv)))

            _ob._style_origin_layer_boxed(
                gl,
                str(d.get("x_label", "X")).replace("$", ""),
                str(d.get("y_label", "Intensity (a.u.)")).replace("$", ""),
                hide_y_labels=True,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                layer_rect_pct=rect,
                layer_rect_in=box_in,
                remove_legend=True,
                op=op,
                gp=gp,
                layer_num_1based=1,
            )
            snr_v = d.get("snr")
            pk_x = d.get("peak_x")
            note_txt = f"{sample_name} {reg}" + (
                f"  (Peak: {pk_x:.2f}, SNR: {snr_v:.1f})" if (pk_x is not None and snr_v is not None) else ""
            )
            _ob.add_page_text_label(op, gp, gl, 1, "RawHdr", note_txt, rect[0] + 2.8, rect[1] + 5.5, fontsize=float(spec["callout_pt"]), pos_scatter=2, format_math=False)
            pages.append((reg, gp))

        if export_dir is not None:
            for reg, gp in pages:
                figs = _ob.export_origin_publication_figures(op, gp, export_dir, f"{sample_name}_{reg}_RawPreview")
                if exported_figures_out is not None:
                    exported_figures_out[reg] = figs

        return _ob._safe_save_opju(op, out_p)


def build_composite_opju(
    panels_rendered: List[Dict[str, Any]],
    out_opju: str | Path,
    title: str = "Paper_Composite",
    ncols: int = 2,
    minimal_ticks: bool = True,
    box_thickness: float = 3.0,
    export_dir: Optional[str | Path] = None,
    export_stem: Optional[str] = None,
    exported_figures_out: Optional[Dict[str, str]] = None,
) -> str:
    spec = _ob.get_active_spec()
    out_p = Path(out_opju).resolve()
    n_panels = max(1, len(panels_rendered))
    nc = max(1, min(int(ncols), n_panels))
    nr = int(math.ceil(n_panels / nc))

    with _ob.origin_session() as op:
        root_path = op.pe.cd()
        panel_sheets: List[Tuple[str, Dict[str, Any], Any]] = []
        f_id_c = _ob.get_font_id(op)
        bold_i = int(spec["bold_int"])
        cw_u = int(spec["curve_w_units"])
        cell_cw_u = int(round(cw_u * 0.85))
        cell_bt = round(max(1.2, float(spec["box_lw_pt"]) * 0.82), 2)
        pw_s, ph_s = float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])
        box_s = (
            float(spec["box_rect_left_in"]),
            float(spec["box_rect_top_in"]),
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
        )
        rect_s = ot.rect_in_to_page_pct(*box_s, pw_s, ph_s)

        for idx, p in enumerate(panels_rendered):
            op.pe.cd(root_path)
            letter = chr(ord("a") + idx)
            pid = "".join(ch if ch.isalnum() else "_" for ch in p.get("panel_id", p["panel_type"]))[:18]
            sub = op.pe.mkdir(f"Panel_{letter}_{pid}", True)
            op.pe.cd(sub)

            ptype = p["panel_type"]
            if ptype == "deconvolve":
                _populate_deconv_book_and_graph(
                    op, f"Panel_{letter}", pid, p["fit_result"], minimal_ticks=minimal_ticks, box_thickness=box_thickness
                )
                wks_sub = op.find_sheet("w")
                panel_sheets.append((letter, p, wks_sub))

            elif ptype == "waterfall":
                proc = p["processed_curves"]
                wb = op.new_book("w", lname=f"Panel_{letter}_{pid}_Data")
                wks = wb[0]
                wks.name = _ob.sanitize_origin_short_name(f"WF{letter}", "WF")
                wks.cols = len(proc) * 2
                gp = op.new_graph(lname=f"Panel_{letter}_{pid}_Graph")
                _ob.set_graph_page_inches(gp, pw_s, ph_s)
                gl = gp[0]
                xmin_all, xmax_all = [], []
                leg_w: List[Tuple[Any, ...]] = []
                c_i = 0
                for item in proc:
                    nm = ot.clean_semantic_sample_name(str(item["name"]), True)
                    c_hex = ot.normalize_hex(item.get("color", "#3E86DE"))
                    wks.from_list(c_i, np.asarray(item["x"], dtype=float).tolist(), lname=f"{nm}_X", axis="X")
                    wks.from_list(c_i + 1, np.asarray(item["y_offset"], dtype=float).tolist(), lname=nm, axis="Y")
                    po = gl.add_plot(wks, coly=c_i + 1, colx=c_i, type="l")
                    po.color = _ob._hex_to_origin_color(op, c_hex)
                    pi1 = len(gl.plot_list())
                    gl.lt_exec(f"range rr = !{pi1}; set rr -w {cw_u};")
                    leg_w.append((pi1, nm, c_hex, "line"))
                    xmin_all.append(float(np.min(item["x"])))
                    xmax_all.append(float(np.max(item["x"])))
                    c_i += 2
                gl.rescale()
                if p.get("invert_x") and xmin_all:
                    gl.set_xlim(max(xmax_all), min(xmin_all))
                _ob._style_origin_layer_boxed(
                    gl,
                    p.get("x_label", "X").replace("$", ""),
                    p.get("y_label", "Intensity (a.u.)"),
                    hide_y_labels=True,
                    minimal_ticks=minimal_ticks,
                    box_thickness=box_thickness,
                    layer_rect_pct=rect_s,
                    layer_rect_in=box_s,
                    remove_legend=True,
                    op=op,
                    gp=gp,
                    layer_num_1based=1,
                )
                _ob.configure_custom_legend(
                    gl, list(reversed(leg_w)), fontsize=float(spec["legend_pt"]), pos_mode="corner_upper_left", layer_rect_pct=rect_s, op=op, gp=gp, layer_num_1based=1
                )
                panel_sheets.append((letter, p, wks))

            elif ptype == "nyquist":
                wb = op.new_book("w", lname=f"Panel_{letter}_EIS_Book")
                gp = op.new_graph(lname=f"Panel_{letter}_EIS_Graph")
                _ob.set_graph_page_inches(gp, pw_s, ph_s)
                gl = gp[0]
                max_zr_s = 0.0
                max_nzi_s = 0.0
                hf_zr_s = 0.0
                hf_nzi_s = 0.0
                used_sheets: set[str] = set()
                eis_wks_list = []
                leg_e: List[Tuple[Any, ...]] = []
                for s_i, item in enumerate(p["eis_series"]):
                    nm = ot.clean_semantic_sample_name(str(item["name"]), True)
                    c_hex = ot.normalize_hex(item.get("color", "#3E86DE"))
                    sh_short = _ob.unique_origin_short_name(nm, used_sheets, default=f"EIS{s_i + 1}", max_len=20)
                    wks = wb[0] if s_i == 0 else wb.add_sheet(sh_short)
                    if s_i == 0:
                        wks.name = sh_short
                    wks.from_df(pd.DataFrame({"Freq": item["freq_Hz"], "Z_real": item["z_real"], "Neg_Z_imag": item["neg_z_imag"]}))
                    wks.cols_axis("NXY")
                    pe = gl.add_plot(wks, coly=2, colx=1, type="y")
                    pe.color = _ob._hex_to_origin_color(op, c_hex)
                    pe.symbol_size = float(spec["marker_size_pt"])
                    pi1 = len(gl.plot_list())
                    gl.lt_exec(f"range rr = !{pi1}; set rr -w {cw_u};")
                    pe.symbol_kind = 2
                    pe.symbol_interior = 0
                    leg_e.append((pi1, nm, c_hex, "line_sphere"))
                    eis_wks_list.append((wks, item))
                    zr_arr = np.asarray(item["z_real"], dtype=float)
                    nzi_arr = np.asarray(item["neg_z_imag"], dtype=float)
                    max_zr_s = max(max_zr_s, float(np.max(zr_arr)))
                    max_nzi_s = max(max_nzi_s, float(np.max(nzi_arr)))
                    n_hf_s = max(6, len(zr_arr) // 3)
                    hf_zr_s = max(hf_zr_s, float(np.max(zr_arr[:n_hf_s])))
                    hf_nzi_s = max(hf_nzi_s, float(np.max(nzi_arr[:n_hf_s])))

                x_lim_s, y_lim_s, step_s = _ob._compute_nyquist_4_3_bounds(max_zr_s, max_nzi_s)
                gl.set_xlim(0.0, x_lim_s[1])
                gl.set_ylim(0.0, y_lim_s[1])
                _ob._style_origin_layer_boxed(
                    gl,
                    "\\i(Z') (\\g(W))",
                    "-\\i(Z'') (\\g(W))",
                    minimal_ticks=minimal_ticks,
                    box_thickness=box_thickness,
                    layer_rect_pct=rect_s,
                    layer_rect_in=box_s,
                    remove_legend=True,
                    op=op,
                    gp=gp,
                    layer_num_1based=1,
                )
                gl.lt_exec(
                    f"layer.x.from=0; layer.x.to={x_lim_s[1]}; layer.x.inc={step_s}; "
                    f"layer.y.from=0; layer.y.to={y_lim_s[1]}; layer.y.inc={step_s};"
                )

                if p.get("add_hf_inset", False) and 0.0 < max(hf_zr_s, hf_nzi_s) < 0.45 * x_lim_s[1]:
                    in_u_s = max((hf_zr_s * 1.16) / 4.0, (hf_nzi_s * 1.16) / 3.0)
                    in_u_s = math.ceil(in_u_s / 5.0) * 5.0 if in_u_s >= 15.0 else max(round(in_u_s, 2), 0.5)
                    in_xl_s, in_yl_s = 4.0 * in_u_s, 3.0 * in_u_s
                    gl_in_s = gp.add_layer(6)
                    _ob.activate_layer(op, gp, 2)
                    gl_in_s.lt_exec("layer.fsize=1;")
                    white_s_int = ot.hex_to_origin_rgb_int("#FFFFFF")
                    white_s_oc = _ob._hex_to_origin_color(op, "#FFFFFF")
                    ink_s_int = ot.hex_to_origin_rgb_int("#111111")
                    font_in_s = f"layer.x.label.font={f_id_c}; layer.y.label.font={f_id_c}; " if f_id_c > 0 else ""
                    wks_s_bg = wb.add_sheet(_ob.unique_origin_short_name("EISInBG", used_sheets, default="IBG"))
                    wks_s_bg.cols = 3
                    wks_s_bg.from_list(0, [0.0, in_xl_s], axis="X")
                    wks_s_bg.from_list(1, [in_yl_s, in_yl_s], axis="Y")
                    wks_s_bg.from_list(2, [0.0, 0.0], axis="Y")
                    ps_bu = gl_in_s.add_plot(wks_s_bg, coly=1, colx=0, type="l")
                    ps_bl = gl_in_s.add_plot(wks_s_bg, coly=2, colx=0, type="l")
                    ps_bu.color = white_s_oc
                    ps_bl.color = white_s_oc
                    ps_bu.set_fill_area(above=white_s_oc, type=9, below=white_s_oc)
                    ps_bu.transparency = 0
                    ps_bl.transparency = 100
                    gl_in_s.lt_exec("range rbu = !1; set rbu -w 0; range rbl = !2; set rbl -w 0;")
                    ins_s_w_in, ins_s_h_in = 0.42 * box_s[2], 0.42 * box_s[3]
                    ins_s_scale = ot.compute_origin_layer_scale(ins_s_w_in, ins_s_h_in, pw_s, ph_s)
                    for wks_e_s, item_s in eis_wks_list:
                        chx_s = ot.normalize_hex(item_s.get("color", "#3E86DE"))
                        pis = gl_in_s.add_plot(wks_e_s, coly=2, colx=1, type="y")
                        pis.color = _ob._hex_to_origin_color(op, chx_s)
                        pis.symbol_size = round(4.8 / ins_s_scale, 1)
                        isi = len(gl_in_s.plot_list())
                        gl_in_s.lt_exec(f"range rin = !{isi}; set rin -w {int(round((cw_u * 0.72) / ins_s_scale))};")
                        pis.symbol_kind = 2
                        pis.symbol_interior = 0
                    gl_in_s.set_xlim(0.0, in_xl_s)
                    gl_in_s.set_ylim(0.0, in_yl_s)
                    ins_s_bt = float(spec["inset_box_lw_pt"])
                    ins_s_pt = ot.compensate_origin_layer_pt(float(spec["inset_tick_pt"]), ins_s_w_in, ins_s_h_in, pw_s, ph_s)
                    inc_sx = _ob.compute_nice_linear_step(0.0, in_xl_s, max_ticks=4) or in_u_s
                    inc_sy = _ob.compute_nice_linear_step(0.0, in_yl_s, max_ticks=4) or in_u_s
                    gl_in_s.lt_exec(
                        f"layer.fsize=1; layer.unit=7; layer.left=51; layer.top=44; layer.width=42; layer.height=42; "
                        f"layer.color={white_s_int}; layer.x.grid.show=0; layer.y.grid.show=0; "
                        f"layer.x.showAxes=3; layer.y.showAxes=3; "
                        f"layer.x.thickness={ins_s_bt}; layer.y.thickness={ins_s_bt}; layer.x2.thickness={ins_s_bt}; layer.y2.thickness={ins_s_bt}; "
                        f"layer.x.color={ink_s_int}; layer.y.color={ink_s_int}; layer.x2.color={ink_s_int}; layer.y2.color={ink_s_int}; "
                        f"layer.x.label.color={ink_s_int}; layer.y.label.color={ink_s_int}; "
                        f"layer.x.ticks=1; layer.y.ticks=1; layer.x2.ticks=0; layer.y2.ticks=0; "
                        f"layer.x.from=0; layer.x.to={in_xl_s}; layer.x.inc={inc_sx}; "
                        f"layer.y.from=0; layer.y.to={in_yl_s}; layer.y.inc={inc_sy}; "
                        f"layer.x.maxTicks=4; layer.y.maxTicks=4; {font_in_s}"
                        f"layer.x.label.pt={ins_s_pt}; layer.y.label.pt={ins_s_pt}; layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i}; "
                        f"XB.show=0; YL.show=0; label -r Legend;"
                    )

                _ob.configure_custom_legend(
                    gl, leg_e, fontsize=float(spec["legend_pt"]), pos_mode="corner_upper_right", layer_rect_pct=rect_s, op=op, gp=gp, layer_num_1based=1
                )
                panel_sheets.append((letter, p, eis_wks_list))

            elif ptype == "xy_series":
                s_list = p["series_list"]
                wb = op.new_book("w", lname=f"Panel_{letter}_{pid}_Book")
                wks = wb[0]
                wks.name = _ob.sanitize_origin_short_name(f"XY{letter}", "XY")
                wks.cols = len(s_list) * 2
                gp = op.new_graph(lname=f"Panel_{letter}_{pid}_Graph")
                _ob.set_graph_page_inches(gp, pw_s, ph_s)
                gl = gp[0]
                leg_x: List[Tuple[Any, ...]] = []
                c_i = 0
                for s in s_list:
                    nm = ot.clean_semantic_sample_name(str(s["name"]), True)
                    c_hex = ot.normalize_hex(s.get("color", "#3E86DE"))
                    wks.from_list(c_i, np.asarray(s["x"], dtype=float).tolist(), lname=f"{nm}_X", axis="X")
                    wks.from_list(c_i + 1, np.asarray(s["y"], dtype=float).tolist(), lname=nm, axis="Y")
                    po = gl.add_plot(wks, coly=c_i + 1, colx=c_i, type="l")
                    po.color = _ob._hex_to_origin_color(op, c_hex)
                    pi1 = len(gl.plot_list())
                    gl.lt_exec(f"range rr = !{pi1}; set rr -w {cw_u};")
                    leg_x.append((pi1, nm, c_hex, "line"))
                    c_i += 2
                gl.rescale()
                _ob._style_origin_layer_boxed(
                    gl,
                    p.get("x_label", "X").replace("$", ""),
                    p.get("y_label", "Y").replace("$", ""),
                    log_x=bool(p.get("log_x")),
                    log_y=bool(p.get("log_y")),
                    minimal_ticks=minimal_ticks,
                    box_thickness=box_thickness,
                    layer_rect_pct=rect_s,
                    layer_rect_in=box_s,
                    remove_legend=True,
                    op=op,
                    gp=gp,
                    layer_num_1based=1,
                )
                _ob.configure_custom_legend(
                    gl, leg_x, fontsize=float(spec["legend_pt"]), pos_mode="corner_upper_right", layer_rect_pct=rect_s, op=op, gp=gp, layer_num_1based=1
                )
                panel_sheets.append((letter, p, wks))

        # Master 2x2 Composite Page (grid-aligned 4:3 `4.10 x 3.075 in` physical boxes across all 1D & EIS Nyquist panels)
        op.pe.cd(root_path)
        gp_comp = op.new_graph(lname=f"{title}_MasterComposite")
        col_step_in = 6.55
        row_step_in = 4.75
        comp_w_in = 1.25 + col_step_in * nc
        comp_h_in = 0.85 + row_step_in * nr
        _ob.set_graph_page_inches(gp_comp, comp_w_in, comp_h_in)
        wb_comp_deconv = None
        used_cd: set[str] = set()

        for idx, (letter, p, ref_obj) in enumerate(panel_sheets):
            r_i, c_i = idx // nc, idx % nc
            c_left_in = 1.70 + c_i * col_step_in
            c_top_in = 0.96 + r_i * row_step_in
            c_box_in = (c_left_in, c_top_in, 4.10, 3.075)
            rect_c = ot.rect_in_to_page_pct(*c_box_in, comp_w_in, comp_h_in)

            gl_c = gp_comp[0] if idx == 0 else gp_comp.add_layer(0)
            lay_num = int(gp_comp.obj.Layers.Count)
            _ob.activate_layer(op, gp_comp, lay_num)
            gl_c.lt_exec("layer.fsize=1;")
            ptype = p["panel_type"]
            p_title_str = ot.clean_semantic_sample_name(str(p.get("panel_title", "")).strip(), True)

            if ptype == "deconvolve":
                first_d = wb_comp_deconv is None
                if first_d:
                    wb_comp_deconv = op.new_book("w", lname=f"{title}_CompDeconv")
                wks_d = _create_deconv_sheet(
                    op,
                    f"P{letter}",
                    p.get("panel_id", "Spec"),
                    p["fit_result"],
                    wb=wb_comp_deconv,
                    used_names=used_cd,
                    use_first_sheet=first_d,
                )
                leg_c = _populate_deconv_layer(
                    op,
                    gp_comp,
                    wks_d,
                    gl_c,
                    lay_num,
                    p["fit_result"],
                    minimal_ticks=minimal_ticks,
                    box_thickness=cell_bt,
                    layer_rect_pct=rect_c,
                    layer_rect_in=c_box_in,
                    axis_title_pt=20.0,
                    tick_label_pt=16.5,
                    panel_title=p_title_str,
                )
                _ob.activate_layer(op, gp_comp, lay_num)
                res_f = p["fit_result"]
                ymin_d = float(np.min(np.minimum(res_f["y_raw"], res_f["baseline"])))
                ymax_d = float(np.max(np.maximum(res_f["y_raw"], res_f["y_fit"])))
                ysp_d = max(ymax_d - ymin_d, 1e-6)
                gl_c.set_ylim(ymin_d - 0.08 * ysp_d, ymax_d + 1.18 * ysp_d)
                gl_c.lt_exec("layer.x.maxTicks=5;")
                _ob.configure_custom_legend(
                    gl_c,
                    leg_c,
                    fontsize=12.0,
                    horizontal=True,
                    pos_mode="interior_top",
                    layer_rect_pct=rect_c,
                    op=op,
                    gp=gp_comp,
                    layer_num_1based=lay_num,
                )

            elif ptype == "waterfall":
                wks_w = ref_obj
                proc = p["processed_curves"]
                leg_c = []
                xmin_a, xmax_a, ymin_a, ymax_a = [], [], [], []
                for s_i, item in enumerate(proc):
                    c_hex = ot.normalize_hex(item.get("color", "#3E86DE"))
                    po = gl_c.add_plot(wks_w, coly=2 * s_i + 1, colx=2 * s_i, type="l")
                    po.color = _ob._hex_to_origin_color(op, c_hex)
                    pi1 = len(gl_c.plot_list())
                    gl_c.lt_exec(f"range rr = !{pi1}; set rr -w {cell_cw_u};")
                    leg_c.append((pi1, ot.clean_semantic_sample_name(str(item["name"]), True), c_hex, "line"))
                    xmin_a.append(float(np.min(item["x"])))
                    xmax_a.append(float(np.max(item["x"])))
                    ymin_a.append(float(np.min(item["y_offset"])))
                    ymax_a.append(float(np.max(item["y_offset"])))
                gl_c.rescale()
                ysp_w = max(max(ymax_a) - min(ymin_a), 1e-6)
                gl_c.set_ylim(min(ymin_a) - 0.06 * ysp_w, max(ymax_a) + 0.34 * ysp_w)
                if p.get("invert_x") and xmin_a:
                    gl_c.set_xlim(max(xmax_a), min(xmin_a))
                _ob._style_origin_layer_boxed(
                    gl_c,
                    p.get("x_label", "X").replace("$", ""),
                    p.get("y_label", "Intensity (a.u.)"),
                    hide_y_labels=True,
                    minimal_ticks=minimal_ticks,
                    box_thickness=cell_bt,
                    tick_label_pt=16.5,
                    axis_title_pt=20.0,
                    layer_rect_pct=rect_c,
                    layer_rect_in=c_box_in,
                    remove_legend=True,
                    op=op,
                    gp=gp_comp,
                    layer_num_1based=lay_num,
                )
                if p_title_str:
                    _ob.add_page_text_label(op, gp_comp, gl_c, lay_num, f"PnlTitle{lay_num}", p_title_str, rect_c[0] + 0.5 * rect_c[2], max(1.8, rect_c[1] - 2.3), fontsize=17.5, pos_scatter=0, format_math=False)
                _ob.configure_custom_legend(
                    gl_c, list(reversed(leg_c)), fontsize=14.5, pos_mode="corner_upper_left", layer_rect_pct=rect_c, op=op, gp=gp_comp, layer_num_1based=lay_num
                )

            elif ptype == "nyquist":
                max_zr_c, max_nzi_c, hf_zr_c, hf_nzi_c = 0.0, 0.0, 0.0, 0.0
                leg_c = []
                for wks_e, item in ref_obj:
                    c_hex = ot.normalize_hex(item.get("color", "#3E86DE"))
                    pe = gl_c.add_plot(wks_e, coly=2, colx=1, type="y")
                    pe.color = _ob._hex_to_origin_color(op, c_hex)
                    pe.symbol_size = 5.5
                    pi1 = len(gl_c.plot_list())
                    gl_c.lt_exec(f"range rr = !{pi1}; set rr -w {cell_cw_u};")
                    pe.symbol_kind = 2
                    pe.symbol_interior = 0
                    leg_c.append((pi1, ot.clean_semantic_sample_name(str(item["name"]), True), c_hex, "line_sphere"))
                    zr_a = np.asarray(item["z_real"], dtype=float)
                    nzi_a = np.asarray(item["neg_z_imag"], dtype=float)
                    max_zr_c = max(max_zr_c, float(np.max(zr_a)))
                    max_nzi_c = max(max_nzi_c, float(np.max(nzi_a)))
                    n_hf_c = max(6, len(zr_a) // 3)
                    hf_zr_c = max(hf_zr_c, float(np.max(zr_a[:n_hf_c])))
                    hf_nzi_c = max(hf_nzi_c, float(np.max(nzi_a[:n_hf_c])))

                x_lim_c, y_lim_c, step_c = _ob._compute_nyquist_4_3_bounds(max_zr_c, max_nzi_c)
                xlim_c_top = x_lim_c[1]
                ylim_c_top = y_lim_c[1]

                gl_c.set_xlim(0.0, xlim_c_top)
                gl_c.set_ylim(0.0, ylim_c_top)
                _ob._style_origin_layer_boxed(
                    gl_c,
                    "\\i(Z') (\\g(W))",
                    "-\\i(Z'') (\\g(W))",
                    minimal_ticks=minimal_ticks,
                    box_thickness=cell_bt,
                    tick_label_pt=16.5,
                    axis_title_pt=20.0,
                    layer_rect_pct=rect_c,
                    layer_rect_in=c_box_in,
                    remove_legend=True,
                    op=op,
                    gp=gp_comp,
                    layer_num_1based=lay_num,
                )
                _ob.activate_layer(op, gp_comp, lay_num)
                gl_c.lt_exec(
                    f"layer.x.from=0; layer.x.to={xlim_c_top}; layer.x.inc={step_c}; "
                    f"layer.y.from=0; layer.y.to={ylim_c_top}; layer.y.inc={step_c};"
                )
                if p_title_str:
                    _ob.add_page_text_label(op, gp_comp, gl_c, lay_num, f"PnlTitle{lay_num}", p_title_str, rect_c[0] + 0.5 * rect_c[2], max(1.8, rect_c[1] - 2.3), fontsize=17.5, pos_scatter=0, format_math=False)

                hf_max_c = max(hf_zr_c, hf_nzi_c)
                if p.get("add_hf_inset", True) and 0.0 < hf_max_c < 0.45 * xlim_c_top:
                    in_u_c = max((hf_zr_c * 1.16) / 4.0, (hf_nzi_c * 1.16) / 3.0)
                    in_u_c = math.ceil(in_u_c / 5.0) * 5.0 if in_u_c >= 15.0 else max(round(in_u_c, 2), 0.5)
                    in_xl_c, in_yl_c = 4.0 * in_u_c, 3.0 * in_u_c
                    gl_in_c = gp_comp.add_layer(0)
                    in_lay_num = int(gp_comp.obj.Layers.Count)
                    _ob.activate_layer(op, gp_comp, in_lay_num)
                    white_i = ot.hex_to_origin_rgb_int("#FFFFFF")
                    white_oc_c = _ob._hex_to_origin_color(op, "#FFFFFF")
                    ink_i = ot.hex_to_origin_rgb_int("#111111")
                    font_ic = f"layer.x.label.font={f_id_c}; layer.y.label.font={f_id_c}; " if f_id_c > 0 else ""
                    wks_c_bg = op.new_book("w", lname=f"{title}_CInBG")[0]
                    wks_c_bg.cols = 3
                    wks_c_bg.from_list(0, [0.0, in_xl_c], axis="X")
                    wks_c_bg.from_list(1, [in_yl_c, in_yl_c], axis="Y")
                    wks_c_bg.from_list(2, [0.0, 0.0], axis="Y")
                    pc_bu = gl_in_c.add_plot(wks_c_bg, coly=1, colx=0, type="l")
                    pc_bl = gl_in_c.add_plot(wks_c_bg, coly=2, colx=0, type="l")
                    pc_bu.color = white_oc_c
                    pc_bl.color = white_oc_c
                    pc_bu.set_fill_area(above=white_oc_c, type=9, below=white_oc_c)
                    pc_bu.transparency = 0
                    pc_bl.transparency = 100
                    gl_in_c.lt_exec("range rbu = !1; set rbu -w 0; range rbl = !2; set rbl -w 0;")
                    in_wi = 0.42 * c_box_in[2]
                    in_hi = 0.42 * c_box_in[3]
                    in_li = c_left_in + 0.51 * c_box_in[2]
                    in_ti = c_top_in + 0.42 * c_box_in[3]
                    ins_c_scale = ot.compute_origin_layer_scale(in_wi, in_hi, comp_w_in, comp_h_in)
                    for wks_e, item in ref_obj:
                        c_hex_i = ot.normalize_hex(item.get("color", "#3E86DE"))
                        p_ic = gl_in_c.add_plot(wks_e, coly=2, colx=1, type="y")
                        p_ic.color = _ob._hex_to_origin_color(op, c_hex_i)
                        p_ic.symbol_size = round(3.8 / ins_c_scale, 1)
                        ic_idx = len(gl_in_c.plot_list())
                        gl_in_c.lt_exec(f"range ric = !{ic_idx}; set ric -w {int(round((cell_cw_u * 0.72) / ins_c_scale))};")
                        p_ic.symbol_kind = 2
                        p_ic.symbol_interior = 0
                    gl_in_c.set_xlim(0.0, in_xl_c)
                    gl_in_c.set_ylim(0.0, in_yl_c)
                    ins_c_bt = max(1.0, round(cell_bt * 0.72, 2))
                    ins_c_tk_pt = ot.compensate_origin_layer_pt(11.5, in_wi, in_hi, comp_w_in, comp_h_in)
                    inc_cx = _ob.compute_nice_linear_step(0.0, in_xl_c, max_ticks=3) or (2.0 * in_u_c)
                    inc_cy = _ob.compute_nice_linear_step(0.0, in_yl_c, max_ticks=3) or in_u_c
                    gl_in_c.lt_exec(
                        f"layer.fsize=1; "
                        f"layer.unit=2; layer.left={in_li}; layer.top={in_ti}; layer.width={in_wi}; layer.height={in_hi}; "
                        f"layer.color={white_i}; layer.x.grid.show=0; layer.y.grid.show=0; "
                        f"layer.x.showAxes=3; layer.y.showAxes=3; "
                        f"layer.x.thickness={ins_c_bt}; layer.y.thickness={ins_c_bt}; layer.x2.thickness={ins_c_bt}; layer.y2.thickness={ins_c_bt}; "
                        f"layer.x.color={ink_i}; layer.y.color={ink_i}; layer.x2.color={ink_i}; layer.y2.color={ink_i}; "
                        f"layer.x.label.color={ink_i}; layer.y.label.color={ink_i}; "
                        f"layer.x.ticks=1; layer.y.ticks=1; layer.x2.ticks=0; layer.y2.ticks=0; "
                        f"layer.x.from=0; layer.x.to={in_xl_c}; layer.x.inc={inc_cx}; "
                        f"layer.y.from=0; layer.y.to={in_yl_c}; layer.y.inc={inc_cy}; "
                        f"layer.x.maxTicks=3; layer.y.maxTicks=3; "
                        f"{font_ic}"
                        f"layer.x.label.pt={ins_c_tk_pt}; layer.y.label.pt={ins_c_tk_pt}; layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i}; "
                        f"XB.show=0; YL.show=0; label -r Legend;"
                    )

                _ob.configure_custom_legend(
                    gl_c, leg_c, fontsize=13.5, pos_mode="corner_upper_right", layer_rect_pct=rect_c, op=op, gp=gp_comp, layer_num_1based=lay_num
                )

            elif ptype == "xy_series":
                wks_x = ref_obj
                s_list = p["series_list"]
                leg_c = []
                xmin_x, xmax_x, ymin_x, ymax_x = [], [], [], []
                for s_i, s in enumerate(s_list):
                    c_hex = ot.normalize_hex(s.get("color", "#3E86DE"))
                    po = gl_c.add_plot(wks_x, coly=2 * s_i + 1, colx=2 * s_i, type="l")
                    po.color = _ob._hex_to_origin_color(op, c_hex)
                    pi1 = len(gl_c.plot_list())
                    gl_c.lt_exec(f"range rr = !{pi1}; set rr -w {cell_cw_u};")
                    leg_c.append((pi1, ot.clean_semantic_sample_name(str(s["name"]), True), c_hex, "line"))
                    xv_c, yv_c = np.asarray(s["x"], dtype=float), np.asarray(s["y"], dtype=float)
                    xmin_x.append(float(np.min(xv_c)))
                    xmax_x.append(float(np.max(xv_c)))
                    ymin_x.append(float(np.min(yv_c)))
                    ymax_x.append(float(np.max(yv_c)))
                _ob._style_origin_layer_boxed(
                    gl_c,
                    p.get("x_label", "X").replace("$", ""),
                    p.get("y_label", "Y").replace("$", ""),
                    log_x=bool(p.get("log_x")),
                    log_y=bool(p.get("log_y")),
                    minimal_ticks=minimal_ticks,
                    box_thickness=cell_bt,
                    tick_label_pt=16.5,
                    axis_title_pt=20.0,
                    layer_rect_pct=rect_c,
                    layer_rect_in=c_box_in,
                    remove_legend=True,
                    op=op,
                    gp=gp_comp,
                    layer_num_1based=lay_num,
                )
                _ob.activate_layer(op, gp_comp, lay_num)
                gl_c.lt_exec("layer.x.maxTicks=5;")
                x0_c, x1_c = min(xmin_x), max(xmax_x)
                xsp_c = max(x1_c - x0_c, 1e-6)
                xl_lo_c = 0.0 if (x0_c >= 0.0 and x0_c <= 0.08 * xsp_c) else (x0_c - 0.04 * xsp_c)
                xl_hi_c = x1_c + 0.06 * xsp_c
                y0_c, y1_c = min(ymin_x), max(ymax_x)
                ysp_c = max(y1_c - y0_c, 1e-6)
                yl_lo_c = y0_c - 0.06 * ysp_c
                yl_hi_c = max(y1_c + 0.44 * ysp_c, 4.0)
                gl_c.set_xlim(xl_lo_c, xl_hi_c)
                gl_c.set_ylim(yl_lo_c, yl_hi_c)
                if 1.1 <= (yl_hi_c - yl_lo_c) <= 4.5:
                    gl_c.lt_exec("layer.y.inc=0.5;")
                if p_title_str:
                    _ob.add_page_text_label(op, gp_comp, gl_c, lay_num, f"PnlTitle{lay_num}", p_title_str, rect_c[0] + 0.5 * rect_c[2], max(1.8, rect_c[1] - 2.3), fontsize=17.5, pos_scatter=0, format_math=False)
                _ob.configure_custom_legend(
                    gl_c, leg_c, fontsize=13.5, pos_mode="corner_upper_right", layer_rect_pct=rect_c, op=op, gp=gp_comp, layer_num_1based=lay_num
                )

            tag_left_in = c_left_in - 1.24
            tag_top_in = max(0.28, c_top_in - 0.30)
            _ob.add_page_text_label(
                op,
                gp_comp,
                gl_c,
                lay_num,
                f"PnlTag{letter}",
                letter,
                max(1.2, (tag_left_in / comp_w_in) * 100.0),
                max(1.8, (tag_top_in / comp_h_in) * 100.0),
                fontsize=23.0,
                pos_scatter=0,
                format_math=False,
            )

        if export_dir is not None:
            figs = _ob.export_origin_publication_figures(op, gp_comp, export_dir, export_stem or title)
            if exported_figures_out is not None:
                exported_figures_out.update(figs)

        op.lt_exec(f'win -a "{gp_comp.name}";')
        return _ob._safe_save_opju(op, out_p)
