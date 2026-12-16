"""Regression tests for panel-level `show_legend` overrides in `chart_grammar.compile_config_to_figure_spec`."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chart_grammar as cg  # noqa: E402


def _two_panel_cfg(*, global_show=None, p0_show=None, p1_show=None) -> dict:
    p0 = {
        "panel_id": "p0",
        "row": 0,
        "col": 0,
        "layers": [
            {
                "layer_id": "l0",
                "series": [{"series_id": "s0", "name": "A", "mark": "line", "x": [0.0, 1.0], "y": [0.0, 1.0]}],
            }
        ],
    }
    p1 = {
        "panel_id": "p1",
        "row": 0,
        "col": 1,
        "layers": [
            {
                "layer_id": "l1",
                "series": [{"series_id": "s1", "name": "B", "mark": "line", "x": [0.0, 1.0], "y": [1.0, 2.0]}],
            }
        ],
    }
    if p0_show is not None:
        p0["show_legend"] = p0_show
    if p1_show is not None:
        p1["show_legend"] = p1_show
    cfg: dict = {
        "mode": "chart_grammar",
        "title": "ShowLegendOverrideCheck",
        "output_dir": "out_show_legend",
        "panels": [p0, p1],
    }
    if global_show is not None:
        cfg["show_legend"] = global_show
    return cfg


class TestShowLegendPanelOverride(unittest.TestCase):
    def test_global_false_panel0_true_panel1_unset(self):
        spec = cg.compile_config_to_figure_spec(_two_panel_cfg(global_show=False, p0_show=True))
        self.assertNotEqual(spec.panels[0].legend_style, "none")
        self.assertFalse(bool(spec.panels[0].meta.get("explicit_legend_style")))
        self.assertEqual(spec.panels[1].legend_style, "none")
        self.assertTrue(bool(spec.panels[1].meta.get("explicit_legend_style")))

    def test_global_false_both_true(self):
        spec = cg.compile_config_to_figure_spec(_two_panel_cfg(global_show=False, p0_show=True, p1_show=True))
        self.assertNotEqual(spec.panels[0].legend_style, "none")
        self.assertNotEqual(spec.panels[1].legend_style, "none")

    def test_global_false_both_unset(self):
        spec = cg.compile_config_to_figure_spec(_two_panel_cfg(global_show=False))
        self.assertEqual(spec.panels[0].legend_style, "none")
        self.assertEqual(spec.panels[1].legend_style, "none")
        self.assertTrue(bool(spec.panels[0].meta.get("explicit_legend_style")))
        self.assertTrue(bool(spec.panels[1].meta.get("explicit_legend_style")))

    def test_global_true_panel0_false(self):
        spec = cg.compile_config_to_figure_spec(_two_panel_cfg(global_show=True, p0_show=False))
        self.assertEqual(spec.panels[0].legend_style, "none")
        self.assertTrue(bool(spec.panels[0].meta.get("explicit_legend_style")))
        self.assertNotEqual(spec.panels[1].legend_style, "none")

    def test_global_unset_panel1_false(self):
        spec = cg.compile_config_to_figure_spec(_two_panel_cfg(p1_show=False))
        self.assertNotEqual(spec.panels[0].legend_style, "none")
        self.assertEqual(spec.panels[1].legend_style, "none")
        self.assertTrue(bool(spec.panels[1].meta.get("explicit_legend_style")))

    def test_single_panel_global_false_still_hides_legend(self):
        cfg = {
            "mode": "chart_grammar",
            "title": "SinglePanelHide",
            "output_dir": "out_single",
            "show_legend": False,
            "panels": [
                {
                    "panel_id": "p0",
                    "layers": [
                        {
                            "layer_id": "l0",
                            "series": [{"series_id": "s0", "name": "A", "mark": "line", "x": [0.0, 1.0], "y": [0.0, 1.0]}],
                        }
                    ],
                }
            ],
        }
        spec = cg.compile_config_to_figure_spec(cfg)
        self.assertEqual(spec.panels[0].legend_style, "none")
        self.assertTrue(bool(spec.panels[0].meta.get("explicit_legend_style")))


if __name__ == "__main__":
    unittest.main()
