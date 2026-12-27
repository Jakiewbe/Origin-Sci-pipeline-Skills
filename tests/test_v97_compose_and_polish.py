r"""Comprehensive offline + live OriginPro regression tests for OriginSci v9.7.0.

Covers all real-world compose & publication polish upgrades:
- L0 `origin_theme`: `fixed_layer_scale`/`scale_elements`, `canvas_in`, `plot_box_in`,
  `lock_legend_pt`, `legend_ncols`, `legend_grid_align`, `legend_linespace`,
  `export.layout_backend`, `export.clean_delivery`.
- L1 `layout_solver`: balanced multi-row horizontal legend packing (`2+2`), column-aligned
  multi-row legend grid (`3+3+2`), box-swatch width calibration, `align_mode="plot_frame"`
  (equal plot-frame height, row baseline alignment, column left-frame alignment across rows
  with different outer margins, auto transparent-margin `overlap_pairs`), negative `offset_mm`
  and `column_left_above_frame` panel tags.
- L2 `origin_builder` & `chart_grammar`: Origin GUI-saved legend spacing normalization
  (`\l(1.1)\b( Text)` -> `\l(1.1) \b(Text)`), `list_layout_pages_in_project` discovering
  `GetType()==11` LayoutPages when `op.pages("l")` returns empty, `SeriesSpec.baseline_ref` /
  `stack_group`, and `AxisSpec.show_ticks=False`.
- L2/L3 `origin_native_ops` & `run_pipeline`: `detect_image_plot_frame_and_ink_frac`,
  `export-compose`, `sync-layout`, `export-ppt --prefer-layout/--insert-into/--slide/--ppt-mode`,
  and `--clean-delivery` artifact cleanup.
- Live OriginPro 2024 gate: real 3-panel heterogeneous composition (stacked multi-baseline
  inverted spectrum + grouped bar chart + square rotated-tick matrix heatmap), EMF-free direct
  export, plot-frame alignment, read-only `export-compose`, 1:1 `sync-layout` (plus mismatch
  guard), and `export-ppt` on `LayoutPage` (both standalone and `--insert-into` an existing deck).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import List

import numpy as np
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chart_grammar as cg
import layout_solver as ls
import native_workflows as nw
import origin_builder as ob
import origin_native_ops as ono
import origin_renderer as ordr
import origin_theme as ot
import plotter as plt_off
import run_pipeline as rp
import tabular_core as tc
import validator as val

try:
    import originpro as _op_mod  # type: ignore

    _HAS_ORIGINPRO = True
except Exception:
    _op_mod = None
    _HAS_ORIGINPRO = False

try:
    import pptx as _pptx_mod  # type: ignore

    _HAS_PPTX = True
except Exception:
    _pptx_mod = None
    _HAS_PPTX = False


class TestV97OfflineUnit(unittest.TestCase):
    """Deterministic zero-COM tests for all v9.7.0 L0-L3 contracts."""

    def test_01_origin_theme_v97_style_canvas_and_export_contracts(self) -> None:
        spec = ot.resolve_runtime_spec(
            "style_publication_minimal",
            style_overrides={
                "fixed_layer_scale": True,
                "lock_legend_pt": True,
                "legend_ncols": 2,
                "legend_grid_align": True,
                "legend_linespace": 145,
                "canvas_in": [10.4, 8.0],
                "plot_box_in": [2.0, 1.0, 6.4, 5.2],
            },
        )
        self.assertTrue(spec["fixed_layer_scale"])
        self.assertTrue(spec["lock_legend_pt"])
        self.assertEqual(spec["legend_ncols"], 2)
        self.assertTrue(spec["legend_grid_align"])
        self.assertEqual(spec["legend_linespace"], 145)
        self.assertAlmostEqual(spec["page_rect_w_in"], 10.4, places=4)
        self.assertAlmostEqual(spec["page_rect_h_in"], 8.0, places=4)
        self.assertAlmostEqual(spec["box_rect_left_in"], 2.0, places=4)
        self.assertAlmostEqual(spec["box_rect_top_in"], 1.0, places=4)
        self.assertAlmostEqual(spec["box_rect_w_in"], 6.4, places=4)
        self.assertAlmostEqual(spec["box_rect_h_in"], 5.2, places=4)

        # Nested `canvas` block + `scale_elements: "fixed_factor_1"` shorthand
        spec2 = ot.resolve_runtime_spec(
            "style_publication_minimal",
            style_overrides={
                "canvas": {
                    "scale_elements": "fixed_factor_1",
                    "canvas_in": [9.0, 7.2],
                }
            },
        )
        self.assertTrue(spec2["fixed_layer_scale"])
        self.assertAlmostEqual(spec2["page_rect_w_in"], 9.0, places=4)
        self.assertAlmostEqual(spec2["page_rect_h_in"], 7.2, places=4)

        # Export contract: layout_backend + clean_delivery
        exp_default = ot.resolve_export_spec({"formats": ["tif"]})
        self.assertEqual(exp_default["layout_backend"], "auto")
        self.assertFalse(exp_default["clean_delivery"])

        exp_ef = ot.resolve_export_spec(
            {"formats": ["tif"], "layout_backend": "emf_free_direct", "clean_delivery": True}
        )
        self.assertEqual(exp_ef["layout_backend"], "emf_free_direct")
        self.assertTrue(exp_ef["clean_delivery"])

        with self.assertRaises(ValueError):
            ot.resolve_export_spec({"layout_backend": "invalid_backend"})
        with self.assertRaises(ValueError):
            ot.resolve_style_bundle({"style_preset": "style_publication_minimal", "style_overrides": {"legend_ncols": 0}})
        with self.assertRaises(ValueError):
            ot.resolve_style_bundle({"style_preset": "style_publication_minimal", "style_overrides": {"canvas_in": [10.4]}})

    def test_02_layout_solver_balanced_legend_and_grid_align(self) -> None:
        # 4 medium items that fit 3 per row (not 4) should auto-balance to 2+2 instead of 3+1 orphan!
        entries_4 = [
            ("1.1", "Pristine"),
            ("1.2", "0.2C-2.0V"),
            ("1.3", "0.2C-4.3V"),
            ("1.4", "50th-2.0V"),
        ]
        rows_bal, _max_w = ls.pack_horizontal_legend_rows(
            entries_4,
            fs_pt=14.0,
            sw_w_pct=3.0,
            txt_gap_pct=1.0,
            inter_gap_pct=2.5,
            max_row_span_pct=52.0,
            unit_to_pct_w=0.14,
            balanced=True,
        )
        self.assertEqual(len(rows_bal), 2, rows_bal)
        self.assertEqual([r.count("\\l(") for r in rows_bal], [2, 2], rows_bal)

        # Explicit ncols=3 on 8 items -> 3 + 3 + 2
        entries_8 = [(f"1.{i}", f"Sample-{i}") for i in range(1, 9)]
        rows_3, _max_w3 = ls.pack_horizontal_legend_rows(
            entries_8,
            fs_pt=12.0,
            sw_w_pct=3.0,
            txt_gap_pct=1.0,
            inter_gap_pct=2.5,
            max_row_span_pct=85.0,
            unit_to_pct_w=0.14,
            ncols=3,
        )
        self.assertEqual([r.count("\\l(") for r in rows_3], [3, 3, 2], rows_3)

        # Box swatch requires wider swatch allowance than line swatch
        parts_line, ws_line, tot_line = ls.split_horizontal_legend_swatch_segments(
            "\\l(1.1) Short     \\l(1.2) VeryLongLabel",
            phys_fs_pt=12.0,
            w_pct=60.0,
            unit_to_pct_w=0.14,
            has_box_swatch=False,
        )
        parts_box, ws_box, tot_box = ls.split_horizontal_legend_swatch_segments(
            "\\l(1.1) Short     \\l(1.2) VeryLongLabel",
            phys_fs_pt=12.0,
            w_pct=60.0,
            unit_to_pct_w=0.14,
            has_box_swatch=True,
        )
        self.assertEqual(len(parts_line), 2)
        self.assertEqual(len(parts_box), 2)
        self.assertGreater(ws_box[0], ws_line[0])
        self.assertGreater(tot_box, tot_line)

        # align_horizontal_legend_grid: 3+3+2 keeps col 0 and col 1 widths identical across all 3 rows!
        row_splits = [
            ls.split_horizontal_legend_swatch_segments(
                "\\l(1.1) A     \\l(1.2) LongLabelB     \\l(1.3) C",
                phys_fs_pt=12.0,
                w_pct=70.0,
                unit_to_pct_w=0.14,
                has_box_swatch=True,
            ),
            ls.split_horizontal_legend_swatch_segments(
                "\\l(1.4) MediumA     \\l(1.5) B     \\l(1.6) C2",
                phys_fs_pt=12.0,
                w_pct=70.0,
                unit_to_pct_w=0.14,
                has_box_swatch=True,
            ),
            ls.split_horizontal_legend_swatch_segments(
                "\\l(1.7) Short     \\l(1.8) Tail",
                phys_fs_pt=12.0,
                w_pct=70.0,
                unit_to_pct_w=0.14,
                has_box_swatch=True,
            ),
        ]
        aligned = ls.align_horizontal_legend_grid(row_splits, inter_gap_pct=2.5)
        self.assertEqual([len(r[0]) for r in aligned], [3, 3, 2])
        # Column 0 segment width identical across all 3 rows (so Col 1 starts at identical X!)
        self.assertAlmostEqual(aligned[0][1][0], aligned[1][1][0], places=4)
        self.assertAlmostEqual(aligned[0][1][0], aligned[2][1][0], places=4)
        # Column 1 segment width identical across all 3 rows (so Col 2 starts at identical X!)
        self.assertAlmostEqual(aligned[0][1][1], aligned[1][1][1], places=4)
        self.assertAlmostEqual(aligned[0][1][1], aligned[2][1][1], places=4)
        # All 3 rows share identical grid total width so centered alignment keeps shorter 2-item last row left-aligned to Col 0!
        self.assertAlmostEqual(aligned[0][2], aligned[1][2], places=4)
        self.assertAlmostEqual(aligned[0][2], aligned[2][2], places=4)

    def test_03_layout_solver_plot_frame_align_mode_and_tags(self) -> None:
        # 2x3 heterogeneous grid:
        # Row 0: 3 spectra (page_w=10.4, page_h=8.0, frame=[0.18, 0.14, 0.68, 0.64], small left ink)
        # Row 1: 2 bar charts (wide left Y-tick ink, larger page_left_ext!) + 1 square heatmap
        #        (page_w=8.5, page_h=8.0, square frame, large bottom rotated-tick ink & right colorbar)
        panels = [
            {"panel_id": "a", "row": 0, "col": 0},
            {"panel_id": "b", "row": 0, "col": 1},
            {"panel_id": "c", "row": 0, "col": 2},
            {"panel_id": "d", "row": 1, "col": 0},
            {"panel_id": "e", "row": 1, "col": 1},
            {"panel_id": "f", "row": 1, "col": 2},
        ]
        intr = {
            "a": (10.4, 8.0),
            "b": (10.4, 8.0),
            "c": (10.4, 8.0),
            "d": (10.4, 8.0),
            "e": (10.4, 8.0),
            "f": (8.5, 8.0),
        }
        metrics = {
            "a": {"frame_rect_frac": [0.18, 0.14, 0.68, 0.64], "ink_rect_frac": [0.11, 0.10, 0.77, 0.78]},
            "b": {"frame_rect_frac": [0.18, 0.14, 0.68, 0.64], "ink_rect_frac": [0.11, 0.10, 0.77, 0.78]},
            "c": {"frame_rect_frac": [0.18, 0.14, 0.68, 0.64], "ink_rect_frac": [0.11, 0.10, 0.77, 0.78]},
            # Panel d has significantly wider outer left page whitespace (fx0=0.26 vs 0.18) -> tests global uniform_cols origin!
            "d": {"frame_rect_frac": [0.26, 0.14, 0.60, 0.64], "ink_rect_frac": [0.14, 0.10, 0.74, 0.80]},
            "e": {"frame_rect_frac": [0.22, 0.14, 0.64, 0.64], "ink_rect_frac": [0.12, 0.10, 0.76, 0.80]},
            # Square heatmap with tall bottom overhang (rotated X ticks) & right colorbar
            "f": {"frame_rect_frac": [0.20, 0.12, 0.56, 0.595], "ink_rect_frac": [0.11, 0.08, 0.84, 0.87]},
        }
        plan = ls.solve_compose_layout_mm(
            canvas={"width_mm": 183.0, "height_mm": 118.0, "margin_mm": 2.0, "gap_x_mm": 2.5, "gap_y_mm": 3.0},
            layout={
                "type": "grid",
                "rows": 2,
                "cols": 3,
                "align_mode": "plot_frame",
                "uniform_cols": True,
                "allow_margin_overlap": True,
            },
            panels=panels,
            panel_tags={
                "enabled": True,
                "auto": True,
                "style": "paren_lower",
                "anchor": "column_left_above_frame",
                "offset_mm": [-1.0, -1.0],
            },
            intrinsic_sizes=intr,
            panel_content_metrics=metrics,
        )
        self.assertEqual(plan["align_mode"], "plot_frame")
        by_id = plan["placements_by_id"]

        # 1. All 6 panels must have IDENTICAL physical plot-frame height!
        fh_a = by_id["a"]["frame_mm"][3]
        for pid in ("b", "c", "d", "e", "f"):
            self.assertAlmostEqual(by_id[pid]["frame_mm"][3], fh_a, delta=0.05, msg=f"frame_h mismatch on {pid}")

        # 2. Row 0 panels share identical frame top Y; Row 1 panels share identical frame top Y
        self.assertAlmostEqual(by_id["a"]["frame_mm"][1], by_id["b"]["frame_mm"][1], delta=0.05)
        self.assertAlmostEqual(by_id["a"]["frame_mm"][1], by_id["c"]["frame_mm"][1], delta=0.05)
        self.assertAlmostEqual(by_id["d"]["frame_mm"][1], by_id["e"]["frame_mm"][1], delta=0.05)
        self.assertAlmostEqual(by_id["d"]["frame_mm"][1], by_id["f"]["frame_mm"][1], delta=0.05)

        # 3. Columns 0, 1, 2 share identical left-frame X across Row 0 and Row 1 (despite d having larger page_left_ext!)
        self.assertAlmostEqual(by_id["a"]["frame_mm"][0], by_id["d"]["frame_mm"][0], delta=0.05)
        self.assertAlmostEqual(by_id["b"]["frame_mm"][0], by_id["e"]["frame_mm"][0], delta=0.05)
        self.assertAlmostEqual(by_id["c"]["frame_mm"][0], by_id["f"]["frame_mm"][0], delta=0.05)

        # 4. Panel tags stay inside canvas and align cleanly in each row
        for pid, p_rec in by_id.items():
            self.assertTrue(p_rec["tag"], pid)
            self.assertGreaterEqual(p_rec["tag_anchor_lu"][0], 0, pid)
            self.assertGreaterEqual(p_rec["tag_anchor_lu"][1], 0, pid)
        self.assertAlmostEqual(by_id["a"]["tag_anchor_mm"][1], by_id["b"]["tag_anchor_mm"][1], delta=0.05)
        self.assertAlmostEqual(by_id["d"]["tag_anchor_mm"][1], by_id["f"]["tag_anchor_mm"][1], delta=0.05)

        # 5. Any transparent-margin overlaps between adjacent GraphPage boxes are auto-recorded in overlap_pairs
        for pair in plan["margin_overlap_pairs"]:
            self.assertIn(pair, plan["overlap_pairs"])

    def test_04_gui_legend_spacing_and_layout_page_discovery(self) -> None:
        # Origin GUI saves `\l(1.1) \b(Pristine)` as `\l(1.1)\b( Pristine)` -> normalize back cleanly!
        gui_txt = "\\l(1.1)\\b( Pristine)\r\n\\l(1.2)\\b( 0.2C-2.0V)\n\\l(1.3)RawLabel"
        fixed = ob._normalize_legend_swatch_spacing(gui_txt)
        lines = fixed.splitlines()
        self.assertEqual(lines[0], "\\l(1.1) \\b(Pristine)")
        self.assertEqual(lines[1], "\\l(1.2) \\b(0.2C-2.0V)")
        self.assertEqual(lines[2], "\\l(1.3) RawLabel")
        self.assertEqual(ob._normalize_legend_swatch_spacing(fixed), fixed)

        # Fake Origin session where `op.pages("l")` is empty (exact real `originpro` behavior!)
        # while `op.po.GetPages()` returns Graph1 (type=3) + ComposeFig (type=11).
        class _FakePage:
            def __init__(self, name: str, ptype: int) -> None:
                self._name = name
                self.Name = name
                self._ptype = ptype

            def GetName(self) -> str:
                return self._name

            def GetType(self) -> int:
                return self._ptype

        class _FakePO:
            def GetPages(self) -> List[_FakePage]:
                return [_FakePage("Graph1", 3), _FakePage("ComposeFig", 11), _FakePage("Book1", 2)]

        class _FakeOp:
            po = _FakePO()

            def pages(self, ptype: str = ""):
                if ptype == "l":
                    return []
                return []

        found = ob.list_layout_pages_in_project(_FakeOp())
        self.assertEqual(found, ["ComposeFig"])

    def test_05_chart_grammar_multi_baseline_and_axis_show_ticks(self) -> None:
        cfg = {
            "mode": "chart_grammar",
            "title": "XPS_Stacked_Deconv",
            "x_axis": {"label": "Binding Energy", "unit": "eV", "invert": True, "major_step": 2.0, "show_ticks": True},
            "y_axis": {"label": "Intensity", "unit": "a.u.", "show_ticks": False},
            "layers": [
                {
                    "mark": "line_scatter",
                    "series": [
                        {"name": "BG_0", "x": [290, 288, 286], "y": [0.0, 0.0, 0.0], "role": "baseline", "stack_group": "s0"},
                        {
                            "name": "C-C_0",
                            "x": [290, 288, 286],
                            "y": [0.0, 0.8, 0.0],
                            "role": "component",
                            "fill_to_baseline": True,
                            "baseline_ref": "BG_0",
                            "stack_group": "s0",
                        },
                        {"name": "BG_1", "x": [290, 288, 286], "y": [1.5, 1.5, 1.5], "role": "baseline", "stack_group": "s1"},
                        {
                            "name": "C-O_1",
                            "x": [290, 288, 286],
                            "y": [1.5, 2.2, 1.5],
                            "role": "component",
                            "fill_to_baseline": True,
                            "baseline_ref": "BG_1",
                            "stack_group": "s1",
                        },
                    ],
                }
            ],
        }
        fig = cg.compile_config_to_figure_spec(cfg)
        p0 = fig.panels[0]
        self.assertTrue(p0.x_axis.invert)
        self.assertIs(p0.x_axis.show_ticks, True)
        self.assertIs(p0.y1_axis.show_ticks, False)
        ser = p0.layers[0].series
        self.assertEqual(ser[1].baseline_ref, "BG_0")
        self.assertEqual(ser[1].stack_group, "s0")
        self.assertEqual(ser[3].baseline_ref, "BG_1")
        self.assertEqual(ser[3].stack_group, "s1")

    def test_06_cli_help_and_clean_delivery_cleanup(self) -> None:
        cli_py = str(SCRIPTS_DIR / "run_pipeline.py")
        for subcmd, expected_flags in (
            ("export-compose", ("--layout", "--dpi", "--crop", "--layout-backend")),
            ("sync-layout", ("--from", "--to", "--export-tif", "--dpi")),
            ("export-ppt", ("--prefer-layout", "--insert-into", "--slide", "--ppt-mode")),
            ("run", ("--clean-delivery",)),
            ("run-batch", ("--clean-delivery",)),
        ):
            proc = subprocess.run(
                [sys.executable, "-B", cli_py, subcmd, "--help"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"{subcmd} --help failed: {proc.stderr}")
            for flg in expected_flags:
                self.assertIn(flg, proc.stdout, f"Missing {flg} in `{subcmd} --help`")

        # Clean-delivery cleanup removes intermediate QA/repro artifacts while keeping deliverables untouched
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            keep_opju = d / "Fig1.opju"
            keep_tif = d / "Fig1.tif"
            keep_xlsx = d / "Source_Data.xlsx"
            del_audit = d / "quality_audit.json"
            del_repro = d / "Fig1_repro_config.json"
            del_qa_dir = d / "_qa_previews"
            del_qa_dir.mkdir()
            (del_qa_dir / "Fig1_preview.jpg").write_bytes(b"jpg")
            for f in (keep_opju, keep_tif, keep_xlsx, del_audit, del_repro):
                f.write_bytes(b"data")

            removed = rp._cleanup_delivery_process_artifacts(d)
            self.assertTrue(keep_opju.is_file())
            self.assertTrue(keep_tif.is_file())
            self.assertTrue(keep_xlsx.is_file())
            self.assertFalse(del_audit.exists())
            self.assertFalse(del_repro.exists())
            self.assertFalse(del_qa_dir.exists())
            self.assertGreaterEqual(len(removed), 3)

    def test_07_detect_image_plot_frame_and_ink_frac_synthetic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img_p = Path(td) / "panel.png"
            im = Image.new("RGB", (600, 480), (255, 255, 255))
            dr = ImageDraw.Draw(im)
            # Draw sharp 3px plot frame at x=[120..500], y=[60..340]
            dr.rectangle([120, 60, 500, 340], outline=(0, 0, 0), width=3)
            # Draw Y-axis title blob to the left & dense rotated X-axis label block below
            dr.rectangle([48, 160, 72, 240], fill=(0, 0, 0))
            dr.rectangle([150, 360, 470, 420], fill=(30, 30, 30))
            im.save(img_p)

            m = ono.detect_image_plot_frame_and_ink_frac(img_p)
            fx, fy, fw, fh = m["frame_rect_frac"]
            ix, iy, iw, ih = m["ink_rect_frac"]
            self.assertAlmostEqual(fx, 120.0 / 600.0, delta=0.01)
            self.assertAlmostEqual(fy, 60.0 / 480.0, delta=0.01)
            self.assertAlmostEqual(fw, 381.0 / 600.0, delta=0.015)
            self.assertAlmostEqual(fh, 281.0 / 480.0, delta=0.015)
            self.assertLess(ix, fx)
            self.assertGreater(iy + ih, fy + fh)

    def test_08_zorder_overlap_compositor_and_uniform_cols_and_validate_compose(self) -> None:
        # 1. Verify z-order compositor NEVER mixes colors like ImageChops.darker and respects z-order!
        base = Image.new("RGB", (40, 40), (255, 255, 255))
        blue_panel = Image.new("RGB", (40, 40), (255, 255, 255))
        ImageDraw.Draw(blue_panel).rectangle([5, 5, 35, 35], fill=(43, 108, 176))
        red_panel = Image.new("RGB", (40, 40), (255, 255, 255))
        ImageDraw.Draw(red_panel).rectangle([12, 12, 28, 28], fill=(216, 75, 92))

        # Blue below, red on top (margin-transparent mode): red stays crisp red, white margin keeps blue!
        c1 = base.copy()
        ono._composite_panel_patch_zorder(c1, blue_panel, 0, 0, opaque=False)
        ono._composite_panel_patch_zorder(c1, red_panel, 0, 0, opaque=False)
        self.assertEqual(c1.getpixel((20, 20)), (216, 75, 92))
        self.assertEqual(c1.getpixel((8, 8)), (43, 108, 176))

        # Reverse order (red below, blue on top): blue wins cleanly (proving true non-commutative z-order!)
        c2 = base.copy()
        ono._composite_panel_patch_zorder(c2, red_panel, 0, 0, opaque=False)
        ono._composite_panel_patch_zorder(c2, blue_panel, 0, 0, opaque=False)
        self.assertEqual(c2.getpixel((20, 20)), (43, 108, 176))

        # Opaque inset paste: top panel white margin covers underlying blue cleanly!
        c3 = base.copy()
        ono._composite_panel_patch_zorder(c3, blue_panel, 0, 0, opaque=False)
        ono._composite_panel_patch_zorder(c3, red_panel, 0, 0, opaque=True)
        self.assertEqual(c3.getpixel((8, 8)), (255, 255, 255))
        self.assertEqual(c3.getpixel((20, 20)), (216, 75, 92))

        # 2. Verify `layout.uniform_cols=False` genuinely relaxes cross-row column locking
        panels = [
            {"panel_id": "a", "row": 0, "col": 0},
            {"panel_id": "b", "row": 0, "col": 1},
            {"panel_id": "c", "row": 1, "col": 0},
            {"panel_id": "d", "row": 1, "col": 1},
        ]
        intr = {"a": (10.4, 8.0), "b": (10.4, 8.0), "c": (10.4, 8.0), "d": (8.5, 8.0)}
        metrics = {
            "a": {"frame_rect_frac": [0.16, 0.14, 0.72, 0.64], "ink_rect_frac": [0.10, 0.10, 0.80, 0.78]},
            "b": {"frame_rect_frac": [0.16, 0.14, 0.72, 0.64], "ink_rect_frac": [0.10, 0.10, 0.80, 0.78]},
            "c": {"frame_rect_frac": [0.30, 0.14, 0.56, 0.64], "ink_rect_frac": [0.12, 0.10, 0.76, 0.80]},
            "d": {"frame_rect_frac": [0.18, 0.14, 0.60, 0.64], "ink_rect_frac": [0.10, 0.10, 0.80, 0.80]},
        }
        plan_u = ls.solve_compose_layout_mm(
            canvas={"width_mm": 183.0, "height_mm": 120.0, "margin_mm": 2.0, "gap_x_mm": 3.0, "gap_y_mm": 3.0},
            layout={"type": "grid", "rows": 2, "cols": 2, "align_mode": "plot_frame", "uniform_cols": True},
            panels=panels,
            intrinsic_sizes=intr,
            panel_content_metrics=metrics,
        )
        plan_free = ls.solve_compose_layout_mm(
            canvas={"width_mm": 183.0, "height_mm": 120.0, "margin_mm": 2.0, "gap_x_mm": 3.0, "gap_y_mm": 3.0},
            layout={"type": "grid", "rows": 2, "cols": 2, "align_mode": "plot_frame", "uniform_cols": False},
            panels=panels,
            intrinsic_sizes=intr,
            panel_content_metrics=metrics,
        )
        # uniform_cols=True locks b & d left frames; uniform_cols=False allows row 1 to pack independently!
        self.assertAlmostEqual(
            plan_u["placements_by_id"]["b"]["frame_mm"][0],
            plan_u["placements_by_id"]["d"]["frame_mm"][0],
            delta=0.05,
        )
        self.assertGreater(
            abs(plan_free["placements_by_id"]["b"]["frame_mm"][0] - plan_free["placements_by_id"]["d"]["frame_mm"][0]),
            1.0,
        )

        # 3. Verify `validate_compose_figure_config` accepts gap_x_mm, gap_y_mm, align_mode, uniform_cols, backend, clean_delivery
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            img1 = td_p / "p1.png"
            img2 = td_p / "p2.png"
            blue_panel.save(img1)
            red_panel.save(img2)
            cfg_v = {
                "mode": "compose_figure",
                "title": "ValTest",
                "output_dir": str(td_p / "out"),
                "canvas": {"width_mm": 183.0, "height_mm": 80.0, "margin_mm": 2.0, "gap_x_mm": 3.0, "gap_y_mm": 2.5},
                "layout": {
                    "type": "grid",
                    "rows": 1,
                    "cols": 2,
                    "align_mode": "plot_frame",
                    "allow_margin_overlap": True,
                    "uniform_cols": True,
                },
                "panel_tags": {
                    "enabled": True,
                    "anchor": "column_left_above_frame",
                    "offset_mm": [-1.5, -1.0],
                    "backend": "grobj_text",
                },
                "panels": [
                    {"panel_id": "a", "kind": "image", "source_image": str(img1), "row": 0, "col": 0},
                    {"panel_id": "b", "kind": "image", "source_image": str(img2), "row": 0, "col": 1},
                ],
                "export": {
                    "formats": ["tif"],
                    "dpi": 300,
                    "crop": "tight_in_page",
                    "layout_backend": "auto",
                    "clean_delivery": True,
                },
            }
            norm_cfg, _pre_plan, _inl, _meta = nw.validate_compose_figure_config(cfg_v, base_dir=td_p)
            self.assertEqual(norm_cfg["canvas"]["gap_mm"], {"x": 3.0, "y": 2.5})

            # 4. Verify tight-crop EMF-free ExportReceipt passes audit_rendered_deliverables cleanly
            tight_tif = td_p / "tight_out.tif"
            im_t = Image.new("RGB", (2161, 900), (255, 255, 255))
            ImageDraw.Draw(im_t).rectangle([80, 60, 2080, 840], outline=(0, 0, 0), width=4)
            ImageDraw.Draw(im_t).rectangle([200, 140, 1800, 720], fill=(43, 108, 176))
            im_t.save(tight_tif, format="TIFF", dpi=(300, 300), compression="tiff_lzw")
            exp_tight = ot.resolve_export_spec(
                {"formats": ["tif"], "dpi": 300, "compression": "lzw", "crop": "tight_in_page", "layout_backend": "auto"},
                journal_spec="nature_double_183mm",
            )
            aud_t = val.audit_rendered_deliverables(
                [tight_tif],
                export_spec=exp_tight,
                opju_snapshot={
                    "exports": [
                        {
                            "graph_name": "ComposeFig",
                            "format": "tif",
                            "path": str(tight_tif),
                            "requested": True,
                            "backend": "emf_free_direct",
                            "requested_margin": 3,
                            "effective_margin": None,
                            "requested_width_in": round(183.0 / 25.4, 6),
                            "requested_dpi": 300,
                            "image_size_px": [2161, 900],
                            "trimmed_margin": True,
                            "post_trim_size_px": [2161, 900],
                        }
                    ]
                },
            )
            self.assertEqual(aud_t["blocking_errors"], [], aud_t)
            self.assertTrue(aud_t["passed"], aud_t)

    def test_09_plotter_reversed_limits_and_white_bg_exact_composite(self) -> None:
        # 1. Reversed limits [292, 282] with invert=False, invert=True, or ascending [282, 292] + invert=True
        #    MUST all yield descending X axis (`from > to`, `invert == True`) in offline preview (never double-inverted!).
        for label, x_cfg, y_cfg in (
            ("rev_limits_only", {"limits": [292.0, 282.0]}, {"limits": [10.0, 0.0]}),
            ("rev_limits_plus_invert", {"limits": [292.0, 282.0], "invert": True}, {"limits": [10.0, 0.0], "invert": True}),
            ("asc_limits_plus_invert", {"limits": [282.0, 292.0], "invert": True}, {"limits": [0.0, 10.0], "invert": True}),
        ):
            cfg = {
                "mode": "chart_grammar",
                "title": f"OfflineRev_{label}",
                "x_axis": {"label": "Binding Energy", "unit": "eV", **x_cfg},
                "y_axis": {"label": "Depth", "unit": "nm", **y_cfg},
                "layers": [
                    {
                        "mark": "line_scatter",
                        "series": [{"name": "XPS", "x": [290.0, 286.0, 284.0], "y": [2.0, 7.0, 3.0]}],
                    }
                ],
            }
            fig = cg.compile_config_to_figure_spec(cfg)
            snap: dict = {}
            with tempfile.TemporaryDirectory() as td:
                plt_off.render_figure_spec_offline_preview(fig, td, qa_snapshot=snap, draft=True)
            ax_x = snap["graphs"][0]["layers"][0]["axes"]["x"]
            ax_y = snap["graphs"][0]["layers"][0]["axes"]["y"]
            self.assertTrue(ax_x["invert"], f"{label}: X axis double-inverted -> {ax_x}")
            self.assertGreater(ax_x["from"], ax_x["to"], f"{label}: X axis not descending -> {ax_x}")
            self.assertTrue(ax_y["invert"], f"{label}: Y axis double-inverted -> {ax_y}")
            self.assertGreater(ax_y["from"], ax_y["to"], f"{label}: Y axis not descending -> {ax_y}")

        # 1b. Inverted Y without limits + `interior_top` legend + >=2 series must expand visual top (`to < min(y)`),
        #     NEVER shrink `from` and clip data near max(y)!
        cfg_itop_inv = {
            "mode": "chart_grammar",
            "title": "OfflineRev_InteriorTopHeadroom",
            "legend_style": "interior_top",
            "x_axis": {"label": "X"},
            "y_axis": {"label": "Depth", "invert": True},
            "layers": [
                {
                    "mark": "line_scatter",
                    "series": [
                        {"name": "S1", "x": [1.0, 2.0, 3.0], "y": [0.0, 5.0, 10.0]},
                        {"name": "S2", "x": [1.0, 2.0, 3.0], "y": [1.0, 6.0, 9.0]},
                    ],
                }
            ],
        }
        fig_itop = cg.compile_config_to_figure_spec(cfg_itop_inv)
        snap_itop: dict = {}
        with tempfile.TemporaryDirectory() as td:
            plt_off.render_figure_spec_offline_preview(fig_itop, td, qa_snapshot=snap_itop, draft=True)
        ax_y_it = snap_itop["graphs"][0]["layers"][0]["axes"]["y"]
        self.assertTrue(ax_y_it["invert"], ax_y_it)
        self.assertGreaterEqual(ax_y_it["from"], 10.0, f"Inverted interior_top clipped data at bottom: {ax_y_it}")
        self.assertLess(ax_y_it["to"], 0.0, f"Inverted interior_top did not add visual top headroom: {ax_y_it}")

        # 2. White-background bit-exact preservation in `_composite_panel_patch_zorder(opaque=False)`:
        #    subtle pale tones (within 12 levels of white, e.g. colormap light end RGB=(249, 250, 252))
        #    pasted over pure white canvas must remain exact (249, 250, 252), never brightened!
        base_w = Image.new("RGB", (20, 20), (255, 255, 255))
        pale_im = Image.new("RGB", (20, 20), (255, 255, 255))
        ImageDraw.Draw(pale_im).rectangle([4, 4, 15, 15], fill=(249, 250, 252))
        ono._composite_panel_patch_zorder(base_w, pale_im, 0, 0, opaque=False)
        self.assertEqual(base_w.getpixel((10, 10)), (249, 250, 252))


@unittest.skipUnless(_HAS_ORIGINPRO, "Live OriginPro COM environment required")
class TestV97LiveOriginComposeAndRoundTrip(unittest.TestCase):
    """Host live OriginPro 2024 end-to-end gate (zero built-in templates, real complex composition)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="sciorigin_v97_live_")
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        ob.set_active_style()
        self._tmp.cleanup()

    def test_08_live_heterogeneous_compose_emf_free_roundtrip_and_layout_ppt(self) -> None:
        # --- 1. Build 3 real heterogeneous subpanels from scratch (zero built-in templates) ---
        # Panel A: Stacked multi-baseline inverted deconvolution spectrum (XPS-like)
        be = np.linspace(292.0, 282.0, 81)
        bg0 = np.zeros_like(be)
        pk0_a = 0.85 * np.exp(-0.5 * ((be - 284.8) / 0.65) ** 2)
        pk0_b = 0.42 * np.exp(-0.5 * ((be - 286.4) / 0.70) ** 2)
        env0 = bg0 + pk0_a + pk0_b

        bg1 = np.full_like(be, 1.35)
        pk1_a = 0.75 * np.exp(-0.5 * ((be - 284.8) / 0.65) ** 2)
        pk1_b = 0.62 * np.exp(-0.5 * ((be - 288.6) / 0.75) ** 2)
        env1 = bg1 + pk1_a + pk1_b

        cfg_a = {
            "mode": "chart_grammar",
            "title": "V97_PanelA_Deconv",
            "style_preset": "style_publication_minimal",
            "style_overrides": {
                "fixed_layer_scale": True,
                "lock_legend_pt": True,
                "legend_ncols": 2,
                "legend_grid_align": True,
                "canvas_in": [10.4, 8.0],
                "plot_box_in": [1.8, 0.9, 6.8, 5.4],
            },
            # Reversed limits [292, 282] WITHOUT explicit `invert: True` must still produce reversed X axis!
            "x_axis": {"label": "Binding Energy", "unit": "eV", "limits": [292.0, 282.0], "major_step": 2.0},
            "y_axis": {"label": "Intensity", "unit": "a.u.", "show_ticks": False, "limits": [-0.08, 2.55]},
            "legend_style": "interior_top",
            "layers": [
                {
                    "mark": "line_scatter",
                    "series": [
                        {"name": "BG_Pristine", "x": be.tolist(), "y": bg0.tolist(), "role": "baseline", "stack_group": "s0", "color": "#888888", "line_style": "dash", "line_width_pt": 1.0},
                        {"name": "C-C", "x": be.tolist(), "y": (bg0 + pk0_a).tolist(), "role": "component", "fill_to_baseline": True, "fill_alpha": 0.35, "baseline_ref": "BG_Pristine", "stack_group": "s0", "color": "#2B6CB0"},
                        {"name": "C-O", "x": be.tolist(), "y": (bg0 + pk0_b).tolist(), "role": "component", "fill_to_baseline": True, "fill_alpha": 0.35, "baseline_ref": "BG_Pristine", "stack_group": "s0", "color": "#D84B5C"},
                        {"name": "Fit_Pristine", "x": be.tolist(), "y": env0.tolist(), "role": "fit", "color": "#222222", "line_width_pt": 2.0},
                        {"name": "BG_Cycled", "x": be.tolist(), "y": bg1.tolist(), "role": "baseline", "stack_group": "s1", "color": "#888888", "line_style": "dash", "line_width_pt": 1.0},
                        {"name": "C-C (Cycled)", "x": be.tolist(), "y": (bg1 + pk1_a).tolist(), "role": "component", "fill_to_baseline": True, "fill_alpha": 0.35, "baseline_ref": "BG_Cycled", "stack_group": "s1", "color": "#3E86DE"},
                        {"name": "O-C=O", "x": be.tolist(), "y": (bg1 + pk1_b).tolist(), "role": "component", "fill_to_baseline": True, "fill_alpha": 0.35, "baseline_ref": "BG_Cycled", "stack_group": "s1", "color": "#009E73"},
                        {"name": "Fit_Cycled", "x": be.tolist(), "y": env1.tolist(), "role": "fit", "color": "#222222", "line_width_pt": 2.0},
                    ],
                }
            ],
            "export": {"formats": ["png"], "dpi": 150, "make_qa_preview": False},
        }
        out_a = self.tmp_dir / "panel_a"
        fig_a = cg.compile_config_to_figure_spec(cfg_a)
        res_a = ordr.render_figure_spec_origin(fig_a, out_a, out_opju=out_a / "panel_a.opju")
        opju_a = Path(res_a["opju"])
        self.assertTrue(opju_a.is_file())
        # Verify reversed [292, 282] limits without explicit invert=True still inverted X axis in Origin!
        snap_a_layers = ((res_a.get("opju_snapshot") or {}).get("graphs") or [{}])[0].get("layers") or [{}]
        xlim_a = snap_a_layers[0].get("xlim") or []
        self.assertEqual(len(xlim_a), 2, snap_a_layers[0])
        self.assertGreater(float(xlim_a[0]), float(xlim_a[1]), f"Expected inverted X axis for [292, 282], got {xlim_a}")

        # Panel B: Grouped bar chart with quantitative Y-ticks
        cfg_b = {
            "mode": "bar_grouped_gradient",
            "title": "V97_PanelB_Bar",
            "style_preset": "style_publication_minimal",
            "style_overrides": {
                "fixed_layer_scale": True,
                "lock_legend_pt": True,
                "canvas_in": [10.4, 8.0],
                "plot_box_in": [2.2, 0.9, 6.4, 5.4],
            },
            "categories": ["Pristine", "0.2C", "1.0C", "50th"],
            "x_axis": {"label": "Sample"},
            "y_axis": {"label": "Peak Area Ratio", "unit": "%", "limits": [0.0, 100.0]},
            "series": [
                {"name": "C-C", "y": [62.0, 54.0, 48.0, 42.0], "color": "#2B6CB0"},
                {"name": "C-O", "y": [24.0, 29.0, 32.0, 34.0], "color": "#D84B5C"},
                {"name": "C=O", "y": [10.0, 12.0, 14.0, 16.0], "color": "#009E73"},
                {"name": "CO3", "y": [4.0, 5.0, 6.0, 8.0], "color": "#E69F00"},
            ],
            "export": {"formats": ["png"], "dpi": 150, "make_qa_preview": False},
        }
        out_b = self.tmp_dir / "panel_b"
        fig_b = cg.compile_config_to_figure_spec(cfg_b)
        res_b = ordr.render_figure_spec_origin(fig_b, out_b, out_opju=out_b / "panel_b.opju")
        opju_b = Path(res_b["opju"])
        self.assertTrue(opju_b.is_file())

        # Panel C: Square matrix heatmap with categorical rotated X ticks & colorbar
        hm_panel = cg.PanelSpec(
            panel_id="hm",
            x_axis=cg.AxisSpec(
                which="x",
                label="State",
                categories=["Pristine", "0.2C-2V", "0.2C-4V", "50th-2V"],
                axis_kind="categorical",
                tick_policy={"angle_deg": 45},
            ),
            y1_axis=cg.AxisSpec(
                which="y1",
                label="Region",
                categories=["Surf", "Sub", "Bulk", "Core"],
                axis_kind="categorical",
            ),
            z_axis=cg.AxisSpec(which="z", label="Rel. Int.", unit="a.u."),
            layers=[
                cg.LayerSpec(
                    mark="matrix_heatmap",
                    show_value_labels=False,
                    series=[
                        cg.SeriesSpec(
                            name="Z",
                            matrix_x=[1, 2, 3, 4],
                            matrix_y=[1, 2, 3, 4],
                            matrix_z=[
                                [0.12, 0.34, 0.58, 0.81],
                                [0.22, 0.45, 0.67, 0.90],
                                [0.35, 0.55, 0.72, 0.86],
                                [0.48, 0.63, 0.79, 0.95],
                            ],
                        )
                    ],
                )
            ],
        )
        fig_c = cg.FigureSpec(
            title="V97_PanelC_Heatmap",
            mode="matrix_heatmap",
            panels=[hm_panel],
            style_preset="style_publication_minimal",
            journal_spec="nature_single_89mm",
            meta={"export_spec": {"formats": ["png"], "dpi": 150, "make_qa_preview": False}},
        )
        out_c = self.tmp_dir / "panel_c"
        res_c = ordr.render_figure_spec_origin(fig_c, out_c, out_opju=out_c / "panel_c.opju")
        opju_c = Path(res_c["opju"])
        self.assertTrue(opju_c.is_file())

        # --- 2. Compose heterogeneous 1x3 plate with plot_frame alignment & EMF-free auto export ---
        comp_dir = self.tmp_dir / "compose_out"
        comp_cfg = {
            "mode": "compose_figure",
            "title": "V97_Composite_Plate",
            "output_dir": str(comp_dir),
            "journal_spec": "nature_double_183mm",
            "canvas": {"width_mm": 183.0, "height_mm": 74.0, "margin_mm": 2.0, "gap_x_mm": 3.0, "gap_y_mm": 3.0},
            "layout": {
                "type": "grid",
                "rows": 1,
                "cols": 3,
                "align_mode": "plot_frame",
                "allow_margin_overlap": True,
            },
            "panel_tags": {
                "enabled": True,
                "auto": True,
                "style": "paren_lower",
                "font": "Times New Roman",
                "bold": True,
                "size_pt": 11.0,
                "anchor": "column_left_above_frame",
                "offset_mm": [-1.0, -1.0],
            },
            "panels": [
                {"panel_id": "a", "kind": "opju_graph", "source_opju": str(opju_a), "graph_index": 0, "row": 0, "col": 0},
                {"panel_id": "b", "kind": "opju_graph", "source_opju": str(opju_b), "graph_index": 0, "row": 0, "col": 1},
                {"panel_id": "c", "kind": "opju_graph", "source_opju": str(opju_c), "graph_index": 0, "row": 0, "col": 2},
            ],
            "export": {
                "formats": ["tif"],
                "dpi": 300,
                "compression": "lzw",
                "crop": "page",
                "layout_backend": "auto",
                "build_opju": True,
                "make_qa_preview": True,
            },
        }
        # Validate via the exact CLI preflight validator (`validate_compose_figure_config`) too!
        norm_comp_cfg, _pre_plan, _inl_specs, _pre_meta = nw.validate_compose_figure_config(
            comp_cfg, base_dir=comp_dir
        )
        comp_res = ono.compose_figure_origin(norm_comp_cfg, comp_dir)
        self.assertEqual(comp_res["status"], "ok", comp_res)
        self.assertTrue(comp_res["reopen_verified"])
        rec = comp_res["compose_receipt"]
        self.assertEqual(rec["align_mode"], "plot_frame")
        self.assertEqual(rec["layout_backend_used"], "emf_free_direct")
        self.assertTrue(rec["source_hashes_unchanged"])

        # Verify plot_frame alignment actually measured live frames and locked equal frame heights (not slot fallback!)
        lay_snap_chk = (comp_res["opju_snapshot"].get("layouts") or [{}])[0]
        g_objs_chk = [o for o in (lay_snap_chk.get("objects") or []) if o.get("kind") == "graph"]
        # Heterogeneous Panel A/B (10.4x8.0) vs Panel C heatmap (square) must NOT get identical page box heights!
        obj_heights_lu = [int(o["rect_lu"][3]) for o in g_objs_chk]
        self.assertEqual(len(obj_heights_lu), 3)
        self.assertGreater(max(obj_heights_lu) - min(obj_heights_lu), 50, f"Expected heterogeneous object heights in plot_frame mode, got {obj_heights_lu}")

        comp_opju = Path(comp_res["opju"])
        comp_tif = Path(comp_res["figures"]["tif"])
        self.assertTrue(comp_opju.is_file())
        self.assertTrue(comp_tif.is_file())

        # Audit rendered deliverables closed loop must pass with zero blocking errors!
        exp_spec = ot.resolve_export_spec(comp_cfg["export"], journal_spec="nature_double_183mm")
        audit = val.audit_rendered_deliverables(
            comp_res["all_exported_files"],
            export_spec=exp_spec,
            opju_snapshot=comp_res["opju_snapshot"],
            compose_receipt=rec,
        )
        self.assertEqual(audit["blocking_errors"], [], audit)
        self.assertTrue(audit["passed"], audit)

        # Verify TIFF metadata: 300 DPI RGB LZW, exact 183 mm width (+/- 3 px)
        with Image.open(comp_tif) as im_out:
            self.assertEqual(im_out.mode, "RGB")
            expected_px = int(round((183.0 / 25.4) * 300.0))
            self.assertAlmostEqual(im_out.width, expected_px, delta=3)
            arr_out = np.asarray(im_out)
            self.assertLess(float(arr_out.mean()), 252.0, "Composed TIFF looks blank!")

        # Verify live-linked panels & native editable tags in reopen snapshot
        lay_snap = (comp_res["opju_snapshot"].get("layouts") or [{}])[0]
        objs = list(lay_snap.get("objects") or [])
        graph_objs = [o for o in objs if o.get("kind") == "graph"]
        tag_objs = [o for o in objs if o.get("kind") == "tag"]
        self.assertEqual(len(graph_objs), 3)
        self.assertEqual(len(tag_objs), 3)
        self.assertTrue(all(int(o.get("oc_type_id") or 0) == 18 for o in graph_objs))
        self.assertTrue(all(int(o.get("oc_type_id") or 0) == 2 for o in tag_objs))
        self.assertFalse(any(str(o.get("name") or "").startswith("_TmpShTag_") for o in objs))

        # --- 3. Post-GUI hand-edit round-trip: `export_compose_opju` (read-only) ---
        sha_comp_before = tc.sha256_file(comp_opju)
        reexp_tif = self.tmp_dir / "reexport_300dpi.tif"
        re_res = ono.export_compose_opju(
            comp_opju,
            reexp_tif,
            dpi=300,
            crop="tight_in_page",
            trim_pad_px=24,
            target_width_mm=183.0,
            layout_backend="auto",
        )
        self.assertEqual(re_res["status"], "success", re_res)
        self.assertTrue(re_res["source_unchanged"])
        self.assertEqual(tc.sha256_file(comp_opju), sha_comp_before)
        self.assertEqual(re_res["layout_backend_used"], "emf_free_direct")
        self.assertTrue(reexp_tif.is_file())

        # --- 4. `sync_compose_layout` (1:1 panel/tag sync + topology mismatch guard) ---
        target_copy = self.tmp_dir / "target_plate.opju"
        shutil.copy2(comp_opju, target_copy)
        sync_tif = self.tmp_dir / "target_synced.tif"
        sync_res = ono.sync_compose_layout(
            comp_opju,
            target_copy,
            export_output=sync_tif,
            dpi=300,
            overwrite=True,
        )
        self.assertEqual(sync_res["status"], "success", sync_res)
        self.assertTrue(sync_res["reference_unchanged"])
        self.assertEqual(tc.sha256_file(comp_opju), sha_comp_before)
        self.assertEqual(sync_res["panels_synced"], 3)
        self.assertEqual(sync_res["tags_synced"], 3)
        self.assertTrue(Path(sync_res["backup_opju"]).is_file())
        self.assertTrue(sync_tif.is_file())

        # Topology mismatch guard: syncing 3-panel ref onto 1-graph non-layout opju must fail cleanly!
        bad_sync = ono.sync_compose_layout(comp_opju, opju_a, overwrite=True)
        self.assertEqual(bad_sync["status"], "error")
        self.assertEqual(bad_sync["error_code"], "ERR_LAYOUT_NOT_FOUND")

        # --- 5. `export_opju_to_ppt_ole` on composed `LayoutPage` (fixes `op.pages("l")` bug!) ---
        if _HAS_PPTX:
            deck_p = self.tmp_dir / "existing_deck.pptx"
            prs_init = _pptx_mod.Presentation()
            prs_init.slides.add_slide(prs_init.slide_layouts[6])
            prs_init.save(str(deck_p))

            out_deck = self.tmp_dir / "deck_with_compose.pptx"
            ppt_res = ono.export_opju_to_ppt_ole(
                comp_opju,
                out_deck,
                prefer_layout=True,
                insert_into_pptx=deck_p,
                slide_index=1,
                ppt_mode="image_300dpi",
            )
            self.assertEqual(ppt_res["status"], "success", ppt_res)
            self.assertTrue(out_deck.is_file())
            self.assertEqual([s["page_name"] for s in ppt_res["slides"]], [rec["layout_name"]])
            self.assertEqual(ppt_res["slides_updated"], 1)
            self.assertEqual(ppt_res["slides"][0]["slide_index"], 1)
            self.assertEqual(tc.sha256_file(comp_opju), sha_comp_before)

        # --- 6. Freeform real-overlap inset with `layout_backend: "auto"` MUST fall back to `native_expgraph` ---
        # Preserves opaque Origin top-over-bottom z-order instead of blending overlapping panels!
        ff_dir = self.tmp_dir / "compose_freeform_overlap"
        ff_cfg = {
            "mode": "compose_figure",
            "title": "V97_Freeform_Inset",
            "output_dir": str(ff_dir),
            "journal_spec": "nature_single_89mm",
            "canvas": {"width_mm": 89.0, "height_mm": 68.0, "margin_mm": 2.0},
            "layout": {
                "type": "freeform",
                "overlap_pairs": [["main", "inset"]],
            },
            "panel_tags": {"enabled": False},
            "panels": [
                {
                    "panel_id": "main",
                    "kind": "opju_graph",
                    "source_opju": str(opju_a),
                    "graph_index": 0,
                    "rect_mm": [2.0, 2.0, 85.0, 64.0],
                },
                {
                    "panel_id": "inset",
                    "kind": "opju_graph",
                    "source_opju": str(opju_b),
                    "graph_index": 0,
                    "rect_mm": [46.0, 6.0, 38.0, 29.0],
                },
            ],
            "export": {
                "formats": ["png"],
                "dpi": 150,
                "crop": "page",
                "layout_backend": "auto",
                "build_opju": True,
                "make_qa_preview": False,
            },
        }
        ff_res = ono.compose_figure_origin(ff_cfg, ff_dir)
        self.assertEqual(ff_res["status"], "ok", ff_res)
        self.assertEqual(ff_res["compose_receipt"]["layout_backend_used"], "native_expgraph")
        self.assertTrue(Path(ff_res["figures"]["png"]).is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
