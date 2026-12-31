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

    # Blocker #6: curve_kind="pr" MUST reject ANY model lacking valid PR curve data (even without fill, or with scalar auprc=0.37)
    for bad_pr_model in (
        {"name": "RocOnly", "fpr": [0.0, 0.0, 1.0], "tpr": [0.0, 1.0, 1.0]},
        {"name": "RocScalarAuprc", "fpr": [0.0, 0.2, 1.0], "tpr": [0.0, 0.8, 1.0], "auprc": 0.37},
        {"name": "RocFill", "fpr": [0.0, 0.05, 1.0], "tpr": [0.0, 0.95, 1.0], "fill_to_baseline": True},
        {"name": "RocAlpha", "fpr": [0.0, 0.05, 1.0], "tpr": [0.0, 0.95, 1.0], "fill_alpha": 0.3},
    ):
        with pytest.raises(ValueError, match="precision-recall curve data"):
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
                        bad_pr_model,
                    ],
                }
            )

    # Constant y=[0.1, 0.1, 0.1] must omit r2 (avoid IEEE-754 mean-rounding ss_tot=1e-33 -> r2=-5.19e31 blowup!)
    const_par = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "x": [0.1, 0.1, 0.1],
            "y": [0.1, 0.1, 0.1],
            "y_fit": [0.2, 0.2, 0.2],
        }
    )
    assert "r2" not in const_par.summary_metrics
    assert abs(const_par.summary_metrics["rmse"] - 0.1) < 1e-12

    # Blocker #4: large-offset (1e15) R^2 uses shifted variance (returns exact -1.0, not 0.0) & rejects fake zero residual
    hi_off_par = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "metrics_reference": "y",
            "x": [0.0, 1.0],
            "y": [1e15, 1e15 + 0.125],
            "y_fit": [1e15, 1e15],
        }
    )
    assert abs(hi_off_par.summary_metrics["r2"] - (-1.0)) < 1e-12

    hi_fake_res = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "metrics_reference": "y",
            "x": [0.0, 1.0, 2.0],
            "y": [1e15, 1e15 + 1.0, 1e15 + 2.0],
            "y_fit": [1e15, 1e15, 1e15],
            "y_residual": [0.0, 0.0, 0.0],
        }
    )
    # Blocker #7: inconsistent external residual suppresses ALL contradicting fit metrics (r2, rmse, mae) & top callout
    assert "r2" not in hi_fake_res.summary_metrics
    assert "rmse" not in hi_fake_res.summary_metrics
    assert "mae" not in hi_fake_res.summary_metrics
    assert not any(g.kind == "text" and "RMSE = 0.00" in g.label for g in hi_fake_res.panels[0].guides)

    # Blocker #7: conflicting top-level y/y_fit alongside `series` MUST fail fast (single source of truth)
    with pytest.raises(ValueError, match="conflicting top-level"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "parity_residual_plot",
                "show_metrics": True,
                "series": [
                    {"name": "Obs", "x": [0.0, 1.0, 2.0], "y": [0.0, 1.0, 2.0]},
                    {"name": "Fit", "x": [0.0, 1.0, 2.0], "y": [2.0, 1.0, 0.0]},
                ],
                "y": [0.0, 1.0, 2.0],
                "y_fit": [0.0, 1.0, 2.0],
            }
        )

    # Blocker #5: PR empty recall=[]/precision=[] rejected; heterogeneous prevalences emit matched per-model baselines
    with pytest.raises(ValueError, match="length >= 2"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "roc_pr_curve",
                "curve_kind": "pr",
                "models": [
                    {"name": "EmptyPR", "fpr": [0.0, 0.2, 1.0], "tpr": [0.0, 0.8, 1.0], "recall": [], "precision": [], "fill_to_baseline": True},
                ],
            }
        )

    het_pr = cg.compile_config_to_figure_spec(
        {
            "mode": "roc_pr_curve",
            "curve_kind": "pr",
            "fill_top_model": True,
            "models": [
                {"name": "LowPrev", "y_true": [0] * 9 + [1], "y_score": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.65]},
                {"name": "HalfPrev", "y_true": [0] * 5 + [1] * 5, "y_score": [0.05, 0.1, 0.15, 0.2, 0.25, 0.75, 0.8, 0.85, 0.9, 0.95]},
            ],
        }
    )
    het_series = het_pr.panels[0].layers[0].series
    win_ser = het_series[1]
    assert win_ser.y_low is not None and min(win_ser.y_low) == pytest.approx(0.5, abs=1e-6)
    base_lines = [s for s in het_series if s.meta.get("is_chance_line")]
    assert len(base_lines) == 2
    assert base_lines[0].y == [pytest.approx(0.1, abs=1e-6), pytest.approx(0.1, abs=1e-6)]
    assert base_lines[1].y == [pytest.approx(0.5, abs=1e-6), pytest.approx(0.5, abs=1e-6)]

    # Suggestion #3: unrounded float precision preserved in PR shade_lo (1/3 not truncated to 6 decimals)
    unrnd_pr = cg.compile_config_to_figure_spec(
        {
            "mode": "roc_pr_curve",
            "curve_kind": "pr",
            "fill_top_model": True,
            "models": [
                {"name": "ThirdPrev", "y_true": [0, 0, 1], "y_score": [0.1, 0.2, 0.9]},
            ],
        }
    )
    assert abs(min(unrnd_pr.panels[0].layers[0].series[0].y_low) - (1.0 / 3.0)) < 1e-12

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


def test_part8_cs_modern_rng_isolation_and_exact_unclipped_ci():
    import numpy as np
    from examples.gallery_part8_cs_modern import build_part8_entries

    entries = {e["id"]: e for e in build_part8_entries()}

    # Blocker #8 + Suggestion #1: isolated RNG preserves exact committed p12_b, p12_d, p12_g, p13_f, p13_g data
    import hashlib
    import json

    for pid_h, exp_h in (
        ("p12_g", "795cb7c67dd3c472"),
        ("p13_f", "2f17a805f2e13238"),
        ("p13_g", "fb25148863cdadaa"),
    ):
        blob = json.dumps(entries[pid_h]["data"], sort_keys=True, separators=(",", ":")).encode("utf-8")
        assert hashlib.sha256(blob).hexdigest()[:16] == exp_h

    p12b_x = np.asarray(entries["p12_b"]["data"]["x"], dtype=float)
    p12b_y = np.asarray(entries["p12_b"]["data"]["y"], dtype=float)
    sl, ic = np.polyfit(p12b_x, p12b_y, 1)
    r2_12b = 1.0 - float(np.sum((p12b_y - (sl * p12b_x + ic)) ** 2)) / float(np.sum((p12b_y - float(p12b_y.mean())) ** 2))
    assert f"{r2_12b:.4f}" == "0.9856"

    spec_12d = cg.compile_config_to_figure_spec({**entries["p12_d"]["data"], **entries["p12_d"]["cfg"]})
    names_12d = [s.name for s in spec_12d.panels[0].layers[0].series[:3]]
    assert names_12d == [
        "CalibProbe (AUC = 0.952)",
        "SelfCheck (AUC = 0.861)",
        "Perplexity (AUC = 0.743)",
    ]

    # Blocker #7: p12_a and p13_c use exact unclipped symmetric Student-t 95% CIs (zero clamping)
    for pid, ulp_tol in (("p12_a", 1.1e-4), ("p13_c", 0.11)):
        ylim = entries[pid]["cfg"]["y_limits"]
        for s in entries[pid]["data"]["layers"][0]["series"]:
            ym = np.asarray(s["y"], dtype=float)
            yl = np.asarray(s["y_low"], dtype=float)
            yh = np.asarray(s["y_high"], dtype=float)
            assert bool(np.all(yl < ym) and np.all(ym < yh))
            assert float(np.max(np.abs((yh - ym) - (ym - yl)))) <= ulp_tol
            assert float(np.min(yl)) >= float(ylim[0]) and float(np.max(yh)) <= float(ylim[1])
            if pid == "p13_c":
                assert float(np.min(yl)) > 0.0

    # Suggestion #1: independent SciPy benchmark for non-default n_seeds=7 Student-t 95% CI
    from scipy import stats as _sp_stats
    from examples.gallery_part8_cs_modern import _simulate_seed_mean_ci95

    base_7 = np.array([10.0, 20.0, 30.0])
    scale_7 = np.array([1.5, 2.0, 2.5])
    m7, lo7, hi7 = _simulate_seed_mean_ci95(base_7, scale_7, seed_id=987654, n_seeds=7)
    # Reconstruct identical trajectories independently and verify against scipy.stats.t.interval(0.95, df=6)
    rng_chk = np.random.default_rng(987654)
    runs_chk = np.empty((7, 3), dtype=float)
    for si in range(7):
        ep = rng_chk.normal(0.0, 1.0, size=3)
        ar = np.empty(3, dtype=float)
        ar[0] = ep[0]
        for ti in range(1, 3):
            ar[ti] = 0.72 * ar[ti - 1] + np.sqrt(1.0 - 0.72 * 0.72) * ep[ti]
        runs_chk[si] = base_7 + scale_7 * (0.65 * ar + rng_chk.normal(0.0, 0.45))
    for col_i in range(3):
        ci_l, ci_h = _sp_stats.t.interval(0.95, df=6, loc=runs_chk[:, col_i].mean(), scale=_sp_stats.sem(runs_chk[:, col_i]))
        assert abs(lo7[col_i] - ci_l) < 1e-12
        assert abs(hi7[col_i] - ci_h) < 1e-12


def test_round7_parity_x_mismatch_pr_reverse_ties_and_exact_crossing_shade():
    import numpy as np

    # 1. Blocker #5a: parity_residual_plot with mismatched top_series X grids MUST suppress contradicting RMSE/MAE/R^2
    mis_x_spec = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "series": [
                {"name": "Obs", "x": [0.0, 1.0, 2.0], "y": [2.0, 4.0, 6.0]},
                {"name": "Fit", "x": [2.0, 1.0, 0.0], "y": [1.0, 2.0, 3.0]},
            ],
            "y_residual": [0.0, 0.0, 0.0],
        }
    )
    assert "rmse" not in mis_x_spec.summary_metrics
    assert "mae" not in mis_x_spec.summary_metrics
    assert "r2" not in mis_x_spec.summary_metrics
    assert not any(g.kind == "text" for g in mis_x_spec.panels[0].guides)

    with pytest.raises(ValueError, match="mismatched x-coordinates"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "parity_residual_plot",
                "series": [
                    {"name": "Obs", "x": [0.0, 1.0, 2.0], "y": [2.0, 4.0, 6.0]},
                    {"name": "Fit", "x": [2.0, 1.0, 0.0], "y": [1.0, 2.0, 3.0]},
                ],
            }
        )

    # 2. Blocker #5b: explicit reversed x_residual rejects auto-computed mismatch and suppresses metrics on explicit y_residual
    with pytest.raises(ValueError, match="explicit 'x_residual' does not match"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "parity_residual_plot",
                "x": [0.0, 1.0, 2.0],
                "y": [2.0, 4.0, 6.0],
                "y_fit": [1.0, 2.0, 3.0],
                "x_residual": [2.0, 1.0, 0.0],
            }
        )

    rev_rx_spec = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "x": [0.0, 1.0, 2.0],
            "y": [2.0, 4.0, 6.0],
            "y_fit": [1.0, 2.0, 3.0],
            "x_residual": [2.0, 1.0, 0.0],
            "y_residual": [1.0, 2.0, 3.0],
        }
    )
    assert "rmse" not in rev_rx_spec.summary_metrics
    assert "mae" not in rev_rx_spec.summary_metrics
    assert "r2" not in rev_rx_spec.summary_metrics
    assert not any(g.kind == "text" for g in rev_rx_spec.panels[0].guides)

    # 3. Blocker #6: Precomputed PR decreasing recall with ties preserves exact AUPRC = 19/24 (0.791667) & wins fill_top_model
    pr_rev = cg.compile_config_to_figure_spec(
        {
            "mode": "roc_pr_curve",
            "curve_kind": "pr",
            "fill_top_model": True,
            "models": [
                {
                    "name": "ReversedPR",
                    "fpr": [0.0, 0.5, 1.0],
                    "tpr": [0.0, 0.8, 1.0],
                    "recall": [1.0, 1.0, 0.5, 0.5, 0.0],
                    "precision": [0.5, 2.0 / 3.0, 0.5, 1.0, 1.0],
                    "n_pos": 2,
                    "n_neg": 2,
                },
                {
                    "name": "RunnerUp",
                    "fpr": [0.0, 0.5, 1.0],
                    "tpr": [0.0, 0.8, 1.0],
                    "recall": [0.0, 1.0],
                    "precision": [0.77, 0.77],
                    "pos_rate": 0.5,
                },
            ],
        }
    )
    s_rev, s_ru = pr_rev.panels[0].layers[0].series[:2]
    assert abs(float(s_rev.meta["auprc"]) - (19.0 / 24.0)) < 1e-12
    assert s_rev.y_low is not None and s_ru.y_low is None

    # 4. Blocker #7: PR & ROC baseline-crossing gain shading inserts exact crossing points -> ZERO area shaded below baseline!
    pr_cross = cg.compile_config_to_figure_spec(
        {
            "mode": "roc_pr_curve",
            "curve_kind": "pr",
            "fill_top_model": True,
            "models": [
                {"name": "CrossPR", "y_true": [1, 0, 0, 1], "y_score": [2.0, 2.0, 2.0, 1.0]},
            ],
        }
    )
    sc_pr = pr_cross.panels[0].layers[0].series[0]
    xs_pr = np.asarray(sc_pr.x, dtype=float)
    lo_pr = np.asarray(sc_pr.y_low, dtype=float)
    hi_pr = np.asarray(sc_pr.y_high, dtype=float)
    assert any(abs(v - 0.375) < 1e-12 for v in xs_pr)
    assert bool(np.allclose(lo_pr, 0.5, atol=1e-12))
    assert bool(np.all(hi_pr >= 0.5 - 1e-12))
    shaded_area_pr = float(np.trapezoid(hi_pr - lo_pr, xs_pr) if hasattr(np, "trapezoid") else np.trapz(hi_pr - lo_pr, xs_pr))
    assert abs(shaded_area_pr - (0.5 * 0.375 * 0.5)) < 1e-12

    roc_cross = cg.compile_config_to_figure_spec(
        {
            "mode": "roc_pr_curve",
            "curve_kind": "roc",
            "fill_top_model": True,
            "models": [
                {"name": "CrossROC", "fpr": [0.0, 0.2, 0.5, 1.0], "tpr": [0.0, 0.6, 0.2, 1.0]},
            ],
        }
    )
    sc_roc = roc_cross.panels[0].layers[0].series[0]
    xs_r = np.asarray(sc_roc.x, dtype=float)
    lo_r = np.asarray(sc_roc.y_low, dtype=float)
    hi_r = np.asarray(sc_roc.y_high, dtype=float)
    assert bool(np.allclose(lo_r, xs_r, atol=1e-12))
    assert bool(np.all(hi_r >= xs_r - 1e-12))
    # Crossing between (0.2, 0.6) and (0.5, 0.2) with y=x occurs at x = 22/70? Solve 0.6 - (4/3)(x - 0.2) = x -> (7/3)x = 13/15 -> x = 13/35!
    assert any(abs(v - (13.0 / 35.0)) < 1e-12 for v in xs_r)


def test_round8_parity_top_x_implicit_index_and_pr_prevalence_parity():
    import numpy as np

    # 1. Blocker #6a: top-level x=[1, 2, 3] with series providing only y inherits shared X cleanly (no empty min() crash!)
    topx_spec = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "x": [1.0, 2.0, 3.0],
            "series": [
                {"name": "Obs", "y": [2.0, 4.0, 6.0]},
                {"name": "Fit", "y": [1.0, 2.0, 3.0]},
            ],
        }
    )
    assert topx_spec.panels[0].layers[0].series[0].x == [1.0, 2.0, 3.0]
    assert topx_spec.panels[1].layers[0].series[0].x == [1.0, 2.0, 3.0]
    assert topx_spec.panels[1].layers[0].series[0].y == [1.0, 2.0, 3.0]
    assert "rmse" in topx_spec.summary_metrics

    # 2. Blocker #6b: series omitting explicit X uses implicit row index [1, 2, 3]; misaligned x_residual=[10, 20, 30] suppressed & x_lim covers both!
    imp_mis = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "series": [
                {"name": "Obs", "y": [2.0, 4.0, 6.0]},
                {"name": "Fit", "y": [1.0, 2.0, 3.0]},
            ],
            "x_residual": [10.0, 20.0, 30.0],
            "y_residual": [1.0, 2.0, 3.0],
        }
    )
    assert "rmse" not in imp_mis.summary_metrics
    assert "mae" not in imp_mis.summary_metrics
    assert "r2" not in imp_mis.summary_metrics
    assert not any(g.kind == "text" for g in imp_mis.panels[0].guides)
    assert imp_mis.panels[0].x_axis.limits[0] <= 1.0 and imp_mis.panels[0].x_axis.limits[1] >= 30.0

    with pytest.raises(ValueError, match="explicit 'x_residual' does not match"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "parity_residual_plot",
                "series": [
                    {"name": "Obs", "y": [2.0, 4.0, 6.0]},
                    {"name": "Fit", "y": [1.0, 2.0, 3.0]},
                ],
                "x_residual": [10.0, 20.0, 30.0],
            }
        )

    # 3. Blocker #7: Precomputed PR curve never fabricates 0.5 baseline; raw labels vs explicit counts/pos_rate give exact 0.375 shaded area
    raw_1pos3neg = cg.compile_config_to_figure_spec(
        {
            "mode": "roc_pr_curve",
            "curve_kind": "pr",
            "fill_top_model": True,
            "models": [{"name": "Raw", "y_true": [1, 0, 0, 0], "y_score": [0.5, 0.5, 0.5, 0.5]}],
        }
    )
    s_raw = raw_1pos3neg.panels[0].layers[0].series[0]
    area_raw = float(np.trapezoid(np.asarray(s_raw.y_high) - np.asarray(s_raw.y_low), np.asarray(s_raw.x)) if hasattr(np, "trapezoid") else np.trapz(np.asarray(s_raw.y_high) - np.asarray(s_raw.y_low), np.asarray(s_raw.x)))
    assert abs(float(s_raw.meta["auprc"]) - 0.625) < 1e-12
    assert abs(area_raw - 0.375) < 1e-12

    for extra_prev in ({"n_pos": 1, "n_neg": 3}, {"pos_rate": 0.25}):
        pre_eq = cg.compile_config_to_figure_spec(
            {
                "mode": "roc_pr_curve",
                "curve_kind": "pr",
                "fill_top_model": True,
                "models": [
                    {
                        "name": "PreEq",
                        "fpr": [0.0, 1.0],
                        "tpr": [0.0, 1.0],
                        "recall": [0.0, 1.0],
                        "precision": [1.0, 0.25],
                        **extra_prev,
                    }
                ],
            }
        )
        s_pre = pre_eq.panels[0].layers[0].series[0]
        area_pre = float(np.trapezoid(np.asarray(s_pre.y_high) - np.asarray(s_pre.y_low), np.asarray(s_pre.x)) if hasattr(np, "trapezoid") else np.trapz(np.asarray(s_pre.y_high) - np.asarray(s_pre.y_low), np.asarray(s_pre.x)))
        assert abs(float(s_pre.meta["auprc"]) - 0.625) < 1e-12
        assert abs(area_pre - 0.375) < 1e-12

    # Without pos_rate / n_pos+n_neg: gain shading MUST fail fast (refuse to fabricate 0.5 baseline!), and unshaded omits fake 0.5 baseline
    with pytest.raises(ValueError, match="refusing to fabricate 0.5"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "roc_pr_curve",
                "curve_kind": "pr",
                "fill_top_model": True,
                "models": [{"name": "NoPrev", "fpr": [0.0, 1.0], "tpr": [0.0, 1.0], "recall": [0.0, 1.0], "precision": [1.0, 0.25]}],
            }
        )

    pre_noshade = cg.compile_config_to_figure_spec(
        {
            "mode": "roc_pr_curve",
            "curve_kind": "pr",
            "models": [{"name": "NoPrev", "fpr": [0.0, 1.0], "tpr": [0.0, 1.0], "recall": [0.0, 1.0], "precision": [1.0, 0.25]}],
        }
    )
    assert abs(float(pre_noshade.panels[0].layers[0].series[0].meta["auprc"]) - 0.625) < 1e-12
    assert not any(s.meta.get("is_chance_line") for s in pre_noshade.panels[0].layers[0].series)


def test_round9_invariants_parity_implicit_x_r2_and_precomputed_pr_counts():
    import numpy as np

    # 1. Blocker #6a [high]: Omitted-X series where Fit=[1, 2, 3] happens to equal implicit row indices [1, 2, 3]
    # MUST NOT trigger identity-parity classification -> SS_tot uses Obs=[2, 4, 6] (SS_tot=8, SS_res=14 -> R^2 = -0.75, NOT -6.0!)
    fig_imp_fit = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "series": [
                {"name": "Obs", "y": [2.0, 4.0, 6.0]},
                {"name": "Fit", "y": [1.0, 2.0, 3.0]},
            ],
        }
    )
    assert abs(float(fig_imp_fit.summary_metrics["r2"]) - (-0.75)) < 1e-12

    # Explicitly requesting metrics_reference="x" when X was omitted MUST fail fast
    with pytest.raises(ValueError, match="requires explicit X coordinates"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "parity_residual_plot",
                "metrics_reference": "x",
                "series": [
                    {"name": "Obs", "y": [2.0, 4.0, 6.0]},
                    {"name": "Fit", "y": [1.0, 2.0, 3.0]},
                ],
            }
        )

    # 2. Blocker #6b [high]: Top-level `x` with mismatched length alongside omitted-X `series` MUST raise ValueError (never silently drop `x`!)
    with pytest.raises(ValueError, match="top-level 'x' length"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "parity_residual_plot",
                "x": [10.0, 20.0, 30.0, 40.0],
                "series": [
                    {"name": "Obs", "y": [2.0, 4.0, 6.0]},
                    {"name": "Fit", "y": [1.0, 2.0, 3.0]},
                ],
            }
        )

    # Conflicting top-level `x` against series[1] explicit `x` MUST also fail fast
    with pytest.raises(ValueError, match="conflicting top-level 'x'"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "parity_residual_plot",
                "x": [1.0, 2.0, 3.0],
                "series": [
                    {"name": "Obs", "x": [1.0, 2.0, 3.0], "y": [2.0, 4.0, 6.0]},
                    {"name": "Fit", "x": [1.0, 2.0, 4.0], "y": [1.0, 2.0, 3.0]},
                ],
            }
        )

    # 3. Blocker #7 [medium]: Precomputed PR/ROC rejects conflicting pos_rate vs n_pos/n_neg, bool/float counts, and partial counts
    base_pr_model = {
        "name": "M",
        "fpr": [0.0, 1.0],
        "tpr": [0.0, 1.0],
        "recall": [0.0, 1.0],
        "precision": [1.0, 0.25],
    }
    for bad_extra, err_pat in (
        ({"n_pos": 1, "n_neg": 3, "pos_rate": 0.75}, "conflicting pos_rate"),
        ({"n_pos": True, "n_neg": 3}, "positive integers"),
        ({"n_pos": 1, "n_neg": False}, "positive integers"),
        ({"n_pos": 1.9, "n_neg": 3}, "positive integers"),
        ({"n_pos": 1, "n_neg": 3.0}, "positive integers"),
        ({"n_pos": 1}, "both 'n_pos' and 'n_neg'"),
        ({"n_neg": 3}, "both 'n_pos' and 'n_neg'"),
    ):
        with pytest.raises(ValueError, match=err_pat):
            cg.compile_config_to_figure_spec(
                {
                    "mode": "roc_pr_curve",
                    "curve_kind": "pr",
                    "fill_top_model": True,
                    "models": [{**base_pr_model, **bad_extra}],
                }
            )

    # Consistent n_pos=1, n_neg=3, pos_rate=0.25 succeeds cleanly with exact 0.375 gain area
    ok_both = cg.compile_config_to_figure_spec(
        {
            "mode": "roc_pr_curve",
            "curve_kind": "pr",
            "fill_top_model": True,
            "models": [{**base_pr_model, "n_pos": 1, "n_neg": 3, "pos_rate": 0.25}],
        }
    )
    s_ok = ok_both.panels[0].layers[0].series[0]
    area_ok = float(
        np.trapezoid(np.asarray(s_ok.y_high) - np.asarray(s_ok.y_low), np.asarray(s_ok.x))
        if hasattr(np, "trapezoid")
        else np.trapz(np.asarray(s_ok.y_high) - np.asarray(s_ok.y_low), np.asarray(s_ok.x))
    )
    assert abs(area_ok - 0.375) < 1e-12


def test_round10_invariants_precomputed_pr_no_fake_significance_and_single_point_residual():
    import numpy as np

    # 1. Blocker #5 [high]: Precomputed ROC/PR with ONLY pos_rate=0.25 (missing real n_pos/n_neg) MUST preserve descriptive curves
    # and NEVER fabricate n=100/100 Hanley-McNeil p-value (4.655e-5, ****) or CI!
    fpr_23 = [0.0, 1.0 / 3.0, 1.0 / 3.0, 1.0]
    tpr_23 = [0.0, 0.0, 1.0, 1.0]
    fig_no_cnt = cg.compile_config_to_figure_spec(
        {
            "mode": "roc_pr_curve",
            "curve_kind": "pr",
            "fill_top_model": True,
            "models": [
                {
                    "name": "OnlyPosRate",
                    "fpr": fpr_23,
                    "tpr": tpr_23,
                    "recall": [0.0, 1.0],
                    "precision": [1.0, 0.25],
                    "pos_rate": 0.25,
                }
            ],
        }
    )
    rc_nc = fig_no_cnt.meta["roc_curves"][0]
    assert abs(float(rc_nc["auroc"]) - (2.0 / 3.0)) < 1e-12
    assert abs(float(rc_nc["auprc"]) - 0.625) < 1e-12
    assert rc_nc["n_pos"] is None and rc_nc["n_neg"] is None
    assert rc_nc["se_auc"] is None and rc_nc["ci_low"] is None and rc_nc["ci_high"] is None and rc_nc["p_value"] is None
    assert fig_no_cnt.meta["statistical_tests"] == []

    # With real counts n_pos=1, n_neg=3, exact Hanley-McNeil inference matches raw labels (p ≈ 0.654721, ns)
    fig_with_cnt = cg.compile_config_to_figure_spec(
        {
            "mode": "roc_pr_curve",
            "curve_kind": "roc",
            "models": [{"name": "RealCounts", "fpr": fpr_23, "tpr": tpr_23, "n_pos": 1, "n_neg": 3}],
        }
    )
    rc_wc = fig_with_cnt.meta["roc_curves"][0]
    assert rc_wc["p_value"] is not None and abs(float(rc_wc["p_value"]) - 0.6547208460185769) < 1e-6
    assert len(fig_with_cnt.meta["statistical_tests"]) == 1
    assert fig_with_cnt.meta["statistical_tests"][0]["Significance"] == "ns"

    # 2. Blocker #6 [medium]: Single-point parity_residual_plot enforces residual consistency & metrics_reference="x" guard!
    fig_1pt_bad = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "show_metrics": True,
            "x": [1.0],
            "y": [10.0],
            "y_fit": [2.0],
            "y_residual": [0.0],
        }
    )
    assert "rmse" not in fig_1pt_bad.summary_metrics
    assert "mae" not in fig_1pt_bad.summary_metrics
    assert "r2" not in fig_1pt_bad.summary_metrics
    assert not any(g.kind == "text" for g in fig_1pt_bad.panels[0].guides)

    # Single-point implicit X MUST still reject metrics_reference="x"
    with pytest.raises(ValueError, match="requires explicit X coordinates"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "parity_residual_plot",
                "metrics_reference": "x",
                "series": [
                    {"name": "Obs", "y": [2.0]},
                    {"name": "Fit", "y": [1.0]},
                ],
            }
        )

    # Single-point consistent auto-computed residual yields exact rmse=8.0, mae=8.0 and omits undefined r2
    fig_1pt_ok = cg.compile_config_to_figure_spec(
        {
            "mode": "parity_residual_plot",
            "x": [1.0],
            "y": [10.0],
            "y_fit": [2.0],
        }
    )
    assert abs(float(fig_1pt_ok.summary_metrics["rmse"]) - 8.0) < 1e-12
    assert abs(float(fig_1pt_ok.summary_metrics["mae"]) - 8.0) < 1e-12
    assert "r2" not in fig_1pt_ok.summary_metrics
    assert np.isfinite(float(fig_1pt_ok.summary_metrics["rmse"]))


def test_round11_invariants_parity_mref_x_no_yfit_and_all_nan_precomputed_roc():
    # 1. Blocker #7 [medium]: metrics_reference="x" (or "y_fit") without y_fit MUST reject (never emit bogus RMSE=0, MAE=0!)
    for bad_mref in ("x", "y_fit"):
        with pytest.raises(ValueError, match="metrics_reference"):
            cg.compile_config_to_figure_spec(
                {
                    "mode": "parity_residual_plot",
                    "show_metrics": True,
                    "metrics_reference": bad_mref,
                    "x": [1.0, 2.0],
                    "y": [10.0, 12.0],
                    "y_residual": [0.0, 0.0],
                }
            )

    # 2. Stock observation: All-NaN precomputed ROC raises clean ValueError (never IndexError)
    with pytest.raises(ValueError, match="at least 2 finite"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "roc_pr_curve",
                "curve_kind": "roc",
                "models": [
                    {
                        "name": "AllNaN",
                        "fpr": [float("nan"), float("nan")],
                        "tpr": [float("nan"), float("nan")],
                    }
                ],
            }
        )
