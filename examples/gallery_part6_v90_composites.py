"""
gallery_part6_v90_composites.py - Part 6 Native OriginPro LayoutPage Composite Gallery Generator for SciOrigin v9.3.

Assembles all 43 single-panel / coupled synthetic showcase figures (`demo_*.jpg`) via `mode: "compose_figure"`
directly in headless OriginPro 2024 into 6 compact, frame-anchored, uniform-scale composite plates
(while the 2x2 multi-model sensitivity audit `demo_model_sensitivity.jpg` stands as its own dedicated plate):
  - 4 Times New Roman Bold plates (`(a), (b), ...`):
      1. composite_tnr_characterization.jpg      (3x3, 183.0 mm wide, (a)-(i))
      2. composite_tnr_electrochem.jpg           (3x3, 183.0 mm wide, (a)-(i))
      3. composite_tnr_stats_bars.jpg            (3x3, 183.0 mm wide, (a)-(i))
      4. composite_tnr_chem_optics_physics.jpg   (2x3, 183.0 mm wide, (a)-(f))
  - 2 Arial Bold plates (`A, B, ...`):
      5. composite_arial_biomed_ml.jpg           (2x3, 183.0 mm wide, A-F)
      6. composite_arial_physics_electrochem.jpg (2x2, 183.0 mm wide, A-D)
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

EXAMPLES_DIR = Path(__file__).resolve().parent
REPO_ROOT = EXAMPLES_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
GALLERY_DIR = REPO_ROOT / "assets" / "gallery"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

_NON_RECT_PANELS = {
    "demo_chem_ternary_phase.jpg",
    "demo_ml_radar_benchmark.jpg",
    "demo_optics_polar_radiation.jpg",
    "demo_v95_drt_4d_surface.jpg",
    "demo_v95_catalytic_pes_4d.jpg",
    "demo_v95_scaling_law_4d_surface.jpg",
    "demo_v95_watershed_nitrate_4d_surface.jpg",
    "demo_v95_multimodel_radar.jpg",
    "demo_cs_llm_capability_radar.jpg",
}

_COLORBAR_2D_PANELS = {
    "demo_drt_contour.jpg",
    "demo_matrix_heatmap.jpg",
    "demo_physics_vector_quiver.jpg",
    "demo_operando_contour_side.jpg",
    "demo_v95_operando_xrd_lshape.jpg",
    "demo_v95_battery_pareto_4d_bubble.jpg",
    "demo_v95_eem_fluorescence_lshape.jpg",
    "demo_v95_catalyst_activity_4d_bubble.jpg",
    "demo_v95_ai4s_pareto_4d_bubble.jpg",
    "demo_v95_polymorph_confusion_matrix.jpg",
    "demo_v95_sst_hovmoller_lshape.jpg",
    "demo_v95_drug_bliss_synergy_matrix.jpg",
    "demo_v95_pathway_enrichment_4d_bubble.jpg",
    "demo_cs_attention_similarity_heatmap.jpg",
    "demo_cs_hparam_contour.jpg",
    "demo_cs_ann_pareto_bubble.jpg",
}

V90_COMPOSITE_PLATES: List[Dict[str, Any]] = [
    {
        "output_jpg": "composite_tnr_characterization.jpg",
        "title": "TNR_Characterization_9Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "paren_lower",
            "font": "Times New Roman", "bold": True, "size_pt": 11.0,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.6, "y": 2.0},
        "pad_mm": {"left": 5.4, "right": 0.5, "top": 0.5, "bottom": 0.5},
        "nrows": 3,
        "ncols": 3,
        "panels": [
            {"file": "demo_xps_deconv.jpg"},
            {"file": "demo_raman_deconv.jpg"},
            {"file": "demo_xrd_waterfall.jpg"},
            {"file": "demo_ftir_waterfall.jpg"},
            {"file": "demo_bet_porosity.jpg"},
            {"file": "demo_particle_size.jpg"},
            {"file": "demo_epr_derivative.jpg"},
            {"file": "demo_tga_thermal.jpg"},
            {"file": "demo_conductivity_pressure.jpg"},
        ],
    },
    {
        "output_jpg": "composite_tnr_electrochem.jpg",
        "title": "TNR_Electrochem_9Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "paren_lower",
            "font": "Times New Roman", "bold": True, "size_pt": 11.0,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.6, "y": 2.0},
        "pad_mm": {"left": 5.4, "right": 0.5, "top": 0.5, "bottom": 0.5},
        "nrows": 3,
        "ncols": 3,
        "panels": [
            {"file": "demo_rate_galvanostatic.jpg"},
            {"file": "demo_pulse_align.jpg"},
            {"file": "demo_ragone_loglog.jpg"},
            {"file": "demo_bode_dual_panel.jpg"},
            {"file": "demo_nyquist_tnr.jpg"},
            {"file": "demo_drt_contour.jpg"},
            {"file": "demo_qv_charge_discharge.jpg"},
            {"file": "demo_dqdv_differential.jpg"},
            {"file": "demo_operando_contour_side.jpg", "normalize_frame_h_px": 666},
        ],
    },
    {
        "output_jpg": "composite_tnr_stats_bars.jpg",
        "title": "TNR_Stats_Bars_9Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "paren_lower",
            "font": "Times New Roman", "bold": True, "size_pt": 11.0,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.6, "y": 2.0},
        "pad_mm": {"left": 5.4, "right": 0.5, "top": 0.5, "bottom": 0.5},
        "nrows": 3,
        "ncols": 3,
        "panels": [
            {"file": "demo_bar_grouped_gradient.jpg"},
            {"file": "demo_bar_stacked_abs.jpg"},
            {"file": "demo_bar_stacked_100pct.jpg"},
            {"file": "demo_box_jitter.jpg"},
            {"file": "demo_xy_fit_band.jpg"},
            {"file": "demo_dual_y_tnr.jpg"},
            {"file": "demo_matrix_heatmap.jpg"},
            {"file": "demo_bio_bar_dot_sig.jpg"},
            {"file": "demo_pharma_ic50_4pl.jpg"},
        ],
    },
    {
        "output_jpg": "composite_tnr_chem_optics_physics.jpg",
        "title": "TNR_Chem_Optics_Physics_6Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "paren_lower",
            "font": "Times New Roman", "bold": True, "size_pt": 11.0,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.6, "y": 2.0},
        "pad_mm": {"left": 5.4, "right": 0.5, "top": 0.5, "bottom": 0.5},
        "nrows": 2,
        "ncols": 3,
        "row_frame_align": ["top", "bottom"],
        "panels": [
            {"file": "demo_chem_free_energy.jpg"},
            {"file": "demo_chem_nmr_spectrum.jpg"},
            {"file": "demo_chem_ternary_phase.jpg"},
            {"file": "demo_optics_uvvis_ev_topx.jpg"},
            {"file": "demo_physics_vector_quiver.jpg"},
            {"file": "demo_ml_roc_curves.jpg"},
        ],
    },
    {
        "output_jpg": "composite_arial_biomed_ml.jpg",
        "title": "Arial_Biomed_ML_Geo_6Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "upper",
            "font": "Arial", "bold": True, "size_pt": 11.5,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.6, "y": 2.0},
        "pad_mm": {"left": 4.4, "right": 0.5, "top": 0.5, "bottom": 0.5},
        "nrows": 2,
        "ncols": 3,
        "panels": [
            {"file": "demo_clinical_kaplan_meier.jpg"},
            {"file": "demo_bio_violin_okabe.jpg"},
            {"file": "demo_omics_volcano.jpg"},
            {"file": "demo_ml_forest_ablation.jpg"},
            {"file": "demo_ml_radar_benchmark.jpg"},
            {"file": "demo_geo_multitrack_depth.jpg"},
        ],
    },
    {
        "output_jpg": "composite_arial_physics_electrochem.jpg",
        "title": "Arial_Physics_Electrochem_4Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "upper",
            "font": "Arial", "bold": True, "size_pt": 12.0,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.8, "y": 2.2},
        "pad_mm": {"left": 4.6, "right": 0.6, "top": 0.6, "bottom": 0.6},
        "nrows": 2,
        "ncols": 2,
        "panels": [
            {"file": "demo_physics_broken_x_ta.jpg"},
            {"file": "demo_optics_polar_radiation.jpg"},
            {"file": "demo_nyquist_arial.jpg"},
            {"file": "demo_dual_y_arial.jpg"},
        ],
    },
    {
        "output_jpg": "composite_tnr_electrochem_4d_lshape.jpg",
        "title": "TNR_Electrochem_4D_LShape_9Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "paren_lower",
            "font": "Times New Roman", "bold": True, "size_pt": 11.0,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.6, "y": 2.0},
        "pad_mm": {"left": 5.4, "right": 0.5, "top": 0.5, "bottom": 0.5},
        "nrows": 3,
        "ncols": 3,
        "row_frame_align": ["bottom", "bottom", "bottom"],
        "panels": [
            {"file": "demo_v95_drt_4d_surface.jpg"},
            {"file": "demo_v95_operando_xrd_lshape.jpg"},
            {"file": "demo_v95_eis_bode_openl.jpg"},
            {"file": "demo_v95_gitt_pulse_inset.jpg"},
            {"file": "demo_v95_cycle_ce_dual_y.jpg"},
            {"file": "demo_v95_arrhenius_dual_x_fit.jpg"},
            {"file": "demo_v95_sei_composition_100pct.jpg"},
            {"file": "demo_v95_eis_impedance_dumbbell.jpg"},
            {"file": "demo_v95_orr_free_energy_openl.jpg"},
        ],
    },
    {
        "output_jpg": "composite_tnr_catalysis_mlip_4d.jpg",
        "title": "TNR_Catalysis_MLIP_4D_9Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "paren_lower",
            "font": "Times New Roman", "bold": True, "size_pt": 11.0,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.6, "y": 2.0},
        "pad_mm": {"left": 5.4, "right": 0.5, "top": 0.5, "bottom": 0.5},
        "nrows": 3,
        "ncols": 3,
        "row_frame_align": ["bottom", "top", "bottom"],
        "panels": [
            {"file": "demo_v95_catalyst_ternary.jpg"},
            {"file": "demo_v95_mlip_dft_lshape.jpg"},
            {"file": "demo_v95_catalytic_pes_contour.jpg"},
            {"file": "demo_v95_raman_seiras_ridge.jpg"},
            {"file": "demo_v95_alloy_convex_hull.jpg"},
            {"file": "demo_v95_solid_nmr_openl.jpg"},
            {"file": "demo_v95_uvvis_dualx_ev.jpg"},
            {"file": "demo_v95_tas_broken_axis_openl.jpg"},
            {"file": "demo_v95_perovskite_grad_bar_openl.jpg"},
        ],
    },
    {
        "output_jpg": "composite_arial_ai4s_4d_lshape.jpg",
        "title": "Arial_AI4S_4D_LShape_9Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "upper",
            "font": "Arial", "bold": True, "size_pt": 11.5,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.6, "y": 2.0},
        "pad_mm": {"left": 4.4, "right": 0.5, "top": 0.5, "bottom": 0.5},
        "nrows": 3,
        "ncols": 3,
        "row_frame_align": ["bottom", "top", "top"],
        "panels": [
            {"file": "demo_v95_pde_quiver_flow.jpg"},
            {"file": "demo_v95_ai4s_pareto_4d_bubble.jpg"},
            {"file": "demo_v95_distributed_scaling_residual.jpg"},
            {"file": "demo_v95_polymorph_confusion_matrix.jpg"},
            {"file": "demo_v95_multimodel_pr_curve.jpg"},
            {"file": "demo_v95_shap_attribution_lollipop.jpg"},
            {"file": "demo_v95_ablation_forest_openl.jpg"},
            {"file": "demo_v95_multimodel_radar.jpg"},
            {"file": "demo_v95_inference_latency_stack.jpg"},
        ],
    },
    {
        "output_jpg": "composite_arial_biomed_climate_4d.jpg",
        "title": "Arial_Biomed_Climate_4D_9Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "upper",
            "font": "Arial", "bold": True, "size_pt": 11.5,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.6, "y": 2.0},
        "pad_mm": {"left": 4.4, "right": 0.5, "top": 0.5, "bottom": 0.5},
        "nrows": 3,
        "ncols": 3,
        "row_frame_align": ["top", "top", "top"],
        "panels": [
            {"file": "demo_v95_clinical_km_openl.jpg"},
            {"file": "demo_v95_dose_4pl_openl.jpg"},
            {"file": "demo_v95_singlecell_violin_openl.jpg"},
            {"file": "demo_v95_biomarker_bardot_sig_openl.jpg"},
            {"file": "demo_v95_deg_volcano_openl.jpg"},
            {"file": "demo_v95_bland_altman_agreement.jpg"},
            {"file": "demo_v95_ocean_multitrack.jpg"},
            {"file": "demo_v95_monsoon_polar.jpg"},
            {"file": "demo_v95_ssp_climate_bands_openl.jpg"},
        ],
    },
    {
        "output_jpg": "composite_arial_cs_neurips.jpg",
        "title": "Arial_CS_LLM_NeurIPS_9Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "upper",
            "font": "Arial", "bold": True, "size_pt": 11.5,
            "color": "#1E293B", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.6, "y": 2.0},
        "pad_mm": {"left": 4.4, "right": 0.5, "top": 0.5, "bottom": 0.5},
        "nrows": 3,
        "ncols": 3,
        "row_frame_align": ["bottom", "top", "top"],
        "panels": [
            {"file": "demo_cs_llm_pretrain_loss.jpg"},
            {"file": "demo_cs_scaling_law_fit.jpg"},
            {"file": "demo_cs_benchmark_grouped_bar.jpg"},
            {"file": "demo_cs_roc_shaded.jpg"},
            {"file": "demo_cs_attention_similarity_heatmap.jpg"},
            {"file": "demo_cs_hparam_contour.jpg"},
            {"file": "demo_cs_latency_violin.jpg"},
            {"file": "demo_cs_quantization_dumbbell.jpg"},
            {"file": "demo_cs_llm_capability_radar.jpg"},
        ],
    },
    {
        "output_jpg": "composite_arial_cs_systems.jpg",
        "title": "Arial_CS_Systems_RL_9Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "upper",
            "font": "Arial", "bold": True, "size_pt": 11.5,
            "color": "#1E293B", "anchor": "slot_top_left", "offset_mm": [0.0, 0.0],
        },
        "width_mm": 183.0,
        "margin_mm": 1.2,
        "gap_mm": {"x": 1.6, "y": 2.0},
        "pad_mm": {"left": 4.4, "right": 0.5, "top": 0.5, "bottom": 0.5},
        "nrows": 3,
        "ncols": 3,
        "row_frame_align": ["bottom", "top", "top"],
        "panels": [
            {"file": "demo_cs_throughput_p99_inset.jpg"},
            {"file": "demo_cs_comm_compute_100pct.jpg"},
            {"file": "demo_cs_rl_reward_bands.jpg"},
            {"file": "demo_cs_ann_pareto_bubble.jpg"},
            {"file": "demo_cs_compiler_ablation_forest.jpg"},
            {"file": "demo_cs_embedding_lshape_kde.jpg"},
            {"file": "demo_cs_gpu_box_jitter.jpg"},
            {"file": "demo_cs_tail_latency_brokenx.jpg"},
            {"file": "demo_cs_layer_activation_ridge.jpg"},
        ],
    },
]


def _longest_true_run_1d(mask_1d: np.ndarray) -> int:
    """Return length of the longest contiguous True run in a 1D boolean array."""
    if not mask_1d.any():
        return 0
    padded = np.concatenate(([False], mask_1d, [False]))
    diffs = np.diff(padded.astype(np.int8))
    starts = np.where(diffs == 1)[0]
    ends = np.where(diffs == -1)[0]
    return int(np.max(ends - starts)) if len(starts) else 0


def _detect_plot_frame(
    gray: np.ndarray,
    *,
    file_name: str,
) -> Optional[Tuple[int, int, int, int]]:
    """
    Detect exact `(fx0, fy0, fx1, fy1)` pixel borders of a rectangular Origin plot frame.
    Uses longest contiguous dark horizontal run (>= 25% image width) so text titles/labels
    are never mistaken for axis borders, and skips right-hand colorbars on 2D field panels.
    """
    if file_name in _NON_RECT_PANELS:
        return None
    h, w = gray.shape
    dark = gray < 120
    min_run_x = int(round(0.25 * w))
    # Pre-filter candidate rows with >= 25% dark pixels before running exact contiguous run check
    cand_rows = np.where(dark.sum(axis=1) >= min_run_x)[0]
    h_rows = [int(r) for r in cand_rows if _longest_true_run_1d(dark[r]) >= min_run_x]
    if len(h_rows) < 2:
        return None
    fy0, fy1 = h_rows[0], h_rows[-1]
    if (fy1 - fy0) < int(0.30 * h):
        return None

    v_strong = np.where(dark[fy0 : fy1 + 1, :].mean(axis=0) > 0.72)[0]
    if len(v_strong) < 2:
        return None
    runs: List[Tuple[int, int]] = []
    cur = [int(v_strong[0])]
    for x in v_strong[1:]:
        if int(x) - cur[-1] <= 3:
            cur.append(int(x))
        else:
            runs.append((cur[0], cur[-1]))
            cur = [int(x)]
    runs.append((cur[0], cur[-1]))

    fx0 = runs[0][0]
    if file_name in _COLORBAR_2D_PANELS and len(runs) >= 3 and (runs[-1][0] - runs[-2][1]) < 65:
        fx1 = runs[-3][1]
    else:
        fx1 = runs[-1][1]
    if (fx1 - fx0) < int(0.30 * w):
        return None
    return (fx0, fy0, fx1, fy1)


def _load_panel_metrics(
    img_path: Path,
    *,
    normalize_frame_h_px: Optional[int] = None,
    white_thresh: int = 248,
) -> Dict[str, Any]:
    """Load a panel JPEG, optionally normalize its frame height, and extract ink & frame bboxes."""
    with Image.open(img_path) as im:
        rgb = im.convert("RGB")
    gray = np.asarray(rgb.convert("L"))
    frame = _detect_plot_frame(gray, file_name=img_path.name)
    if normalize_frame_h_px is not None and frame is not None:
        fh_cur = max(1, frame[3] - frame[1])
        if abs(fh_cur - int(normalize_frame_h_px)) > 2:
            sc = float(normalize_frame_h_px) / float(fh_cur)
            new_w = max(1, int(round(rgb.width * sc)))
            new_h = max(1, int(round(rgb.height * sc)))
            rgb = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
            gray = np.asarray(rgb.convert("L"))
            frame = _detect_plot_frame(gray, file_name=img_path.name)

    ys, xs = np.where(gray < white_thresh)
    if len(ys) == 0:
        ix0, iy0, ix1, iy1 = 0, 0, rgb.width - 1, rgb.height - 1
    else:
        ix0, iy0, ix1, iy1 = int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())
    crop_im = rgb.crop((ix0, iy0, ix1 + 1, iy1 + 1))

    if frame is not None:
        fx0, fy0, fx1, fy1 = frame
        # Express frame relative to the tight ink crop
        rfx0, rfy0, rfx1, rfy1 = fx0 - ix0, fy0 - iy0, fx1 - ix0, fy1 - iy0
        return {
            "name": img_path.name,
            "im": crop_im,
            "has_frame": True,
            "w": crop_im.width,
            "h": crop_im.height,
            "rfx0": rfx0,
            "rfy0": rfy0,
            "rfx1": rfx1,
            "rfy1": rfy1,
            "fw": rfx1 - rfx0,
            "fh": rfy1 - rfy0,
            "left_oh": rfx0,
            "span_from_fx0": crop_im.width - rfx0,
            "top_oh": rfy0,
            "bot_oh": crop_im.height - rfy1,
        }
    return {
        "name": img_path.name,
        "im": crop_im,
        "has_frame": False,
        "w": crop_im.width,
        "h": crop_im.height,
    }


def _prepare_frame_aligned_tiles(
    plate: Dict[str, Any],
    gallery_dir: Path,
    stage_dir: Path,
) -> Tuple[List[Path], Dict[str, Any], Dict[str, Any]]:
    """
    Stage uniform-scale, frame-anchored tiles for native OriginPro `compose_figure`:
      1. Every rectangular panel in Column c aligns its LEFT plot-frame border (`fx0`) on ONE vertical line
         (and equal-width 4:3 panels align BOTH left & right borders);
      2. Every rectangular panel in Row r aligns its TOP (and BOTTOM when frame heights match) plot-frame
         borders on ONE horizontal line — even when one panel has a top X-axis (`UV-Vis/PL`) or tilted X labels;
      3. Non-rectangular panels (Ternary, Radar, Polar) scale cleanly to the row's visual vertical height
         and center squarely over their column's plot-frame box;
      4. Every panel renders at the exact same physical `mm/px` scale (uniform typography) with tight gutters.
    """
    nrows = int(plate["nrows"])
    ncols = int(plate["ncols"])
    width_mm = float(plate["width_mm"])
    margin_mm = float(plate["margin_mm"])
    gx = float(plate["gap_mm"]["x"])
    gy = float(plate["gap_mm"]["y"])
    pad = plate["pad_mm"]
    pl_mm, pr_mm, pt_mm, pb_mm = float(pad["left"]), float(pad["right"]), float(pad["top"]), float(pad["bottom"])
    row_aligns = list(plate.get("row_frame_align") or ["top"] * nrows)

    items: List[Dict[str, Any]] = []
    for p_item in plate["panels"]:
        src_img = gallery_dir / p_item["file"]
        if not src_img.exists():
            raise FileNotFoundError(f"Missing base gallery image for compose plate: {src_img}")
        norm_fh = p_item.get("normalize_frame_h_px")
        items.append(_load_panel_metrics(src_img, normalize_frame_h_px=(int(norm_fh) if norm_fh else None)))

    # 1. Compute row frame geometry (top_oh, fh, bot_oh) from rectangular panels in each row
    row_top_oh: List[int] = []
    row_fh: List[int] = []
    row_bot_oh: List[int] = []
    row_tot_h: List[int] = []
    for r in range(nrows):
        r_items = [items[r * ncols + c] for c in range(ncols)]
        rect_r = [it for it in r_items if it["has_frame"]]
        align_mode = row_aligns[r] if r < len(row_aligns) else "top"
        if rect_r:
            fh_max = max(it["fh"] for it in rect_r)
            if align_mode == "bottom":
                # Align all panels' bottom frame (`fy1`) at `top_above_fy1`; shorter top-X-axis panels
                # extend their top axis cleanly into `top_above_fy1` above the shared frame height.
                above_fy1 = max(it["rfy1"] for it in rect_r)
                t_oh = max(0, above_fy1 - fh_max)
                b_oh = max(it["bot_oh"] for it in rect_r)
            else:
                t_oh = max(it["top_oh"] for it in rect_r)
                b_oh = max((it["rfy1"] - it["rfy0"]) + it["bot_oh"] - fh_max for it in rect_r)
                b_oh = max(b_oh, max(it["bot_oh"] for it in rect_r))
            tot_h = t_oh + fh_max + b_oh
        else:
            t_oh = 0
            fh_max = max(it["h"] for it in r_items)
            b_oh = 0
            tot_h = fh_max
        row_top_oh.append(t_oh)
        row_fh.append(fh_max)
        row_bot_oh.append(b_oh)
        row_tot_h.append(tot_h)

    # 2. Scale non-rectangular panels (Ternary, Radar, Polar) gracefully to match their row's total visual height
    for idx, it in enumerate(items):
        if it["has_frame"]:
            continue
        r = idx // ncols
        target_h = row_tot_h[r]
        if it["h"] > target_h:
            sc = float(target_h) / float(it["h"])
            nw = max(1, int(round(it["w"] * sc)))
            nh = max(1, int(round(it["h"] * sc)))
            it["im"] = it["im"].resize((nw, nh), Image.Resampling.LANCZOS)
            it["w"], it["h"] = nw, nh

    # 3. Compute column frame geometry (left_oh, span_from_fx0) from rectangular panels in each column
    col_left_oh: List[int] = []
    col_span_fx0: List[int] = []
    col_fw_ref: List[int] = []
    col_tot_w: List[int] = []
    for c in range(ncols):
        c_items = [items[r * ncols + c] for r in range(nrows)]
        rect_c = [it for it in c_items if it["has_frame"]]
        if rect_c:
            l_oh = max(it["left_oh"] for it in rect_c)
            sp_fx0 = max(it["span_from_fx0"] for it in rect_c)
            fw_ref = max(it["fw"] for it in rect_c)
        else:
            l_oh = 0
            sp_fx0 = max(it["w"] for it in c_items)
            fw_ref = sp_fx0
        # Ensure any non-rect panel in column c fits cleanly inside [0 .. l_oh + sp_fx0]
        tot_w = l_oh + sp_fx0
        for it in c_items:
            if not it["has_frame"] and it["w"] > tot_w:
                extra = it["w"] - tot_w
                sp_fx0 += extra
                tot_w = l_oh + sp_fx0
        col_left_oh.append(l_oh)
        col_span_fx0.append(sp_fx0)
        col_fw_ref.append(fw_ref)
        col_tot_w.append(tot_w)

    # 4. Solve exact uniform physical `mm/px` scale across the entire plate
    avail_ink_w_mm = width_mm - 2.0 * margin_mm - (ncols - 1) * gx - ncols * (pl_mm + pr_mm)
    mm_per_px = avail_ink_w_mm / float(sum(col_tot_w))

    col_w_mm = [round(pl_mm + w * mm_per_px + pr_mm, 4) for w in col_tot_w]
    row_h_mm = [round(pt_mm + h * mm_per_px + pb_mm, 4) for h in row_tot_h]
    height_mm = round(2.0 * margin_mm + sum(row_h_mm) + (nrows - 1) * gy, 1)

    pl_px = max(1, int(round(pl_mm / mm_per_px)))
    pr_px = max(1, int(round(pr_mm / mm_per_px)))
    pt_px = max(1, int(round(pt_mm / mm_per_px)))
    pb_px = max(1, int(round(pb_mm / mm_per_px)))

    # 5. Composite each tile with razor-exact frame border alignment
    staged_paths: List[Path] = []
    for idx, it in enumerate(items):
        r, c = divmod(idx, ncols)
        align_mode = row_aligns[r] if r < len(row_aligns) else "top"
        tile_w = pl_px + col_tot_w[c] + pr_px
        tile_h = pt_px + row_tot_h[r] + pb_px
        tile = Image.new("RGB", (tile_w, tile_h), (255, 255, 255))

        if it["has_frame"]:
            # Align left plot-frame border `fx0` to the exact column vertical axis line `pl_px + col_left_oh[c]`
            paste_x = pl_px + col_left_oh[c] - it["rfx0"]
            if align_mode == "bottom":
                # Align bottom plot-frame border `fy1` to the exact row bottom line `pt_px + row_top_oh[r] + row_fh[r]`
                paste_y = pt_px + row_top_oh[r] + row_fh[r] - it["rfy1"]
            else:
                # Align top plot-frame border `fy0` to the exact row top line `pt_px + row_top_oh[r]`
                paste_y = pt_px + row_top_oh[r] - it["rfy0"]
        else:
            # Center non-rectangular graphic (Ternary/Radar/Polar) cleanly over the column's frame center
            frame_cx = pl_px + col_left_oh[c] + col_fw_ref[c] // 2
            paste_x = max(pl_px, min(tile_w - pr_px - it["w"], frame_cx - it["w"] // 2))
            # Align its bottom with the row's visual bottom (matches bottom axis titles cleanly)
            paste_y = max(pt_px, pt_px + row_tot_h[r] - it["h"])

        tile.paste(it["im"], (int(paste_x), int(paste_y)))
        dst_tile = stage_dir / f"tile_{idx + 1:02d}.png"
        tile.save(dst_tile, format="PNG")
        staged_paths.append(dst_tile)

    canvas_cfg = {
        "width_mm": width_mm,
        "height_mm": height_mm,
        "margin_mm": margin_mm,
        "gap_mm": {"x": gx, "y": gy},
    }
    layout_cfg = {
        "type": "grid",
        "rows": nrows,
        "cols": ncols,
        "col_ratios": col_w_mm,
        "row_ratios": row_h_mm,
    }
    return staged_paths, canvas_cfg, layout_cfg


def generate_part6(
    gallery_dir: Path = GALLERY_DIR,
    target_width_px: int = 2200,
    only_outputs: List[str] | None = None,
    *,
    reuse_session: bool = False,
) -> List[Path]:
    """Assemble all 6 v9.3 frame-aligned compact composite plates via native OriginPro `compose_figure`."""
    import contextlib
    import origin_builder as ob
    import origin_compat as oc
    import run_pipeline as rp

    gallery_dir = Path(gallery_dir).resolve()
    filter_set = set(only_outputs) if only_outputs else None
    outputs: List[Path] = []
    ctx_mgr = ob.shared_origin_session() if reuse_session else contextlib.nullcontext()
    with ctx_mgr:
        for plate in V90_COMPOSITE_PLATES:
            if filter_set is not None and plate["output_jpg"] not in filter_set:
                continue
            ob.set_active_style(None)
            ob.set_active_export_spec(None)
            out_jpg = gallery_dir / plate["output_jpg"]
            with tempfile.TemporaryDirectory(prefix=f"sciorigin_p6_{plate['title']}_") as tmp_s:
                tmp_dir = Path(tmp_s)
                stage_dir = tmp_dir / "tiles"
                stage_dir.mkdir(parents=True, exist_ok=True)
                out_dir = tmp_dir / "out"

                staged_tiles, canvas_cfg, layout_cfg = _prepare_frame_aligned_tiles(plate, gallery_dir, stage_dir)
                panels_cfg: List[Dict[str, Any]] = [
                    {
                        "panel_id": f"p{idx + 1}",
                        "kind": "image",
                        "source_image": str(tile_p),
                        "fit_mode": "contain",
                        "align": "center",
                    }
                    for idx, tile_p in enumerate(staged_tiles)
                ]

                cfg = {
                    "mode": "compose_figure",
                    "title": plate["title"],
                    "output_dir": str(out_dir),
                    "journal_spec": "nature_double_183mm",
                    "canvas": canvas_cfg,
                    "layout": layout_cfg,
                    "panel_tags": plate["tag_spec"],
                    "panels": panels_cfg,
                    "export": {
                        "formats": ["tif"],
                        "dpi": 300,
                        "compression": "lzw",
                        "crop": "page",
                        "build_opju": True,
                        "make_qa_preview": True,
                    },
                }
                cfg_path = tmp_dir / f"{plate['title']}.json"
                cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
                payload = rp.cmd_run_config(cfg_path, skip_origin=False)
                if payload.get("status") != "success":
                    raise RuntimeError(f"compose_figure failed for {plate['title']}: {payload}")
                raw_figs = payload.get("primary_figures") or payload.get("figures") or {}
                fig_vals = raw_figs.values() if isinstance(raw_figs, dict) else raw_figs
                tifs = [Path(f) for f in fig_vals if str(f).lower().endswith((".tif", ".tiff"))]
                if not tifs:
                    raise RuntimeError(f"No primary TIFF emitted for {plate['title']}: {payload}")
                # Tighten outer whitespace solely for compact README preview JPEG display (compose_figure already audited the full 183 mm page TIFF).
                oc.trim_raster_uniform_pad(tifs[0], 20, expected_dpi=300)
                with Image.open(tifs[0]) as im:
                    rgb = im.convert("RGB")
                    if rgb.width > target_width_px:
                        new_h = max(1, int(round(rgb.height * (target_width_px / float(rgb.width)))))
                        rgb = rgb.resize((target_width_px, new_h), Image.Resampling.LANCZOS)
                    rgb.save(out_jpg, format="JPEG", quality=92, subsampling=0, optimize=True)
                print(
                    f"[Part 6] Rendered {out_jpg.name} "
                    f"({canvas_cfg['width_mm']:.1f}x{canvas_cfg['height_mm']:.1f} mm, "
                    f"{rgb.width}x{rgb.height} px, {out_jpg.stat().st_size:,} B)",
                    flush=True,
                )
                outputs.append(out_jpg)
    return outputs


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render Part 6 SciOrigin v9.3 native compose_figure plates.")
    parser.add_argument("--gallery-dir", type=Path, default=GALLERY_DIR)
    parser.add_argument("--reuse-session", action="store_true", help="Reuse one shared OriginPro COM session.")
    parser.add_argument("--only", nargs="*", default=None, help="Optional subset of composite output filenames.")
    args = parser.parse_args(argv)
    generate_part6(args.gallery_dir, only_outputs=args.only, reuse_session=bool(args.reuse_session))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
