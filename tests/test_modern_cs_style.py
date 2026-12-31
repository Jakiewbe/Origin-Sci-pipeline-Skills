"""Regression tests for opt-in modern CS/ML gridlines, borderless bars, ROC gain bands,
parity metrics, and all 18 deterministic specs in `examples/gallery_part8_cs_modern.py`."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chart_grammar as cg
import origin_builder as ob
import origin_theme as ot
from examples.gallery_part8_cs_modern import build_part8_specs


def test_modern_grid_and_borderless_bar_style_resolution():
    # Default legacy preset keeps grids OFF and dark bar borders intact.
    legacy = ot.resolve_runtime_spec("style_publication_minimal")
    assert legacy["grid_x"] is False
    assert legacy["grid_y"] is False
    assert legacy["bar_border_lw_pt"] > 0.0
    assert ob.build_origin_grid_lt_clause(legacy) == "layer.x.grid.show=0; layer.y.grid.show=0; "

    # Upgraded ML & AI classification presets enable subtle grids and borderless modern bars.
    for preset in ("style_machine_learning", "style_ai_classification"):
        sp = ot.resolve_runtime_spec(preset)
        assert sp["axis_frame"] == "open_l"
        assert sp["tick_direction"] == "out"
        assert sp["grid_x"] is True and sp["grid_y"] is True
        assert sp["bar_border_lw_pt"] == 0.0
        assert sp["pastel_fill_weight"] >= 0.80
        lt_xy = ob.build_origin_grid_lt_clause(sp)
        assert "layer.x.grid.show=1;" in lt_xy
        assert "layer.y.grid.show=1;" in lt_xy
        assert "layer.y.grid.majorWidth=" in lt_xy
        lt_y_only = ob.build_origin_grid_lt_clause(sp, allow_x=False, allow_y=True)
        assert "layer.x.grid.show=0; layer.y.grid.show=1;" in lt_y_only

    # Override validation permits bar_border_lw_pt == 0.0 and rejects negative / out-of-range values.
    ov_ok = ot.resolve_runtime_spec(
        "style_arial_clean",
        style_overrides={
            "axes": {"show_grid": "y", "grid_color": "#DCE3EC", "grid_style": "dashed"},
            "plots": {"bar_border_lw_pt": 0.0, "pastel_fill_weight": 0.88},
        },
    )
    assert ov_ok["grid_x"] is False and ov_ok["grid_y"] is True
    assert ov_ok["bar_border_lw_pt"] == 0.0
    assert abs(ov_ok["pastel_fill_weight"] - 0.88) < 1e-9

    with pytest.raises(ValueError, match="bar_border_lw_pt"):
        ot._validate_style_overrides_dict({"plots": {"bar_border_lw_pt": -0.5}})
    with pytest.raises(ValueError, match="pastel_fill_weight"):
        ot._validate_style_overrides_dict({"plots": {"pastel_fill_weight": 1.25}})


def test_roc_fill_top_model_and_parity_show_metrics():
    roc_cfg = {
        "mode": "roc_pr_curve",
        "curve_kind": "roc",
        "style_preset": "style_ai_classification",
        "fill_top_model": True,
        "fill_alpha": 0.14,
        "models": [
            {"name": "M1", "y_true": [0, 0, 0, 1, 1, 1], "y_score": [0.1, 0.2, 0.3, 0.7, 0.8, 0.9]},
            {"name": "M2", "y_true": [0, 0, 0, 1, 1, 1], "y_score": [0.2, 0.4, 0.5, 0.55, 0.7, 0.8]},
        ],
    }
    roc_spec = cg.compile_config_to_figure_spec(roc_cfg)
    s0, s1, chance = roc_spec.panels[0].layers[0].series[:3]
    assert s0.y_low is not None and s0.y_high is not None
    assert s0.fill_to_baseline is False
    assert abs(float(s0.fill_alpha) - 0.14) < 1e-9
    assert s1.y_low is None
    assert chance.meta["is_chance_line"]

    par_cfg = {
        "mode": "parity_residual_plot",
        "style_preset": "style_machine_learning",
        "show_metrics": True,
        "x": [1.0, 2.0, 3.0, 4.0, 5.0],
        "y": [1.1, 1.9, 3.2, 3.8, 5.1],
        "y_fit": [1.0, 2.0, 3.0, 4.0, 5.0],
    }
    par_spec = cg.compile_config_to_figure_spec(par_cfg)
    txt_guides = [g for g in par_spec.panels[0].guides if g.kind == "text"]
    assert len(txt_guides) == 1
    assert "R^2 =" in txt_guides[0].label and "RMSE =" in txt_guides[0].label and "MAE =" in txt_guides[0].label


@pytest.mark.parametrize("item", build_part8_specs(), ids=lambda it: it["jpg"])
def test_part8_cs_modern_specs_compile_cleanly(item):
    spec = cg.compile_config_to_figure_spec(item["config"])
    assert spec.panels, f"{item['jpg']} compiled with no panels"
    assert spec.mode == item["config"]["mode"]
