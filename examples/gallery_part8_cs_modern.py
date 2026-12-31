#!/usr/bin/env python3
"""
gallery_part8_cs_modern.py - Part 8 Modern CS / LLM / Systems 2x(3x3) Showcase Generator.

Reproduces 18 modern NeurIPS / ICLR / OSDI / SIGCOMM style publication showcase figures
(`demo_cs_*.jpg`) rendered natively in OriginPro 2024 as editable `.opju` projects with:
  - Open L-Axis (`open_l` + outward ticks + `#1E293B` charcoal axes)
  - Whisper-soft `#DCE3EC` dashed gridlines behind data
  - Zero-border flat grouped & 100%-stacked bars (`bar_border_lw_pt=0.0`)
  - Translucent 95% CI bands, shaded ROC AUC, true translucent radar fills, and auto-contrast heatmaps
  - Plate 12 (`composite_arial_cs_neurips.jpg`): LLM & Deep Learning (9 panels, A-I)
  - Plate 13 (`composite_arial_cs_systems.jpg`): Systems, RL & Algorithms (9 panels, A-I)

100% deterministic synthetic data (`np.random.default_rng(20261231)`), zero external files.
"""
from __future__ import annotations

import argparse
import contextlib
import json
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


def _std_norm(rng: np.random.Generator, n: int) -> np.ndarray:
    raw = rng.normal(0.0, 1.0, size=int(n))
    if len(raw) > 1 and float(np.std(raw, ddof=1)) > 1e-9:
        raw = (raw - float(np.mean(raw))) / float(np.std(raw, ddof=1))
    return raw


def _cs_style(
    *,
    grid: str = "xy",
    palette: List[str] | None = None,
    bar_border_lw_pt: float | None = None,
    pastel_fill_weight: float | None = None,
    lw_pt: float = 1.4,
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
        },
        "typography": {
            "axis_title_pt": 23.0,
            "tick_label_pt": 19.5,
            "legend_pt": 18.0,
            "callout_pt": 17.5,
            **(extra_typo or {}),
        },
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
    return ov


def build_part8_entries() -> List[Dict[str, Any]]:
    """Build deterministic `(id, plate, jpg, data, cfg)` entries for 18 CS/Systems showcase panels."""
    rng = np.random.default_rng(20261231)
    entries: List[Dict[str, Any]] = []

    def add(pid: str, plate: int, jpg: str, data_dict: Dict[str, Any], cfg_dict: Dict[str, Any]) -> None:
        cfg_clean = dict(cfg_dict)
        cfg_clean.setdefault("export", {"formats": ["tif"], "dpi": 300, "compression": "lzw", "crop": "page", "build_opju": False})
        entries.append({"id": pid, "plate": plate, "jpg": jpg, "data": data_dict, "cfg": cfg_clean})

    # =========================================================================
    # PLATE 12: CS / LLM / Deep Learning Modern NeurIPS/ICLR Style (A-I)
    # =========================================================================

    # p12_a: LLM Pretraining Loss Curves + 5-Seed Synthetic Replicate Student-t 95% CI Bands
    # Exact two-sided 95% Student-t critical value for df = 4 (n_seeds = 5): t_{0.975, 4} = 2.7764451051977987
    _T95_DF4 = 2.7764451051977987

    def _student_t_crit_95(df: int) -> float:
        if df == 4:
            return _T95_DF4
        from scipy import stats as _sp_stats

        return float(_sp_stats.t.ppf(0.975, df=df))

    def _simulate_seed_mean_ci95(
        base_curve: np.ndarray,
        noise_scale: np.ndarray,
        *,
        seed_id: int,
        n_seeds: int = 5,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Generate `n_seeds` correlated synthetic seed trajectories on an isolated RNG stream
        and compute exact unclipped sample mean +/- Student-t 95% CI (without shifting shared `rng`)."""
        if type(n_seeds) is not int or n_seeds < 2:
            raise ValueError(f"n_seeds must be an integer >= 2, got {n_seeds!r}")
        ci_rng = np.random.default_rng(int(seed_id))
        n_pts = base_curve.size
        runs = np.empty((n_seeds, n_pts), dtype=float)
        for s_i in range(n_seeds):
            # Smooth AR(1)-correlated seed perturbation so replicate curves mimic realistic training runs
            eps = ci_rng.normal(0.0, 1.0, size=n_pts)
            ar = np.empty(n_pts, dtype=float)
            ar[0] = eps[0]
            for t_i in range(1, n_pts):
                ar[t_i] = 0.72 * ar[t_i - 1] + np.sqrt(1.0 - 0.72 * 0.72) * eps[t_i]
            seed_offset = ci_rng.normal(0.0, 0.45)
            runs[s_i] = base_curve + noise_scale * (0.65 * ar + seed_offset)
        mean_c = runs.mean(axis=0)
        sem_c = runs.std(axis=0, ddof=1) / np.sqrt(float(n_seeds))
        ci_hw = _student_t_crit_95(n_seeds - 1) * sem_c
        return mean_c, mean_c - ci_hw, mean_c + ci_hw

    toks = np.linspace(20.0, 1000.0, 42)
    moe_m, moe_lo, moe_hi = _simulate_seed_mean_ci95(
        1.62 + 1.55 * np.power(toks / 20.0, -0.44) + 0.012 * np.sin(toks / 90.0),
        0.022 + 0.036 * np.exp(-toks / 220.0),
        seed_id=2026123101,
    )
    d7_m, d7_lo, d7_hi = _simulate_seed_mean_ci95(
        1.76 + 1.62 * np.power(toks / 20.0, -0.41) + 0.010 * np.cos(toks / 80.0),
        0.024 + 0.040 * np.exp(-toks / 240.0),
        seed_id=2026123102,
    )
    d3_m, d3_lo, d3_hi = _simulate_seed_mean_ci95(
        1.98 + 1.68 * np.power(toks / 20.0, -0.38) + 0.011 * np.sin(toks / 70.0),
        0.028 + 0.045 * np.exp(-toks / 250.0),
        seed_id=2026123103,
    )
    add(
        "p12_a", 12, "demo_cs_llm_pretrain_loss.jpg",
        {
            "layers": [{
                "layer_id": "pretrain_loss", "mark": "line_scatter",
                "series": [
                    {"name": "MoE-7B (Ours)", "x": np.round(toks, 1).tolist(), "y": np.round(moe_m, 4).tolist(), "y_low": np.round(moe_lo, 4).tolist(), "y_high": np.round(moe_hi, 4).tolist(), "color": "#2563EB", "line_width_pt": 2.6, "marker_style": "none"},
                    {"name": "Dense-7B", "x": np.round(toks, 1).tolist(), "y": np.round(d7_m, 4).tolist(), "y_low": np.round(d7_lo, 4).tolist(), "y_high": np.round(d7_hi, 4).tolist(), "color": "#0D9488", "line_width_pt": 2.4, "marker_style": "none"},
                    {"name": "Dense-3B", "x": np.round(toks, 1).tolist(), "y": np.round(d3_m, 4).tolist(), "y_low": np.round(d3_lo, 4).tolist(), "y_high": np.round(d3_hi, 4).tolist(), "color": "#E11D48", "line_width_pt": 2.4, "marker_style": "none"},
                ],
            }],
        },
        {
            "mode": "chart_grammar", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="xy"),
            "title": "P12A_LLM_Pretrain_Loss", "locale": "en",
            "x_label": "Training Tokens (B)", "y_label": "Validation Loss (nats)",
            "x_limits": [0.0, 1020.0], "y_limits": [1.70, 3.85], "legend_style": "corner_upper_right",
        },
    )

    # p12_b: Compute-Optimal Scaling Linear Fit vs log10(Compute) + 95% CI
    log_flops = np.linspace(19.0, 24.0, 15)
    test_loss = 2.42 - 0.088 * (log_flops - 19.0) + rng.normal(0.0, 0.018, size=len(log_flops))
    add(
        "p12_b", 12, "demo_cs_scaling_law_fit.jpg",
        {"x": np.round(log_flops, 3).tolist(), "y": np.round(test_loss, 4).tolist()},
        {
            "mode": "xy_fit_and_band", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="xy"),
            "title": "P12B_Scaling_Law_Fit", "locale": "en",
            "model": "linear", "ci_level": 0.95, "color": "#2563EB",
            "scatter_name": "Iso-FLOP Runs", "fit_name": "Linear Fit vs log_{10}(C) (95% CI)",
            "x_label": "Compute log_{10}(FLOPs)", "y_label": "Test Loss L(C)",
            "marker_style": "circle_solid", "marker_size_pt": 8.0, "legend_style": "corner_upper_right",
        },
    )

    # p12_c: Multi-Benchmark Grouped Flat Bars (Zero-Border Modern Bars + Error Bars)
    add(
        "p12_c", 12, "demo_cs_benchmark_grouped_bar.jpg",
        {
            "categories": ["MMLU", "GSM8K", "Code", "MATH"],
            "series": [
                {"name": "Ours (7B)", "values": [78.4, 85.2, 74.6, 56.8], "errors": [0.9, 1.1, 1.3, 1.4], "color": "#2563EB"},
                {"name": "Open-7B", "values": [73.1, 79.4, 67.2, 48.5], "errors": [1.0, 1.2, 1.4, 1.5], "color": "#0D9488"},
                {"name": "Base-7B", "values": [68.5, 72.0, 59.8, 40.2], "errors": [1.1, 1.3, 1.5, 1.6], "color": "#94A3B8"},
            ],
        },
        {
            "mode": "bar_grouped_gradient", "style_preset": "style_arial_clean",
            "style_overrides": {
                **_cs_style(grid="y", bar_border_lw_pt=0.0, pastel_fill_weight=0.88, extra_typo={"legend_pt": 16.5}),
                "legend": {"ncols": 3},
            },
            "title": "P12C_Benchmark_Grouped_FlatBar", "locale": "en",
            "x_label": "Evaluation Suite", "y_label": "Accuracy (%)",
            "y_limits": [0.0, 108.0], "error_bar": "SD", "show_value_labels": False,
            "legend_style": "interior_top",
        },
    )

    # p12_d: Multi-Model Hallucination Detection ROC + Shaded AUC
    y_true_12d = ([0] * 220) + ([1] * 220)
    roc_models = []
    for nm, dmu, col, ls in [
        ("CalibProbe", 2.35, "#2563EB", "solid"),
        ("SelfCheck", 1.55, "#0D9488", "solid"),
        ("Perplexity", 0.92, "#E11D48", "dashed"),
    ]:
        zn = _std_norm(rng, 220)
        zp = _std_norm(rng, 220) + dmu
        sc = 1.0 / (1.0 + np.exp(-np.concatenate([zn, zp])))
        roc_models.append({"name": nm, "color": col, "line_style": ls, "y_true": y_true_12d, "y_score": np.round(sc, 5).tolist()})
    add(
        "p12_d", 12, "demo_cs_roc_shaded.jpg",
        {"models": roc_models},
        {
            "mode": "roc_pr_curve", "curve_kind": "roc", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="xy", extra_typo={"legend_pt": 16.5}),
            "title": "P12D_Hallucination_ROC", "locale": "en",
            "fill_top_model": True, "fill_alpha": 0.11, "show_optimal_point": True,
            "x_label": "False Positive Rate", "y_label": "True Positive Rate",
            "x_limits": [-0.05, 1.1], "y_limits": [-0.05, 1.1], "legend_style": "corner_lower_right",
        },
    )

    # p12_e: Layer-Wise CKA Representation Similarity Matrix Heatmap
    layers_6 = ["L1", "L4", "L8", "L16", "L24", "L32"]
    idx_a = np.arange(6)[:, None]
    idx_b = np.arange(6)[None, :]
    cka_mat = np.round(np.exp(-0.34 * np.abs(idx_a - idx_b)) * (1.0 - 0.04 * (idx_a != idx_b)), 2)
    np.fill_diagonal(cka_mat, 1.00)
    add(
        "p12_e", 12, "demo_cs_attention_similarity_heatmap.jpg",
        {"x_labels": layers_6, "y_labels": layers_6, "matrix_z": cka_mat.tolist()},
        {
            "mode": "matrix_heatmap", "style_preset": "style_arial_clean",
            "style_overrides": {"axes": {"ink_color": "#1E293B", "box_lw_pt": 1.2}, "typography": {"axis_title_pt": 23.0, "tick_label_pt": 19.0}},
            "title": "P12E_CKA_Similarity_Heatmap", "locale": "en",
            "x_label": "Target Layer", "y_label": "Source Layer", "z_label": "CKA",
            "color_stops": ["#F8FAFC", "#CCFBF1", "#2DD4BF", "#0D9488", "#115E59"],
            "z_limits": [0.0, 1.0], "equal_aspect": True,
            "show_value_labels": True, "value_format": ".2f",
        },
    )

    # p12_f: Hyperparameter Sensitivity 2D Landscape (LR vs Weight Decay)
    lr_g = np.linspace(-5.0, -2.5, 36)
    wd_g = np.linspace(-4.0, -1.0, 32)
    LR, WD = np.meshgrid(lr_g, wd_g)
    acc_2d = np.round(
        86.5
        - 7.8 * ((LR + 3.65) ** 2)
        - 2.6 * ((WD + 2.35) ** 2)
        - 2.1 * (LR + 3.65) * (WD + 2.35)
        + 1.4 * np.exp(-((LR + 3.55) ** 2) / 0.25 - ((WD + 2.20) ** 2) / 0.45),
        2,
    )
    acc_2d = np.clip(acc_2d, 64.0, 88.0)
    add(
        "p12_f", 12, "demo_cs_hparam_contour.jpg",
        {"matrix_x": np.round(lr_g, 3).tolist(), "matrix_y": np.round(wd_g, 3).tolist(), "matrix_z": acc_2d.tolist()},
        {
            "mode": "contour_pseudocolor_2d", "style_preset": "style_arial_clean",
            "style_overrides": {"axes": {"ink_color": "#1E293B", "box_lw_pt": 1.3}, "typography": {"axis_title_pt": 23.0, "tick_label_pt": 19.0}},
            "title": "P12F_HParam_Landscape_2D", "locale": "en",
            "field_name": "ValAcc", "x_label": "log_{10}(Learning Rate)", "y_label": "log_{10}(Weight Decay)",
            "x_limits": [-5.0, -2.5], "y_limits": [-4.0, -1.0],
            "z_label": "Acc (%)", "z_limits": [64.0, 88.0], "color_scheme": "viridis", "hide_contour_lines": True,
        },
    )

    # p12_g: Inference Engine Latency Distribution (Raincloud Violin + Significance)
    eng_groups = {
        nm: np.round(mu + sd * _std_norm(rng, 40), 2).tolist()
        for nm, mu, sd in [("PyTorch", 42.5, 4.2), ("vLLM", 24.8, 2.8), ("SGLang", 21.4, 2.4), ("TRT-LLM", 18.2, 2.0)]
    }
    add(
        "p12_g", 12, "demo_cs_latency_violin.jpg",
        {"groups": eng_groups},
        {
            "mode": "stat_violin_raincloud", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="y", palette=["#94A3B8", "#0D9488", "#7C3AED", "#2563EB"]),
            "title": "P12G_Engine_Latency_Violin", "locale": "en",
            "x_label": "Serving Engine", "y_label": "TPOT Latency (ms)",
            "show_stats": True, "hide_ns": True, "max_brackets": 3,
        },
    )

    # p12_h: Post-Training Quantization Accuracy Shift Dumbbell (FP16 -> INT4)
    add(
        "p12_h", 12, "demo_cs_quantization_dumbbell.jpg",
        {
            "categories": ["Mistral-7B", "Llama3-8B", "Gemma2-9B", "Qwen2.5-7B", "Ours-7B"],
            "x_before": [66.2, 71.8, 74.1, 76.5, 79.4],
            "x_after": [62.4, 68.7, 71.5, 74.6, 78.7],
        },
        {
            "mode": "dumbbell_slope_plot", "variant": "dumbbell", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="x", palette=["#2563EB", "#E11D48"]),
            "title": "P12H_Quantization_Dumbbell", "locale": "en",
            "x_label": "MMLU Score (%)", "before_label": "FP16", "after_label": "INT4-AWQ",
            "x_limits": [58.0, 88.5], "show_delta": True,
        },
    )

    # p12_i: Foundation Model Six-Axis Capability Radar (True Translucent Polygon Fill)
    add(
        "p12_i", 12, "demo_cs_llm_capability_radar.jpg",
        {
            "categories": ["Code", "Math", "Reasoning", "Long-Ctx", "Safety", "Speed"],
            "series": [
                {"name": "Ours-7B", "y": [0.91, 0.88, 0.92, 0.94, 0.90, 0.89], "color": "#2563EB", "fill_alpha": 0.26},
                {"name": "Open-7B", "y": [0.80, 0.76, 0.81, 0.78, 0.84, 0.82], "color": "#0D9488", "fill_alpha": 0.22},
                {"name": "Base-7B", "y": [0.66, 0.61, 0.68, 0.64, 0.72, 0.86], "color": "#E11D48", "fill_alpha": 0.18},
            ],
        },
        {
            "mode": "polar_radar_plot", "subtype": "radar", "style_preset": "style_arial_clean",
            "title": "P12I_LLM_Capability_Radar", "locale": "en", "r_limits": [0.0, 1.0], "fill_alpha": 0.24,
        },
    )

    # =========================================================================
    # PLATE 13: Systems / Distributed / RL / Algorithms Modern Style (A-I)
    # =========================================================================

    # p13_a: Serving Throughput vs P99 Latency Knee + Zoom Inset
    qps = np.linspace(5.0, 110.0, 44)
    lat_spec = 14.0 + 0.16 * qps + 18.0 * np.exp((qps - 92.0) / 14.0)
    lat_cont = 19.0 + 0.24 * qps + 24.0 * np.exp((qps - 76.0) / 13.0)
    lat_stat = 28.0 + 0.38 * qps + 30.0 * np.exp((qps - 58.0) / 12.0)
    add(
        "p13_a", 13, "demo_cs_throughput_p99_inset.jpg",
        {
            "series": [
                {"name": "SpecDecode", "x": np.round(qps, 1).tolist(), "y": np.round(np.minimum(lat_spec, 195.0), 2).tolist(), "color": "#0F766E", "line_width_pt": 2.5},
                {"name": "ContBatch", "x": np.round(qps, 1).tolist(), "y": np.round(np.minimum(lat_cont, 195.0), 2).tolist(), "color": "#4F46E5", "line_width_pt": 2.4},
                {"name": "StaticBatch", "x": np.round(qps[:32], 1).tolist(), "y": np.round(np.minimum(lat_stat[:32], 195.0), 2).tolist(), "color": "#EA580C", "line_width_pt": 2.3},
            ],
            "insets": [{"inset_id": "knee_zoom", "mode": "zoom", "bbox_pct": [10.0, 24.0, 42.0, 36.0], "xlim": [5.0, 50.0], "ylim": [10.0, 62.0], "xlabel": "QPS", "ylabel": "P99 (ms)", "color": "#0F766E"}],
        },
        {
            "mode": "curve_with_inset", "style_preset": "style_arial_clean",
            "style_overrides": {
                **_cs_style(grid="xy", extra_typo={"legend_pt": 15.5}),
                "legend": {"ncols": 3},
            },
            "title": "P13A_Throughput_P99_Inset", "locale": "en",
            "x_label": "Throughput (req s^{-1})", "y_label": "P99 Latency (ms)",
            "x_limits": [0.0, 115.0], "y_limits": [0.0, 235.0], "legend_style": "interior_top",
        },
    )

    # p13_b: Distributed Training 100% Step Time Breakdown (Zero-Border Flat Stacked)
    add(
        "p13_b", 13, "demo_cs_comm_compute_100pct.jpg",
        {
            "categories": ["8G", "32G", "128G", "512G", "1024G"],
            "stacks": [
                {"name": "GEMM", "values": [78.0, 72.0, 64.0, 55.0, 47.0], "color": "#0F766E"},
                {"name": "AllReduce", "values": [10.0, 15.0, 21.0, 27.0, 33.0], "color": "#4F46E5"},
                {"name": "PP Bubble", "values": [6.0, 7.0, 9.0, 11.0, 13.0], "color": "#EA580C"},
                {"name": "Ckpt / IO", "values": [6.0, 6.0, 6.0, 7.0, 7.0], "color": "#94A3B8"},
            ],
        },
        {
            "mode": "bar_stacked_100pct", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="y", bar_border_lw_pt=0.0, pastel_fill_weight=0.86, extra_typo={"legend_pt": 17.0}),
            "title": "P13B_Comm_Compute_100pct", "locale": "en",
            "x_label": "Cluster Size (GPUs)", "y_label": "Step Time Share (%)", "legend_style": "interior_top",
        },
    )

    # p13_c: Multi-Seed RL Episodic Return Curves + 5-Seed Synthetic Student-t 95% CI Bands (exact unclipped CI)
    steps_m = np.linspace(0.0, 2.0, 41)
    early_var_ramp = 0.28 + 0.72 * (1.0 - np.exp(-steps_m / 0.22))
    sac_m, sac_lo, sac_hi = _simulate_seed_mean_ci95(
        260.0 + 4340.0 * (1.0 - np.exp(-steps_m / 0.42)) + 140.0 * np.sin(steps_m * 3.1),
        (155.0 + 135.0 * np.exp(-steps_m)) * early_var_ramp,
        seed_id=2026123111,
    )
    ppo_m, ppo_lo, ppo_hi = _simulate_seed_mean_ci95(
        240.0 + 3710.0 * (1.0 - np.exp(-steps_m / 0.58)) + 110.0 * np.cos(steps_m * 2.8),
        (175.0 + 125.0 * np.exp(-steps_m)) * early_var_ramp,
        seed_id=2026123112,
    )
    td3_m, td3_lo, td3_hi = _simulate_seed_mean_ci95(
        220.0 + 3330.0 * (1.0 - np.exp(-steps_m / 0.66)) + 100.0 * np.sin(steps_m * 2.4),
        (180.0 + 115.0 * np.exp(-steps_m)) * early_var_ramp,
        seed_id=2026123113,
    )
    dqn_m, dqn_lo, dqn_hi = _simulate_seed_mean_ci95(
        200.0 + 2250.0 * (1.0 - np.exp(-steps_m / 0.78)) + 85.0 * np.cos(steps_m * 2.1),
        (140.0 + 100.0 * np.exp(-steps_m)) * early_var_ramp,
        seed_id=2026123114,
    )
    add(
        "p13_c", 13, "demo_cs_rl_reward_bands.jpg",
        {
            "layers": [{
                "layer_id": "rl_curves", "mark": "line_scatter",
                "series": [
                    {"name": "SAC", "x": np.round(steps_m, 3).tolist(), "y": np.round(sac_m, 1).tolist(), "y_low": np.round(sac_lo, 1).tolist(), "y_high": np.round(sac_hi, 1).tolist(), "color": "#0F766E", "line_width_pt": 2.5, "marker_style": "none"},
                    {"name": "PPO", "x": np.round(steps_m, 3).tolist(), "y": np.round(ppo_m, 1).tolist(), "y_low": np.round(ppo_lo, 1).tolist(), "y_high": np.round(ppo_hi, 1).tolist(), "color": "#4F46E5", "line_width_pt": 2.4, "marker_style": "none"},
                    {"name": "TD3", "x": np.round(steps_m, 3).tolist(), "y": np.round(td3_m, 1).tolist(), "y_low": np.round(td3_lo, 1).tolist(), "y_high": np.round(td3_hi, 1).tolist(), "color": "#EA580C", "line_width_pt": 2.3, "marker_style": "none"},
                    {"name": "DQN", "x": np.round(steps_m, 3).tolist(), "y": np.round(dqn_m, 1).tolist(), "y_low": np.round(dqn_lo, 1).tolist(), "y_high": np.round(dqn_hi, 1).tolist(), "color": "#BE185D", "line_width_pt": 2.2, "marker_style": "none"},
                ],
            }],
        },
        {
            "mode": "chart_grammar", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="xy", extra_typo={"legend_pt": 17.0}),
            "title": "P13C_RL_Reward_Bands", "locale": "en",
            "x_label": "Env Steps (10^{6})", "y_label": "Episodic Return",
            "x_limits": [0.0, 2.05], "y_limits": [0.0, 5200.0], "legend_style": "corner_lower_right",
        },
    )

    # p13_d: Vector Search ANN 4D Pareto Bubble (QPS vs Recall@10 vs Index RAM vs Build Speed)
    add(
        "p13_d", 13, "demo_cs_ann_pareto_bubble.jpg",
        {
            "x": [1.4, 3.2, 5.8, 9.4, 14.2, 20.5],
            "y": [89.2, 93.8, 96.4, 97.9, 98.8, 99.4],
            "size": [70.0, 120.0, 185.0, 290.0, 460.0, 650.0],
            "color_value": [9.2, 8.1, 6.9, 5.3, 3.8, 2.2],
            "labels": ["IVF-PQ", "ScaNN", "DiskANN", "HNSW-16", "HNSW-32", "Flat"],
            "label_offsets": [[0.050, -0.025], [0.050, -0.025], [0.048, -0.032], [-0.018, 0.088], [0.015, -0.082], [-0.070, -0.082]],
            "pareto_frontier": {"name": "Pareto Front", "x": [1.4, 3.2, 5.8, 9.4, 20.5], "y": [89.2, 93.8, 96.4, 97.9, 99.4]},
        },
        {
            "mode": "bubble_4d_scatter", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="xy"),
            "title": "P13D_ANN_Pareto_4D", "locale": "en",
            "x_label": "Query Latency (ms)", "y_label": "Recall@10 (%)",
            "c_label": "Throughput (kQPS)", "c_limits": [1.5, 10.0], "color_scheme": "viridis",
            "x_limits": [0.0, 24.5], "y_limits": [87.0, 101.2], "legend_style": "corner_lower_right",
        },
    )

    # p13_e: Kernel & Compiler Pass Speedup Forest Plot (95% CI)
    add(
        "p13_e", 13, "demo_cs_compiler_ablation_forest.jpg",
        {
            "items": [
                {"name": "All Passes", "estimate": 2.84, "ci_low": 2.68, "ci_high": 3.00, "color": "#0F766E"},
                {"name": "- FlashAttn3", "estimate": 2.12, "ci_low": 1.98, "ci_high": 2.26, "color": "#4F46E5"},
                {"name": "- FP8 GEMM", "estimate": 1.85, "ci_low": 1.72, "ci_high": 1.98, "color": "#0284C7"},
                {"name": "- Fusion", "estimate": 1.54, "ci_low": 1.42, "ci_high": 1.66, "color": "#EA580C"},
                {"name": "- Async TMA", "estimate": 1.28, "ci_low": 1.18, "ci_high": 1.38, "color": "#BE185D"},
                {"name": "Eager Base", "estimate": 1.00, "ci_low": 0.94, "ci_high": 1.06, "color": "#64748B"},
            ]
        },
        {
            "mode": "forest_ablation_plot", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="x"),
            "title": "P13E_Compiler_Speedup_Forest", "locale": "en",
            "x_label": "Speedup vs. Eager (x, 95% CI)", "x_limits": [0.75, 4.35], "y_label": "",
            "null_value": 1.0, "value_format": "{:.2f}x", "show_ci_text": True,
        },
    )

    # p13_f: Embedding Space Cluster Separation L-Shape Joint + Marginal KDE
    add(
        "p13_f", 13, "demo_cs_embedding_lshape_kde.jpg",
        {
            "series": [
                {"name": "Code", "x": np.round(rng.normal(-1.45, 0.34, 28), 3).tolist(), "y": np.round(rng.normal(1.15, 0.30, 28), 3).tolist(), "color": "#0F766E"},
                {"name": "Math", "x": np.round(rng.normal(1.35, 0.32, 28), 3).tolist(), "y": np.round(rng.normal(0.95, 0.32, 28), 3).tolist(), "color": "#4F46E5"},
                {"name": "Prose", "x": np.round(rng.normal(-0.05, 0.36, 28), 3).tolist(), "y": np.round(rng.normal(-1.25, 0.30, 28), 3).tolist(), "color": "#EA580C"},
            ]
        },
        {
            "mode": "marginal_joint_lshape", "style_preset": "style_arial_clean",
            "style_overrides": {"axes": {"ink_color": "#1E293B", "box_lw_pt": 1.3}},
            "title": "P13F_Embedding_LShape_KDE", "locale": "en",
            "x_label": "UMAP-1", "y_label": "UMAP-2",
            "x_limits": [-2.75, 2.75], "y_limits": [-2.45, 2.45],
            "show_ellipses": True, "marginal_kind": "kde", "legend_style": "corner_lower_left",
        },
    )

    # p13_g: Cross-GPU Decode Throughput Box + Jitter Distribution
    gpu_cats = ["RTX4090", "L40S", "A100", "H20", "H100"]
    gpu_cols = ["#64748B", "#0284C7", "#4F46E5", "#EA580C", "#0F766E"]
    gpu_means = [68.0, 94.0, 128.0, 162.0, 238.0]
    gpu_sds = [5.2, 6.8, 8.5, 9.5, 13.0]
    add(
        "p13_g", 13, "demo_cs_gpu_box_jitter.jpg",
        {
            "layers": [{
                "layer_id": "gpu_box", "mark": "stat_distribution", "categories": gpu_cats,
                "series": [
                    {"name": nm, "y": np.round(mu + sd * _std_norm(rng, 14), 1).tolist(), "color": col}
                    for nm, mu, sd, col in zip(gpu_cats, gpu_means, gpu_sds, gpu_cols)
                ],
            }]
        },
        {
            "mode": "chart_grammar", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="y"),
            "title": "P13G_GPU_Throughput_Box", "locale": "en",
            "x_label": "Accelerator", "y_label": "Decode Throughput (tok s^{-1})",
            "y_limits": [40.0, 285.0], "legend_style": "none",
        },
    )

    # p13_h: RPC Tail-Latency Decay with Broken X-Axis
    t_fast = np.array([0.5, 1.5, 3.0, 5.0, 7.5, 10.5, 14.0, 18.0])
    t_tail = np.array([150.0, 320.0, 600.0, 1000.0, 1500.0, 2000.0])
    t_rpc = np.concatenate([t_fast, t_tail])
    ccdf_rust = np.round(98.2 * np.exp(-t_rpc / 5.5) + 1.8 * np.exp(-t_rpc / 950.0), 2)
    ccdf_cpp = np.round(96.8 * np.exp(-t_rpc / 6.8) + 3.2 * np.exp(-t_rpc / 1100.0), 2)
    ccdf_go = np.round(88.5 * np.exp(-t_rpc / 8.5) + 11.5 * np.exp(-t_rpc / 850.0), 2)
    add(
        "p13_h", 13, "demo_cs_tail_latency_brokenx.jpg",
        {
            "x_breaks": [{"from": 22.0, "to": 100.0, "position_pct": 48.0, "inc_before": 5.0, "inc_after": 1000.0}],
            "series": [
                {"name": "Rust (Tokio)", "color": "#0F766E", "marker_style": "circle_solid", "marker_size_pt": 6.5, "x": t_rpc.tolist(), "y": ccdf_rust.tolist()},
                {"name": "C++ (gRPC)", "color": "#4F46E5", "marker_style": "circle_open", "marker_size_pt": 6.5, "x": t_rpc.tolist(), "y": ccdf_cpp.tolist()},
                {"name": "Go (GC)", "color": "#EA580C", "marker_style": "circle_solid", "marker_size_pt": 6.0, "x": t_rpc.tolist(), "y": ccdf_go.tolist()},
            ],
        },
        {
            "mode": "broken_axis_plot", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="xy"),
            "title": "P13H_RPC_Tail_BrokenX", "locale": "en",
            "x_label": "RPC Latency (ms)", "y_label": "Tail Exceedance (%)",
            "x_limits": [0.0, 2200.0], "y_limits": [-2.0, 108.0], "legend_style": "corner_upper_right",
        },
    )

    # p13_i: Transformer Layer Activation Distribution Ridge Joyplot
    act_x = np.linspace(-4.5, 4.5, 73)
    add(
        "p13_i", 13, "demo_cs_layer_activation_ridge.jpg",
        {
            "curves": [
                {
                    "name": lbl,
                    "x": np.round(act_x, 3).tolist(),
                    "y": np.round(
                        0.015
                        + a1 * np.exp(-0.5 * ((act_x - m1) / s1) ** 2)
                        + a2 * np.exp(-0.5 * ((act_x - m2) / s2) ** 2),
                        4,
                    ).tolist(),
                }
                for lbl, a1, m1, s1, a2, m2, s2 in [
                    ("Layer 1", 0.92, -0.10, 0.72, 0.10, 1.4, 0.65),
                    ("Layer 6", 0.84, 0.15, 0.82, 0.18, -1.6, 0.60),
                    ("Layer 12", 0.76, -0.25, 0.95, 0.28, 1.85, 0.58),
                    ("Layer 18", 0.70, 0.30, 1.02, 0.36, -1.95, 0.55),
                    ("Layer 24", 0.64, -0.35, 1.10, 0.44, 2.25, 0.52),
                    ("Layer 32", 0.58, 0.20, 1.18, 0.52, -2.40, 0.48),
                ]
            ]
        },
        {
            "mode": "ridge_joyplot", "style_preset": "style_arial_clean",
            "style_overrides": _cs_style(grid="x"),
            "title": "P13I_Layer_Activation_Ridge", "locale": "en",
            "x_label": "Normalized Activation (z)", "x_limits": [-4.5, 4.5],
            "color_scheme": "viridis", "overlap": 0.46,
        },
    )

    return entries


def build_part8_specs() -> List[Dict[str, Any]]:
    return [{"jpg": e["jpg"], "config": {**e["data"], **e["cfg"]}} for e in build_part8_entries()]


def generate_part8(
    gallery_dir: Path = GALLERY_DIR,
    max_width_px: int = 2200,
    only_files: List[str] | None = None,
    *,
    skip_origin: bool = False,
    reuse_session: bool = False,
    validate_only: bool = False,
) -> List[Path]:
    import origin_builder as ob

    gallery_dir = Path(gallery_dir).resolve()
    gallery_dir.mkdir(parents=True, exist_ok=True)
    filter_set = set(only_files) if only_files else None
    specs = build_part8_specs()
    outputs: List[Path] = []
    ctx_mgr = (
        ob.shared_origin_session()
        if (reuse_session and not skip_origin and not validate_only)
        else contextlib.nullcontext()
    )
    with ctx_mgr:
        for item in specs:
            if filter_set is not None and item["jpg"] not in filter_set:
                continue
            with tempfile.TemporaryDirectory(prefix="sciorigin_p8_") as td_s:
                td = Path(td_s)
                cfg = dict(item["config"])
                cfg["output_dir"] = str(td / "out")
                cfg_p = td / "config.json"
                cfg_p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
                v_res = rp.cmd_validate_config(cfg_p)
                if v_res.get("status") != "valid":
                    raise RuntimeError(f"Validation failed for {item['jpg']}: {v_res}")
                if validate_only:
                    print(f"[Part 8] Validated {item['jpg']}", flush=True)
                    continue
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
                print(f"[Part 8] Rendered {out_jpg.name} ({rgb.width}x{rgb.height} px)", flush=True)
                outputs.append(out_jpg)
    return outputs


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reproduce Part 8 modern CS/LLM/Systems showcase figures (Plates 12-13).")
    parser.add_argument("--gallery-dir", type=Path, default=GALLERY_DIR)
    parser.add_argument("--reuse-session", action="store_true")
    parser.add_argument("--skip-origin", action="store_true")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--only", nargs="*", default=None)
    args = parser.parse_args(argv)
    generate_part8(
        args.gallery_dir,
        only_files=args.only,
        skip_origin=bool(args.skip_origin),
        reuse_session=bool(args.reuse_session),
        validate_only=bool(args.validate_only),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
