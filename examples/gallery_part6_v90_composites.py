"""
gallery_part6_v90_composites.py - Part 6 Native OriginPro LayoutPage Composite Gallery Generator for SciOrigin v9.0.

Assembles all 42 distinct synthetic showcase figures (`demo_*.jpg`) via `mode: "compose_figure"`
directly in headless OriginPro 2024 into 6 publication-ready composite plates:
  - 4 Times New Roman Bold plates (`(a), (b), ...`):
      1. composite_tnr_characterization.jpg      (3x3, 183.0 x 158.6 mm, (a)-(i))
      2. composite_tnr_electrochem.jpg           (rows [3, 3, 2], 183.0 x 151.6 mm, (a)-(h))
      3. composite_tnr_stats_bars.jpg            (3x3, 183.0 x 155.6 mm, (a)-(i))
      4. composite_tnr_chem_optics_physics.jpg   (2x3, 183.0 x 107.4 mm, (a)-(f))
  - 2 Arial Regular plates (`A, B, ...`, bold=False):
      5. composite_arial_biomed_ml.jpg           (2x3, 183.0 x 100.4 mm, A-F)
      6. composite_arial_physics_electrochem.jpg (2x2, 183.0 x 144.9 mm, A-D)
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from PIL import Image

EXAMPLES_DIR = Path(__file__).resolve().parent
REPO_ROOT = EXAMPLES_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
GALLERY_DIR = REPO_ROOT / "assets" / "gallery"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

V90_COMPOSITE_PLATES: List[Dict[str, Any]] = [
    {
        "output_jpg": "composite_tnr_characterization.jpg",
        "title": "TNR_Characterization_9Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "paren_lower",
            "font": "Times New Roman", "bold": True, "size_pt": 11.5,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.5, 0.2],
        },
        "canvas": {"width_mm": 183.0, "height_mm": 158.6, "margin_mm": 2.0, "gap_mm": 2.0},
        "layout": {"type": "grid", "rows": 3, "cols": 3},
        "panels": [
            {"file": "demo_xps_deconv.jpg"},
            {"file": "demo_raman_deconv.jpg"},
            {"file": "demo_xrd_waterfall.jpg"},
            {"file": "demo_ftir_waterfall.jpg"},
            {"file": "demo_bet_porosity.jpg"},
            {"file": "demo_particle_size.jpg"},
            {"file": "demo_epr_derivative.jpg"},
            {"file": "demo_conductivity_pressure.jpg"},
            {"file": "demo_model_sensitivity.jpg"},
        ],
    },
    {
        "output_jpg": "composite_tnr_electrochem.jpg",
        "title": "TNR_Electrochem_8Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "paren_lower",
            "font": "Times New Roman", "bold": True, "size_pt": 11.5,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.5, 0.2],
        },
        "canvas": {"width_mm": 183.0, "height_mm": 151.6, "margin_mm": 2.0, "gap_mm": 2.0},
        "layout": {
            "type": "rows",
            "rows": [
                {"cols": 3},
                {"cols": 3},
                {"cols": 2},
            ],
            "row_ratios": [43.0, 43.0, 56.0],
        },
        "panels": [
            {"row": 0, "file": "demo_rate_galvanostatic.jpg"},
            {"row": 0, "file": "demo_pulse_align.jpg"},
            {"row": 0, "file": "demo_ragone_loglog.jpg"},
            {"row": 1, "file": "demo_bode_dual_panel.jpg"},
            {"row": 1, "file": "demo_nyquist_tnr.jpg"},
            {"row": 1, "file": "demo_drt_contour.jpg"},
            {"row": 2, "file": "demo_dqdv_coupled.jpg"},
            {"row": 2, "file": "demo_operando_contour_side.jpg"},
        ],
    },
    {
        "output_jpg": "composite_tnr_stats_bars.jpg",
        "title": "TNR_Stats_Bars_9Panel",
        "tag_spec": {
            "enabled": True, "auto": True, "style": "paren_lower",
            "font": "Times New Roman", "bold": True, "size_pt": 11.5,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.5, 0.2],
        },
        "canvas": {"width_mm": 183.0, "height_mm": 155.6, "margin_mm": 2.0, "gap_mm": 2.0},
        "layout": {"type": "grid", "rows": 3, "cols": 3},
        "panels": [
            {"file": "demo_bar_grouped_gradient.jpg"},
            {"file": "demo_bar_stacked_abs.jpg"},
            {"file": "demo_bar_stacked_100pct.jpg"},
            {"file": "demo_dual_y_tnr.jpg"},
            {"file": "demo_box_jitter.jpg"},
            {"file": "demo_xy_fit_band.jpg"},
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
            "font": "Times New Roman", "bold": True, "size_pt": 11.5,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.5, 0.2],
        },
        "canvas": {"width_mm": 183.0, "height_mm": 107.4, "margin_mm": 2.0, "gap_mm": 2.0},
        "layout": {"type": "grid", "rows": 2, "cols": 3},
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
            "font": "Arial", "bold": True, "size_pt": 12.0,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.6, 0.2],
        },
        "canvas": {"width_mm": 183.0, "height_mm": 100.4, "margin_mm": 2.0, "gap_mm": 2.0},
        "layout": {"type": "grid", "rows": 2, "cols": 3},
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
            "font": "Arial", "bold": True, "size_pt": 12.5,
            "color": "#000000", "anchor": "slot_top_left", "offset_mm": [0.8, 0.3],
        },
        "canvas": {"width_mm": 183.0, "height_mm": 144.9, "margin_mm": 2.0, "gap_mm": 2.0},
        "layout": {"type": "grid", "rows": 2, "cols": 2},
        "panels": [
            {"file": "demo_physics_broken_x_ta.jpg"},
            {"file": "demo_optics_polar_radiation.jpg"},
            {"file": "demo_nyquist_arial.jpg"},
            {"file": "demo_dual_y_arial.jpg"},
        ],
    },
]


def generate_part6(gallery_dir: Path = GALLERY_DIR, target_width_px: int = 2200) -> List[Path]:
    """Assemble all 6 v9.3 composite showcase plates via native OriginPro `compose_figure`."""
    import origin_compat as oc
    import run_pipeline as rp

    gallery_dir = Path(gallery_dir).resolve()
    outputs: List[Path] = []
    for plate in V90_COMPOSITE_PLATES:
        out_jpg = gallery_dir / plate["output_jpg"]
        with tempfile.TemporaryDirectory(prefix=f"sciorigin_p6_{plate['title']}_") as tmp_s:
            tmp_dir = Path(tmp_s)
            out_dir = tmp_dir / "out"
            panels_cfg: List[Dict[str, Any]] = []
            for idx, p_item in enumerate(plate["panels"]):
                src_img = gallery_dir / p_item["file"]
                if not src_img.exists():
                    raise FileNotFoundError(f"Missing base gallery image for compose plate: {src_img}")
                entry: Dict[str, Any] = {
                    "panel_id": f"p{idx + 1}",
                    "kind": "image",
                    "source_image": str(src_img),
                    "fit_mode": "contain",
                    "align": "center",
                }
                if "row" in p_item:
                    entry["row"] = int(p_item["row"])
                panels_cfg.append(entry)

            cfg = {
                "mode": "compose_figure",
                "title": plate["title"],
                "output_dir": str(out_dir),
                "journal_spec": "nature_double_183mm",
                "canvas": plate["canvas"],
                "layout": plate["layout"],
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
            oc.trim_raster_uniform_pad(tifs[0], 34, expected_dpi=300)
            with Image.open(tifs[0]) as im:
                rgb = im.convert("RGB")
                if rgb.width > target_width_px:
                    new_h = max(1, int(round(rgb.height * (target_width_px / float(rgb.width)))))
                    rgb = rgb.resize((target_width_px, new_h), Image.Resampling.LANCZOS)
                rgb.save(out_jpg, format="JPEG", quality=92, subsampling=0, optimize=True)
            print(f"[Part 6] Rendered {out_jpg.name} ({out_jpg.stat().st_size:,} B)", flush=True)
            outputs.append(out_jpg)
    return outputs


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render Part 6 SciOrigin v9.0 native compose_figure plates.")
    parser.add_argument("--gallery-dir", type=Path, default=GALLERY_DIR)
    args = parser.parse_args(argv)
    generate_part6(args.gallery_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
