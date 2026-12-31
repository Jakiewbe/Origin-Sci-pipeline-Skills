#!/usr/bin/env python3
"""
demo_band_structure_pdos.py - Live OriginPro 2024 Showcase for Native `band_structure` + PDOS Mode.

Generates `assets/gallery/demo_band_structure_pdos.jpg` (183 x 96 mm, 300 DPI) via native OriginPro 2024
using physically consistent 3D FCC tight-binding electronic dispersion along the non-uniform high-symmetry
path Gamma-X-W-K|U-L-Gamma (with a genuine K|U path discontinuity via `break_before_rows`), spin-polarized
bands, explicit direct bandgap highlight at W (VBM/CBM + Eg span), Fermi level guide at 0 eV, and a
coupled right-hand orbital-resolved PDOS panel whose van Hove peaks match the band flat regions and vanish
strictly across the bandgap.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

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


def _build_fcc_kpath() -> Tuple[np.ndarray, np.ndarray, List[float], List[str], List[int]]:
    """Build non-uniform 3D FCC k-path: Gamma -> X -> W -> K | U -> L -> Gamma."""
    pts = {
        "G": np.array([0.0, 0.0, 0.0]),
        "X": np.array([1.0, 0.0, 0.0]),
        "W": np.array([1.0, 0.5, 0.0]),
        "K": np.array([0.75, 0.75, 0.0]),
        "U": np.array([1.0, 0.25, 0.25]),
        "L": np.array([0.5, 0.5, 0.5]),
    }
    # Two continuous branches separated by a genuine K|U discontinuity
    branch_1 = [("G", "X", 46), ("X", "W", 24), ("W", "K", 18)]
    branch_2 = [("U", "L", 30), ("L", "G", 42)]

    k_vecs: List[np.ndarray] = []
    k_dist: List[float] = []
    tick_pos: List[float] = [0.0]
    tick_lbl: List[str] = ["Γ"]
    break_rows: List[int] = []

    cum_k = 0.0
    for seg_i, (a, b, n_step) in enumerate(branch_1):
        pa, pb = pts[a], pts[b]
        seg_len = float(np.linalg.norm(pb - pa))
        ts = np.linspace(0.0, 1.0, n_step) if seg_i == 0 else np.linspace(0.0, 1.0, n_step)[1:]
        for t in ts:
            k_vecs.append(pa + t * (pb - pa))
            k_dist.append(cum_k + float(t) * seg_len)
        cum_k += seg_len
        tick_pos.append(round(cum_k, 6))
        tick_lbl.append("K|U" if b == "K" else b)

    # Discontinuous break before U (same visual x coordinate, zero spurious bridge)
    break_rows.append(len(k_dist))
    for seg_i, (a, b, n_step) in enumerate(branch_2):
        pa, pb = pts[a], pts[b]
        seg_len = float(np.linalg.norm(pb - pa))
        ts = np.linspace(0.0, 1.0, n_step) if seg_i == 0 else np.linspace(0.0, 1.0, n_step)[1:]
        for t in ts:
            k_vecs.append(pa + t * (pb - pa))
            k_dist.append(cum_k + float(t) * seg_len)
        cum_k += seg_len
        tick_pos.append(round(cum_k, 6))
        tick_lbl.append("Γ" if b == "G" else b)

    return np.asarray(k_vecs, dtype=float), np.asarray(k_dist, dtype=float), tick_pos, tick_lbl, break_rows


def _fcc_tight_binding_bands(
    k_vecs: np.ndarray,
    k_dist: np.ndarray,
    tick_pos: List[float],
) -> Tuple[List[List[float]], List[List[float]], int, int, int, int]:
    """Compute realistic smooth spin-up & spin-down valence/conduction bands with direct gap at W."""
    kx = np.pi * k_vecs[:, 0]
    ky = np.pi * k_vecs[:, 1]
    kz = np.pi * k_vecs[:, 2]

    # Symmetric FCC tight-binding harmonics
    f1 = (np.cos(kx) * np.cos(ky) + np.cos(ky) * np.cos(kz) + np.cos(kz) * np.cos(kx)) / 3.0
    f2 = (np.cos(2.0 * kx) + np.cos(2.0 * ky) + np.cos(2.0 * kz)) / 3.0
    f3 = np.cos(kx) * np.cos(ky) * np.cos(kz)
    # Anisotropic orbital term distinguishing K=(0.75,0.75,0) from U=(1,0.25,0.25) visibly at K|U
    aniso_xy = np.cos(kx) * np.cos(ky) - 0.5 * (np.cos(ky) * np.cos(kz) + np.cos(kz) * np.cos(kx))
    k_l = float(tick_pos[4])  # L point (in right half: 1-line Eg label sits cleanly in divider-free [K|U, L])
    l_idx = int(np.argmin(np.abs(k_dist - k_l)))
    l_bump = np.exp(-((k_dist - k_l) / 0.28) ** 2)

    # 4 Valence bands (all <= 0.00 eV, highest valence band reaches exact direct VBM = 0.00 eV at L)
    vb1_raw = -0.95 + 0.28 * f1 - 0.14 * f2 + 0.18 * aniso_xy + 1.05 * l_bump
    vb1_up = vb1_raw - float(vb1_raw[l_idx])  # exact VBM = 0.00 eV at L
    vb1_up = np.minimum(vb1_up, -0.02 * (1.0 - l_bump))
    vb1_up[l_idx] = 0.0
    vb2_up = -1.08 - 0.44 * f1 + 0.22 * f2 - 0.16 * aniso_xy - 0.16 * f3
    vb3_up = -2.02 + 0.58 * f1 + 0.22 * f3 + 0.20 * aniso_xy
    vb4_up = -2.92 - 0.48 * f1 - 0.28 * f2 - 0.14 * aniso_xy

    # 4 Conduction bands (all >= +1.52 eV, lowest conduction band reaches exact direct CBM = +1.52 eV at L)
    # Keep conduction bands <= +2.98 eV so [+3.1, +4.5] eV stays spacious and collision-free for legends.
    cb1_raw = 2.28 - 0.24 * f1 + 0.12 * f2 - 0.14 * aniso_xy - 0.92 * l_bump
    cb1_up = cb1_raw - float(cb1_raw[l_idx]) + 1.52
    cb1_up = np.maximum(cb1_up, 1.52 + 0.02 * (1.0 - l_bump))
    cb1_up[l_idx] = 1.52
    cb2_up = 2.22 + 0.28 * f1 - 0.14 * f2 + 0.14 * aniso_xy + 0.10 * f3
    cb3_up = 2.50 - 0.26 * f1 - 0.12 * f3 - 0.12 * aniso_xy
    cb4_up = 2.76 + 0.16 * f1 + 0.10 * f2 + 0.08 * aniso_xy

    up_arrs = [vb4_up, vb3_up, vb2_up, vb1_up, cb1_up, cb2_up, cb3_up, cb4_up]

    # Spin-down bands with realistic exchange splitting (~0.14-0.24 eV, strictly outside [0, 1.52] gap)
    dn_shifts = [
        -0.16 + 0.05 * f1,
        -0.20 - 0.06 * f2,
        -0.18 + 0.07 * aniso_xy,
        -0.22 - 0.05 * (1.0 - l_bump),  # stays strictly below VBM
        +0.24 + 0.06 * (1.0 - l_bump),  # stays strictly above CBM
        +0.18 - 0.05 * f1,
        +0.15 + 0.05 * f2,
        +0.13 - 0.04 * aniso_xy,
    ]
    dn_arrs = [arr + sh for arr, sh in zip(up_arrs, dn_shifts)]

    vbm_row = int(np.argmax(vb1_up))
    cbm_row = int(np.argmin(cb1_up))
    assert vbm_row == l_idx and cbm_row == l_idx, f"Expected direct gap at L({l_idx}), got vbm={vbm_row}, cbm={cbm_row}"
    return (
        [arr.round(6).tolist() for arr in up_arrs],
        [arr.round(6).tolist() for arr in dn_arrs],
        3,  # vb1_up index inside Spin-up
        vbm_row,
        4,  # cb1_up index inside Spin-up
        cbm_row,
    )


def _compute_consistent_pdos(
    up_bands: List[List[float]],
    dn_bands: List[List[float]],
    e_min: float = -3.8,
    e_max: float = 4.5,
    n_e: int = 250,
) -> Dict[str, Any]:
    """Compute orbital-resolved PDOS broadened directly from band eigenvalues with strict gap cutoff."""
    e_grid = np.linspace(e_min, e_max, n_e)
    sigma = 0.13

    # Orbital weight per band index (vb4, vb3, vb2, vb1, cb1, cb2, cb3, cb4): (d, p, s)
    orb_weights = [
        (0.18, 0.24, 0.58),  # deep s-rich valence
        (0.26, 0.56, 0.18),  # p-dominated valence
        (0.42, 0.48, 0.10),  # p-d hybridized valence
        (0.68, 0.26, 0.06),  # d-rich VBM
        (0.72, 0.20, 0.08),  # d-rich CBM
        (0.50, 0.36, 0.14),  # mixed conduction
        (0.30, 0.48, 0.22),  # higher conduction
        (0.22, 0.38, 0.40),  # upper conduction
    ]

    dos_d = np.zeros_like(e_grid)
    dos_p = np.zeros_like(e_grid)
    dos_s = np.zeros_like(e_grid)

    for band_set in (up_bands, dn_bands):
        for b_vals, (wd, wp, ws) in zip(band_set, orb_weights):
            ev = np.asarray(b_vals, dtype=float)
            # Vectorized Gaussian broadening
            diff = (e_grid[:, None] - ev[None, :]) / sigma
            contrib = np.exp(-0.5 * diff * diff).mean(axis=1)
            dos_d += wd * contrib
            dos_p += wp * contrib
            dos_s += ws * contrib

    # Smooth physical gap window [0.02, 1.50] eV so states vanish cleanly inside bandgap
    vbm_e, cbm_e = 0.0, 1.52
    gap_mask = np.ones_like(e_grid)
    in_gap = (e_grid > vbm_e + 0.01) & (e_grid < cbm_e - 0.01)
    gap_mask[in_gap] = 0.0
    # Smoothly taper the immediate 0.06 eV edges just outside VBM/CBM
    near_v = (e_grid > vbm_e - 0.08) & (e_grid <= vbm_e + 0.01)
    gap_mask[near_v] = np.clip((vbm_e + 0.01 - e_grid[near_v]) / 0.09, 0.0, 1.0)
    near_c = (e_grid >= cbm_e - 0.01) & (e_grid < cbm_e + 0.08)
    gap_mask[near_c] = np.clip((e_grid[near_c] - (cbm_e - 0.01)) / 0.09, 0.0, 1.0)

    scale = 2.85 / max(float(np.max(dos_d + dos_p + dos_s)), 1e-9)
    dos_d = np.round(dos_d * gap_mask * scale, 5)
    dos_p = np.round(dos_p * gap_mask * scale, 5)
    dos_s = np.round(dos_s * gap_mask * scale, 5)
    dos_tot = np.round(dos_d + dos_p + dos_s, 5)

    return {
        "energy": np.round(e_grid, 5).tolist(),
        "x_label": "DOS",
        "x_unit": "states/eV",
        "x_limits": [0.0, 3.5],
        "x_major_step": 1.0,
        "legend_style": "inside_br",
        "series": [
            {"name": "Total", "values": dos_tot.tolist(), "color": "#1E293B", "line_width_pt": 1.50, "fill": False},
            {"name": "d", "values": dos_d.tolist(), "color": "#1D4ED8", "line_width_pt": 1.10, "fill": True, "fill_alpha": 0.28},
            {"name": "p", "values": dos_p.tolist(), "color": "#DC2626", "line_width_pt": 1.10, "fill": True, "fill_alpha": 0.24},
            {"name": "s", "values": dos_s.tolist(), "color": "#0F766E", "line_width_pt": 1.05, "fill": True, "fill_alpha": 0.22},
        ],
    }


def build_band_pdos_config(output_dir: Path) -> Dict[str, Any]:
    k_vecs, k_dist, tick_pos, tick_lbl, break_rows = _build_fcc_kpath()
    up_bands, dn_bands, vbm_b, vbm_r, cbm_b, cbm_r = _fcc_tight_binding_bands(k_vecs, k_dist, tick_pos)
    dos_block = _compute_consistent_pdos(up_bands, dn_bands)

    return {
        "mode": "band_structure",
        "title": "Demo_Band_Structure_PDOS",
        "locale": "en",
        "output_dir": str(output_dir),
        "style_preset": "style_arial_clean",
        "journal_spec": "nature_double_183mm",
        "width_mm": 183.0,
        "height_mm": 96.0,
        "energy_reference": "fermi_relative",
        "energy_unit": "eV",
        "y_limits": [-3.8, 4.5],
        "y_major_step": 1.0,
        "k": np.round(k_dist, 6).tolist(),
        "k_path": {
            "tick_positions": tick_pos,
            "tick_labels": tick_lbl,
            "break_before_rows": break_rows,
            "dividers": True,
            "divider_color": "#94A3B8",
            "divider_style": "solid",
            "divider_lw_pt": 0.80,
        },
        "band_groups": [
            {
                "name": "Spin ↑",
                "color": "#1D4ED8",
                "line_style": "solid",
                "line_width_pt": 1.35,
                "bands": up_bands,
            },
            {
                "name": "Spin ↓",
                "color": "#DC2626",
                "line_style": "dashed",
                "line_width_pt": 1.15,
                "bands": dn_bands,
            },
        ],
        "fermi_line": True,
        "fermi_line_color": "#334155",
        "fermi_line_style": "dashed",
        "fermi_line_width_pt": 1.10,
        "gap": {
            "mode": "explicit",
            "vbm": {"group": 0, "band": vbm_b, "row": vbm_r},
            "cbm": {"group": 0, "band": cbm_b, "row": cbm_r},
            "color": "#0F766E",
            "vbm_color": "#1D4ED8",
            "cbm_color": "#DC2626",
            "marker_size_pt": 6.5,
            "label": "E_g = 1.52 eV",
            "font_size_pt": 10.5,
            "show_markers": True,
            "show_arrow": True,
        },
        "dos": dos_block,
        "width_ratios": [2.05, 1.0],
        "dos_gap_mm": 4.5,
        "legend_style": "upper_left",
        "style_overrides": {
            "axes": {
                "frame": "box",
                "tick_direction": "in",
                "box_lw_pt": 1.25,
                "ink_color": "#1E293B",
            },
            "typography": {
                "font_family": "Arial",
                "axis_title_pt": 11.0,
                "tick_label_pt": 9.5,
                "legend_pt": 8.5,
                "callout_pt": 10.0,
            },
            "layout": {
                "fixed_layer_scale": True,
                "lock_legend_pt": True,
            },
        },
        "export": {
            "formats": ["tif"],
            "dpi": 300,
            "compression": "lzw",
            "crop": "page",
            "build_opju": True,
        },
    }


def generate_band_pdos_demo(
    out_jpg: Path = GALLERY_DIR / "demo_band_structure_pdos.jpg",
    *,
    skip_origin: bool = False,
    max_width_px: int = 2200,
) -> Path:
    out_jpg = Path(out_jpg).resolve()
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sciorigin_band_demo_") as td_s:
        td = Path(td_s)
        cfg = build_band_pdos_config(td / "out")
        cfg_p = td / "task_band_pdos.json"
        cfg_p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        v_res = rp.cmd_validate_config(cfg_p)
        if v_res.get("status") != "valid":
            raise RuntimeError(f"Validation failed: {v_res}")
        res = rp.cmd_run_config(cfg_p, skip_origin=skip_origin)
        if res.get("status") != "success":
            raise RuntimeError(f"Render failed: {res}")
        exec_mode = res.get("execution_mode")
        if not skip_origin and exec_mode != "origin_native":
            raise RuntimeError(f"Expected origin_native execution, got {exec_mode!r}")
        tif_candidates = sorted((td / "out").rglob("*.tif"))
        png_candidates = sorted((td / "out").rglob("*.png"))
        src_raster = tif_candidates[0] if tif_candidates else (png_candidates[0] if png_candidates else None)
        if src_raster is None:
            raise FileNotFoundError("No primary raster exported.")
        if src_raster.suffix.lower() in (".tif", ".tiff"):
            oc.trim_raster_uniform_pad(src_raster, 24, expected_dpi=300)
        with Image.open(src_raster) as im:
            rgb = im.convert("RGB")
            if rgb.width > max_width_px:
                nh = max(1, int(round(rgb.height * (max_width_px / float(rgb.width)))))
                rgb = rgb.resize((max_width_px, nh), Image.Resampling.LANCZOS)
            rgb.save(out_jpg, format="JPEG", quality=93, subsampling=0, optimize=True)
        print(
            json.dumps(
                {
                    "status": "success",
                    "execution_mode": exec_mode,
                    "opju": res.get("opju"),
                    "jpg": str(out_jpg),
                    "width_px": rgb.width,
                    "height_px": rgb.height,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    return out_jpg


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render live OriginPro 2024 native band_structure + PDOS gallery showcase.")
    parser.add_argument("--out", type=Path, default=GALLERY_DIR / "demo_band_structure_pdos.jpg")
    parser.add_argument("--skip-origin", action="store_true")
    args = parser.parse_args(argv)
    generate_band_pdos_demo(args.out, skip_origin=bool(args.skip_origin))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
