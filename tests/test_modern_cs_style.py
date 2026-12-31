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
    # Reversed model order: weaker model FIRST, stronger model SECOND -> shading must follow highest AUROC (index 1)!
    roc_cfg = {
        "mode": "roc_pr_curve",
        "curve_kind": "roc",
        "style_preset": "style_ai_classification",
        "fill_top_model": True,
        "fill_alpha": 0.14,
        "models": [
            {"name": "Weak", "y_true": [0, 0, 0, 0, 1, 1, 1, 1], "y_score": [0.45, 0.60, 0.30, 0.55, 0.50, 0.65, 0.40, 0.70]},
            {"name": "Strong", "y_true": [0, 0, 0, 0, 1, 1, 1, 1], "y_score": [0.05, 0.12, 0.18, 0.25, 0.75, 0.85, 0.92, 0.98]},
        ],
    }
    roc_spec = cg.compile_config_to_figure_spec(roc_cfg)
    s_weak, s_strong, chance = roc_spec.panels[0].layers[0].series[:3]
    assert s_weak.y_low is None
    assert s_strong.y_low is not None and s_strong.y_high is not None
    assert s_strong.fill_to_baseline is False
    assert abs(float(s_strong.fill_alpha) - 0.14) < 1e-9
    assert chance.meta["is_chance_line"]

    # Tie-break deterministically by lowest index when scores are equal (PR curve)
    pr_tie_cfg = {
        "mode": "roc_pr_curve",
        "curve_kind": "pr",
        "fill_top_model": True,
        "models": [
            {"name": "TieA", "y_true": [0, 0, 1, 1], "y_score": [0.1, 0.2, 0.8, 0.9]},
            {"name": "TieB", "y_true": [0, 0, 1, 1], "y_score": [0.1, 0.2, 0.8, 0.9]},
        ],
    }
    pr_spec = cg.compile_config_to_figure_spec(pr_tie_cfg)
    assert pr_spec.panels[0].layers[0].series[0].y_low is not None
    assert pr_spec.panels[0].layers[0].series[1].y_low is None

    # Exact independent R^2 / RMSE check on `discipline_gallery.machine_learning` parity plot (SS_tot uses Reference, NOT noisy Prediction!)
    import numpy as np
    from examples.discipline_gallery import configurations as _disc_cfgs

    ml_cfg = dict(_disc_cfgs()["machine_learning"])
    ml_cfg["style_preset"] = "style_machine_learning"
    par_spec = cg.compile_config_to_figure_spec(ml_cfg)
    ref_arr = np.asarray(ml_cfg["x"], dtype=float)
    pred_arr = np.asarray(ml_cfg["y"], dtype=float)
    err_arr = pred_arr - ref_arr
    expected_r2 = 1.0 - float(np.sum(err_arr ** 2)) / float(np.sum((ref_arr - float(np.mean(ref_arr))) ** 2))
    expected_rmse = float(np.sqrt(np.mean(err_arr ** 2)))
    assert abs(par_spec.summary_metrics["r2"] - expected_r2) < 1e-6
    assert abs(par_spec.summary_metrics["rmse"] - expected_rmse) < 1e-5
    txt_guides = [g for g in par_spec.panels[0].guides if g.kind == "text"]
    assert len(txt_guides) == 1
    assert f"R^2 = {expected_r2:.3f}" in txt_guides[0].label
    assert "R^2 = 0.986" in txt_guides[0].label

    # Mismatched external y_residual must NOT fabricate an R^2 from incompatible residuals
    bad_res_spec = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "x": [1.0, 2.0, 3.0, 4.0],
            "y": [1.1, 2.1, 3.1, 4.1],
            "y_fit": [1.0, 2.0, 3.0, 4.0],
            "y_residual": [5.0, -5.0, 5.0, -5.0],
        }
    )
    assert "r2" not in bad_res_spec.summary_metrics

    # metrics_reference='x' MUST reject non-identity y_fit != x so summary never contradicts plotted y - y_fit residuals
    with pytest.raises(ValueError, match="metrics_reference='x'"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "parity_residual_plot",
                "show_metrics": True,
                "metrics_reference": "x",
                "x": [1.0, 2.0, 3.0],
                "y": [1.0, 2.0, 3.0],
                "y_fit": [2.0, 3.0, 4.0],
            }
        )

    # Identical explicit y_residual on identity parity plot gives identical RMSE, MAE, R^2
    par_base_cfg = {
        "mode": "parity_residual_plot",
        "show_metrics": True,
        "metrics_reference": "x",
        "x": [1.0, 2.0, 3.0, 4.0],
        "y": [1.2, 1.9, 3.1, 3.8],
        "y_fit": [1.0, 2.0, 3.0, 4.0],
    }
    s_imp = cg.compile_config_to_figure_spec(par_base_cfg)
    s_exp = cg.compile_config_to_figure_spec({**par_base_cfg, "y_residual": [0.2, -0.1, 0.1, -0.2]})
    assert s_imp.summary_metrics == s_exp.summary_metrics

    # PR fill_top_model MUST NOT mix ROC-only fallback AUROC=1.0 against genuine PR AUPRC=0.8
    pr_mixed_spec = cg.compile_config_to_figure_spec(
        {
            "mode": "roc_pr_curve",
            "curve_kind": "pr",
            "fill_top_model": True,
            "models": [
                {
                    "name": "RealPR",
                    "fpr": [0.0, 0.2, 1.0],
                    "tpr": [0.0, 0.75, 1.0],
                    "recall": [0.0, 0.5, 1.0],
                    "precision": [1.0, 0.8, 0.6],
                },
                {"name": "RocOnly", "fpr": [0.0, 0.0, 1.0], "tpr": [0.0, 1.0, 1.0]},
            ],
        }
    )
    assert pr_mixed_spec.panels[0].layers[0].series[0].y_low is not None
    assert pr_mixed_spec.panels[0].layers[0].series[1].y_low is None

    # PR manual fill_to_baseline=True on ROC-only fallback model MUST fail fast (refuse fake PR shading)
    with pytest.raises(ValueError, match="no precision-recall curve data"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "roc_pr_curve",
                "curve_kind": "pr",
                "models": [
                    {
                        "name": "RealPR",
                        "fpr": [0.0, 0.2, 1.0],
                        "tpr": [0.0, 0.75, 1.0],
                        "recall": [0.0, 0.5, 1.0],
                        "precision": [1.0, 0.8, 0.6],
                    },
                    {"name": "RocOnly", "fpr": [0.0, 0.05, 1.0], "tpr": [0.0, 0.95, 1.0], "fill_to_baseline": True},
                ],
            }
        )

    # Parity scale invariance: offset x=1e9 rejects y_fit = x + 0.75 under metrics_reference='x'
    with pytest.raises(ValueError, match="metrics_reference='x'"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "parity_residual_plot",
                "show_metrics": True,
                "metrics_reference": "x",
                "x": [1e9, 1e9 + 1.0, 1e9 + 2.0],
                "y": [1e9, 1e9 + 1.0, 1e9 + 2.0],
                "y_fit": [1e9 + 0.75, 1e9 + 1.75, 1e9 + 2.75],
            }
        )

    # Parity tiny scale (1e-7): exact scale-invariance vs 1.0 scale (R^2 = -1.5 on [0,1,2]), non-zero RMSE/MAE, non-'0.00' callout
    ref_par = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "x": [0.0, 1.0, 2.0],
            "y": [0.0, 2.0, 4.0],
            "y_fit": [0.0, 1.0, 2.0],
        }
    )
    tiny_par = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "x": [0.0, 1e-7, 2e-7],
            "y": [0.0, 2e-7, 4e-7],
            "y_fit": [0.0, 1e-7, 2e-7],
        }
    )
    assert abs(ref_par.summary_metrics["r2"] - (-1.5)) < 1e-9
    assert abs(tiny_par.summary_metrics["r2"] - ref_par.summary_metrics["r2"]) < 1e-9
    assert tiny_par.summary_metrics["rmse"] > 1e-7
    assert tiny_par.summary_metrics["mae"] > 9e-8
    tiny_txt = [g.label for g in tiny_par.panels[0].guides if g.kind == "text"][0]
    assert "RMSE = 0.00" not in tiny_txt and "MAE = 0.00" not in tiny_txt and "R^2 = -1.500" in tiny_txt


@pytest.mark.parametrize("item", build_part8_specs(), ids=lambda it: it["jpg"])
def test_part8_cs_modern_specs_compile_cleanly(item):
    spec = cg.compile_config_to_figure_spec(item["config"])
    assert spec.panels, f"{item['jpg']} compiled with no panels"
    assert spec.mode == item["config"]["mode"]
