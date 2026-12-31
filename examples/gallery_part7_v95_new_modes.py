#!/usr/bin/env python3
"""
gallery_part7_v95_new_modes.py - Part 7 OpenCode + OriginSci MCP 4x(3x3) Composite Panel Reproducer.

Reproduces all 36 zero-repetition publication showcase figures (`demo_v95_*.jpg`) spanning 36
distinct chart morphologies, 24 Open L-Axis (`open_l` + outward ticks) frames, nonlinear linked
top-X Arrhenius/UV-Vis axes, 4D surfaces/bubbles, L-shape marginals/operando triples, non-Cartesian
ternary/polar/radar/quiver/multi-track panels, and 4 differentiated plate palettes for Plates 8-11
in `examples/gallery_part6_v90_composites.py`.

100% deterministic synthetic data (`np.random.default_rng(20260417)`), zero external files.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
from PIL import Image

EXAMPLES_DIR = Path(__file__).resolve().parent
REPO_ROOT = EXAMPLES_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
GALLERY_DIR = REPO_ROOT / "assets" / "gallery"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import origin_compat as oc  # noqa: E402
import run_pipeline as rp  # noqa: E402


def _standardized_normal(rng: np.random.Generator, n: int) -> np.ndarray:
    raw = rng.normal(0.0, 1.0, size=int(n))
    if len(raw) > 1 and float(np.std(raw, ddof=1)) > 1e-9:
        raw = (raw - float(np.mean(raw))) / float(np.std(raw, ddof=1))
    return raw


def _lorentzian(x: np.ndarray, x0: float, gamma: float, amp: float) -> np.ndarray:
    return amp * (gamma ** 2) / ((x - x0) ** 2 + gamma ** 2)


def _randles_warburg_eis(
    freqs: np.ndarray, rs: float, rct: float, cdl: float, sigma_w: float
) -> tuple[np.ndarray, np.ndarray]:
    omega = 2.0 * math.pi * freqs
    z_f = rct + sigma_w / np.sqrt(omega) * (1.0 - 1j)
    y_tot = 1.0 / z_f + 1j * omega * cdl
    z = rs + 1.0 / y_tot
    return np.abs(z), -np.rad2deg(np.angle(z))


def _vortex_pair_velocity(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rc2 = 0.56 ** 2
    vortices = [(-0.75, 0.0, +3.10), (+0.75, 0.0, -3.10)]
    u = np.zeros_like(x, dtype=float)
    v = np.zeros_like(y, dtype=float)
    vort = np.zeros_like(x, dtype=float)
    for x0, y0, gamma in vortices:
        dx = x - x0
        dy = y - y0
        r2 = dx ** 2 + dy ** 2
        factor = (gamma / (2.0 * math.pi * np.maximum(r2, 1e-6))) * (1.0 - np.exp(-r2 / rc2))
        u += -factor * dy
        v += +factor * dx
        vort += (gamma / (math.pi * rc2)) * np.exp(-r2 / rc2)
    return u, v, vort


def _open_l(lw_pt: float, palette: List[str] | None = None) -> Dict[str, Any]:
    ov: Dict[str, Any] = {
        "axes": {
            "frame": "open_l",
            "tick_direction": "out",
            "box_lw_pt": float(lw_pt),
        }
    }
    if palette:
        ov["colors"] = {"palette": list(palette)}
    return ov


def _cs_modern(
    lw_pt: float = 1.5,
    palette: List[str] | None = None,
    *,
    grid: str = "xy",
    bar_border_lw_pt: float | None = None,
    pastel_fill_weight: float | None = None,
    extra_typo: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    ov: Dict[str, Any] = {
        "axes": {
            "frame": "open_l",
            "tick_direction": "out",
            "box_lw_pt": float(lw_pt),
            "ink_color": "#1E293B",
            "show_grid": grid,
            "grid_color": "#DCE3EC",
            "grid_style": "dashed",
            "grid_lw_pt": 0.75,
        }
    }
    if palette:
        ov["colors"] = {"palette": list(palette)}
    plots_d: Dict[str, Any] = {}
    if bar_border_lw_pt is not None:
        plots_d["bar_border_lw_pt"] = float(bar_border_lw_pt)
    if pastel_fill_weight is not None:
        plots_d["pastel_fill_weight"] = float(pastel_fill_weight)
    if plots_d:
        ov["plots"] = plots_d
    if extra_typo:
        ov["typography"] = dict(extra_typo)
    return ov


def build_part7_entries() -> List[Dict[str, Any]]:
    """Build deterministic `(id, plate, jpg, data, cfg)` entries for all 36 zero-repetition panels."""
    rng = np.random.default_rng(20260417)
    entries: List[Dict[str, Any]] = []

    def add(pid: str, plate: int, jpg: str, data_dict: Dict[str, Any], cfg_dict: Dict[str, Any]) -> None:
        cfg_clean = dict(cfg_dict)
        cfg_clean.setdefault(
            "export",
            {"formats": ["tif"], "dpi": 300, "compression": "lzw", "build_opju": False, "make_qa_preview": False},
        )
        entries.append({"id": pid, "plate": plate, "jpg": jpg, "data": data_dict, "cfg": cfg_clean})

    # =========================================================================
    # PLATE 8: TNR Electrochemistry & Energy (Navy/Terracotta/Forest/Ochre, 6 Open-L)
    # =========================================================================

    # p8_a: surface_4d_colormap (DRT 4D relaxation surface)
    mx_8a, my_8a = np.linspace(-5.0, 1.0, 35), np.linspace(10.0, 90.0, 29)
    X8a, Y8a = np.meshgrid(mx_8a, my_8a)
    soc_n = (Y8a - 10.0) / 80.0
    Z8a = np.round(
        0.03
        + (0.34 + 0.14 * soc_n) * np.exp(-((X8a - (-3.3 + 0.25 * soc_n)) ** 2) / (2 * 0.42 ** 2))
        + (0.55 + 0.58 * (1.0 - np.sin(0.85 * math.pi * soc_n)) ** 1.3)
        * np.exp(-((X8a - (-1.2 + 0.55 * (1.0 - soc_n))) ** 2) / (2 * 0.50 ** 2))
        + (0.18 + 0.30 * (1.0 - soc_n) ** 1.5) * np.exp(-((X8a - 0.35) ** 2) / (2 * 0.38 ** 2)),
        4,
    )
    c_raw_8a = 28.0 * (1.0 - 0.55 * soc_n) + 18.0 * Z8a
    c_norm_8a = (c_raw_8a - np.min(c_raw_8a)) / max(float(np.max(c_raw_8a) - np.min(c_raw_8a)), 1e-9)
    C8a = np.round(25.0 + 60.0 * c_norm_8a, 2)
    add(
        "p8_a", 8, "demo_v95_drt_4d_surface.jpg",
        {"matrix_x": np.round(mx_8a, 3).tolist(), "matrix_y": np.round(my_8a, 2).tolist(), "matrix_z": Z8a.tolist(), "matrix_c": C8a.tolist()},
        {
            "mode": "surface_4d_colormap", "sub_type": "surface_projection",
            "style_preset": "style_publication_minimal", "title": "P8A_DRT_4D_Surface", "locale": "en",
            "x_label": "log_{10}(\\tau / s)", "y_label": "SOC (%)", "z_label": "\\gamma(\\tau) (\\Omega)",
            "c_label": "\\eta (mV)", "c_limits": [25.0, 85.0], "color_scheme": "batlow",
        },
    )

    # p8_b: lshape_operando_triple (Operando XRD L-shape)
    mx_8b, my_8b = np.linspace(18.2, 20.2, 41), np.linspace(0.0, 6.0, 31)
    X8b, Y8b = np.meshgrid(mx_8b, my_8b)
    frac_b = np.sin(math.pi * (Y8b / 6.0)) ** 1.1
    Z8b = np.round(
        np.clip(
            0.04
            + (0.90 - 0.52 * frac_b) * np.exp(-((X8b - (18.74 - 0.28 * frac_b)) ** 2) / (2 * 0.12 ** 2))
            + (0.10 + 0.86 * (frac_b ** 1.15)) * np.exp(-((X8b - (19.22 + 0.38 * frac_b)) ** 2) / (2 * 0.13 ** 2)),
            0.0, 0.98,
        ),
        4,
    )
    v_8b = np.round(3.20 + 1.20 * (np.sin(math.pi * (my_8b / 6.0)) ** 1.05), 3)
    k_peak_8b = int(np.argmin(np.abs(my_8b - 3.0)))
    add(
        "p8_b", 8, "demo_v95_operando_xrd_lshape.jpg",
        {
            "matrix_x": np.round(mx_8b, 3).tolist(), "matrix_y": np.round(my_8b, 3).tolist(), "matrix_z": Z8b.tolist(),
            "top_series": [
                {"name": "Pristine (0 h)", "x": np.round(mx_8b, 3).tolist(), "y": Z8b[0].tolist(), "color": "#1D4E89"},
                {"name": "4.4 V (3 h)", "x": np.round(mx_8b, 3).tolist(), "y": Z8b[k_peak_8b].tolist(), "color": "#C85A32"},
            ],
            "right_series": [{"name": "Voltage", "x": v_8b.tolist(), "y": np.round(my_8b, 3).tolist(), "color": "#111111"}],
        },
        {
            "mode": "lshape_operando_triple", "style_preset": "style_publication_minimal",
            "title": "P8B_Operando_XRD_LShape", "locale": "en",
            "x_label": "2\\theta (deg.)", "y_label": "Time (h)", "z_label": "Norm. Int.",
            "right_x_label": "V (V)", "top_y_label": "Norm. I",
            "x_limits": [18.2, 20.2], "y_limits": [0.0, 6.0], "z_limits": [0.0, 1.0],
            "color_scheme": "pseudocolor_zero_white",
        },
    )

    # p8_c: bode_dual_panel (Open-L EIS Bode |Z| & -Phase)
    freqs_8c = np.logspace(-2.0, 5.0, 44)
    bode_series = []
    for nm, rs, rct, cdl, sw, col in [
        ("Pristine", 16.0, 240.0, 2.4e-5, 185.0, "#1D4E89"),
        ("SEI-Coated", 12.0, 110.0, 2.8e-5, 120.0, "#2A7F62"),
        ("500 Cycles", 22.0, 320.0, 2.0e-5, 215.0, "#C85A32"),
    ]:
        zmag, nph = _randles_warburg_eis(freqs_8c, rs, rct, cdl, sw)
        bode_series.append({"name": nm, "freq": np.round(freqs_8c, 6).tolist(), "z_mag": np.round(zmag, 3).tolist(), "neg_phase": np.round(nph, 3).tolist(), "color": col})
    add(
        "p8_c", 8, "demo_v95_eis_bode_openl.jpg",
        {"series": bode_series},
        {
            "mode": "bode_dual_panel", "style_preset": "style_publication_minimal",
            "style_overrides": _open_l(2.2),
            "title": "P8C_EIS_Bode_OpenL", "locale": "en",
            "x_label": "Frequency (Hz)", "z_label": "|Z| (\\Omega)", "phase_label": "-Phase (deg.)",
        },
    )

    # p8_d: curve_with_inset (Open-L GITT Pulse + Zoom Inset)
    t_gitt = np.linspace(0.0, 12.0, 320)
    cycle_phase = np.mod(t_gitt, 1.5)
    step_idx = np.floor(t_gitt / 1.5)
    ocv_gitt = 4.22 - 0.115 * step_idx
    pulse_mask = cycle_phase < 0.32
    v_gitt = np.where(
        pulse_mask,
        ocv_gitt - 0.08 - 0.075 * np.sqrt(np.maximum(cycle_phase, 0.0) / 0.32),
        ocv_gitt - 0.03 * np.exp(-3.2 * (cycle_phase - 0.32)),
    ) + rng.normal(0.0, 0.004, size=len(t_gitt))
    add(
        "p8_d", 8, "demo_v95_gitt_pulse_inset.jpg",
        {
            "series": [{"name": "GITT Voltage", "x": np.round(t_gitt, 4).tolist(), "y": np.round(v_gitt, 4).tolist(), "color": "#2A7F62", "line_width_pt": 2.4}],
            "insets": [{"inset_id": "gitt_pulse_zoom", "mode": "zoom", "bbox_pct": [54.0, 52.0, 40.0, 40.0], "xlim": [2.2, 5.0], "ylim": [3.70, 4.04], "xlabel": "Time (h)", "ylabel": "V (V)", "color": "#C85A32"}],
        },
        {
            "mode": "curve_with_inset", "style_preset": "style_publication_minimal",
            "style_overrides": _open_l(2.2),
            "title": "P8D_GITT_Pulse_OpenL", "locale": "en",
            "x_label": "Time (h)", "y_label": "Voltage (V vs. Li^{+}/Li)",
            "x_limits": [-0.3, 12.3], "y_limits": [3.05, 4.38], "legend_style": "corner_lower_left",
        },
    )

    # p8_e: dual_y_combo (Open-top Dual-Y Cycling Stability & CE)
    cyc_8e = np.arange(0, 501, 20)
    cap_a = 204.0 * np.exp(-0.00018 * cyc_8e) + rng.normal(0.0, 1.0, size=len(cyc_8e))
    cap_b = 198.0 * np.exp(-0.00062 * cyc_8e) + rng.normal(0.0, 1.1, size=len(cyc_8e))
    ce_8e = 98.4 + 1.45 * (1.0 - np.exp(-cyc_8e / 55.0)) + rng.normal(0.0, 0.14, size=len(cyc_8e))
    add(
        "p8_e", 8, "demo_v95_cycle_ce_dual_y.jpg",
        {
            "left_y": {
                "label": "Discharge Capacity", "unit": "mAh g^{-1}", "geom": "line_scatter", "axis_color": "#1D4E89", "limits": [125.0, 225.0],
                "series": [
                    {"name": "CS-NCM", "x": cyc_8e.tolist(), "y": np.round(cap_a, 1).tolist(), "color": "#1D4E89", "marker_size_pt": 6.5},
                    {"name": "Bare", "x": cyc_8e.tolist(), "y": np.round(cap_b, 1).tolist(), "color": "#2A7F62", "marker_size_pt": 6.5},
                ],
            },
            "right_y": {
                "label": "Coulombic Eff.", "unit": "%", "geom": "line_scatter", "axis_color": "#C85A32", "limits": [94.0, 103.5],
                "series": [{"name": "CE (CS-NCM)", "x": cyc_8e.tolist(), "y": np.round(ce_8e, 2).tolist(), "color": "#C85A32", "marker_size_pt": 5.5}],
            },
        },
        {
            "mode": "dual_y_combo", "style_preset": "style_publication_minimal",
            "style_overrides": _open_l(2.2),
            "title": "P8E_Cycle_CE_DualY", "locale": "en",
            "align_zero": False, "x_label": "Cycle Number", "x_limits": [-10.0, 515.0],
        },
    )

    # p8_f: xy_fit_and_band + linked_top_x (Arrhenius dual-X fixed top spine + full frame!)
    t_deg_8f = np.linspace(75.0, 5.0, 10)
    inv_t_8f = 1000.0 / (t_deg_8f + 273.15)
    add(
        "p8_f", 8, "demo_v95_arrhenius_dual_x_fit.jpg",
        {"x": np.round(inv_t_8f, 4).tolist(), "y": np.round(4.15 - 3.42 * (inv_t_8f - 2.95) + rng.normal(0.0, 0.06, size=len(inv_t_8f)), 3).tolist()},
        {
            "mode": "xy_fit_and_band", "style_preset": "style_publication_minimal",
            "style_overrides": {"axes": {"frame": "box", "tick_direction": "out", "box_lw_pt": 2.2}},
            "title": "P8F_Arrhenius_DualX_Fit", "locale": "en", "model": "linear", "color": "#1D4E89",
            "x_label": "1000 / T (K^{-1})", "y_label": "ln(T / R_{ct}) (K \\Omega^{-1} cm^{-2})",
            "linked_top_x": {"label": "Temperature (°C)", "formula": "1000.0/x - 273.15"},
            "legend_style": "corner_upper_right",
        },
    )

    # p8_g: bar_stacked_100pct (Open-L SEI 100% normalized composition)
    add(
        "p8_g", 8, "demo_v95_sei_composition_100pct.jpg",
        {
            "categories": ["0 cyc", "50 cyc", "150 cyc", "300 cyc", "500 cyc"],
            "stacks": [
                {"name": "LiF", "values": [22.0, 29.0, 36.0, 41.0, 45.0], "color": "#1D4E89"},
                {"name": "Li\\-(2)CO\\-(3)", "values": [34.0, 31.0, 27.0, 24.0, 20.0], "color": "#2A7F62"},
                {"name": "ROCO\\-(2)Li", "values": [28.0, 24.0, 20.0, 18.0, 16.0], "color": "#D49A2A"},
                {"name": "Li\\-(x)PF\\-(y)O\\-(z)", "values": [16.0, 16.0, 17.0, 17.0, 19.0], "color": "#C85A32"},
            ],
        },
        {
            "mode": "bar_stacked_100pct", "style_preset": "style_publication_minimal",
            "style_overrides": _open_l(2.2),
            "title": "P8G_SEI_Composition_100pct", "locale": "en",
            "x_label": "Aging Stage", "y_label": "SEI Fraction (%)", "legend_style": "interior_top",
        },
    )

    # p8_h: dumbbell_slope_plot (Open-L EIS impedance breakdown)
    add(
        "p8_h", 8, "demo_v95_eis_impedance_dumbbell.jpg",
        {"categories": ["R_0", "R_{SEI}", "R_{ct}", "R_{diff}", "R_{total}"], "x_before": [1.8, 3.1, 6.4, 4.2, 15.5], "x_after": [2.4, 5.9, 11.6, 5.5, 25.4]},
        {
            "mode": "dumbbell_slope_plot", "variant": "dumbbell", "style_preset": "style_publication_minimal",
            "style_overrides": _open_l(2.2, ["#1D4E89", "#C85A32"]),
            "title": "P8H_EIS_Impedance_Dumbbell", "locale": "en",
            "x_label": "Impedance (\\Omega cm^{2})", "before_label": "Fresh", "after_label": "500 Cycles",
            "x_limits": [0.0, 31.5], "show_delta": True,
        },
    )

    # p8_i: free_energy_diagram (Open-L ORR 4e- free energy step profile)
    add(
        "p8_i", 8, "demo_v95_orr_free_energy_openl.jpg",
        {
            "step_labels": ["O_2", "*OOH", "*O", "*OH", "H_2O"],
            "pathways": [
                {"name": "Fe-N_4 (Opt.)", "color": "#1D4E89", "steps": [0.0, -0.78, -1.65, -2.52, -4.92]},
                {"name": "FeCo-N_6", "color": "#2A7F62", "steps": [0.0, -0.92, -1.98, -3.12, -4.92]},
                {"name": "Pt(111)", "color": "#C85A32", "steps": [0.0, -1.15, -2.35, -3.65, -4.92]},
            ],
        },
        {
            "mode": "free_energy_diagram", "style_preset": "style_publication_minimal",
            "style_overrides": _open_l(2.2),
            "title": "P8I_ORR_FreeEnergy_OpenL", "locale": "en",
            "x_label": "Reaction Coordinate", "y_label": "Free Energy \\g(D)\\i(G) (eV)",
            "legend_style": "corner_upper_right",
        },
    )

    # =========================================================================
    # PLATE 9: TNR Catalysis, Materials & Spectroscopy (Emerald/Crimson/Amber/Plum, 5 Open-L)
    # =========================================================================

    # p9_a: ternary_diagram (Ternary catalyst composition phase diagram)
    u_g = np.linspace(0.08, 0.92, 41)
    c_dome = 46.0 * np.maximum(0.0, 1.0 - ((u_g - 0.50) / 0.42) ** 2) ** 0.85 + 3.0
    rem_d = 100.0 - c_dome
    sp_a, sp_b, sp_c = [], [], []
    for ui, dc in zip(np.linspace(0.15, 0.85, 14) + rng.uniform(-0.015, 0.015, 14), rng.uniform(8.0, 32.0, 14)):
        cb = 46.0 * max(0.0, 1.0 - ((float(ui) - 0.50) / 0.42) ** 2) ** 0.85 + 3.0
        ci = min(86.0, cb + float(dc))
        sp_a.append(round(float(ui) * (100.0 - ci), 2))
        sp_b.append(round((1.0 - float(ui)) * (100.0 - ci), 2))
        sp_c.append(round(ci, 2))
    ps_a, ps_b, ps_c = [], [], []
    for ui, fh in zip(np.linspace(0.22, 0.78, 12) + rng.uniform(-0.015, 0.015, 12), rng.uniform(0.18, 0.78, 12)):
        cb = 46.0 * max(0.0, 1.0 - ((float(ui) - 0.50) / 0.42) ** 2) ** 0.85 + 3.0
        ci = max(5.0, float(fh) * (cb - 5.0))
        ps_a.append(round(float(ui) * (100.0 - ci), 2))
        ps_b.append(round((1.0 - float(ui)) * (100.0 - ci), 2))
        ps_c.append(round(ci, 2))
    add(
        "p9_a", 9, "demo_v95_catalyst_ternary.jpg",
        {
            "component_labels": ["Ni (%)", "Fe (%)", "CeO_2 (%)"],
            "series": [
                {"name": "Active Solid Sol.", "color": "#0F766E", "marker_style": "circle", "line_style": "none", "marker_size_pt": 9.0, "a": sp_a, "b": sp_b, "c": sp_c},
                {"name": "Phase-Separated", "color": "#B91C1C", "marker_style": "open_circle", "line_style": "none", "marker_size_pt": 9.5, "a": ps_a, "b": ps_b, "c": ps_c},
                {"name": "Binodal", "color": "#1E3A8A", "marker_style": "none", "line_style": "solid", "line_width_pt": 3.0, "a": np.round(u_g * rem_d, 2).tolist(), "b": np.round((1.0 - u_g) * rem_d, 2).tolist(), "c": np.round(c_dome, 2).tolist()},
            ],
        },
        {"mode": "ternary_diagram", "style_preset": "style_publication_minimal", "title": "P9A_Catalyst_Ternary", "locale": "en"},
    )

    # p9_b: marginal_joint_lshape (MLIP-DFT 3-cluster descriptor joint + KDE)
    add(
        "p9_b", 9, "demo_v95_mlip_dft_lshape.jpg",
        {"series": [
            {"name": "Cu(111)", "x": np.round(rng.normal(-0.65, 0.16, 22), 3).tolist(), "y": np.round(rng.normal(0.25, 0.14, 22), 3).tolist(), "color": "#0F766E"},
            {"name": "Ag(111)", "x": np.round(rng.normal(-0.18, 0.14, 22), 3).tolist(), "y": np.round(rng.normal(0.88, 0.15, 22), 3).tolist(), "color": "#D97706"},
            {"name": "Pt(111)", "x": np.round(rng.normal(-1.28, 0.16, 22), 3).tolist(), "y": np.round(rng.normal(0.72, 0.14, 22), 3).tolist(), "color": "#7C3AED"},
        ]},
        {
            "mode": "marginal_joint_lshape", "style_preset": "style_publication_minimal",
            "title": "P9B_MLIP_DFT_LShape", "locale": "en",
            "x_label": "\\g(D)E_{*CO} (eV)", "y_label": "\\g(D)E_{*OH} (eV)",
            "x_limits": [-1.85, 0.35], "y_limits": [-0.15, 1.45],
            "show_ellipses": True, "marginal_kind": "kde", "legend_style": "corner_lower_left",
        },
    )

    # p9_c: contour_pseudocolor_2d (Standalone 2D catalytic PES contour, magma)
    mx_9c, my_9c = np.linspace(1.0, 2.5, 35), np.linspace(1.5, 2.9, 29)
    X9c, Y9c = np.meshgrid(mx_9c, my_9c)
    u_r, v_r = (X9c - 1.25) / 1.15, (Y9c - 2.65) / (-1.05)
    s_c, n_c = 0.5 * (u_r + v_r), 0.5 * (u_r - v_r)
    Z9c = np.round(1.70 * np.exp(-((s_c - 0.45) ** 2) / 0.12) * np.exp(-(n_c ** 2) / 0.24) + 0.72 * (n_c ** 2) + 0.18 * (s_c - 0.35) ** 2, 4)
    add(
        "p9_c", 9, "demo_v95_catalytic_pes_contour.jpg",
        {"matrix_x": np.round(mx_9c, 3).tolist(), "matrix_y": np.round(my_9c, 3).tolist(), "matrix_z": Z9c.tolist()},
        {
            "mode": "contour_pseudocolor_2d", "style_preset": "style_publication_minimal",
            "title": "P9C_Catalytic_PES_Contour2D", "locale": "en",
            "field_name": "FreeEnergy", "x_label": "d_{C-O} (Å)", "y_label": "d_{M-C} (Å)",
            "x_limits": [1.0, 2.5], "y_limits": [1.5, 2.9], "x_major_step": 0.5,
            "z_label": "\\g(D)E (eV)", "z_limits": [0.0, 2.0], "color_scheme": "magma", "hide_contour_lines": True,
        },
    )

    # p9_d: ridge_joyplot (Open-L operando ATR-SEIRAS CO* evolution)
    wn_9d = np.linspace(1880.0, 2120.0, 61)
    add(
        "p9_d", 9, "demo_v95_raman_seiras_ridge.jpg",
        {"curves": [
            {"name": lbl, "x": wn_9d.tolist(), "y": np.round(0.02 + amp_l * np.exp(-((wn_9d - (2048.0 - sh)) ** 2) / (2 * 14.0 ** 2)) + amp_b * np.exp(-((wn_9d - (1962.0 - 0.6 * sh)) ** 2) / (2 * 18.0 ** 2)), 4).tolist()}
            for lbl, amp_l, amp_b, sh in [("0.0 V", 0.12, 0.04, 0.0), ("-0.2 V", 0.34, 0.12, 6.0), ("-0.4 V", 0.62, 0.28, 12.0), ("-0.6 V", 0.88, 0.45, 18.0), ("-0.8 V", 0.72, 0.76, 24.0), ("-1.0 V", 0.48, 0.92, 30.0)]
        ]},
        {
            "mode": "ridge_joyplot", "style_preset": "style_publication_minimal",
            "style_overrides": _open_l(2.0),
            "title": "P9D_SEIRAS_CO_Ridge_OpenL", "locale": "en",
            "x_label": "Wavenumber (cm^{-1})", "x_limits": [1880.0, 2120.0],
            "color_scheme": "viridis", "overlap": 0.45,
        },
    )

    # p9_e: chart_grammar (Open-L Binary Alloy Convex Hull)
    xc_9e = np.array([0.0, 0.12, 0.25, 0.33, 0.50, 0.67, 0.75, 0.88, 1.0])
    hull_9e = np.array([0.0, -0.11, -0.22, -0.25, -0.34, -0.28, -0.21, -0.10, 0.0])
    uns_x = np.array([0.08, 0.17, 0.29, 0.42, 0.58, 0.71, 0.82, 0.93])
    uns_y = np.interp(uns_x, xc_9e, hull_9e) + rng.uniform(0.035, 0.135, size=len(uns_x))
    add(
        "p9_e", 9, "demo_v95_alloy_convex_hull.jpg",
        {
            "layers": [{"layer_id": "hull", "mark": "line_scatter", "series": [
                {"name": "Ground-State Hull", "x": xc_9e.tolist(), "y": hull_9e.tolist(), "color": "#0F766E", "line_style": "solid", "line_width_pt": 2.8, "marker_style": "diamond_solid", "marker_size_pt": 8.0},
                {"name": "Above Hull (DFT)", "x": uns_x.tolist(), "y": np.round(uns_y, 3).tolist(), "color": "#B91C1C", "line_style": "none", "marker_style": "circle_open", "marker_size_pt": 7.5},
            ]}],
            "guides": [{"kind": "hline", "value": 0.0, "color": "#64748B", "line_style": "dashed"}],
        },
        {
            "mode": "chart_grammar", "style_preset": "style_publication_minimal",
            "style_overrides": _open_l(2.0),
            "title": "P9E_Alloy_Convex_Hull_OpenL", "locale": "en",
            "x_label": "Composition \\i(x) in Ni_{1-\\i(x)}Pt_{\\i(x)}", "y_label": "\\g(D)\\i(H)_f (eV atom^{-1})",
            "x_limits": [-0.04, 1.04], "y_limits": [-0.42, 0.08], "legend_style": "corner_lower_right",
        },
    )

    # p9_f: nmr_spectrum (Open-L Solid-state 13C MAS NMR inverted ppm)
    ppm_9f = np.linspace(210.0, -10.0, 2200)
    y_9f = (
        _lorentzian(ppm_9f, 174.0, 2.1, 0.55)
        + _lorentzian(ppm_9f, 131.5, 2.6, 0.88)
        + _lorentzian(ppm_9f, 64.0, 2.3, 0.70)
        + _lorentzian(ppm_9f, 18.5, 1.8, 1.00)
        + rng.normal(0.0, 0.004, size=len(ppm_9f))
    )
    y_9f = np.clip(y_9f - float(np.percentile(y_9f, 5)), 0.0, None)
    y_9f = y_9f / float(np.max(y_9f))
    add(
        "p9_f", 9, "demo_v95_solid_nmr_openl.jpg",
        {
            "series": [{
                "name": "^{13}C MAS NMR", "color": "#1E3A8A", "integral_color": "#B91C1C",
                "x": np.round(ppm_9f, 3).tolist(), "y": np.round(y_9f, 4).tolist(),
                "integrals": [{"ppm_range": [162.0, 188.0], "label": ""}, {"ppm_range": [118.0, 145.0], "label": ""}, {"ppm_range": [52.0, 76.0], "label": ""}, {"ppm_range": [8.0, 30.0], "label": ""}],
            }],
            "guides": [
                {"kind": "peak_tag", "x": 174.0, "y": 0.92, "label": "C=O", "color": "#1E3A8A", "font_size_pt": 17.5},
                {"kind": "peak_tag", "x": 131.5, "y": 1.12, "label": "Ar-C", "color": "#1E3A8A", "font_size_pt": 17.5},
                {"kind": "peak_tag", "x": 64.0, "y": 0.94, "label": "C-O", "color": "#1E3A8A", "font_size_pt": 17.5},
                {"kind": "peak_tag", "x": 18.5, "y": 1.24, "label": "-CH_3", "color": "#1E3A8A", "font_size_pt": 17.5},
            ],
        },
        {
            "mode": "nmr_spectrum", "style_preset": "style_publication_minimal",
            "style_overrides": _open_l(2.0),
            "title": "P9F_Solid_NMR_OpenL", "locale": "en",
            "x_label": "^{13}C Shift \\g(d) (ppm)", "y_label": "Intensity (a.u.)",
            "invert_x": True, "x_limits": [-10.0, 210.0], "y_limits": [-0.05, 1.55], "legend_style": "corner_upper_left",
        },
    )

    # p9_g: dual_x_optical_spectrum (UV-Vis + PL with Photon Energy top-X)
    wl_9g = np.linspace(380.0, 820.0, 221)
    ev_9g = 1239.84193 / wl_9g
    abs_9g = (1.0 / (1.0 + np.exp(-(ev_9g - 2.35) / 0.04))) * 0.78 + 0.24 * np.exp(-0.5 * ((wl_9g - 516.0) / 10.0) ** 2)
    abs_9g = np.clip((abs_9g - abs_9g[-1]) / float(np.max(abs_9g)), 0.0, 1.0)
    pl_9g = np.exp(-0.5 * ((wl_9g - 538.0) / 11.0) ** 2)
    add(
        "p9_g", 9, "demo_v95_uvvis_dualx_ev.jpg",
        {"series": [
            {"name": "UV-Vis Abs.", "color": "#0F766E", "x": np.round(wl_9g, 1).tolist(), "y": np.round(abs_9g, 4).tolist()},
            {"name": "PL Emission", "color": "#B91C1C", "x": np.round(wl_9g, 1).tolist(), "y": np.round(pl_9g, 4).tolist()},
        ]},
        {
            "mode": "dual_x_optical_spectrum", "style_preset": "style_publication_minimal",
            "style_overrides": {"axes": {"frame": "box", "tick_direction": "out", "box_lw_pt": 2.0}},
            "title": "P9G_UVVis_DualX_eV", "locale": "en",
            "x_label": "Wavelength (nm)", "y_label": "Norm. Intensity (a.u.)",
            "x_limits": [380.0, 820.0], "y_limits": [-0.04, 1.22],
            "linked_top_x": {"label": "Photon Energy (eV)", "formula": "1239.84193/x", "major_step": 0.5},
            "legend_style": "corner_upper_right",
        },
    )

    # p9_h: broken_axis_plot (Open-L Ultrafast TAS kinetics)
    t_pre_9h = np.array([-2.0, -0.8, 0.2, 0.8, 1.8, 3.2, 5.5, 8.5, 12.0, 16.5])
    t_post_9h = np.array([150.0, 320.0, 620.0, 1100.0, 1800.0, 2800.0, 4200.0])
    t_9h = np.concatenate([t_pre_9h, t_post_9h])
    gate_9h = 0.5 * (1.0 + np.tanh(t_9h / 0.30))
    pos_9h = np.maximum(t_9h, 0.0)
    y_pass = np.round(gate_9h * (7.0 * np.exp(-pos_9h / 9.5) + 17.8 * np.exp(-pos_9h / 3300.0)) + rng.normal(0.0, 0.18, len(t_9h)), 2)
    y_pris = np.round(gate_9h * (14.2 * np.exp(-pos_9h / 4.2) + 7.5 * np.exp(-pos_9h / 900.0)) + rng.normal(0.0, 0.18, len(t_9h)), 2)
    add(
        "p9_h", 9, "demo_v95_tas_broken_axis_openl.jpg",
        {
            "x_breaks": [{"from": 20.0, "to": 100.0, "position_pct": 48.0, "inc_before": 5.0, "inc_after": 2000.0}],
            "guides": [{"kind": "hline", "value": 0.0, "color": "#94A3B8", "line_style": "dashed"}],
            "series": [
                {"name": "Passivated", "color": "#0F766E", "marker_style": "circle_solid", "marker_size_pt": 6.5, "x": t_9h.tolist(), "y": y_pass.tolist()},
                {"name": "Pristine", "color": "#7C3AED", "marker_style": "circle_open", "marker_size_pt": 6.5, "x": t_9h.tolist(), "y": y_pris.tolist()},
            ],
        },
        {
            "mode": "broken_axis_plot", "style_preset": "style_publication_minimal",
            "style_overrides": _open_l(2.0),
            "title": "P9H_TAS_BrokenX_OpenL", "locale": "en",
            "x_label": "Time Delay (ps)", "y_label": "-\\g(D)A (mOD)",
            "x_limits": [-2.5, 4800.0], "y_limits": [-1.5, 27.0], "legend_style": "corner_upper_right",
        },
    )

    # p9_i: bar_grouped_gradient (Open-L Perovskite efficiency grouped gradient bars)
    add(
        "p9_i", 9, "demo_v95_perovskite_grad_bar_openl.jpg",
        {
            "categories": ["Ctrl.", "+Cs", "+Rb", "+FA/Cs", "Dual-Pass."],
            "series": [{
                "name": "PCE",
                "values": [20.4, 22.1, 23.6, 24.8, 26.2],
                "errors": [0.45, 0.38, 0.35, 0.32, 0.28],
                "bar_colors": ["#64748B", "#0F766E", "#D97706", "#7C3AED", "#B91C1C"],
            }],
        },
        {
            "mode": "bar_grouped_gradient", "style_preset": "style_publication_minimal",
            "style_overrides": _open_l(2.0),
            "title": "P9I_Perovskite_GradBar_OpenL", "locale": "en",
            "x_label": "Device Strategy", "y_label": "PCE (%)", "y_limits": [0.0, 31.0],
            "error_bar": "SD", "show_value_labels": True, "value_format": "{:.1f}", "per_bar_semantic": True,
        },
    )

    # =========================================================================
    # PLATE 10: Arial AI4S & Compute Systems (Cobalt/Cyan/Amber/Magenta, 6 Open-L)
    # =========================================================================

    # p10_a: vector_quiver_field (2D PDE neural operator vorticity + flow vectors)
    gx_10a = np.linspace(-2.0, 2.0, 41)
    gy_10a = np.linspace(-2.0, 2.0, 41)
    gxx, gyy = np.meshgrid(gx_10a, gy_10a)
    _gu, _gv, g_vort = _vortex_pair_velocity(gxx, gyy)
    qx_10a = np.linspace(-1.7, 1.7, 12)
    qy_10a = np.linspace(-1.7, 1.7, 12)
    qxx, qyy = np.meshgrid(qx_10a, qy_10a)
    qu, qv, _qvort = _vortex_pair_velocity(qxx, qyy)
    add(
        "p10_a", 10, "demo_v95_pde_quiver_flow.jpg",
        {
            "matrix_x": np.round(gx_10a, 3).tolist(), "matrix_y": np.round(gy_10a, 3).tolist(), "matrix_z": np.round(g_vort, 3).tolist(),
            "x": np.round(qxx.ravel(), 3).tolist(), "y": np.round(qyy.ravel(), 3).tolist(),
            "u": np.round(qu.ravel(), 3).tolist(), "v": np.round(qv.ravel(), 3).tolist(),
        },
        {
            "mode": "vector_quiver_field", "style_preset": "style_arial_clean",
            "title": "P10A_PDE_Quiver_Flow", "locale": "en",
            "x_label": "X (mm)", "y_label": "Y (mm)", "z_label": "\\omega (s^{-1})",
            "x_limits": [-2.0, 2.0], "y_limits": [-2.0, 2.0], "z_limits": [-3.0, 3.0],
            "equal_aspect": True, "color_scheme": "vik", "vector_color": "#0F172A",
        },
    )

    # p10_b: bubble_4d_scatter (Open-L AI4S Accuracy-Latency-Throughput-Params 4D bubble)
    add(
        "p10_b", 10, "demo_v95_ai4s_pareto_4d_bubble.jpg",
        {
            "x": [1.8, 3.4, 6.2, 10.5, 16.0, 24.5],
            "y": [87.4, 92.8, 95.3, 96.4, 97.1, 97.5],
            "size": [48.0, 92.0, 160.0, 280.0, 440.0, 680.0],
            "color_value": [8.6, 7.9, 6.8, 5.4, 4.1, 2.8],
            "labels": ["Tiny", "Lite", "Equi-S", "Equi-M", "Equi-L", "Giga"],
            "label_offsets": [[0.045, -0.025], [0.050, -0.025], [0.050, -0.030], [-0.015, 0.085], [0.015, -0.080], [-0.075, -0.080]],
            "pareto_frontier": {"name": "Pareto Front", "x": [1.8, 3.4, 6.2, 10.5, 24.5], "y": [87.4, 92.8, 95.3, 96.4, 97.5]},
        },
        {
            "mode": "bubble_4d_scatter", "style_preset": "style_arial_clean",
            "style_overrides": _cs_modern(1.5, grid="xy"),
            "title": "P10B_AI4S_Pareto_4DBubble_OpenL", "locale": "en",
            "x_label": "Latency (ms)", "y_label": "Force Acc. (%)",
            "c_label": "Speedup (x)", "c_limits": [2.0, 9.0], "color_scheme": "viridis",
            "x_limits": [0.0, 29.0], "y_limits": [85.0, 99.8], "legend_style": "corner_lower_right",
        },
    )

    # p10_c: parity_residual_plot (Open-L Distributed strong-scaling residual)
    ngpus = np.array([8.0, 16.0, 32.0, 48.0, 64.0, 96.0, 128.0, 192.0, 256.0, 384.0, 512.0, 768.0, 1024.0])
    ideal_t = ngpus / 8.0
    eff_fac = np.array([1.0, 0.992, 0.984, 0.974, 0.964, 0.950, 0.938, 0.922, 0.908, 0.888, 0.870, 0.844, 0.820])
    meas_t = np.round(ideal_t * eff_fac, 2)
    add(
        "p10_c", 10, "demo_v95_distributed_scaling_residual.jpg",
        {"x": ngpus.tolist(), "y": meas_t.tolist(), "y_fit": ideal_t.tolist()},
        {
            "mode": "parity_residual_plot", "style_preset": "style_arial_clean",
            "style_overrides": _cs_modern(1.5, ["#2563EB", "#0891B2"], grid="xy"),
            "title": "P10C_Scaling_Residual_OpenL", "locale": "en",
            "x_label": "Accelerators (GPUs)", "y_label": "Speedup (x)", "residual_label": "Loss",
            "obs_name": "Measured", "fit_name": "Ideal Linear",
            "marker_size_pt": 7.5, "residual_marker_pt": 6.5,
        },
    )

    # p10_d: matrix_heatmap (Crystal polymorph confusion matrix, Blues)
    add(
        "p10_d", 10, "demo_v95_polymorph_confusion_matrix.jpg",
        {
            "x_labels": ["FCC", "BCC", "HCP", "Diam", "Perov"],
            "y_labels": ["FCC", "BCC", "HCP", "Diam", "Perov"],
            "matrix_z": [
                [0.95, 0.02, 0.02, 0.01, 0.00],
                [0.03, 0.93, 0.01, 0.02, 0.01],
                [0.03, 0.01, 0.94, 0.01, 0.01],
                [0.01, 0.02, 0.00, 0.96, 0.01],
                [0.00, 0.01, 0.01, 0.01, 0.97],
            ],
        },
        {
            "mode": "matrix_heatmap", "style_preset": "style_arial_clean",
            "style_overrides": {"axes": {"ink_color": "#1E293B", "box_lw_pt": 1.2}},
            "title": "P10D_Polymorph_Confusion_Matrix", "locale": "en",
            "x_label": "Predicted", "y_label": "True", "z_label": "",
            "color_stops": ["#F8FAFC", "#BFDBFE", "#60A5FA", "#2563EB", "#1E3A8A"],
            "z_limits": [0.0, 1.0], "equal_aspect": True,
            "show_value_labels": True, "value_format": ".2f",
        },
    )

    # p10_e: roc_pr_curve (Open-L Precision-Recall 300 pts/model)
    y_true_10e = ([0] * 180) + ([1] * 120)
    pr_models = []
    for nm, dmu, col in [("EquiNet", 2.45, "#2563EB"), ("SchNet++", 1.80, "#0891B2"), ("GNN-Base", 1.25, "#D97706"), ("MLP", 0.72, "#C026D3")]:
        zn = _standardized_normal(rng, 180)
        zp = _standardized_normal(rng, 120) + dmu
        probs = 1.0 / (1.0 + np.exp(-np.concatenate([zn, zp])))
        pr_models.append({"name": nm, "color": col, "y_true": y_true_10e, "y_score": np.round(probs, 5).tolist()})
    add(
        "p10_e", 10, "demo_v95_multimodel_pr_curve.jpg",
        {"models": pr_models},
        {
            "mode": "roc_pr_curve", "curve_kind": "pr", "style_preset": "style_arial_clean",
            "style_overrides": _cs_modern(1.5, grid="xy", extra_typo={"legend_pt": 17.5}),
            "title": "P10E_Multimodel_PR_OpenL", "locale": "en",
            "fill_top_model": True, "fill_alpha": 0.09,
            "show_optimal_point": True, "legend_style": "corner_lower_left",
        },
    )

    # p10_f: dumbbell_slope_plot variant lollipop (Open-L bidirectional SHAP attribution)
    add(
        "p10_f", 10, "demo_v95_shap_attribution_lollipop.jpg",
        {"categories": ["Band Gap", "Electroneg.", "Vol./Atom", "Coordination", "d-Band Ctr.", "M-O Bond"], "values": [-0.26, 0.34, -0.14, 0.28, 0.43, -0.21]},
        {
            "mode": "dumbbell_slope_plot", "variant": "lollipop", "style_preset": "style_arial_clean",
            "style_overrides": _cs_modern(1.5, ["#C026D3", "#059669"], grid="x"),
            "title": "P10F_SHAP_Lollipop_OpenL", "locale": "en",
            "x_label": "Mean |SHAP| Impact", "x_limits": [-0.46, 0.70],
        },
    )

    # p10_g: forest_ablation_plot (Open-L Model Ablation Forest Plot)
    add(
        "p10_g", 10, "demo_v95_ablation_forest_openl.jpg",
        {"items": [
            {"name": "Full Model", "estimate": 0.000, "ci_low": -0.006, "ci_high": 0.006, "color": "#1E3A8A"},
            {"name": "- Equivariance", "estimate": -0.022, "ci_low": -0.031, "ci_high": -0.013, "color": "#2563EB"},
            {"name": "- Long Range", "estimate": -0.038, "ci_low": -0.049, "ci_high": -0.027, "color": "#0891B2"},
            {"name": "- Stress Loss", "estimate": -0.056, "ci_low": -0.068, "ci_high": -0.044, "color": "#059669"},
            {"name": "- Pretrain", "estimate": -0.078, "ci_low": -0.092, "ci_high": -0.064, "color": "#D97706"},
            {"name": "MLP Baseline", "estimate": -0.098, "ci_low": -0.115, "ci_high": -0.081, "color": "#C026D3"},
        ]},
        {
            "mode": "forest_ablation_plot", "style_preset": "style_arial_clean",
            "style_overrides": _cs_modern(1.5, grid="x"),
            "title": "P10G_Ablation_Forest_OpenL", "locale": "en",
            "x_label": "\\g(D)R^2 (95% CI)", "x_limits": [-0.132, 0.165], "y_label": "",
            "null_value": 0.0, "value_format": "{:+.3f}", "show_ci_text": True,
        },
    )

    # p10_h: polar_radar_plot subtype radar (6-axis AI4S benchmark radar)
    add(
        "p10_h", 10, "demo_v95_multimodel_radar.jpg",
        {
            "categories": ["Force Acc.", "OOD Gen.", "Throughput", "Calib.", "Data Eff.", "Symmetry"],
            "series": [
                {"name": "EquiNet (Ours)", "y": [0.95, 0.90, 0.85, 0.92, 0.89, 0.96], "color": "#2563EB", "fill_alpha": 0.26},
                {"name": "SchNet++", "y": [0.82, 0.71, 0.88, 0.76, 0.69, 0.74], "color": "#0891B2", "fill_alpha": 0.22},
                {"name": "GNN Base", "y": [0.68, 0.55, 0.75, 0.64, 0.53, 0.52], "color": "#D97706", "fill_alpha": 0.18},
            ],
        },
        {
            "mode": "polar_radar_plot", "subtype": "radar", "style_preset": "style_arial_clean",
            "title": "P10H_Multimodel_Radar", "locale": "en", "r_limits": [0.0, 1.0], "fill_alpha": 0.24,
        },
    )

    # p10_i: bar_stacked (Open-L Inference Latency Breakdown Stacked Bar — clean borderless modern bars)
    add(
        "p10_i", 10, "demo_v95_inference_latency_stack.jpg",
        {
            "categories": ["Tiny", "Lite", "Net-S", "Net-M", "Net-L"],
            "stacks": [
                {"name": "Neighbor Graph", "values": [0.4, 0.7, 1.2, 1.9, 2.8], "color": "#1E3A8A"},
                {"name": "MP Layers", "values": [0.8, 1.6, 3.1, 5.2, 8.1], "color": "#0891B2"},
                {"name": "Readout Grad.", "values": [0.4, 0.8, 1.4, 2.4, 3.6], "color": "#D97706"},
                {"name": "Comm. Sync.", "values": [0.2, 0.3, 0.5, 1.0, 1.5], "color": "#C026D3"},
            ],
        },
        {
            "mode": "bar_stacked", "style_preset": "style_arial_clean",
            "style_overrides": _cs_modern(1.5, grid="y", bar_border_lw_pt=0.0, pastel_fill_weight=0.86),
            "title": "P10I_Inference_Latency_Stack_OpenL", "locale": "en",
            "x_label": "Model Variant", "y_label": "Latency (ms)", "legend_style": "interior_top",
        },
    )

    # =========================================================================
    # PLATE 11: Arial Biomed & Climate (Nature/Cell Teal/Coral/Sage/Lavender, 7 Open-L)
    # =========================================================================

    # p11_a: kaplan_meier_plot (Open-L 3-arm survival + Risk Table)
    n_arm = 48
    km_groups = []
    for nm, scale_t, shape_k, col in [("Immuno", 44.0, 1.65, "#0E8A8A"), ("Targeted", 30.0, 1.50, "#8B6BB8"), ("Control", 19.5, 1.38, "#E06C75")]:
        u = np.clip(rng.uniform(0.03, 0.97, size=n_arm), 1e-4, 0.999)
        t_fail = scale_t * np.power(-np.log(u), 1.0 / shape_k)
        t_cens = rng.uniform(14.0, 42.0, size=n_arm)
        t_cens[:10] = 36.0
        km_groups.append({"name": nm, "color": col, "time": np.round(np.minimum(np.minimum(t_fail, t_cens), 36.0), 2).tolist(), "event": ((t_fail <= t_cens) & (t_fail <= 36.0)).astype(int).tolist()})
    add(
        "p11_a", 11, "demo_v95_clinical_km_openl.jpg",
        {"groups": km_groups},
        {
            "mode": "kaplan_meier_plot", "style_preset": "style_arial_clean",
            "style_overrides": {**_open_l(1.8), "typography": {"legend_pt": 15.5}},
            "title": "P11A_Clinical_KM_OpenL", "locale": "en",
            "x_label": "Time (months)", "y_label": "Survival Prob.",
            "x_limits": [0.0, 36.0], "y_limits": [0.0, 1.20], "x_major_step": 6.0,
            "risk_times": [0.0, 6.0, 12.0, 18.0, 24.0, 30.0, 36.0],
            "show_ci": True, "show_censor": True, "show_risk_table": True, "legend_style": "interior_top",
        },
    )

    # p11_b: dose_response_4pl (Open-L 3-compound 4PL + IC50 guides)
    concs_11b = np.geomspace(0.1, 10000.0, 8)
    s_4pl = []
    for nm, btm, top_v, ic50, col in [("Lead A", 4.5, 99.5, 16.0, "#0E8A8A"), ("Analog B", 5.2, 99.4, 145.0, "#8B6BB8"), ("Control", 6.0, 99.8, 920.0, "#E06C75")]:
        mc = btm + (top_v - btm) / (1.0 + np.power(concs_11b / ic50, 1.08))
        reps = np.clip(mc[:, None] + rng.normal(0.0, 1.5, size=(len(concs_11b), 3)), 0.5, 103.0)
        s_4pl.append({"name": nm, "color": col, "x": np.round(concs_11b, 4).tolist(), "y": np.round(np.mean(reps, axis=1), 2).tolist(), "y_err": np.round(np.std(reps, axis=1, ddof=1), 2).tolist()})
    add(
        "p11_b", 11, "demo_v95_dose_4pl_openl.jpg",
        {"series": s_4pl},
        {
            "mode": "dose_response_4pl", "style_preset": "style_arial_clean",
            "style_overrides": {**_open_l(1.8), "typography": {"legend_pt": 18.0}},
            "title": "P11B_Dose_4PL_OpenL", "locale": "en",
            "x_label": "Concentration (nM)", "y_label": "Viability (%)", "y_limits": [0.0, 160.0],
            "error_bar": "SD", "ci_level": 0.95, "show_ic50_guides": True,
        },
    )

    # p11_c: stat_violin_raincloud (Open-L single-cell subpopulation violin + raincloud)
    sc_groups = {
        nm: np.round(mu + sd * _standardized_normal(rng, 42), 3).tolist()
        for nm, mu, sd in [("Naive T", 4.85, 0.72), ("Memory T", 5.95, 0.78), ("Effector", 7.25, 0.84), ("Exhausted", 6.35, 0.80)]
    }
    add(
        "p11_c", 11, "demo_v95_singlecell_violin_openl.jpg",
        {"groups": sc_groups},
        {
            "mode": "stat_violin_raincloud", "style_preset": "style_arial_clean",
            "style_overrides": _open_l(1.8, ["#0E8A8A", "#5B9A68", "#E5A93C", "#E06C75"]),
            "title": "P11C_SingleCell_Violin_OpenL", "locale": "en",
            "x_label": "T-Cell Subtype", "y_label": "Cytotoxic Score (a.u.)",
            "show_stats": True, "hide_ns": True, "max_brackets": 3,
        },
    )

    # p11_d: stat_bar_dot_sig (Open-L cohort biomarker bar + jitter dot + sig brackets)
    bm_groups = {
        nm: np.round(mu + 0.21 * _standardized_normal(rng, 8), 3).tolist()
        for nm, mu in [("Healthy", 1.00), ("Early", 1.38), ("Prog.", 1.56), ("Treated", 1.18)]
    }
    add(
        "p11_d", 11, "demo_v95_biomarker_bardot_sig_openl.jpg",
        {"groups": bm_groups},
        {
            "mode": "stat_bar_dot_sig", "style_preset": "style_arial_clean",
            "style_overrides": _open_l(1.8, ["#0E8A8A", "#5B9A68", "#E06C75", "#8B6BB8"]),
            "title": "P11D_Biomarker_BarDot_OpenL", "locale": "en",
            "x_label": "Clinical Cohort", "y_label": "Rel. Expression (fold)",
            "error_bar": "SD", "hide_ns": True, "max_brackets": 3,
        },
    )

    # p11_e: volcano_plot (Open-L RNA-seq DEG volcano)
    fc_bg = np.clip(np.concatenate([rng.normal(0.0, 0.65, 720), rng.normal(-1.60, 0.50, 137), rng.normal(1.62, 0.52, 137)]), -3.5, 3.5)
    nlp_bg = np.clip(0.45 * (np.abs(fc_bg) ** 1.4) + rng.gamma(1.25, 0.50, size=len(fc_bg)), 0.04, 4.2)
    hits_11e = [("SOX9", -3.70, 9.2), ("CXCL10", -3.30, 7.3), ("FOXP3", -2.95, 5.6), ("VEGFA", 3.75, 9.5), ("MMP9", 3.35, 7.7), ("IL6", 3.05, 5.8)]
    all_g = [f"G_{i+1:04d}" for i in range(len(fc_bg))] + [h[0] for h in hits_11e]
    all_fc = np.round(np.concatenate([fc_bg, [h[1] for h in hits_11e]]), 4)
    all_fdr = np.power(10.0, -np.concatenate([nlp_bg, [h[2] for h in hits_11e]]))
    add(
        "p11_e", 11, "demo_v95_deg_volcano_openl.jpg",
        {"genes": all_g, "log2fc": all_fc.tolist(), "fdr": np.round(all_fdr, 12).tolist()},
        {
            "mode": "volcano_plot", "style_preset": "style_arial_clean",
            "style_overrides": _open_l(1.8),
            "title": "P11E_DEG_Volcano_OpenL", "locale": "en",
            "x_label": "log_2 Fold Change", "y_label": "-log_{10}(FDR)",
            "fc_cutoff": 1.0, "p_cutoff": 0.01, "top_n_labels": 6,
            "highlight_genes": [h[0] for h in hits_11e],
            "down_color": "#0E8A8A", "ns_color": "#CBD5E1", "up_color": "#E06C75", "x_limits": [-4.6, 4.6],
        },
    )

    # p11_f: chart_grammar (Open-L Bland-Altman assay agreement)
    x_11f = np.linspace(12.0, 96.0, 28)
    y_11f = np.round(rng.normal(0.45, 2.20, size=len(x_11f)), 2)
    bias_ba = round(float(np.mean(y_11f)), 2)
    sd_ba = float(np.std(y_11f, ddof=1))
    loa_hi, loa_lo = round(bias_ba + 1.96 * sd_ba, 2), round(bias_ba - 1.96 * sd_ba, 2)
    add(
        "p11_f", 11, "demo_v95_bland_altman_agreement.jpg",
        {
            "layers": [{
                "layer_id": "bland_altman", "mark": "line_scatter",
                "series": [
                    {"name": "95% LoA", "x": [8.0, 100.0], "y": [bias_ba, bias_ba], "y_low": [loa_lo, loa_lo], "y_high": [loa_hi, loa_hi], "color": "#5EEAD4", "line_style": "none", "marker_style": "none", "skip_legend": True},
                    {"name": f"Assay Diff. (Bias {bias_ba:+.2f})", "x": np.round(x_11f, 2).tolist(), "y": y_11f.tolist(), "color": "#0E8A8A", "line_style": "none", "marker_style": "circle_solid", "marker_size_pt": 7.5},
                ],
            }],
            "guides": [
                {"kind": "hline", "value": bias_ba, "label": "Bias", "color": "#1E293B", "line_style": "solid"},
                {"kind": "hline", "value": loa_hi, "label": f"+1.96 SD ({loa_hi:+.2f})", "color": "#E06C75", "line_style": "dashed"},
                {"kind": "hline", "value": loa_lo, "label": f"-1.96 SD ({loa_lo:+.2f})", "color": "#E06C75", "line_style": "dashed"},
            ],
        },
        {
            "mode": "chart_grammar", "style_preset": "style_arial_clean",
            "style_overrides": _open_l(1.8),
            "title": "P11F_Bland_Altman_OpenL", "locale": "en",
            "x_label": "Mean Assay (mg L^{-1})", "y_label": "Diff. (A - B, mg L^{-1})",
            "x_limits": [8.0, 100.0], "y_limits": [-6.5, 8.8], "legend_style": "interior_top",
        },
    )

    # p11_g: multi_track_profile (Ocean CTD 3-track vertical depth profile)
    depths_11g = np.array([0.0, 10.0, 20.0, 30.0, 38.0, 47.0, 56.0, 65.0, 80.0, 100.0, 125.0, 150.0, 175.0, 200.0])
    sig_th = 1.0 / (1.0 + np.exp((depths_11g - 47.5) / 8.5))
    temp_11g = 10.2 + 15.4 * sig_th - 0.012 * np.maximum(depths_11g - 65.0, 0.0) + rng.normal(0.0, 0.14, len(depths_11g))
    sal_11g = 35.12 - 0.96 * sig_th + 0.0012 * np.maximum(depths_11g - 65.0, 0.0) + rng.normal(0.0, 0.018, len(depths_11g))
    do_11g = 122.0 + 96.0 / (1.0 + np.exp((depths_11g - 58.0) / 14.0)) + 18.0 * np.exp(-0.5 * ((depths_11g - 26.0) / 11.0) ** 2)
    add(
        "p11_g", 11, "demo_v95_ocean_multitrack.jpg",
        {
            "horizons": [{"depth_start": 30.0, "depth_end": 65.0, "label": "Thermocline", "color": "#CCFBF1"}],
            "tracks": [
                {"name": "Temp.", "x_label": "Temp. (°C)", "color": "#E06C75", "x_limits": [7.5, 27.5], "x": np.round(temp_11g, 2).tolist(), "depth": depths_11g.tolist()},
                {"name": "Salinity", "x_label": "Salinity (PSU)", "color": "#0E8A8A", "x_limits": [33.85, 35.45], "x": np.round(sal_11g, 3).tolist(), "depth": depths_11g.tolist()},
                {"name": "DO", "x_label": "DO (\\g(m)mol/kg)", "color": "#8B6BB8", "x_limits": [60.0, 245.0], "x": np.round(do_11g, 1).tolist(), "depth": depths_11g.tolist()},
            ],
        },
        {
            "mode": "multi_track_profile", "style_preset": "style_arial_clean",
            "title": "P11G_Ocean_Multitrack", "locale": "en",
            "depth_label": "Depth (m)", "depth_invert": True, "depth_limits": [0.0, 200.0],
        },
    )

    # p11_h: polar_radar_plot subtype polar (Monsoon angular flux rose/pattern)
    th_11h = np.linspace(0.0, 360.0, 181)
    rad_11h = np.deg2rad(th_11h)
    add(
        "p11_h", 11, "demo_v95_monsoon_polar.jpg",
        {"series": [
            {"name": "Summer Flux", "color": "#E06C75", "line_style": "solid", "line_width_pt": 3.0, "marker_style": "none", "theta": np.round(th_11h, 1).tolist(), "r": np.round(0.25 + 0.72 * (np.cos(rad_11h - 0.9) ** 4), 4).tolist()},
            {"name": "Winter Flux", "color": "#0E8A8A", "line_style": "solid", "line_width_pt": 3.0, "marker_style": "none", "theta": np.round(th_11h, 1).tolist(), "r": np.round(0.18 + 0.64 * (np.cos(rad_11h + 2.1) ** 4), 4).tolist()},
        ]},
        {
            "mode": "polar_radar_plot", "subtype": "polar", "style_preset": "style_arial_clean",
            "title": "P11H_Monsoon_Polar", "locale": "en", "y_label": "Norm. Wind Flux", "r_limits": [0.0, 1.0],
        },
    )

    # p11_i: chart_grammar (Open-L SSP Multi-Scenario Climate Uncertainty Bands)
    yr_11i = np.linspace(1980.0, 2100.0, 25)
    t_rel = np.maximum(0.0, (yr_11i - 1980.0) / 120.0)
    ssp1_m = 0.25 + 1.45 * t_rel - 0.35 * (t_rel ** 2)
    ssp2_m = 0.25 + 2.25 * (t_rel ** 1.15)
    ssp5_m = 0.25 + 4.35 * (t_rel ** 1.45)
    add(
        "p11_i", 11, "demo_v95_ssp_climate_bands_openl.jpg",
        {
            "layers": [{"layer_id": "ssp", "mark": "line_scatter", "series": [
                {"name": "SSP1-2.6", "x": yr_11i.tolist(), "y": np.round(ssp1_m, 3).tolist(), "y_low": np.round(ssp1_m - (0.14 + 0.28 * t_rel), 3).tolist(), "y_high": np.round(ssp1_m + (0.14 + 0.28 * t_rel), 3).tolist(), "color": "#0E8A8A", "line_width_pt": 2.6, "marker_style": "none"},
                {"name": "SSP2-4.5", "x": yr_11i.tolist(), "y": np.round(ssp2_m, 3).tolist(), "y_low": np.round(ssp2_m - (0.16 + 0.40 * t_rel), 3).tolist(), "y_high": np.round(ssp2_m + (0.16 + 0.40 * t_rel), 3).tolist(), "color": "#E5A93C", "line_width_pt": 2.6, "marker_style": "none"},
                {"name": "SSP5-8.5", "x": yr_11i.tolist(), "y": np.round(ssp5_m, 3).tolist(), "y_low": np.round(ssp5_m - (0.18 + 0.62 * t_rel), 3).tolist(), "y_high": np.round(ssp5_m + (0.18 + 0.62 * t_rel), 3).tolist(), "color": "#E06C75", "line_width_pt": 2.6, "marker_style": "none"},
            ]}],
            "guides": [{"kind": "hline", "value": 1.5, "label": "1.5 °C", "color": "#64748B", "line_style": "dashed"}],
        },
        {
            "mode": "chart_grammar", "style_preset": "style_arial_clean",
            "style_overrides": _open_l(1.8),
            "title": "P11I_SSP_Climate_Bands_OpenL", "locale": "en",
            "x_label": "Year", "y_label": "Warming Anomaly (°C)",
            "x_limits": [1980.0, 2100.0], "y_limits": [0.0, 5.5], "legend_style": "corner_upper_left",
        },
    )

    return entries


def build_part7_specs() -> List[Dict[str, Any]]:
    """Return merged `(jpg, config)` specs for standalone deterministic CLI reproduction."""
    return [{"jpg": e["jpg"], "config": {**e["data"], **e["cfg"]}} for e in build_part7_entries()]


def generate_part7(
    gallery_dir: Path = GALLERY_DIR,
    max_width_px: int = 2200,
    only_files: List[str] | None = None,
    *,
    skip_origin: bool = False,
    reuse_session: bool = False,
) -> List[Path]:
    """Render Part 7 showcase figures cleanly into `assets/gallery/demo_v95_*.jpg`."""
    import contextlib
    import origin_builder as ob

    gallery_dir = Path(gallery_dir).resolve()
    gallery_dir.mkdir(parents=True, exist_ok=True)
    filter_set = set(only_files) if only_files else None
    specs = build_part7_specs()
    outputs: List[Path] = []
    ctx_mgr = ob.shared_origin_session() if (reuse_session and not skip_origin) else contextlib.nullcontext()
    with ctx_mgr:
        for item in specs:
            if filter_set is not None and item["jpg"] not in filter_set:
                continue
            with tempfile.TemporaryDirectory(prefix="sciorigin_p7_") as td_s:
                td = Path(td_s)
                cfg = dict(item["config"])
                cfg["output_dir"] = str(td / "out")
                cfg_p = td / "config.json"
                cfg_p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
                res = rp.cmd_run_config(cfg_p, skip_origin=skip_origin)
                if res.get("status") != "success":
                    raise RuntimeError(f"Failed rendering {item['jpg']}: {res}")
                tif_candidates = sorted((td / "out").rglob("*.tif"))
                png_candidates = sorted((td / "out").rglob("*.png"))
                src_raster = tif_candidates[0] if tif_candidates else (png_candidates[0] if png_candidates else None)
                if src_raster is None:
                    raise FileNotFoundError(f"No primary raster produced for {item['jpg']}")
                if src_raster.suffix.lower() in (".tif", ".tiff"):
                    oc.trim_raster_uniform_pad(src_raster, 20, expected_dpi=300)
                out_jpg = gallery_dir / item["jpg"]
                with Image.open(src_raster) as im:
                    rgb = im.convert("RGB")
                    if rgb.width > max_width_px:
                        nh = max(1, int(round(rgb.height * (max_width_px / float(rgb.width)))))
                        rgb = rgb.resize((max_width_px, nh), Image.Resampling.LANCZOS)
                    rgb.save(out_jpg, format="JPEG", quality=92, subsampling=0, optimize=True)
                outputs.append(out_jpg)
    return outputs


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reproduce Part 7 v9.5 OpenCode MCP showcase figures.")
    parser.add_argument("--gallery-dir", type=Path, default=GALLERY_DIR)
    parser.add_argument("--reuse-session", action="store_true")
    parser.add_argument("--skip-origin", action="store_true")
    parser.add_argument("--only", nargs="*", default=None)
    args = parser.parse_args(argv)
    generate_part7(args.gallery_dir, only_files=args.only, skip_origin=bool(args.skip_origin), reuse_session=bool(args.reuse_session))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
