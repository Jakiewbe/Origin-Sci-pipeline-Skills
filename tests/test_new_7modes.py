"""Regression tests for the 7 v9.5 chart_grammar modes (`surface_4d_colormap`, L-shape triples, ridgeline, 4D bubble, parity-residual, dumbbell/lollipop) and JSON `data_file` hydration."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chart_grammar as cg  # noqa: E402
import run_pipeline as rp  # noqa: E402

NEW_7_MODES = (
    "surface_4d_colormap",
    "marginal_joint_lshape",
    "lshape_operando_triple",
    "ridge_joyplot",
    "bubble_4d_scatter",
    "parity_residual_plot",
    "dumbbell_slope_plot",
)


class TestNewSevenModes(unittest.TestCase):
    def test_all_7_templates_compile_and_validate_in_memory(self):
        for mode in NEW_7_MODES:
            with self.subTest(mode=mode):
                tpl = cg.generate_mode_template(mode)
                self.assertEqual(tpl.get("mode"), mode)
                spec = cg.compile_config_to_figure_spec(tpl)
                self.assertEqual(spec.mode, mode)
                self.assertGreaterEqual(len(spec.panels), 1)
                spec.validate()

    def test_waterfall_3d_and_lollipop_and_cat_bubble_variants(self):
        wf = cg.generate_mode_template("surface_4d_colormap")
        wf["sub_type"] = "waterfall_3d"
        spec_wf = cg.compile_config_to_figure_spec(wf)
        self.assertEqual(spec_wf.panels[0].layers[0].mark, "waterfall_3d")

        lol = {
            "mode": "dumbbell_slope_plot",
            "variant": "lollipop",
            "title": "Lollipop_Test",
            "categories": ["Feat A", "Feat B", "Feat C"],
            "values": [0.42, -0.18, -0.35],
            "x_label": "SHAP impact",
        }
        spec_lol = cg.compile_config_to_figure_spec(lol)
        self.assertEqual(spec_lol.subtype, "lollipop")
        self.assertLess(spec_lol.panels[0].x_axis.limits[0], -0.40)

        bub = {
            "mode": "bubble_4d_scatter",
            "title": "CatBubble_Test",
            "x": [0.35, 0.48, 0.62],
            "y": ["MAPK pathway", "Oxidative stress", "Apoptosis"],
            "size": [18, 26, 12],
            "color_value": [2.4, 4.1, 1.9],
            "x_label": "GeneRatio",
            "y_label": "Pathway",
        }
        spec_bub = cg.compile_config_to_figure_spec(bub)
        self.assertEqual(spec_bub.panels[0].y1_axis.axis_kind, "categorical")
        self.assertEqual(len(spec_bub.panels[0].y1_axis.categories), 3)

    def test_data_file_json_hydration_and_security_whitelist(self):
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            data_p = td / "parity_payload.json"
            data_p.write_text(
                json.dumps(
                    {
                        "x": [1.0, 2.0, 3.0, 4.0],
                        "y": [1.1, 1.9, 3.2, 3.9],
                        "y_fit": [1.0, 2.0, 3.0, 4.0],
                        "origin_extension": {"kind": "should_be_ignored"},
                        "writeback": {"enabled": True},
                        "output_dir": "/evil/path",
                    }
                ),
                encoding="utf-8",
            )
            cfg_p = td / "task_config.json"
            cfg_p.write_text(
                json.dumps(
                    {
                        "mode": "parity_residual_plot",
                        "title": "DataFile_Hydrate_Test",
                        "output_dir": str(td / "out"),
                        "data_file": "parity_payload.json",
                        "x_label": "Observed (mV)",
                        "y_label": "Predicted (mV)",
                    }
                ),
                encoding="utf-8",
            )
            val_res = rp.cmd_validate_config(cfg_p)
            self.assertEqual(val_res.get("status"), "valid", msg=str(val_res))
            raw_cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
            raw_cfg["_config_dir"] = str(td)
            spec = cg.compile_config_to_figure_spec(raw_cfg)
            self.assertEqual(len(spec.panels), 2)
            self.assertNotIn("origin_extension", raw_cfg)
            self.assertNotIn("writeback", raw_cfg)

    def test_all_7_modes_skip_origin_pipeline_and_validate(self):
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            for mode in NEW_7_MODES:
                with self.subTest(mode=mode):
                    tpl = cg.generate_mode_template(mode)
                    out_dir = td / f"out_{mode}"
                    tpl["output_dir"] = str(out_dir)
                    tpl["export"] = {"formats": ["png"], "dpi": 150, "make_qa_preview": True}
                    cfg_p = td / f"cfg_{mode}.json"
                    cfg_p.write_text(json.dumps(tpl, indent=2), encoding="utf-8")

                    val_res = rp.cmd_validate_config(cfg_p)
                    self.assertEqual(val_res.get("status"), "valid", msg=str(val_res))

                    run_res = rp.cmd_run_config(cfg_p, skip_origin=True)
                    self.assertEqual(run_res.get("status"), "success", msg=str(run_res))
                    self.assertEqual(run_res.get("execution_mode"), "offline_preview")
                    self.assertTrue((out_dir / "quality_audit.json").is_file())

    def test_linked_top_x_formula_compaction_and_xy_fit_propagation(self):
        import origin_renderer as ordr

        raw_compact, expr_x1, expr_x2 = ordr._compact_axis_formula("1000.0 / x - 273.15")
        self.assertEqual(raw_compact, "1000.0/x-273.15")
        self.assertEqual(expr_x1, "1000.0/X1-273.15")
        self.assertEqual(expr_x2, "1000.0/X2-273.15")
        self.assertNotIn(" ", expr_x1)
        self.assertNotIn(" ", expr_x2)

        spec = cg.compile_config_to_figure_spec(
            {
                "mode": "xy_fit_and_band",
                "title": "Arrhenius_DualX_Check",
                "model": "linear",
                "x": [2.85, 3.0, 3.15, 3.3, 3.45, 3.6],
                "y": [4.45, 3.92, 3.41, 2.91, 2.42, 1.92],
                "x_label": "1000 / T (K^{-1})",
                "y_label": "ln(T / R_{ct})",
                "linked_top_x": {"label": "Temperature (°C)", "formula": "1000.0/x - 273.15"},
                "style_overrides": {"axes": {"frame": "box", "tick_direction": "out"}},
            }
        )
        self.assertIsNotNone(spec.panels[0].x_axis.linked_top)
        self.assertEqual(spec.panels[0].x_axis.linked_top["formula"], "1000.0/x - 273.15")
        self.assertEqual(spec.theme.get("tick_direction"), "out")

    def test_open_l_axis_and_expanded_hydration_keys(self):
        spec = cg.compile_config_to_figure_spec(
            {
                "mode": "free_energy_diagram",
                "title": "OpenL_Style_Test",
                "style_preset": "style_publication_minimal",
                "style_overrides": {"axes": {"frame": "open_l", "tick_direction": "out", "box_lw_pt": 2.2}},
                "x_label": "Reaction Coordinate",
                "y_label": "Delta G (eV)",
                "steps": ["*", "*OOH", "*O", "*OH", "H2O"],
                "pathways": [{"name": "Cat A", "values": [0.0, 0.35, -0.8, -0.25, -1.2]}],
            }
        )
        self.assertEqual(spec.theme.get("axis_frame"), "open_l")
        self.assertEqual(spec.theme.get("tick_direction"), "out")
        import origin_theme as ot
        rt = ot.resolve_runtime_spec(spec.theme, style_overrides=spec.theme.get("style_overrides"))
        self.assertEqual(rt.get("axis_frame"), "open_l")
        self.assertEqual(rt.get("tick_direction"), "out")
        self.assertAlmostEqual(float(rt.get("box_lw_pt")), 2.2)

        for k in ("vectors", "u", "v", "genes", "log2fc", "fdr", "pathways", "steps", "integrals", "tracks", "x_breaks"):
            self.assertIn(k, cg._DATA_FILE_HYDRATE_KEYS)


if __name__ == "__main__":
    unittest.main()
