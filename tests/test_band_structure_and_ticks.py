"""Tests for non-uniform quantitative custom ticks, band_structure mode, Band+PDOS, wide-table caching, and offline parity."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chart_grammar as cg
import layout_solver as ls
import origin_theme as ot
import run_pipeline as rp
import validator


def test_axis_spec_custom_quantitative_ticks_validation_and_roundtrip():
    ax = cg.AxisSpec(
        which="x",
        label="",
        axis_kind="quantitative",
        limits=(0.0, 2.0),
        tick_positions=[0.0, 0.55, 1.05, 1.55, 2.0],
        tick_labels=["Γ", "L", "X|U", "K", "Γ"],
    )
    rt = cg.AxisSpec.from_dict(ax.to_dict())
    assert rt.tick_positions == [0.0, 0.55, 1.05, 1.55, 2.0]
    assert rt.tick_labels == ["Γ", "L", "X|U", "K", "Γ"]

    with pytest.raises(ValueError, match="strictly increasing"):
        cg.AxisSpec(which="x", tick_positions=[0.0, 1.0, 0.9])
    with pytest.raises(ValueError, match="length"):
        cg.AxisSpec(which="x", tick_positions=[0.0, 1.0], tick_labels=["Γ"])
    with pytest.raises(ValueError, match="cannot be combined with axis_kind='categorical'"):
        cg.AxisSpec(which="x", axis_kind="categorical", tick_positions=[1.0, 2.0], tick_labels=["A", "B"])
    with pytest.raises(ValueError, match="outside limits"):
        cg.AxisSpec(which="x", limits=(0.0, 1.0), tick_positions=[0.0, 1.5], tick_labels=["Γ", "K"])
    with pytest.raises(ValueError, match="at most 1 break"):
        cg.AxisSpec(which="x", breaks=[{"from": 1, "to": 2}, {"from": 4, "to": 5}])


def test_validator_custom_ticks_not_categorical_and_local_crowding():
    ax_d = {
        "axis_kind": "quantitative",
        "scale": "linear",
        "limits": [0.0, 2.0],
        "tick_positions": [0.0, 0.03, 1.0, 2.0],
        "tick_labels": ["Γ", "X|U", "K", "Γ"],
        "tick_label_pt": 10.0,
    }
    assert validator._is_categorical_axis(ax_d, ax_d["tick_labels"]) is False

    warns = []
    errs = []
    metrics = {}
    validator._audit_axis_space(
        ax_d,
        "x",
        span_pt=180.0,
        bounds=[(0.0, 2.0)],
        region="panel_a",
        warn=lambda code, msg, **kw: warns.append((code, msg, kw)),
        error=lambda code, msg, **kw: errs.append((code, msg, kw)),
        metrics_out=metrics,
    )
    assert errs == []
    assert any(w[0] == "WARN_VISUAL_TICK_CROWDING" for w in warns)
    assert metrics["x"]["categorical"] is False
    assert metrics["x"]["ratio"] > 1.05


def test_layout_solver_propagates_custom_ticks_and_checks_conflicts():
    k = [0.0, 0.5, 1.0, 1.5]
    p1 = cg.PanelSpec(
        panel_id="band",
        row=0,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=(0.0, 1.5), tick_positions=[0.0, 0.5, 1.5], tick_labels=["Γ", "M", "Γ"]),
        y1_axis=cg.AxisSpec(which="y1", label="E - E_F", unit="eV", limits=(-4.0, 4.0)),
        layers=[cg.LayerSpec(layer_id="l1", mark="line_scatter", series=[cg.SeriesSpec(name="b1", x=k, y=[-1, 0, 1, 0])])],
    )
    p2 = cg.PanelSpec(
        panel_id="dos",
        row=0,
        col=1,
        x_axis=cg.AxisSpec(which="x", label="DOS", limits=(0.0, 5.0)),
        y1_axis=cg.AxisSpec(which="y1", label="E - E_F", unit="eV", limits=(-4.0, 4.0)),
        layers=[cg.LayerSpec(layer_id="l2", mark="line_scatter", series=[cg.SeriesSpec(name="tot", x=[1, 2, 1, 0.5], y=[-3, -1, 1, 3])])],
    )
    fig = cg.FigureSpec(
        title="BandDOS",
        mode="band_structure",
        nrows=1,
        ncols=2,
        panels=[p1, p2],
        layout=cg.LayoutSpec(type="grid", nrows=1, ncols=2, width_ratios=(2.6, 1.0), share_y="all", inner_y_labels="ticks_only"),
    )
    plan = ls.solve_figure_layout_inches(fig, ot.resolve_runtime_spec("style_semiconductor"))
    pl_band = next(pl for pl in plan.placements if pl.panel_id == "band")
    pl_dos = next(pl for pl in plan.placements if pl.panel_id == "dos")
    assert pl_band.x_plan.tick_positions == (0.0, 0.5, 1.5)
    assert pl_band.x_plan.tick_labels == ("Γ", "M", "Γ")
    assert pl_band.x_plan.major_step is None
    assert pl_dos.y1_plan.label_mode == "ticks_only"
    assert pl_dos.y1_plan.show_title is False

    # Conflicting shared X tick_positions must raise ERR_SHARED_AXIS_CONFLICT
    p2_bad = cg.PanelSpec(
        panel_id="band2",
        row=1,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=(0.0, 1.5), tick_positions=[0.0, 0.8, 1.5], tick_labels=["Γ", "K", "Γ"]),
        y1_axis=cg.AxisSpec(which="y1", label="E", limits=(-4.0, 4.0)),
        layers=[cg.LayerSpec(layer_id="l2", mark="line_scatter", series=[cg.SeriesSpec(name="b2", x=k, y=[-1, 0, 1, 0])])],
    )
    fig_bad = cg.FigureSpec(
        title="BadShare",
        mode="chart_grammar",
        nrows=2,
        ncols=1,
        panels=[p1, p2_bad],
        layout=cg.LayoutSpec(type="grid", nrows=2, ncols=1, share_x="all"),
    )
    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        ls.solve_figure_layout_inches(fig_bad, ot.resolve_runtime_spec("style_semiconductor"))


def test_band_structure_energy_reference_and_spin_polarized_gap_contracts():
    k = [0.0, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5]
    # 1. Double-Fermi guard: fermi_relative + non-zero fermi_energy rejected
    with pytest.raises(ValueError, match="Ambiguous energy reference"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "output_dir": "./out",
                "energy_reference": "fermi_relative",
                "fermi_energy": 5.2,
                "k": k,
                "bands": [[-2, -1, -0.5, -1, -1.5, -2, -2.2]],
            }
        )

    # 2. Absolute energy subtracts fermi_energy exactly once
    fig_abs = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "output_dir": "./out",
            "energy_reference": "absolute",
            "fermi_energy": 5.0,
            "k": k,
            "bands": [[4.0, 4.5, 4.8, 4.6, 4.2, 4.0, 4.0], [6.2, 6.0, 5.9, 6.1, 6.4, 6.5, 6.2]],
            "k_path": {"tick_positions": [0.0, 0.5, 1.0, 1.5], "tick_labels": ["Γ", "M", "K", "Γ"]},
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 2}, "cbm": {"band": 1, "row": 2}},
        }
    )
    s0 = fig_abs.panels[0].layers[0].series[0]
    s1 = fig_abs.panels[0].layers[0].series[1]
    assert math.isclose(s0.y[2], -0.2, abs_tol=1e-9)
    assert math.isclose(s1.y[2], 0.9, abs_tol=1e-9)
    assert fig_abs.panels[0].legend_style == "none"
    assert all(sr.meta.get("skip_legend") for sr in fig_abs.panels[0].layers[0].series)
    assert fig_abs.panels[0].x_axis.limits == (0.0, 1.5)
    assert math.isclose(fig_abs.summary_metrics["bandgap_ev"], 1.1, abs_tol=1e-4)
    assert fig_abs.summary_metrics["direct_gap"] is True

    # 3. Spin-polarized with X|U break: identical k across break is NOT direct gap, 2 legend entries
    k_brk = [0.0, 0.5, 1.0, 1.0, 1.5, 2.0]
    fig_spin = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "style_preset": "style_semiconductor",
            "output_dir": "./out",
            "energy_reference": "fermi_relative",
            "k": k_brk,
            "k_path": {
                "tick_positions": [0.0, 1.0, 2.0],
                "tick_labels": ["Γ", "X|U", "Γ"],
                "break_before_rows": [3],
            },
            "band_groups": [
                {"name": "Spin up", "bands": [[-1.0, -0.5, -0.1, -0.3, -0.6, -1.0], [1.2, 1.0, 0.9, 0.8, 1.1, 1.2]]},
                {"name": "Spin down", "bands": [[-1.2, -0.7, -0.2, -0.4, -0.8, -1.2], [1.5, 1.3, 1.1, 1.0, 1.3, 1.5]]},
            ],
            "gap": {"mode": "explicit", "vbm": {"group": 0, "band": 0, "row": 2}, "cbm": {"group": 0, "band": 1, "row": 3}},
        }
    )
    band_ser = fig_spin.panels[0].layers[0].series
    visible_leg = [s.name for s in band_ser if not s.meta.get("skip_legend")]
    assert visible_leg == ["Spin up", "Spin down"]
    # Regression guard: discipline style_preset must NEVER overwrite uniform group band colors into rainbow cycles!
    assert {s.color for s in band_ser[:2]} == {"#1D4ED8"}
    assert {s.color for s in band_ser[2:]} == {"#DC2626"}
    assert fig_spin.panels[0].legend_style == "above_frame"
    # Across an X|U path break without explicit gap_type or non-split symmetry identity, direct_gap stays honestly unknown (None).
    assert fig_spin.summary_metrics["direct_gap"] is None
    assert fig_spin.summary_metrics["gap_type"] == "unknown"
    assert all(s.break_before_rows == [3] for s in band_ser)

    # 4. Unit conversion & periodic Γ–M–K–Γ direct gap + strict case-sensitive meV vs MeV check
    fig_mev = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "output_dir": "./out",
            "energy_reference": "fermi_relative",
            "energy_unit": "meV",
            "k": [0.0, 0.5, 1.0, 1.5],
            "k_path": {"tick_positions": [0.0, 0.5, 1.0, 1.5], "tick_labels": ["Γ", "M", "K", "Γ"]},
            "bands": [[-200.0, -500.0, -600.0, -200.0], [900.0, 1300.0, 1400.0, 900.0]],
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 0}, "cbm": {"band": 1, "row": 3}},
        }
    )
    assert math.isclose(fig_mev.summary_metrics["bandgap"], 1100.0, abs_tol=1e-6)
    assert fig_mev.summary_metrics["bandgap_unit"] == "meV"
    assert math.isclose(fig_mev.summary_metrics["bandgap_ev"], 1.1, abs_tol=1e-6)
    # Periodic left Γ and right Γ represent the same physical k-point -> direct gap!
    assert fig_mev.summary_metrics["direct_gap"] is True
    assert fig_mev.summary_metrics["gap_type"] == "direct"

    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "output_dir": "./out",
                "energy_reference": "fermi_relative",
                "energy_unit": "meV",
                "k": [0.0, 0.5, 1.0],
                "bands": [[-100.0, -200.0, -100.0], [200.0, 300.0, 200.0]],
                "dos": {"energy_unit": "MeV", "energy": [-300.0, 0.0, 300.0], "series": [{"name": "Tot", "values": [1.0, 0.0, 1.0]}]},
            }
        )


def test_propose_band_table_sheet_propagation_and_wide_table_single_read(tmp_path: Path):
    k = np.linspace(0.0, 1.8, 30)
    data = {"k_dist": k}
    for i in range(1, 7):
        data[f"up_{i}"] = -2.0 + 0.6 * i + 0.2 * np.cos(3.0 * k + i)
        data[f"dn_{i}"] = -1.9 + 0.6 * i + 0.2 * np.sin(3.0 * k + i)
    xlsx_path = tmp_path / "spin_bands.xlsx"
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        pd.DataFrame({"dummy": [1, 2, 3]}).to_excel(writer, sheet_name="Notes", index=False)
        pd.DataFrame(data).to_excel(writer, sheet_name="Bands", index=False)

    # 1. propose --sheet Bands detects spin-polarized band_structure, preserves sheet="Bands",
    # and does NOT fabricate Γ labels or Fermi shift without evidence!
    prop = rp.cmd_propose(type("Args", (), {"target": str(xlsx_path), "output": None, "journal_spec": None, "style_preset": None, "sheet": "Bands"})())
    rec = prop["chart_recommendation"]
    assert rec["mode"] == "band_structure"
    starter = rec["starter_config"]
    assert starter["sheet"] == "Bands"
    assert starter["energy_reference"] == "as_provided"
    assert starter["fermi_line"] is False
    assert "k_path" not in starter
    assert len(starter["band_groups"]) == 2
    assert [g["name"] for g in starter["band_groups"]] == ["Spin up", "Spin down"]

    # 2. Wide CSV read caching: preload parses wide band CSV only ONCE per request
    csv_path = tmp_path / "wide_bands.csv"
    pd.DataFrame(data).to_csv(csv_path, index=False)
    dos_e = np.linspace(-3.0, 3.0, 40)
    dos_csv = tmp_path / "pdos.csv"
    pd.DataFrame(
        {
            "Energy": dos_e,
            "Total": np.exp(-((dos_e + 1.0) ** 2)) + np.exp(-((dos_e - 1.2) ** 2)),
            "Mo_4d": 0.6 * np.exp(-((dos_e + 1.0) ** 2)) + 0.7 * np.exp(-((dos_e - 1.2) ** 2)),
        }
    ).to_csv(dos_csv, index=False)

    cfg_path = tmp_path / "band_dos.json"
    out_dir = tmp_path / "out_band_dos"
    cfg_obj = {
        "mode": "band_structure",
        "title": "Test_Band_PDOS",
        "output_dir": str(out_dir),
        "input_file": str(csv_path),
        "k_col": "k_dist",
        "energy_reference": "fermi_relative",
        "y_limits": [-3.0, 3.0],
        "k_path": {"tick_positions": [0.0, 0.6, 1.2, 1.8], "tick_labels": ["Γ", "M", "K", "Γ"]},
        "band_groups": [
            {"name": "Spin up", "cols": [f"up_{i}" for i in range(1, 7)]},
            {"name": "Spin down", "cols": [f"dn_{i}" for i in range(1, 7)]},
        ],
        "dos": {
            "input_file": str(dos_csv),
            "energy_col": "Energy",
            "series": [
                {"name": "Total", "col": "Total", "fill": False},
                {"name": "Mo 4d", "col": "Mo_4d", "fill": True, "fill_alpha": 0.28},
            ],
        },
    }
    cfg_path.write_text(json.dumps(cfg_obj, indent=2), encoding="utf-8")

    orig_loader = rp._load_plain_tabular_sheet
    read_calls = []

    def _spy_loader(fp, *a, **kw):
        read_calls.append(Path(fp).name)
        return orig_loader(fp, *a, **kw)

    with mock.patch.object(rp, "_load_plain_tabular_sheet", side_effect=_spy_loader):
        res = rp.cmd_run_config(cfg_path, skip_origin=True, auto_heal=0)

    assert res["status"] == "success"
    assert res["execution_mode"] == "offline_preview"
    # Each CSV file read at most once during preload!
    assert read_calls.count("wide_bands.csv") == 1
    assert read_calls.count("pdos.csv") == 1
    qa_jpg = Path(res["figures"]["qa_preview_jpg"])
    assert qa_jpg.is_file() and qa_jpg.stat().st_size > 5000


def test_review_regressions_offline_labels_breaks_nan_fail_and_nonband_k(tmp_path: Path):
    import plotter

    # 1. Offline Matplotlib preview keeps custom Γ/M/K/Γ labels visible even when show_ticks=False
    # AND supports break_before_rows together with y_err & y_low/y_high without shape mismatch!
    fig_s = cg.FigureSpec(
        title="Offline_Break_And_Ticks",
        mode="chart_grammar",
        panels=[
            cg.PanelSpec(
                panel_id="p1",
                x_axis=cg.AxisSpec(
                    which="x",
                    limits=(0.0, 2.0),
                    tick_positions=[0.0, 1.0, 2.0],
                    tick_labels=["Γ", "X|U", "Γ"],
                    show_ticks=False,
                ),
                y1_axis=cg.AxisSpec(which="y1", label="E - E_F", unit="eV", limits=(-2.0, 2.0)),
                layers=[
                    cg.LayerSpec(
                        layer_id="l1",
                        mark="line_scatter",
                        series=[
                            cg.SeriesSpec(
                                name="CurveWithErrAndBand",
                                x=[0.0, 0.5, 1.0, 1.0, 1.5, 2.0],
                                y=[-1.0, -0.5, -0.2, 0.4, 0.8, 1.1],
                                y_err=[0.1, 0.1, 0.1, 0.1, 0.1, 0.1],
                                y_low=[-1.2, -0.7, -0.4, 0.2, 0.6, 0.9],
                                y_high=[-0.8, -0.3, 0.0, 0.6, 1.0, 1.3],
                                break_before_rows=[3],
                            )
                        ],
                    )
                ],
            )
        ],
    )
    out_off = tmp_path / "offline_brk"
    prev_res = plotter.render_figure_spec_offline_preview(fig_s, out_off)
    assert Path(prev_res["qa_preview_jpg"]).is_file()

    # 2. band_cols with NaN must fail fast instead of silently dropping the band column
    bad_csv = tmp_path / "bad_band.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "band_1": [-1.0, np.nan, -0.5], "band_2": [1.0, 1.2, 1.1]}).to_csv(
        bad_csv, index=False
    )
    bad_cfg = tmp_path / "bad_band.json"
    bad_cfg.write_text(
        json.dumps(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "out_bad"),
                "input_file": str(bad_csv),
                "k_col": "k",
                "band_cols": ["band_1", "band_2"],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="non-finite"):
        rp.cmd_run_config(bad_cfg, skip_origin=True, auto_heal=0)

    # 3. Non-band table with bare 'k' (e.g., k-means cluster count with positive metric columns) must NOT route to band_structure!
    kmeans_csv = tmp_path / "kmeans_metrics.csv"
    pd.DataFrame(
        {
            "k": list(range(2, 22)),
            "silhouette": np.linspace(0.3, 0.7, 20),
            "calinski": np.linspace(100, 350, 20),
            "davies_bouldin": np.linspace(1.8, 0.9, 20),
            "inertia": np.linspace(900, 200, 20),
        }
    ).to_csv(kmeans_csv, index=False)
    prop_km = rp.cmd_propose(type("Args", (), {"target": str(kmeans_csv), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})())
    assert prop_km["chart_recommendation"]["mode"] != "band_structure"


def test_astra_review_regressions_preloader_cache_universal_grammar_and_scale_tolerance(tmp_path: Path):
    # 1. Table cache distinguishes sheet=1 (int index) vs sheet="1" (sheet named "1")
    wb_path = tmp_path / "sheets_ambig.xlsx"
    with pd.ExcelWriter(wb_path, engine="openpyxl") as writer:
        pd.DataFrame({"x": [0, 1], "y": [10, 20]}).to_excel(writer, sheet_name="1", index=False)
        pd.DataFrame({"x": [0, 1], "y": [99, 100]}).to_excel(writer, sheet_name="Second", index=False)
    tok = rp._ACTIVE_PRELOAD_TABLE_CACHE_VAR.set({})
    try:
        df_named = rp._load_plain_tabular_sheet_cached(wb_path, sheet="1")
        df_idx1 = rp._load_plain_tabular_sheet_cached(wb_path, sheet=1)
        assert df_named["y"].tolist() == [10, 20]
        assert df_idx1["y"].tolist() == [99, 100]
    finally:
        rp._ACTIVE_PRELOAD_TABLE_CACHE_VAR.reset(tok)

    # 2. External band_groups[*].file with reversed k-grid is rejected; bad k rows are rejected (zero silent row drops); dos col=0 works
    k_main = [0.0, 0.5, 1.0, 1.5]
    p_main = tmp_path / "k_main.csv"
    p_rev = tmp_path / "k_rev.csv"
    p_badk = tmp_path / "k_bad.csv"
    p_dos = tmp_path / "dos_col0.csv"
    pd.DataFrame({"k": k_main, "up_1": [-1.0, -0.5, -0.2, -1.0]}).to_csv(p_main, index=False)
    pd.DataFrame({"k": list(reversed(k_main)), "dn_1": [-1.1, -0.6, -0.3, -1.1]}).to_csv(p_rev, index=False)
    pd.DataFrame({"k": [0.0, "bad", 1.0, 1.5], "b1": [-1.0, -0.5, -0.2, -1.0]}).to_csv(p_badk, index=False)
    pd.DataFrame({"Total": [0.2, 1.5, 0.8, 0.1], "E": [-2.0, -0.5, 0.5, 2.0]}).to_csv(p_dos, index=False)

    with pytest.raises(ValueError, match="point-by-point"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o1"),
                "input_file": str(p_main),
                "k_col": "k",
                "band_groups": [
                    {"name": "Up", "cols": ["up_1"]},
                    {"name": "Dn", "file": str(p_rev), "cols": ["dn_1"]},
                ],
            },
            [],
        )
    with pytest.raises(ValueError, match="refusing to drop rows silently"):
        rp._preload_grammar_config_data(
            {"mode": "band_structure", "output_dir": str(tmp_path / "o2"), "input_file": str(p_badk), "k_col": "k"},
            [],
        )
    pre_dos, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o3"),
            "input_file": str(p_main),
            "k_col": "k",
            "dos": {"input_file": str(p_dos), "energy_col": 1, "series": [{"name": "Total", "col": 0}]},
        },
        [],
    )
    assert pre_dos["dos"]["series"][0]["values"] == [0.2, 1.5, 0.8, 0.1]

    # 3. Universal `mode="chart_grammar"` preserves break_before_rows, fill_axis, fill_baseline, and y2_axis custom ticks!
    fig_uni = cg.compile_config_to_figure_spec(
        {
            "mode": "chart_grammar",
            "output_dir": "./out",
            "panels": [
                {
                    "panel_id": "p1",
                    "x_axis": {"limits": [0.0, 2.0], "tick_positions": [0.0, 1.0, 2.0], "tick_labels": ["Γ", "X|U", "Γ"]},
                    "y1_axis": {"label": "E", "limits": [-2.0, 2.0]},
                    "y2_axis": {"label": "Aux", "limits": [0.0, 10.0], "tick_positions": [0.0, 5.0, 10.0], "tick_labels": ["Low", "Mid", "High"]},
                    "layers": [
                        {
                            "mark": "line_scatter",
                            "y_axis": "y1",
                            "series": [
                                {
                                    "name": "s1",
                                    "x": [0.0, 1.0, 1.0, 2.0],
                                    "y": [-1.0, 0.0, 0.5, 1.0],
                                    "break_before_rows": [2],
                                    "fill_to_baseline": True,
                                    "fill_axis": "x",
                                    "fill_baseline": 0.0,
                                }
                            ],
                        },
                        {
                            "mark": "line_scatter",
                            "y_axis": "y2",
                            "series": [{"name": "s2", "x": [0.0, 1.0, 2.0], "y": [1.0, 5.0, 9.0]}],
                        },
                    ],
                }
            ],
        }
    )
    sr1 = fig_uni.panels[0].layers[0].series[0]
    assert sr1.break_before_rows == [2]
    assert sr1.fill_axis == "x"
    assert sr1.fill_baseline == 0.0
    assert fig_uni.panels[0].y2_axis is not None
    assert fig_uni.panels[0].y2_axis.tick_positions == [0.0, 5.0, 10.0]
    assert fig_uni.panels[0].y2_axis.tick_labels == ["Low", "Mid", "High"]

    # 4. Scale-relative shared tick_positions tolerance rejects sub-picosecond coordinate shifts (1e-13 s)
    pa = cg.PanelSpec(
        panel_id="a",
        row=0,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=(0.0, 2e-12), tick_positions=[0.0, 1e-12, 2e-12]),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 1.0)),
        layers=[cg.LayerSpec(layer_id="la", mark="line_scatter", series=[cg.SeriesSpec(name="a", x=[0.0, 2e-12], y=[0.1, 0.9])])],
    )
    pb = cg.PanelSpec(
        panel_id="b",
        row=1,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=(0.0, 2e-12), tick_positions=[0.0, 1.2e-12, 2e-12]),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 1.0)),
        layers=[cg.LayerSpec(layer_id="lb", mark="line_scatter", series=[cg.SeriesSpec(name="b", x=[0.0, 2e-12], y=[0.2, 0.8])])],
    )
    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        ls.solve_figure_layout_inches(
            cg.FigureSpec(
                title="SubPs",
                mode="chart_grammar",
                nrows=2,
                ncols=1,
                panels=[pa, pb],
                layout=cg.LayoutSpec(type="grid", nrows=2, ncols=1, share_x="all"),
            ),
            ot.resolve_runtime_spec("style_publication_minimal"),
        )


def test_custom_quantitative_ticks_right_spine_sets_y2_label_and_text_format_first(monkeypatch):
    import origin_compat as oc
    import origin_renderer as ornd

    events: list[str] = []

    class _FakeCol:
        def __setattr__(self, name, value):
            if name == "DataFormat":
                events.append(f"DataFormat={value}")
            super().__setattr__(name, value)

    class _FakeSheet:
        def __init__(self, nm: str):
            self.name = nm
            self.cols = 0
            self.obj = [_FakeCol(), _FakeCol()]

        def from_list(self, idx, vals, **kw):
            events.append(f"from_list:{idx}:{list(vals)}")

    class _FakeBook:
        def __init__(self):
            self.name = "BookTicks"
            self._sheets = []
            self.obj = type("Obj", (), {"Layers": type("L", (), {"Count": 1})()})()

        def add_sheet(self, nm: str):
            s = _FakeSheet(nm)
            self._sheets.append(s)
            return s

        def __getitem__(self, idx):
            return self._sheets[idx]

    lt_cmds: list[str] = []

    class _FakeGL:
        def lt_exec(self, cmd: str):
            lt_cmds.append(cmd)

    gp = type("GP", (), {"name": "GraphDual"})()
    wb = _FakeBook()
    monkeypatch.setattr(ornd.ob, "activate_layer", lambda *a, **kw: None)
    monkeypatch.setattr(oc, "set_axis_ticks_dataset", lambda *a, **kw: True)

    ornd._apply_custom_quantitative_ticks(
        op=object(),
        gp=gp,
        gl=_FakeGL(),
        layer_num_1based=2,
        axis="y",
        tick_positions=[0.0, 1.5, 4.0],
        tick_labels=["0", "Mid", "+4"],
        wb=wb,
        used_sheets={"Data"},
        comp_tick_pt=9.0,
        font_id=1,
        bold_i=0,
        ink_int=16711680,
        show_labels=True,
        show_ticks=True,
        label_show_code=2,
    )
    assert events.index("DataFormat=1") < events.index("from_list:1:['0', 'Mid', '+4']")
    assert len(lt_cmds) == 1
    cmd = lt_cmds[0]
    assert "layer.y.showLabels=2;" in cmd
    assert 'layer.y2.label.type=2; layer.y2.label.dataset$="[BookTicks]YTkL2!B";' in cmd
    assert "layer.y2.minorTicks=0; layer.y2.showMinorTicks=0;" in cmd
    assert "layer.y2.label.color=16711680;" in cmd

    # Fault injection: Origin C set_axis_ticks_dataset returning False MUST raise and NEVER enter _CUSTOM_TICK_BINDINGS
    ornd._CUSTOM_TICK_BINDINGS.pop(("GraphFail", 2, "y"), None)
    monkeypatch.setattr(oc, "set_axis_ticks_dataset", lambda *a, **kw: False)
    with pytest.raises(RuntimeError, match="ERR_ORIGIN_CUSTOM_TICKS_BIND_FAILED"):
        ornd._apply_custom_quantitative_ticks(
            op=object(),
            gp=type("GP", (), {"name": "GraphFail"})(),
            gl=_FakeGL(),
            layer_num_1based=2,
            axis="y",
            tick_positions=[0.0, 1.5, 4.0],
            tick_labels=["0", "Mid", "+4"],
            wb=_FakeBook(),
            used_sheets={"Data"},
            comp_tick_pt=9.0,
            font_id=1,
            bold_i=0,
            ink_int=16711680,
            show_labels=True,
            show_ticks=True,
            label_show_code=2,
        )
    assert ("GraphFail", 2, "y") not in ornd._CUSTOM_TICK_BINDINGS

    # Fault injection: rebind failure also raises ERR_ORIGIN_CUSTOM_TICKS_BIND_FAILED
    ornd._CUSTOM_TICK_BINDINGS[("GraphRebindFail", 1, "x")] = ("[B]S!A", None, "layer.x.showLabels=1;")
    try:
        with pytest.raises(RuntimeError, match="ERR_ORIGIN_CUSTOM_TICKS_BIND_FAILED"):
            ornd._rebind_custom_quantitative_ticks(
                op=object(),
                gp=type("GP", (), {"name": "GraphRebindFail"})(),
                gl=_FakeGL(),
                layer_num_1based=1,
            )
    finally:
        ornd._CUSTOM_TICK_BINDINGS.pop(("GraphRebindFail", 1, "x"), None)


def test_round2_invariants_alignment_propose_precision_tolerance_strict_int_and_fill_baseline(tmp_path: Path, monkeypatch):
    import origin_compat as oc
    import origin_renderer as ornd
    import plotter

    # 1. External band_groups[*].file with differently named k_dist mismatches primary k -> rejected
    p_main = tmp_path / "k_main.csv"
    p_alt = tmp_path / "k_alt.csv"
    pd.DataFrame({"k": [0.0, 1.0, 2.0], "up_1": [-1.0, 0.0, 1.0]}).to_csv(p_main, index=False)
    pd.DataFrame({"k_dist": [0.0, 1.9, 2.0], "dn_1": [-1.1, 0.1, 1.1]}).to_csv(p_alt, index=False)
    with pytest.raises(ValueError, match="does not match primary k-path"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_kdist"),
                "input_file": str(p_main),
                "k_col": "k",
                "band_groups": [
                    {"name": "Up", "cols": ["up_1"]},
                    {"name": "Dn", "file": str(p_alt), "cols": ["dn_1"]},
                ],
            },
            [],
        )

    # Inline series.x with NaN MUST be rejected
    with pytest.raises(ValueError, match="x-coordinates do not match"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "energy_reference": "fermi_relative",
                "k": [0.0, 1.0, 2.0],
                "series": [{"name": "b0", "x": [0.0, float("nan"), 2.0], "y": [-1.0, 0.0, 1.0]}],
            }
        )

    # 2. Wide-table propose respects SI case (`meV` vs `MeV`), mixed units (`eV` vs `meV`), paired errors (`B4_SD`), and never hardcodes Energy (eV)
    def _propose_rec(csv_p: Path) -> dict[str, Any]:
        ns = type("Args", (), {"target": str(csv_p), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
        return rp.cmd_propose(ns)["chart_recommendation"]

    k_vec = np.linspace(0.0, 2.0, 20)
    p_si = tmp_path / "bands_mixed_si.csv"
    pd.DataFrame(
        {
            "k_dist": k_vec,
            "B1 (meV)": -1.0 + 0.1 * k_vec,
            "B2 (meV)": -0.5 + 0.1 * k_vec,
            "B3 (MeV)": 1.0 + 0.1 * k_vec,
            "B4 (MeV)": 2.0 + 0.1 * k_vec,
        }
    ).to_csv(p_si, index=False)
    prop_si = _propose_rec(p_si)
    assert prop_si["mode"] != "band_structure"

    p_mix = tmp_path / "bands_ev_mev.csv"
    pd.DataFrame(
        {
            "k_dist": k_vec,
            "B1 (eV)": -1.0 + 0.1 * k_vec,
            "B2 (eV)": -0.5 + 0.1 * k_vec,
            "B3 (meV)": 1.0 + 0.1 * k_vec,
            "B4 (meV)": 2.0 + 0.1 * k_vec,
        }
    ).to_csv(p_mix, index=False)
    prop_mix = _propose_rec(p_mix)
    assert prop_mix["mode"] != "band_structure"

    p_err = tmp_path / "bands_with_sd.csv"
    pd.DataFrame(
        {
            "k_dist": k_vec,
            "B1": -1.0 + 0.1 * k_vec,
            "B2": -0.5 + 0.1 * k_vec,
            "B3": 0.5 + 0.1 * k_vec,
            "B4": 1.0 + 0.1 * k_vec,
            "B4_SD": np.full_like(k_vec, 0.05),
        }
    ).to_csv(p_err, index=False)
    prop_err = _propose_rec(p_err)
    assert prop_err["mode"] != "band_structure"
    all_ser = [s for p in prop_err["starter_config"].get("panels", []) for ly in p.get("layers", []) for s in ly.get("series", [])]
    assert any(s.get("y_err_col") == "B4_SD" for s in all_ser)

    p_thz = tmp_path / "phonon_bands.csv"
    pd.DataFrame(
        {
            "k_dist": k_vec,
            "Band1 (THz)": 1.0 + 0.5 * k_vec,
            "Band2 (THz)": 2.0 + 0.5 * k_vec,
            "Band3 (THz)": 3.0 + 0.5 * k_vec,
            "Band4 (THz)": 4.0 + 0.5 * k_vec,
        }
    ).to_csv(p_thz, index=False)
    prop_thz = _propose_rec(p_thz)
    assert prop_thz["mode"] == "band_structure"
    alt_y1 = prop_thz["alternatives"][0]["starter_config"]["panels"][0]["y1_axis"]
    assert "eV" not in str(alt_y1)
    assert alt_y1.get("unit") == "THz"

    # 3. Precision for tiny bandgaps (0.25 µeV, 0.00002 eV) and tiny DOS ([0, 1e-7, 2e-7])
    fig_uev = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "energy_reference": "fermi_relative",
            "energy_unit": "µeV",
            "k": [0.0, 0.5, 1.0],
            "bands": [[-0.2, -0.1, -0.2], [0.2, 0.15, 0.2]],
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 1}, "cbm": {"band": 1, "row": 1}},
            "dos": {
                "energy": [-0.3, 0.0, 0.3],
                "series": [{"name": "Total", "values": [0.0, 1e-7, 2e-7]}],
            },
        }
    )
    assert abs(fig_uev.summary_metrics["bandgap"] - 0.25) < 1e-12
    assert abs(fig_uev.summary_metrics["bandgap_ev"] - 2.5e-7) < 1e-15
    dos_xlim = fig_uev.panels[1].x_axis.limits
    assert dos_xlim is not None and dos_xlim[1] > dos_xlim[0] and dos_xlim[1] > 2.0e-7

    fig_tiny_ev = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "energy_reference": "fermi_relative",
            "energy_unit": "eV",
            "k": [0.0, 0.5, 1.0],
            "bands": [[-1e-5, -1e-5, -1e-5], [1e-5, 1e-5, 1e-5]],
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 1}, "cbm": {"band": 1, "row": 1}},
        }
    )
    assert abs(fig_tiny_ev.summary_metrics["bandgap"] - 2e-5) < 1e-12
    gap_txt = [g.label for g in fig_tiny_ev.panels[0].guides if g.kind == "span_v"]
    assert gap_txt and "0.00 eV" not in gap_txt[0] and "2e-05" in gap_txt[0]

    # 4. Offset shared axis [1e9, 1e9+2] rejects 1e9+1.75 vs 1e9+1, and close distinct tick labels (5e-10) -> indirect gap
    p_hi1 = cg.PanelSpec(
        panel_id="h1",
        row=0,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=(1e9, 1e9 + 2.0), tick_positions=[1e9, 1e9 + 1.0, 1e9 + 2.0]),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 1.0)),
        layers=[cg.LayerSpec(layer_id="l1", mark="line_scatter", series=[cg.SeriesSpec(name="a", x=[1e9, 1e9 + 2.0], y=[0.1, 0.9])])],
    )
    p_hi2 = cg.PanelSpec(
        panel_id="h2",
        row=1,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=(1e9, 1e9 + 2.0), tick_positions=[1e9, 1e9 + 1.75, 1e9 + 2.0]),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 1.0)),
        layers=[cg.LayerSpec(layer_id="l2", mark="line_scatter", series=[cg.SeriesSpec(name="b", x=[1e9, 1e9 + 2.0], y=[0.2, 0.8])])],
    )
    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        ls.solve_figure_layout_inches(
            cg.FigureSpec(
                title="BigOffset",
                mode="chart_grammar",
                nrows=2,
                ncols=1,
                panels=[p_hi1, p_hi2],
                layout=cg.LayoutSpec(type="grid", nrows=2, ncols=1, share_x="all"),
            ),
            ot.resolve_runtime_spec("style_publication_minimal"),
        )

    with pytest.raises(ValueError, match="lies outside limits"):
        cg.AxisSpec(which="x", limits=(0.0, 1e-12), tick_positions=[0.0, 1e-8])

    fig_close_sym = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "energy_reference": "fermi_relative",
            "k": [0.0, 5e-10, 1e-9],
            "bands": [[-0.2, -0.5, -0.4], [0.8, 0.5, 0.9]],
            "k_path": {"tick_positions": [0.0, 5e-10, 1e-9], "tick_labels": ["Γ", "M", "K"]},
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 0}, "cbm": {"band": 1, "row": 1}},
        }
    )
    assert fig_close_sym.summary_metrics["direct_gap"] is False
    assert fig_close_sym.summary_metrics["gap_type"] == "indirect"

    # 5. Strict integer checks reject floats (1.9) and bools (True) for break_before_rows & gap rows
    for bad_br in ([1.9], [True]):
        with pytest.raises(ValueError):
            cg.compile_config_to_figure_spec(
                {
                    "mode": "band_structure",
                    "energy_reference": "fermi_relative",
                    "k": [0.0, 0.5, 1.0, 1.5],
                    "bands": [[-1.0, -0.5, 0.2, 0.8]],
                    "k_path": {"break_before_rows": bad_br},
                }
            )
        with pytest.raises(ValueError):
            cg.compile_config_to_figure_spec(
                {
                    "mode": "chart_grammar",
                    "panels": [
                        {
                            "panel_id": "p",
                            "layers": [{"mark": "line_scatter", "series": [{"name": "s", "x": [0, 1, 2], "y": [0, 1, 2], "break_before_rows": bad_br}]}],
                        }
                    ],
                }
            )
    for bad_row in (1.9, True):
        with pytest.raises(ValueError):
            cg.compile_config_to_figure_spec(
                {
                    "mode": "band_structure",
                    "energy_reference": "fermi_relative",
                    "k": [0.0, 0.5, 1.0],
                    "bands": [[-1.0, -0.5, -1.0], [1.0, 0.8, 1.0]],
                    "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 0}, "cbm": {"band": 1, "row": bad_row}},
                }
            )

    # 6. Serial path (<6 curves) enforces supports_missing_row_line_break capability check
    monkeypatch.setattr(ornd.ob, "activate_layer", lambda *a, **kw: None)
    monkeypatch.setattr(
        oc,
        "get_session_capabilities",
        lambda: type("Caps", (), {"supports_missing_row_line_break": False, "supports_grouped_line_plotxy": True})(),
    )
    ser_brk_layer = cg.LayerSpec(
        layer_id="l_brk",
        mark="line_scatter",
        series=[cg.SeriesSpec(name="s1", x=[0.0, 1.0, 1.0, 2.0], y=[0.0, 1.0, 2.0, 3.0], break_before_rows=[2])],
    )
    with pytest.raises(RuntimeError, match="ERR_ORIGIN_CAPABILITY"):
        ornd._plot_layer_into_glayer(
            op=object(),
            gp=type("GP", (), {"name": "G1"})(),
            gl=object(),
            layer_num_1based=1,
            layer=ser_brk_layer,
            wb=type("WB", (), {"add_sheet": lambda self, nm: type("WS", (), {"name": nm})()})(),
            used_sheets={"Seed"},
            panel=cg.PanelSpec(panel_id="p", layers=[ser_brk_layer]),
            pal_tmp_dir=tmp_path,
        )

    # 7. Non-zero vertical fill_baseline (`fill_axis="y", fill_baseline=5.0`) works in BOTH native renderer AND offline plotter + offline dual-Y custom ticks
    monkeypatch.setattr(
        oc,
        "get_session_capabilities",
        lambda: type("Caps", (), {"supports_missing_row_line_break": True, "supports_grouped_line_plotxy": True})(),
    )
    captured_cols: list[tuple[int, str, list[float]]] = []
    captured_fills: list[dict[str, Any]] = []

    class _MockPlot:
        def __init__(self, coly: int):
            self.coly = coly
            self.color = None
            self.transparency = 0

        def set_fill_area(self, **kw):
            captured_fills.append({"coly": self.coly, **kw})

    class _MockWS:
        def __init__(self, nm: str):
            self.name = nm
            self.cols = 0

        def from_list(self, idx, vals, lname="", axis="Y"):
            captured_cols.append((idx, lname, list(vals)))

        def cols_axis(self, s):
            pass

    class _MockGL2:
        def __init__(self):
            self._plots: list[_MockPlot] = []

        def add_plot(self, wks, coly=0, colx=0, colyerr=-1, type="l"):
            p = _MockPlot(coly)
            self._plots.append(p)
            return p

        def plot_list(self):
            return list(self._plots)

        def lt_exec(self, cmd):
            pass

    monkeypatch.setattr(ornd.ob, "_hex_to_origin_color", lambda op, hx: hx)
    vf_layer = cg.LayerSpec(
        layer_id="l_vf",
        mark="line_scatter",
        series=[
            cg.SeriesSpec(
                name="sig",
                x=[0.0, 1.0, 2.0],
                y=[6.0, 8.0, 7.0],
                fill_to_baseline=True,
                fill_axis="y",
                fill_baseline=5.0,
                fill_alpha=0.3,
            )
        ],
    )
    ornd._plot_layer_into_glayer(
        op=object(),
        gp=type("GP", (), {"name": "GVF"})(),
        gl=_MockGL2(),
        layer_num_1based=1,
        layer=vf_layer,
        wb=type("WB", (), {"add_sheet": lambda self, nm: _MockWS(nm)})(),
        used_sheets={"Seed"},
        panel=cg.PanelSpec(panel_id="p", layers=[vf_layer]),
        pal_tmp_dir=tmp_path,
    )
    base_cols = [vals for _i, nm, vals in captured_cols if nm.endswith("_FillBaseY")]
    assert base_cols == [[5.0, 5.0, 5.0]]
    assert any(f.get("type") == 9 for f in captured_fills)

    # Offline plotter: vertical fill_baseline=5.0 AND right-axis custom ticks on dual-Y
    fig_off = cg.compile_config_to_figure_spec(
        {
            "mode": "chart_grammar",
            "title": "Offline_VFill_DualY_Ticks",
            "output_dir": str(tmp_path / "off_out"),
            "panels": [
                {
                    "panel_id": "p1",
                    "align_zero": False,
                    "x_axis": {"label": "X", "limits": [0.0, 2.0]},
                    "y_axis": {"label": "Y1", "limits": [0.0, 10.0]},
                    "y2_axis": {
                        "label": "Y2",
                        "limits": [0.0, 4.0],
                        "tick_positions": [0.0, 1.5, 4.0],
                        "tick_labels": ["0", "Mid", "Max"],
                    },
                    "layers": [
                        {
                            "mark": "line_scatter",
                            "y_axis": "y1",
                            "series": [
                                {
                                    "name": "Curve1",
                                    "x": [0.0, 1.0, 2.0],
                                    "y": [6.0, 8.0, 7.0],
                                    "fill_to_baseline": True,
                                    "fill_axis": "y",
                                    "fill_baseline": 5.0,
                                }
                            ],
                        },
                        {
                            "mark": "line_scatter",
                            "y_axis": "y2",
                            "series": [{"name": "Curve2", "x": [0.0, 1.0, 2.0], "y": [0.5, 2.0, 3.5]}],
                        },
                    ],
                }
            ],
        }
    )
    import matplotlib.axes
    import matplotlib.axis

    fill_calls: list[Any] = []
    loc_calls: list[list[float]] = []
    fmt_calls: list[list[str]] = []
    orig_fb = matplotlib.axes.Axes.fill_between
    orig_sml = matplotlib.axis.YAxis.set_major_locator
    orig_smf = matplotlib.axis.YAxis.set_major_formatter

    def _spy_fb(self, x, y1, y2=0, *a, **kw):
        fill_calls.append((y1, y2))
        return orig_fb(self, x, y1, y2, *a, **kw)

    def _spy_sml(self, locator):
        if hasattr(locator, "locs"):
            loc_calls.append([float(v) for v in locator.locs])
        return orig_sml(self, locator)

    def _spy_smf(self, formatter):
        if hasattr(formatter, "seq"):
            fmt_calls.append([str(v) for v in formatter.seq])
        return orig_smf(self, formatter)

    monkeypatch.setattr(matplotlib.axes.Axes, "fill_between", _spy_fb)
    monkeypatch.setattr(matplotlib.axis.YAxis, "set_major_locator", _spy_sml)
    monkeypatch.setattr(matplotlib.axis.YAxis, "set_major_formatter", _spy_smf)
    prev_out = plotter.render_figure_spec_offline_preview(fig_off, tmp_path / "off_out")
    assert Path(prev_out["qa_preview_jpg"]).is_file()
    assert any((isinstance(a, (int, float)) and float(a) == 5.0) for a, _b in fill_calls)
    assert [0.0, 1.5, 4.0] in loc_calls
    assert ["0", "Mid", "Max"] in fmt_calls


def test_round3_invariants_external_k_phonon_units_mono_shared_merge_and_offline_callouts(tmp_path: Path, monkeypatch):
    import matplotlib.axes
    import plotter

    # 1. External group CSV with leading row_idx + mismatched k_dist and omitted cols MUST reject (not mistake row_idx for k!)
    p_main = tmp_path / "m_k.csv"
    p_tricky = tmp_path / "tricky_k.csv"
    p_pure = tmp_path / "pure_bands.csv"
    pd.DataFrame({"k": [0.0, 1.0, 2.0], "up_1": [-1.0, 0.0, 1.0]}).to_csv(p_main, index=False)
    pd.DataFrame({"row_idx": [0.0, 1.0, 2.0], "k_dist": [0.0, 1.9, 2.0], "dn_1": [-1.2, 0.2, 1.2]}).to_csv(p_tricky, index=False)
    pd.DataFrame({"dn_a": [-1.1, 0.1, 1.1], "dn_b": [-0.5, 0.5, 1.5]}).to_csv(p_pure, index=False)

    with pytest.raises(ValueError, match="does not match primary k-path"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_tricky"),
                "input_file": str(p_main),
                "k_col": "k",
                "band_groups": [{"name": "Up", "cols": ["up_1"]}, {"name": "Dn", "file": str(p_tricky)}],
            },
            [],
        )

    # String "false" for assume_same_k MUST be rejected (strict bool)
    with pytest.raises(ValueError, match="must be a boolean"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_ask_str"),
                "input_file": str(p_main),
                "k_col": "k",
                "band_groups": [{"name": "Up", "cols": ["up_1"]}, {"name": "Dn", "file": str(p_pure), "assume_same_k": "false"}],
            },
            [],
        )

    # Pure band-only file with explicit assume_same_k=True and omitted cols succeeds and loads all band columns
    pre_pure, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_pure"),
            "input_file": str(p_main),
            "k_col": "k",
            "band_groups": [{"name": "Up", "cols": ["up_1"]}, {"name": "Dn", "file": str(p_pure), "assume_same_k": True}],
        },
        [],
    )
    assert set(pre_pure["band_groups"][1]["bands"].keys()) == {"dn_a", "dn_b"}

    # 2. Phonon THz table -> Frequency (THz), conflicting y_unit vs energy_unit rejected, mixed unitful/unitless rejected from band_structure
    k_vec = np.linspace(0.0, 2.0, 20)
    p_ph = tmp_path / "phonon_disp.csv"
    pd.DataFrame(
        {"k_dist": k_vec, **{f"Branch{i} (THz)": i + 0.4 * k_vec for i in range(1, 5)}}
    ).to_csv(p_ph, index=False)
    ns_ph = type("Args", (), {"target": str(p_ph), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
    st_ph = rp.cmd_propose(ns_ph)["chart_recommendation"]["starter_config"]
    st_ph["input_file"] = str(p_ph)
    st_ph["output_dir"] = str(tmp_path / "o_ph")
    pre_ph, _, _, _ = rp._preload_grammar_config_data(st_ph, [])
    fig_ph = cg.compile_config_to_figure_spec(pre_ph)
    assert fig_ph.panels[0].y1_axis.label == "Frequency"
    assert fig_ph.panels[0].y1_axis.unit == "THz"

    with pytest.raises(ValueError, match="conflicting y_unit"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "energy_reference": "fermi_relative",
                "energy_unit": "meV",
                "y_label": "Energy",
                "y_unit": "eV",
                "k": [0.0, 0.5, 1.0],
                "bands": [[-100.0, -50.0, -100.0], [200.0, 200.0, 200.0]],
            }
        )

    p_mix_u = tmp_path / "mixed_unit_unitless.csv"
    pd.DataFrame(
        {
            "k_dist": k_vec,
            "B1 (eV)": -1.0 + 0.1 * k_vec,
            "B2 (eV)": -0.5 + 0.1 * k_vec,
            "B3": 0.5 + 0.1 * k_vec,
            "B4": 1.0 + 0.1 * k_vec,
        }
    ).to_csv(p_mix_u, index=False)
    ns_mu = type("Args", (), {"target": str(p_mix_u), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
    rec_mu = rp.cmd_propose(ns_mu)["chart_recommendation"]
    assert rec_mu["mode"] != "band_structure"

    # 3. Tiny-scale non-monotonic k = [0, 2e-10, 1e-10] rejected (no 1e-9 fixed floor)
    with pytest.raises(ValueError, match="monotonic non-decreasing"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "energy_reference": "fermi_relative",
                "k": [0.0, 2e-10, 1e-10],
                "bands": [[-1.0, 0.0, 1.0]],
            }
        )

    # 4. Shared axis post-merge validation rejects explicit limits [0,1] combined with tick_positions [0,1,2]
    pa = cg.PanelSpec(
        panel_id="a",
        row=0,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=(0.0, 1.0)),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 1.0)),
        layers=[cg.LayerSpec(layer_id="la", mark="line_scatter", series=[cg.SeriesSpec(name="a", x=[0.0, 1.0], y=[0.1, 0.9])])],
    )
    pb = cg.PanelSpec(
        panel_id="b",
        row=1,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=None, tick_positions=[0.0, 1.0, 2.0], tick_labels=["A", "B", "C"]),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 1.0)),
        layers=[cg.LayerSpec(layer_id="lb", mark="line_scatter", series=[cg.SeriesSpec(name="b", x=[0.0, 2.0], y=[0.2, 0.8])])],
    )
    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        ls.solve_figure_layout_inches(
            cg.FigureSpec(
                title="MergeTickConflict",
                mode="chart_grammar",
                nrows=2,
                ncols=1,
                panels=[pa, pb],
                layout=cg.LayoutSpec(type="grid", nrows=2, ncols=1, share_x="all"),
            ),
            ot.resolve_runtime_spec("style_publication_minimal"),
        )

    # 5. Offline plotter renders indirect bandgap point_callouts text
    fig_ind = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "title": "Indirect_Callout_Offline",
            "energy_reference": "fermi_relative",
            "k": [0.0, 0.5, 1.0],
            "bands": [[-0.2, -0.8, -0.6], [1.4, 0.9, 1.6]],
            "k_path": {"tick_positions": [0.0, 0.5, 1.0], "tick_labels": ["Γ", "X", "M"]},
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 0}, "cbm": {"band": 1, "row": 1}},
        }
    )
    drawn_texts: list[str] = []
    orig_text = matplotlib.axes.Axes.text

    def _spy_text(self, x, y, s, *a, **kw):
        drawn_texts.append(str(s))
        return orig_text(self, x, y, s, *a, **kw)

    monkeypatch.setattr(matplotlib.axes.Axes, "text", _spy_text)
    prev_ind = plotter.render_figure_spec_offline_preview(fig_ind, tmp_path / "off_ind")
    assert Path(prev_ind["qa_preview_jpg"]).is_file()
    assert any("1.10 eV" in t for t in drawn_texts)


def test_round4_invariants_index_cols_header_units_deconv_baseline_and_dual_y_autorange(tmp_path: Path, monkeypatch):
    import matplotlib.axes
    import origin_renderer as ornd
    import plotter

    # 1. Blocker #1: propose on `row_idx, k_dist, Band1..6` selects `k_dist` & excludes `row_idx`
    k_vec = np.linspace(0.0, 2.0, 20)
    p_idx_k = tmp_path / "idx_k_bands.csv"
    pd.DataFrame(
        {
            "row_idx": np.arange(len(k_vec), dtype=float),
            "k_dist": k_vec,
            **{f"Band{i}": -1.5 + 0.5 * i + 0.2 * np.sin(k_vec) for i in range(1, 7)},
        }
    ).to_csv(p_idx_k, index=False)
    ns_ik = type("Args", (), {"target": str(p_idx_k), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
    rec_ik = rp.cmd_propose(ns_ik)["chart_recommendation"]
    assert rec_ik["mode"] == "band_structure"
    st_ik = rec_ik["starter_config"]
    assert st_ik["k_col"] == "k_dist"
    assert "row_idx" not in st_ik["band_cols"]
    assert "k_dist" not in st_ik["band_cols"]
    assert len(st_ik["band_cols"]) == 6

    # External group CSV with `row_idx, k_dist, dn_1` (even matching k_dist!) + omitted cols MUST reject row_idx
    p_m4 = tmp_path / "m4.csv"
    p_ext_idx = tmp_path / "ext_idx_match.csv"
    p_ext_dup_k = tmp_path / "ext_dup_k_mismatch.csv"
    pd.DataFrame({"k": [0.0, 1.0, 2.0], "up_1": [-1.0, 0.0, 1.0]}).to_csv(p_m4, index=False)
    pd.DataFrame({"row_idx": [0, 1, 2], "k_dist": [0.0, 1.0, 2.0], "dn_1": [-1.1, 0.1, 1.1]}).to_csv(p_ext_idx, index=False)
    pd.DataFrame({"k": [0.0, 1.0, 2.0], "k_dist": [0.0, 1.9, 2.0], "dn_1": [-1.1, 0.1, 1.1]}).to_csv(p_ext_dup_k, index=False)

    with pytest.raises(ValueError, match="non-band index/coordinate"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r4_idx"),
                "input_file": str(p_m4),
                "k_col": "k",
                "band_groups": [{"name": "Up", "cols": ["up_1"]}, {"name": "Dn", "file": str(p_ext_idx)}],
            },
            [],
        )
    with pytest.raises(ValueError, match="multiple candidate k-coordinate columns"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r4_dupk"),
                "input_file": str(p_m4),
                "k_col": "k",
                "band_groups": [{"name": "Up", "cols": ["up_1"]}, {"name": "Dn", "file": str(p_ext_dup_k), "cols": ["dn_1"]}],
            },
            [],
        )

    # 2. Blocker #2: CSV header units auto-propagate to energy_unit & bandgap_ev; THz defaults to Frequency (THz)
    p_mev = tmp_path / "bands_mev.csv"
    pd.DataFrame(
        {"k": [0.0, 0.5, 1.0], "VB (meV)": [-100.0, -100.0, -150.0], "CB (meV)": [200.0, 200.0, 250.0]}
    ).to_csv(p_mev, index=False)
    pre_mev, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_mev"),
            "input_file": str(p_mev),
            "k_col": "k",
            "band_cols": ["VB (meV)", "CB (meV)"],
            "energy_reference": "fermi_relative",
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 1}, "cbm": {"band": 1, "row": 1}},
        },
        [],
    )
    assert pre_mev["energy_unit"] == "meV"
    fig_mev = cg.compile_config_to_figure_spec(pre_mev)
    assert abs(fig_mev.summary_metrics["bandgap"] - 300.0) < 1e-9
    assert abs(fig_mev.summary_metrics["bandgap_ev"] - 0.3) < 1e-12
    assert fig_mev.panels[0].y1_axis.unit == "meV"

    # Mixed header units across loaded CSV columns rejected
    p_mix_csv = tmp_path / "bands_mix_u.csv"
    pd.DataFrame({"k": [0.0, 1.0], "VB (eV)": [-1.0, -1.0], "CB (meV)": [200.0, 200.0]}).to_csv(p_mix_csv, index=False)
    with pytest.raises(ValueError, match="mixed or incompatible physical units"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_mix"),
                "input_file": str(p_mix_csv),
                "k_col": "k",
                "band_cols": ["VB (eV)", "CB (meV)"],
                "energy_reference": "fermi_relative",
            },
            [],
        )

    # Direct energy_unit="THz" with no energy_reference/y_label -> Frequency (THz), no Fermi line
    fig_thz_dir = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "energy_unit": "THz",
            "k": [0.0, 0.5, 1.0],
            "bands": [[0.0, 2.5, 4.0], [3.0, 5.2, 6.1]],
        }
    )
    assert fig_thz_dir.panels[0].y1_axis.label == "Frequency"
    assert fig_thz_dir.panels[0].y1_axis.unit == "THz"
    assert "E_F" not in str(fig_thz_dir.panels[0].y1_axis.label)
    assert not any(g.kind == "hline" and g.y == 0.0 for g in fig_thz_dir.panels[0].guides)

    with pytest.raises(ValueError, match="non-energy dispersion unit"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "energy_unit": "THz",
                "energy_reference": "fermi_relative",
                "k": [0.0, 0.5, 1.0],
                "bands": [[0.0, 2.5, 4.0]],
            }
        )

    # Suggestion #1: propose uses shared validate_monotonic_k_coords SSOT (rejects tiny non-monotonic [0, 2e-10, 1e-10])
    p_tiny_nm = tmp_path / "tiny_nm.csv"
    k_nm = np.concatenate([[0.0, 2e-10, 1e-10], np.linspace(1e-9, 1e-8, 17)])
    pd.DataFrame({"k_dist": k_nm, **{f"B{i}": i + 0.1 * np.arange(len(k_nm)) for i in range(1, 5)}}).to_csv(p_tiny_nm, index=False)
    ns_tnm = type("Args", (), {"target": str(p_tiny_nm), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
    assert rp.cmd_propose(ns_tnm)["chart_recommendation"]["mode"] != "band_structure"

    # Suggestion #2: layout_solver rejects shared major_step + tick_positions
    p_st1 = cg.PanelSpec(
        panel_id="s1",
        row=0,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=(0.0, 1.0), major_step=0.5),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 1.0)),
        layers=[cg.LayerSpec(layer_id="ls1", mark="line_scatter", series=[cg.SeriesSpec(name="a", x=[0.0, 1.0], y=[0.1, 0.9])])],
    )
    p_st2 = cg.PanelSpec(
        panel_id="s2",
        row=1,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=(0.0, 1.0), tick_positions=[0.0, 0.5, 1.0], tick_labels=["A", "B", "C"]),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 1.0)),
        layers=[cg.LayerSpec(layer_id="ls2", mark="line_scatter", series=[cg.SeriesSpec(name="b", x=[0.0, 1.0], y=[0.2, 0.8])])],
    )
    with pytest.raises(ValueError, match="cannot combine explicit major_step"):
        ls.solve_figure_layout_inches(
            cg.FigureSpec(
                title="SharedStepTickConflict",
                mode="chart_grammar",
                nrows=2,
                ncols=1,
                panels=[p_st1, p_st2],
                layout=cg.LayoutSpec(type="grid", nrows=2, ncols=1, share_x="all"),
            ),
            ot.resolve_runtime_spec("style_publication_minimal"),
        )

    # 3. Blocker #5: offline deconv_envelope fills to background baseline curve [10, 11, 12], NOT scalar 0
    fig_dec = cg.compile_config_to_figure_spec(
        {
            "mode": "chart_grammar",
            "title": "Deconv_Offline_Base",
            "panels": [
                {
                    "panel_id": "p_dec",
                    "layers": [
                        {
                            "layer_id": "l_dec",
                            "mark": "deconv_envelope",
                            "series": [
                                {"name": "BG", "role": "baseline", "x": [0.0, 1.0, 2.0], "y": [10.0, 11.0, 12.0]},
                                {
                                    "name": "Peak1",
                                    "x": [0.0, 1.0, 2.0],
                                    "y": [10.0, 20.0, 12.0],
                                    "fill_to_baseline": True,
                                    "fill_alpha": 0.35,
                                },
                            ],
                        }
                    ],
                }
            ],
        }
    )
    dec_fills: list[tuple[Any, Any]] = []
    orig_fb_dec = matplotlib.axes.Axes.fill_between

    def _spy_fb_dec(self, x, y1, y2=0, *a, **kw):
        dec_fills.append((np.asarray(y1, dtype=float), np.asarray(y2, dtype=float)))
        return orig_fb_dec(self, x, y1, y2, *a, **kw)

    monkeypatch.setattr(matplotlib.axes.Axes, "fill_between", _spy_fb_dec)
    prev_dec = plotter.render_figure_spec_offline_preview(fig_dec, tmp_path / "off_dec")
    assert Path(prev_dec["qa_preview_jpg"]).is_file()
    assert dec_fills and any(np.allclose(y_lo, [10.0, 11.0, 12.0]) for y_lo, _ in dec_fills)

    # 4. Blocker #6: dual-Y custom tick_positions with limits=None expands BOTH native _infer_panel_xy_bounds & offline ax2 ylim
    fig_dy_auto = cg.compile_config_to_figure_spec(
        {
            "mode": "chart_grammar",
            "title": "DualY_AutoRange_Ticks",
            "panels": [
                {
                    "panel_id": "p_dy",
                    "align_zero": False,
                    "x_axis": {"label": "X", "limits": [0.0, 2.0]},
                    "y_axis": {"label": "Y1", "limits": [0.0, 10.0]},
                    "y2_axis": {
                        "label": "Accuracy",
                        "unit": "%",
                        "tick_positions": [0.0, 50.0, 100.0],
                        "tick_labels": ["Low", "Mid", "High"],
                    },
                    "layers": [
                        {"mark": "line_scatter", "y_axis": "y1", "series": [{"name": "L", "x": [0.0, 2.0], "y": [2.0, 8.0]}]},
                        {"mark": "line_scatter", "y_axis": "y2", "series": [{"name": "R", "x": [0.0, 2.0], "y": [48.0, 52.0]}]},
                    ],
                }
            ],
        }
    )
    _, y2_auto_bounds = ornd._infer_panel_xy_bounds(fig_dy_auto.panels[0], y_axis_filter="y2")
    assert y2_auto_bounds[0] <= 0.0 and y2_auto_bounds[1] >= 100.0

    captured_y2_lims: list[tuple[float, float]] = []
    orig_set_ylim = matplotlib.axes.Axes.set_ylim

    def _spy_set_ylim(self, *a, **kw):
        res = orig_set_ylim(self, *a, **kw)
        captured_y2_lims.append(tuple(float(v) for v in self.get_ylim()))
        return res

    monkeypatch.setattr(matplotlib.axes.Axes, "set_ylim", _spy_set_ylim)
    prev_dy = plotter.render_figure_spec_offline_preview(fig_dy_auto, tmp_path / "off_dy_auto")
    assert Path(prev_dy["qa_preview_jpg"]).is_file()
    assert any(min(lo, hi) <= 0.0 and max(lo, hi) >= 100.0 for lo, hi in captured_y2_lims)


def test_round5_invariants_empty_units_index_cols_small_grid_interp_equal_aspect_contour_and_60band_alt(tmp_path: Path, monkeypatch):
    import matplotlib.axes
    import origin_renderer as ornd
    import plotter

    # 1. Blocker #2: empty y_unit="", dos.energy_unit="", and conflicting embedded y_label="Energy (eV)"
    p_mev5 = tmp_path / "bands_mev5.csv"
    p_dos_ev5 = tmp_path / "dos_ev5.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB (meV)": [-100.0, -100.0, -150.0], "CB (meV)": [200.0, 200.0, 250.0]}).to_csv(p_mev5, index=False)
    pd.DataFrame({"E (eV)": [-1.0, 0.0, 1.0], "Total": [0.2, 0.0, 0.5]}).to_csv(p_dos_ev5, index=False)

    for blank_kw in ({"y_unit": ""}, {"energy_unit": ""}):
        pre_blk, _, _, _ = rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r5_blk"),
                "input_file": str(p_mev5),
                "k_col": "k",
                "band_cols": ["VB (meV)", "CB (meV)"],
                "energy_reference": "fermi_relative",
                "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 1}, "cbm": {"band": 1, "row": 1}},
                **blank_kw,
            },
            [],
        )
        fig_blk = cg.compile_config_to_figure_spec(pre_blk)
        assert abs(fig_blk.summary_metrics["bandgap_ev"] - 0.3) < 1e-12

    pre_dos_conflict, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r5_dosu"),
            "input_file": str(p_mev5),
            "k_col": "k",
            "band_cols": ["VB (meV)", "CB (meV)"],
            "energy_reference": "fermi_relative",
            "dos": {"input_file": str(p_dos_ev5), "energy_unit": ""},
        },
        [],
    )
    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        cg.compile_config_to_figure_spec(pre_dos_conflict)

    with pytest.raises(ValueError, match="conflicts with source band column unit"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r5_ylbl"),
                "input_file": str(p_mev5),
                "k_col": "k",
                "band_cols": ["VB (meV)", "CB (meV)"],
                "y_label": "Energy (eV)",
            },
            [],
        )

    with pytest.raises(ValueError, match="embeds unit"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "energy_unit": "meV",
                "y_label": "Energy (eV)",
                "k": [0.0, 0.5, 1.0],
                "bands": [[-100.0, -50.0, -100.0]],
            }
        )

    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "energy_unit": "meV",
                "k": [0.0, 0.5, 1.0],
                "bands": [[-100.0, -50.0, -100.0]],
                "dos": {"energy_unit": "", "energy": [-1.0, 0.0, 1.0], "series": [{"name": "T", "values": [1.0, 0.0, 1.0]}]},
            }
        )

    # 2. Blocker #3: explicit band_cols with omitted k_col skips row_idx; DOS skips row_idx & rejects row_idx as DOS curve
    p_ridx_b = tmp_path / "ridx_bands.csv"
    p_ridx_d = tmp_path / "ridx_dos.csv"
    pd.DataFrame({"row_idx": [0, 1, 2], "k": [0.0, 0.5, 1.0], "VB": [-1.0, -0.5, -1.0], "CB": [1.0, 0.8, 1.0]}).to_csv(p_ridx_b, index=False)
    pd.DataFrame({"row_idx": [0, 1, 2], "E (eV)": [-1.0, 0.0, 1.0], "Total": [0.2, 0.0, 0.5]}).to_csv(p_ridx_d, index=False)

    pre_ridx, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r5_ridx"),
            "input_file": str(p_ridx_b),
            "band_cols": ["VB", "CB"],
            "dos": {"input_file": str(p_ridx_d), "cols": ["Total"]},
        },
        [],
    )
    assert np.allclose(pre_ridx["k"], [0.0, 0.5, 1.0])
    assert np.allclose(pre_ridx["dos"]["energy"], [-1.0, 0.0, 1.0])

    with pytest.raises(ValueError, match="non-DOS index/coordinate"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r5_dos_ridx"),
                "input_file": str(p_ridx_b),
                "band_cols": ["VB", "CB"],
                "dos": {"input_file": str(p_ridx_d)},
            },
            [],
        )

    # 3. Blocker #6: offline baseline interpolation does NOT skip distinct 1e-9 grids due to np.allclose atol=1e-8
    fig_tiny_dec = cg.compile_config_to_figure_spec(
        {
            "mode": "chart_grammar",
            "title": "Tiny_Grid_Baseline_Interp",
            "panels": [
                {
                    "panel_id": "p_tiny_dec",
                    "layers": [
                        {
                            "layer_id": "l_td",
                            "mark": "deconv_envelope",
                            "series": [
                                {"name": "BG", "role": "baseline", "x": [0.0, 1e-9, 2e-9], "y": [0.0, 10.0, 0.0]},
                                {
                                    "name": "Peak",
                                    "x": [0.0, 5e-10, 2e-9],
                                    "y": [0.0, 15.0, 0.0],
                                    "fill_to_baseline": True,
                                    "fill_alpha": 0.35,
                                },
                            ],
                        }
                    ],
                }
            ],
        }
    )
    tiny_fills: list[np.ndarray] = []
    orig_fb_t = matplotlib.axes.Axes.fill_between

    def _spy_fb_t(self, x, y1, y2=0, *a, **kw):
        tiny_fills.append(np.asarray(y1, dtype=float))
        return orig_fb_t(self, x, y1, y2, *a, **kw)

    monkeypatch.setattr(matplotlib.axes.Axes, "fill_between", _spy_fb_t)
    prev_td = plotter.render_figure_spec_offline_preview(fig_tiny_dec, tmp_path / "off_td")
    assert Path(prev_td["qa_preview_jpg"]).is_file()
    assert tiny_fills and any(np.allclose(arr, [0.0, 5.0, 0.0], atol=1e-9) for arr in tiny_fills)

    # 4. Blocker #7: equal_aspect honors tick_positions [0, 50, 100]; matrix_heatmap rejects tick_positions; shared breaks+ticks conflict
    p_eq_tp = cg.PanelSpec(
        panel_id="eq_tp",
        equal_aspect=True,
        x_axis=cg.AxisSpec(which="x", tick_positions=[0.0, 50.0, 100.0], tick_labels=["0", "50", "100"]),
        y1_axis=cg.AxisSpec(which="y1"),
        layers=[cg.LayerSpec(layer_id="l_eq", mark="line_scatter", series=[cg.SeriesSpec(name="s", x=[0.0, 1.0], y=[0.0, 1.0])])],
    )
    xb_eq, _ = ornd._infer_panel_xy_bounds(p_eq_tp, y_axis_filter="y1")
    assert xb_eq[0] <= 0.0 and xb_eq[1] >= 100.0

    with pytest.raises(ValueError, match="matrix_heatmap"):
        cg.PanelSpec(
            panel_id="hm_bad_tp",
            x_axis=cg.AxisSpec(which="x", tick_positions=[1.0, 2.0], tick_labels=["A", "B"]),
            y1_axis=cg.AxisSpec(which="y1"),
            layers=[
                cg.LayerSpec(
                    layer_id="l_hm",
                    mark="matrix_heatmap",
                    series=[cg.SeriesSpec(name="m", matrix_x=[1.0, 2.0], matrix_y=[1.0, 2.0], matrix_z=[[1.0, 2.0], [3.0, 4.0]])],
                )
            ],
        )

    p_sh_tp = cg.PanelSpec(
        panel_id="sh_tp",
        row=0,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=(0.0, 100.0), tick_positions=[0.0, 50.0, 100.0], tick_labels=["0", "50", "100"]),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 1.0)),
        layers=[cg.LayerSpec(layer_id="l1", mark="line_scatter", series=[cg.SeriesSpec(name="a", x=[0.0, 100.0], y=[0.1, 0.9])])],
    )
    p_sh_brk = cg.PanelSpec(
        panel_id="sh_brk",
        row=1,
        col=0,
        x_axis=cg.AxisSpec(which="x", limits=(0.0, 100.0), breaks=[{"from": 20.0, "to": 80.0}]),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 1.0)),
        layers=[cg.LayerSpec(layer_id="l2", mark="line_scatter", series=[cg.SeriesSpec(name="b", x=[0.0, 100.0], y=[0.2, 0.8])])],
    )
    with pytest.raises(ValueError, match="cannot combine custom tick_positions with axis breaks"):
        ls.solve_figure_layout_inches(
            cg.FigureSpec(
                title="SharedBreakTickConflict",
                mode="chart_grammar",
                nrows=2,
                ncols=1,
                panels=[p_sh_tp, p_sh_brk],
                layout=cg.LayoutSpec(type="grid", nrows=2, ncols=1, share_x="all"),
            ),
            ot.resolve_runtime_spec("style_publication_minimal"),
        )

    # 5. Blocker #8: 60-band wide table fallback line_scatter keeps ALL 60 series (zero [:12] truncation)
    p_60b = tmp_path / "bands_60.csv"
    k60 = np.linspace(0.0, 3.0, 20)
    pd.DataFrame({"k_dist": k60, **{f"Band{i}": -3.0 + 0.1 * i + 0.2 * np.cos(k60) for i in range(1, 61)}}).to_csv(p_60b, index=False)
    ns_60 = type("Args", (), {"target": str(p_60b), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
    rec_60 = rp.cmd_propose(ns_60)["chart_recommendation"]
    assert rec_60["mode"] == "band_structure"
    assert len(rec_60["starter_config"]["band_cols"]) == 60
    alt_ser_60 = rec_60["alternatives"][0]["starter_config"]["panels"][0]["layers"][0]["series"]
    assert len(alt_ser_60) == 60


def test_round6_invariants_unitless_as_provided_fullwidth_dos_units_row_index_large_offset_eq_and_contour_y(tmp_path: Path, monkeypatch):
    import matplotlib.axes
    import origin_renderer as ornd
    import plotter

    # 1. Blocker #3: unitless `as_provided` stays unitless (no fabricated eV); fullwidth `Energy（meV）` enforced; DOS density units enforced
    fig_ul = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "energy_reference": "as_provided",
            "k": [0.0, 0.5, 1.0],
            "bands": [[-1.0, -0.5, -1.0], [2.0, 1.5, 2.0]],
        }
    )
    assert fig_ul.panels[0].y1_axis.unit is None

    with pytest.raises(ValueError, match="embeds unit"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "energy_reference": "fermi_relative",
                "y_label": "Energy（meV）",
                "k": [0.0, 0.5, 1.0],
                "bands": [[-100.0, -100.0, -150.0], [200.0, 200.0, 250.0]],
            }
        )

    fig_fw_ap = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "energy_reference": "as_provided",
            "y_label": "Energy（meV）",
            "k": [0.0, 0.5, 1.0],
            "bands": [[-100.0, -100.0, -150.0], [200.0, 200.0, 250.0]],
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 1}, "cbm": {"band": 1, "row": 1}},
        }
    )
    assert abs(fig_fw_ap.summary_metrics["bandgap_ev"] - 0.3) < 1e-12

    # Mixed DOS density units rejected in BOTH CSV preload AND inline dict
    p_b6 = tmp_path / "b6.csv"
    p_d6_mix = tmp_path / "d6_mix.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB (eV)": [-1.0, -0.5, -1.0], "CB (eV)": [1.0, 0.8, 1.0]}).to_csv(p_b6, index=False)
    pd.DataFrame({"E (eV)": [-1.0, 0.0, 1.0], "s (states/eV)": [0.2, 0.0, 0.4], "p (states/meV)": [0.1, 0.0, 0.3]}).to_csv(p_d6_mix, index=False)
    with pytest.raises(ValueError, match="mixed or incompatible physical units"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r6_dmix"),
                "input_file": str(p_b6),
                "dos": {"input_file": str(p_d6_mix)},
            },
            [],
        )
    with pytest.raises(ValueError, match="mixed or incompatible density units"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "k": [0.0, 0.5, 1.0],
                "bands": [[-1.0, -0.5, -1.0]],
                "dos": {
                    "energy": [-1.0, 0.0, 1.0],
                    "series": [
                        {"name": "s (states/eV)", "values": [0.2, 0.0, 0.4]},
                        {"name": "p (states/meV)", "values": [0.1, 0.0, 0.3]},
                    ],
                },
            }
        )

    # 2. Blocker #4: `row_index` skipped for band k & DOS energy; dict-valued bands/band_groups validate own `x`
    p_ri_b = tmp_path / "ri_b.csv"
    p_ri_d = tmp_path / "ri_d.csv"
    pd.DataFrame({"row_index": [1, 2, 3], "k": [0.0, 0.5, 1.0], "VB": [-1.0, -0.5, -1.0], "CB": [1.0, 0.8, 1.0]}).to_csv(p_ri_b, index=False)
    pd.DataFrame({"row_index": [1, 2, 3], "E (meV)": [-100.0, 0.0, 100.0], "Total": [0.2, 0.0, 0.5]}).to_csv(p_ri_d, index=False)
    pre_ri, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r6_ri"),
            "input_file": str(p_ri_b),
            "band_cols": ["VB", "CB"],
            "dos": {"input_file": str(p_ri_d), "cols": ["Total"]},
        },
        [],
    )
    assert np.allclose(pre_ri["k"], [0.0, 0.5, 1.0])
    assert np.allclose(pre_ri["dos"]["energy"], [-100.0, 0.0, 100.0])

    for bad_dict_cfg in (
        {"mode": "band_structure", "k": [0.0, 0.5, 1.0], "bands": [{"name": "b0", "x": [1.0, 0.5, 0.0], "y": [-1.0, 0.0, 1.0]}]},
        {"mode": "band_structure", "k": [0.0, 0.5, 1.0], "band_groups": [{"name": "Up", "bands": [{"name": "u0", "x": [1.0, 0.5, 0.0], "y": [-1.0, 0.0, 1.0]}]}]},
    ):
        with pytest.raises(ValueError, match="x-coordinates do not match"):
            cg.compile_config_to_figure_spec(bad_dict_cfg)

    # 3. Blocker #5: large offset a=1e15 rejects non-monotonic [a, a+2, a+1], classifies indirect gap, and interpolates baseline
    a = 1e15
    with pytest.raises(ValueError, match="monotonic non-decreasing"):
        cg.validate_monotonic_k_coords([a, a + 2.0, a + 1.0])

    fig_a_gap = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "k": [a, a + 1.0, a + 2.0],
            "bands": [[-0.2, -0.5, -0.4], [1.2, 1.5, 0.8]],
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 0}, "cbm": {"band": 1, "row": 2}},
        }
    )
    assert fig_a_gap.summary_metrics["direct_gap"] is False
    assert fig_a_gap.summary_metrics["gap_type"] == "indirect"

    with pytest.raises(ValueError, match="lies outside limits"):
        cg.AxisSpec(which="x", limits=(a, a + 2.0), tick_positions=[a, a + 3.0])

    fig_a_dec = cg.compile_config_to_figure_spec(
        {
            "mode": "chart_grammar",
            "title": "LargeOffset_Baseline_Interp",
            "panels": [
                {
                    "panel_id": "p_a_dec",
                    "layers": [
                        {
                            "layer_id": "l_ad",
                            "mark": "deconv_envelope",
                            "series": [
                                {"name": "BG", "role": "baseline", "x": [a, a + 1.0, a + 2.0], "y": [0.0, 10.0, 0.0]},
                                {"name": "Peak", "x": [a, a + 0.5, a + 2.0], "y": [0.0, 15.0, 0.0], "fill_to_baseline": True, "fill_alpha": 0.35},
                            ],
                        }
                    ],
                }
            ],
        }
    )
    a_fills: list[np.ndarray] = []
    orig_fb_a = matplotlib.axes.Axes.fill_between

    def _spy_fb_a(self, x, y1, y2=0, *args, **kw):
        a_fills.append(np.asarray(y1, dtype=float))
        return orig_fb_a(self, x, y1, y2, *args, **kw)

    monkeypatch.setattr(matplotlib.axes.Axes, "fill_between", _spy_fb_a)
    prev_ad = plotter.render_figure_spec_offline_preview(fig_a_dec, tmp_path / "off_a_dec")
    assert Path(prev_ad["qa_preview_jpg"]).is_file()
    assert a_fills and any(np.allclose(arr, [0.0, 5.0, 0.0], atol=1e-9) for arr in a_fills)

    # 4. Blocker #8: equal_aspect negative ticks [-10, -5] not clipped; 1e-9 scale preserves exact 4/3 aspect ratio
    p_eq_neg = cg.PanelSpec(
        panel_id="eq_neg",
        equal_aspect=True,
        x_axis=cg.AxisSpec(which="x", tick_positions=[-10.0, -5.0], tick_labels=["-10", "-5"]),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 1.0)),
        layers=[cg.LayerSpec(layer_id="l_en", mark="line_scatter", series=[cg.SeriesSpec(name="s", x=[-9.0, -6.0], y=[0.2, 0.8])])],
    )
    xb_en, yb_en = ornd._infer_panel_xy_bounds(p_eq_neg, y_axis_filter="y1")
    assert xb_en[0] <= -10.0 and xb_en[1] >= -5.0
    assert abs(((xb_en[1] - xb_en[0]) / (yb_en[1] - yb_en[0])) - (4.0 / 3.0)) < 1e-6

    p_eq_tiny = cg.PanelSpec(
        panel_id="eq_tiny",
        equal_aspect=True,
        x_axis=cg.AxisSpec(which="x", tick_positions=[-1e-9, 0.0], tick_labels=["-1n", "0"]),
        y1_axis=cg.AxisSpec(which="y1", tick_positions=[-1e-9, 0.0], tick_labels=["-1n", "0"]),
        layers=[cg.LayerSpec(layer_id="l_et", mark="line_scatter", series=[cg.SeriesSpec(name="s", x=[-5e-10, 0.0], y=[-5e-10, 0.0])])],
    )
    xb_et, yb_et = ornd._infer_panel_xy_bounds(p_eq_tiny, y_axis_filter="y1")
    assert xb_et[0] <= -1e-9 and xb_et[1] >= 0.0 and yb_et[0] <= -1e-9 and yb_et[1] >= 0.0
    assert abs(((xb_et[1] - xb_et[0]) / (yb_et[1] - yb_et[0])) - (4.0 / 3.0)) < 1e-6

    # 5. Blocker #9: descending matrix_y=[3, 2, 1] preserves identical (3.0, 1.0) Y orientation across contour & coupled side panel
    fig_desc_c2d = cg.compile_config_to_figure_spec(
        {
            "mode": "contour_pseudocolor_2d",
            "title": "Desc_Y_Shared_Side",
            "matrix_x": [0.0, 1.0],
            "matrix_y": [3.0, 2.0, 1.0],
            "matrix_z": [[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]],
            "side_panel": {"position": "left", "x": [0.1, 0.5, 0.9], "y": [3.0, 2.0, 1.0]},
        }
    )
    assert len(fig_desc_c2d.panels) == 2
    assert fig_desc_c2d.panels[0].y1_axis.invert == fig_desc_c2d.panels[1].y1_axis.invert

    # Direct renderer probe (Suggestion #1): verify actual gl_c.set_ylim, gl_side.set_ylim, and recorded _c2d_targets invert flags!
    class _FakeMSheet:
        def __init__(self, nm: str):
            self.name = nm
            self.xymap = None
            self.obj = type("MO", (), {"MatrixObjects": lambda self, i: type("M0", (), {"SetLongName": lambda s, v: None})()})()

        def from_np(self, arr):
            self._arr = arr

    class _FakeMBook:
        def __init__(self, nm: str):
            self.name = nm
            self._sheets = [_FakeMSheet("S0")]
            self.obj = type("BO", (), {"Layers": type("L", (), {"Count": 1})()})()

        def __getitem__(self, idx):
            return self._sheets[idx]

        def add_sheet(self, nm: str):
            s = _FakeMSheet(nm)
            self._sheets.append(s)
            return s

    class _FakeMPlot:
        def __init__(self):
            self.zlevels = {"levels": [1.0, 6.0], "minors": 16}
            self.colormap = ""
            self.obj = type("PO", (), {"Theme": None})()

    class _FakeGL2D:
        def __init__(self, idx: int):
            self.idx = idx
            self.xlims: list[tuple[float, float]] = []
            self.ylims: list[tuple[float, float]] = []
            self.cmds: list[str] = []
            self.obj = type("LO", (), {"Theme": None})()

        def add_mplot(self, ms, idx, type=226):
            return _FakeMPlot()

        def set_xlim(self, a, b):
            self.xlims.append((float(a), float(b)))

        def set_ylim(self, a, b):
            self.ylims.append((float(a), float(b)))

        def lt_exec(self, cmd: str):
            self.cmds.append(cmd)

    class _FakeGP2D:
        def __init__(self, nm: str):
            self.name = nm
            self.layers = [_FakeGL2D(1)]

        def __getitem__(self, idx):
            return self.layers[idx]

        def add_layer(self, t=0):
            gl_new = _FakeGL2D(len(self.layers) + 1)
            self.layers.append(gl_new)
            return gl_new

    class _FakeOp2D:
        def new_book(self, kind: str, lname: str = ""):
            return _FakeMBook(lname or "Book")

    fake_gp = _FakeGP2D("DescYGraph")
    recorded_meta: dict[str, Any] = {}
    monkeypatch.setattr(ornd.oc, "safe_new_graph", lambda op, lname="", template="": fake_gp)
    monkeypatch.setattr(ornd.oc, "style_native_colorscale", lambda *a, **kw: None)
    monkeypatch.setattr(ornd.ob, "activate_layer", lambda *a, **kw: None)
    monkeypatch.setattr(ornd.ob, "set_graph_page_inches", lambda *a, **kw: None)
    monkeypatch.setattr(ornd.ob, "get_font_id", lambda *a, **kw: 1)
    monkeypatch.setattr(ornd.ob, "get_font_face_dword", lambda *a, **kw: 1)
    monkeypatch.setattr(ornd.ob, "add_page_text_label", lambda *a, **kw: None)
    monkeypatch.setattr(ornd.ob, "_compute_compensated_layer_pt", lambda op, gp, ln, pt: float(pt))
    monkeypatch.setattr(ornd, "_apply_2d_mplot_colormap_and_zlevels", lambda *a, **kw: [1.0, 3.5, 6.0])
    monkeypatch.setattr(ornd, "_apply_single_axis_layer_style", lambda *a, **kw: None)
    monkeypatch.setattr(ornd, "_plot_layer_into_glayer", lambda *a, **kw: None)
    monkeypatch.setattr(ornd, "_rebind_custom_quantitative_ticks", lambda *a, **kw: None)
    monkeypatch.setattr(
        ornd,
        "_record_graph_render_meta",
        lambda gnm, p_layers, a_targets: recorded_meta.update({"graph": gnm, "layers": p_layers, "targets": a_targets}),
    )

    contour_p = next(p for p in fig_desc_c2d.panels if any(ly.mark == "contour_pseudocolor" for ly in p.layers))
    side_p = next(p for p in fig_desc_c2d.panels if p is not contour_p)
    ornd._render_contour_2d_page(_FakeOp2D(), fig_desc_c2d, contour_p, side_p, "DescYGraph", tmp_path)
    gl_c_probe, gl_side_probe = fake_gp.layers[0], fake_gp.layers[1]
    assert gl_c_probe.ylims and gl_c_probe.ylims[-1] == (3.0, 1.0)
    assert gl_side_probe.ylims and gl_side_probe.ylims[-1] == (3.0, 1.0)
    y_targets_probe = {t["layer_num"]: t["invert"] for t in recorded_meta["targets"] if t["axis"] == "y"}
    assert y_targets_probe == {1: True, 2: True}


def test_round7_invariants_unified_units_coord_inference_inline_precedence_and_equal_aspect(tmp_path: Path):
    import origin_renderer as ornd

    # 1. Blocker #3a: Fullwidth square brackets `VB［meV］`, `CB［meV］` parsed in BOTH CSV preload AND inline bands -> eg_ev = 0.3
    p_fw_sq = tmp_path / "fw_sq_bands.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB［meV］": [-100.0, -100.0, -150.0], "CB［meV］": [200.0, 200.0, 250.0]}).to_csv(
        p_fw_sq, index=False
    )
    pre_fw_sq, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r7_fwsq"),
            "input_file": str(p_fw_sq),
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 0}, "cbm": {"band": 1, "row": 0}},
        },
        [],
    )
    fig_fw_sq = cg.compile_config_to_figure_spec(pre_fw_sq)
    assert pre_fw_sq["energy_unit"] == "meV"
    assert abs(fig_fw_sq.summary_metrics["bandgap_ev"] - 0.3) < 1e-12

    # 2. Blocker #3b: Suffix-style physical units `E_meV` (DOS) & `VB_meV`/`CB_meV` (bands) parsed uniformly
    p_b_ev = tmp_path / "b_ev.csv"
    p_d_emev = tmp_path / "d_emev.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB (eV)": [-1.0, -0.5, -1.0], "CB (eV)": [1.0, 0.8, 1.0]}).to_csv(p_b_ev, index=False)
    pd.DataFrame({"E_meV": [-1000.0, 0.0, 1000.0], "Total": [0.5, 0.0, 0.8]}).to_csv(p_d_emev, index=False)
    pre_emev, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r7_emev"),
            "input_file": str(p_b_ev),
            "dos": {"input_file": str(p_d_emev)},
        },
        [],
    )
    assert pre_emev["dos"]["energy_unit"] == "meV"
    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        cg.compile_config_to_figure_spec(pre_emev)

    fig_suf_b = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "k": [0.0, 0.5, 1.0],
            "bands": {"VB_meV": [-100.0, -100.0, -150.0], "CB_meV": [200.0, 200.0, 250.0]},
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 0}, "cbm": {"band": 1, "row": 0}},
        }
    )
    assert abs(fig_suf_b.summary_metrics["bandgap_ev"] - 0.3) < 1e-12

    # 3. Blocker #3c: Inline bands/band_groups parse & enforce band-name units (ASCII, fullwidth, mixed/conflict rejection)
    fig_inl_mev = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "k": [0.0, 0.5, 1.0],
            "bands": {"VB (meV)": [-100.0, -100.0, -150.0], "CB (meV)": [200.0, 200.0, 250.0]},
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 0}, "cbm": {"band": 1, "row": 0}},
        }
    )
    assert abs(fig_inl_mev.summary_metrics["bandgap_ev"] - 0.3) < 1e-12

    with pytest.raises(ValueError, match="mixed or incompatible physical units"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "k": [0.0, 0.5, 1.0],
                "bands": {"VB (meV)": [-100.0, -100.0, -150.0], "CB (eV)": [0.2, 0.2, 0.25]},
            }
        )
    with pytest.raises(ValueError, match="conflicts with band unit"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "energy_unit": "eV",
                "k": [0.0, 0.5, 1.0],
                "bands": {"VB (meV)": [-100.0, -100.0, -150.0], "CB (meV)": [200.0, 200.0, 250.0]},
            }
        )

    # 4. Blocker #4a: DOS table `Total, Energy` & primary table `Band1, k, Band2` pick coordinate col (never swap axes!)
    p_b_swap = tmp_path / "b_swap.csv"
    p_d_swap = tmp_path / "d_swap.csv"
    pd.DataFrame({"Band1": [-1.0, -0.5, -1.0], "k": [0.0, 0.5, 1.0], "Band2": [1.0, 0.8, 1.0]}).to_csv(p_b_swap, index=False)
    pd.DataFrame({"Total": [2.0, 3.0, 4.0], "Energy": [-1.0, 0.0, 1.0]}).to_csv(p_d_swap, index=False)
    pre_sw, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r7_sw"),
            "input_file": str(p_b_swap),
            "dos": {"input_file": str(p_d_swap)},
        },
        [],
    )
    assert np.allclose(pre_sw["k"], [0.0, 0.5, 1.0])
    assert set(pre_sw["bands"].keys()) == {"Band1", "Band2"}
    assert np.allclose(pre_sw["dos"]["energy"], [-1.0, 0.0, 1.0])
    assert pre_sw["dos"]["series"][0]["name"] == "Total"
    assert np.allclose(pre_sw["dos"]["series"][0]["values"], [2.0, 3.0, 4.0])

    # 5. Blocker #4b & #4c: input_file + reversed inline `x` or inline `series` rejects mismatch & never shadows `series`
    with pytest.raises(ValueError, match="mismatched k-coordinates"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r7_badx"),
                "input_file": str(p_b_ev),
                "x": [1.0, 0.5, 0.0],
            },
            [],
        )
    with pytest.raises(ValueError, match="mismatched k-coordinates"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r7_badsx"),
                "input_file": str(p_b_ev),
                "series": [{"name": "InlineS", "x": [1.0, 0.5, 0.0], "y": [-1.0, 0.0, 1.0]}],
            },
            [],
        )
    pre_inl_ser, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r7_oksx"),
            "input_file": str(p_b_ev),
            "series": [{"name": "InlineS", "x": [0.0, 0.5, 1.0], "y": [-2.0, 0.0, 2.0]}],
        },
        [],
    )
    assert "bands" not in pre_inl_ser
    fig_inl_ser = cg.compile_config_to_figure_spec(pre_inl_ser)
    assert fig_inl_ser.panels[0].layers[0].series[0].y == [-2.0, 0.0, 2.0]

    with pytest.raises(ValueError, match="multiple band containers"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "k": [0.0, 0.5, 1.0],
                "bands": [[-1.0, 0.0, 1.0]],
                "series": [{"name": "S", "x": [0.0, 0.5, 1.0], "y": [1.0, 0.0, -1.0]}],
            }
        )

    # 6. Blocker #8: equal_aspect explicit non-square limits + tick_positions MUST NOT shrink/clip ticks or limits
    p_eq_exp = cg.PanelSpec(
        panel_id="eq_exp_ticks",
        equal_aspect=True,
        x_axis=cg.AxisSpec(which="x", limits=(0.0, 4.0)),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 10.0), tick_positions=[0.0, 5.0, 10.0], tick_labels=["0", "5", "10"]),
        layers=[cg.LayerSpec(layer_id="l_ee", mark="line_scatter", series=[cg.SeriesSpec(name="s", x=[1.0, 2.0], y=[1.0, 2.0])])],
    )
    xb_ee, yb_ee, _ = ornd._resolve_1d_equal_aspect_bounds_and_step(p_eq_exp, [1.0, 2.0], [1.0, 2.0], target_ratio=4.0 / 3.0)
    assert xb_ee[0] <= 0.0 and xb_ee[1] >= 4.0
    assert yb_ee[0] <= 0.0 and yb_ee[1] >= 10.0
    assert abs(((xb_ee[1] - xb_ee[0]) / (yb_ee[1] - yb_ee[0])) - (4.0 / 3.0)) < 1e-6

    # Legacy square Nyquist (0,100)x(0,100) without custom ticks still adapts cleanly to (0,100)x(0,75)
    p_eq_sq = cg.PanelSpec(
        panel_id="eq_legacy_sq",
        equal_aspect=True,
        x_axis=cg.AxisSpec(which="x", limits=(0.0, 100.0)),
        y1_axis=cg.AxisSpec(which="y1", limits=(0.0, 100.0)),
        layers=[cg.LayerSpec(layer_id="l_sq", mark="line_scatter", series=[cg.SeriesSpec(name="s", x=[10.0, 80.0], y=[10.0, 40.0])])],
    )
    xb_sq, yb_sq, _ = ornd._resolve_1d_equal_aspect_bounds_and_step(p_eq_sq, [10.0, 80.0], [10.0, 40.0], target_ratio=4.0 / 3.0)
    assert xb_sq == (0.0, 100.0) and yb_sq == (0.0, 75.0)


def test_round8_invariants_unit_ssot_nested_xk_and_equal_aspect_tick_envelope(tmp_path: Path):
    import origin_renderer as ornd

    # 1. Blocker #4a: DOS tables with Hartree, kJ/mol, GeV suffixes pick Energy col (never swap with Total!) & detect unit conflict
    p_b_ev8 = tmp_path / "b_ev8.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB (eV)": [-1.0, -0.5, -1.0], "CB (eV)": [1.0, 0.8, 1.0]}).to_csv(p_b_ev8, index=False)
    for col_hdr, exp_u in (("Energy_Hartree", "Hartree"), ("Energy_kJ/mol", "kJ/mol"), ("Energy_GeV", "GeV")):
        p_d_u = tmp_path / f"dos_{exp_u.replace('/', '_')}.csv"
        pd.DataFrame({"Total": [3.0, 4.0, 5.0], col_hdr: [-1.0, 0.0, 1.0]}).to_csv(p_d_u, index=False)
        pre_u, _, _, _ = rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / f"o_r8_{exp_u.replace('/', '_')}"),
                "input_file": str(p_b_ev8),
                "dos": {"input_file": str(p_d_u)},
            },
            [],
        )
        assert np.allclose(pre_u["dos"]["energy"], [-1.0, 0.0, 1.0])
        assert pre_u["dos"]["series"][0]["name"] == "Total"
        assert np.allclose(pre_u["dos"]["series"][0]["values"], [3.0, 4.0, 5.0])
        assert pre_u["dos"]["energy_unit"] == exp_u
        with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
            cg.compile_config_to_figure_spec(pre_u)

    # 2. Blocker #4b: VB_J/CB_J and VB_mJ/CB_mJ infer 'J'/'mJ' and MUST NOT report bogus bandgap_ev=300
    for u_s in ("J", "mJ"):
        fig_j = cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "k": [0.0, 0.5, 1.0],
                "bands": {f"VB_{u_s}": [-100.0, -100.0, -150.0], f"CB_{u_s}": [200.0, 200.0, 250.0]},
                "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 0}, "cbm": {"band": 1, "row": 0}},
            }
        )
        assert fig_j.panels[0].y1_axis.unit == u_s
        assert abs(fig_j.summary_metrics["bandgap"] - 300.0) < 1e-12
        assert fig_j.meta["bandgap"]["unit"] == u_s
        assert "bandgap_ev" not in fig_j.summary_metrics

    # 3. Blocker #5: Nested band curve specifying conflicting x=[0, 1] and k=[1, 0] rejected in series, bands, and band_groups!
    for bad_nested in (
        {"mode": "band_structure", "k": [0.0, 1.0], "series": [{"name": "S", "x": [0.0, 1.0], "k": [1.0, 0.0], "y": [2.0, 3.0]}]},
        {"mode": "band_structure", "k": [0.0, 1.0], "bands": [{"name": "B", "x": [0.0, 1.0], "k": [1.0, 0.0], "y": [2.0, 3.0]}]},
        {
            "mode": "band_structure",
            "k": [0.0, 1.0],
            "band_groups": [{"name": "Up", "bands": [{"name": "G", "x": [0.0, 1.0], "k": [1.0, 0.0], "y": [2.0, 3.0]}]}],
        },
    ):
        with pytest.raises(ValueError, match="do not match shared k-path"):
            cg.compile_config_to_figure_spec(bad_nested)

    p_b2 = tmp_path / "b2_k.csv"
    pd.DataFrame({"k": [0.0, 1.0], "VB": [-1.0, -0.5]}).to_csv(p_b2, index=False)
    with pytest.raises(ValueError, match="mismatched k-coordinates"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r8_nxk"),
                "input_file": str(p_b2),
                "series": [{"name": "S", "x": [0.0, 1.0], "k": [1.0, 0.0], "y": [2.0, 3.0]}],
            },
            [],
        )

    # 4. Blocker #8: equal_aspect auto-range (limits=None) MUST NOT clip explicit y_ticks=[0, 500, 1500] to 900!
    p_eq_auto_tk = cg.PanelSpec(
        panel_id="eq_auto_1500",
        equal_aspect=True,
        x_axis=cg.AxisSpec(which="x"),
        y1_axis=cg.AxisSpec(which="y1", tick_positions=[0.0, 500.0, 1500.0], tick_labels=["0", "500", "1500"]),
        layers=[cg.LayerSpec(layer_id="l_a15", mark="line_scatter", series=[cg.SeriesSpec(name="s", x=[0.0, 1.0], y=[0.0, 1.0])])],
    )
    xb_a15, yb_a15, _ = ornd._resolve_1d_equal_aspect_bounds_and_step(p_eq_auto_tk, [0.0, 1.0], [0.0, 1.0], target_ratio=4.0 / 3.0)
    assert yb_a15[0] <= 0.0 and yb_a15[1] >= 1500.0
    assert xb_a15[0] <= 0.0 and xb_a15[1] >= 1.0
    assert abs(((xb_a15[1] - xb_a15[0]) / (yb_a15[1] - yb_a15[0])) - (4.0 / 3.0)) < 1e-6


def test_round9_invariants_dos_energy_suffix_case_and_e_ef_units(tmp_path: Path):
    # Blocker #5 [high]: E-EF_meV and Energy_MJ/Energy_kJ select energy col with exact case-sensitive physical unit & conflict against eV bands
    p_b_ev9 = tmp_path / "b_ev9.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB (eV)": [-1.0, -0.5, -1.0], "CB (eV)": [1.0, 0.8, 1.0]}).to_csv(p_b_ev9, index=False)

    for col_hdr, exp_u in (
        ("E-EF_meV", "meV"),
        ("E-E_F_meV", "meV"),
        ("Energy_MJ", "MJ"),
        ("Energy_kJ", "kJ"),
        ("Energy_MeV", "MeV"),
        ("E_rel_meV", "meV"),
    ):
        p_d9 = tmp_path / f"dos_{col_hdr.replace('/', '_')}.csv"
        pd.DataFrame({"Total": [5.0, 6.0, 7.0], col_hdr: [-1000.0, 0.0, 1000.0]}).to_csv(p_d9, index=False)
        pre9, _, _, _ = rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / f"o_r9_{col_hdr.replace('/', '_')}"),
                "input_file": str(p_b_ev9),
                "dos": {"input_file": str(p_d9)},
            },
            [],
        )
        assert np.allclose(pre9["dos"]["energy"], [-1000.0, 0.0, 1000.0])
        assert pre9["dos"]["series"][0]["name"] == "Total"
        assert pre9["dos"]["energy_unit"] == exp_u
        with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
            cg.compile_config_to_figure_spec(pre9)

    # Zero case-sensitivity divergence between _DOS_ENERGY_COL_HDR_RE and _PHYSICAL_UNIT_SUFFIX_RE:
    # Wrong-case `Energy_KJ` MUST NOT match _DOS_ENERGY_COL_HDR_RE (never silently selected as unitless eV!)
    assert cg._DOS_ENERGY_COL_HDR_RE.match("Energy_KJ") is None
    assert cg._DOS_ENERGY_COL_HDR_RE.match("Energy_MJ") is not None
    assert cg._DOS_ENERGY_COL_HDR_RE.match("E-EF_meV") is not None
    assert cg.parse_header_label_unit("Energy_MJ", allow_physical_suffix=True)[1] == "MJ"
    assert cg.parse_header_label_unit("E-EF_meV", allow_physical_suffix=True)[1] == "meV"
    assert cg.parse_header_label_unit("Energy_KJ", allow_physical_suffix=True)[1] is None


def test_round10_invariants_dos_full_paths_fermi_ref_k_units_and_propose_suffix(tmp_path: Path):
    # 1. Blocker #2a [high]: `Energy_meV (mean)` (suffix unit + non-unit qualifier) preserves `meV` across FULL preload+compile path!
    p_b10 = tmp_path / "b10_ev.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB (eV)": [-1.0, -0.5, -1.0], "CB (eV)": [1.0, 0.8, 1.0]}).to_csv(p_b10, index=False)
    p_d_mean = tmp_path / "d10_mean_mev.csv"
    pd.DataFrame({"Total": [5.0, 6.0, 7.0], "Energy_meV (mean)": [-1000.0, 0.0, 1000.0]}).to_csv(p_d_mean, index=False)
    pre_mean, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r10_mean"),
            "input_file": str(p_b10),
            "dos": {"input_file": str(p_d_mean)},
        },
        [],
    )
    assert pre_mean["dos"]["energy_unit"] == "meV"
    assert np.allclose(pre_mean["dos"]["energy"], [-1000.0, 0.0, 1000.0])
    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        cg.compile_config_to_figure_spec(pre_mean)

    # Contradictory suffix + bracketed unit (`Energy_meV (eV)`) raises ValueError
    with pytest.raises(ValueError, match="conflicting physical units"):
        cg.parse_header_label_unit("Energy_meV (eV)", allow_physical_suffix=True)

    # 2. Blocker #2b [high]: `Total, Energy_KJ` & `Energy_KJ, Total` & `Total, StateA` NEVER fall back to col 0 swapping DOS & energy!
    for fname, cols_d in (
        ("d10_tot_kj.csv", {"Total": [5.0, 6.0, 7.0], "Energy_KJ": [-1.0, 0.0, 1.0]}),
        ("d10_kj_tot.csv", {"Energy_KJ": [-1.0, 0.0, 1.0], "Total": [5.0, 6.0, 7.0]}),
        ("d10_tot_amb.csv", {"Total": [5.0, 6.0, 7.0], "StateA": [1.0, 2.0, 3.0]}),
    ):
        p_bad_d = tmp_path / fname
        pd.DataFrame(cols_d).to_csv(p_bad_d, index=False)
        with pytest.raises(ValueError):
            rp._preload_grammar_config_data(
                {
                    "mode": "band_structure",
                    "output_dir": str(tmp_path / f"o_{fname}"),
                    "input_file": str(p_b10),
                    "dos": {"input_file": str(p_bad_d)},
                },
                [],
            )

    # 3. Blocker #3 [high]: Main band `absolute` (fermi_energy=5 eV) + DOS header `E-EF_eV` MUST NOT double-shift DOS!
    p_b_abs = tmp_path / "b10_abs.csv"
    p_d_eef = tmp_path / "d10_eef.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB (eV)": [4.0, 4.5, 4.0], "CB (eV)": [6.0, 5.8, 6.0]}).to_csv(p_b_abs, index=False)
    pd.DataFrame({"E-EF_eV": [-1.0, 0.0, 1.0], "Total": [2.0, 0.5, 3.0]}).to_csv(p_d_eef, index=False)
    pre_eef, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r10_eef"),
            "input_file": str(p_b_abs),
            "energy_reference": "absolute",
            "fermi_energy": 5.0,
            "dos": {"input_file": str(p_d_eef)},
        },
        [],
    )
    assert pre_eef["dos"]["energy_reference"] == "fermi_relative"
    fig_eef = cg.compile_config_to_figure_spec(pre_eef)
    dos_y_vals = fig_eef.panels[1].layers[0].series[0].y
    assert np.allclose(dos_y_vals, [-1.0, 0.0, 1.0])
    # Explicitly contradicting E-EF_eV with dos.energy_reference='absolute' raises ValueError
    with pytest.raises(ValueError, match="conflicts with Fermi-relative DOS energy header"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r10_eef_bad"),
                "input_file": str(p_b_abs),
                "energy_reference": "absolute",
                "fermi_energy": 5.0,
                "dos": {"input_file": str(p_d_eef), "energy_reference": "absolute"},
            },
            [],
        )

    # 4. Blocker #4 [high]: External band group checks k-column physical units (`1/Angstrom` vs `1/nm`) & propagates `band_x_axis.unit`
    p_k_ang = tmp_path / "b10_k_ang.csv"
    p_k_nm = tmp_path / "b10_k_nm.csv"
    p_k_ang2 = tmp_path / "b10_k_ang2.csv"
    pd.DataFrame({"k (1/Angstrom)": [0.0, 0.5, 1.0], "up_1 (eV)": [-1.0, -0.5, -1.0]}).to_csv(p_k_ang, index=False)
    pd.DataFrame({"k (1/nm)": [0.0, 0.5, 1.0], "dn_1 (eV)": [-1.1, -0.4, -1.1]}).to_csv(p_k_nm, index=False)
    pd.DataFrame({"k (1/Angstrom)": [0.0, 0.5, 1.0], "dn_1 (eV)": [-1.1, -0.4, -1.1]}).to_csv(p_k_ang2, index=False)

    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r10_kbad"),
                "input_file": str(p_k_ang),
                "band_groups": [
                    {"name": "Up", "cols": ["up_1 (eV)"]},
                    {"name": "Dn", "file": str(p_k_nm), "cols": ["dn_1 (eV)"]},
                ],
            },
            [],
        )

    pre_kok, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r10_kok"),
            "input_file": str(p_k_ang),
            "band_groups": [
                {"name": "Up", "cols": ["up_1 (eV)"]},
                {"name": "Dn", "file": str(p_k_ang2), "cols": ["dn_1 (eV)"]},
            ],
        },
        [],
    )
    assert pre_kok["k_unit"] == "1/Angstrom"
    fig_kok = cg.compile_config_to_figure_spec(pre_kok)
    assert fig_kok.panels[0].x_axis.unit == "1/Angstrom"

    # 5. Low Suggestion #3: Generic `cmd_propose` parses suffix units (`_meV` vs `_eV`) and never collapses them onto one unitless Y-axis
    k_vec10 = np.linspace(0.0, 2.0, 20)
    p_mix_suf = tmp_path / "mix_suffix_bands.csv"
    pd.DataFrame(
        {
            "k_dist": k_vec10,
            "B1_meV": -100.0 + 10.0 * k_vec10,
            "B2_meV": -50.0 + 10.0 * k_vec10,
            "B3_eV": 0.5 + 0.1 * k_vec10,
            "B4_eV": 1.0 + 0.1 * k_vec10,
        }
    ).to_csv(p_mix_suf, index=False)
    ns_ms = type("Args", (), {"target": str(p_mix_suf), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
    rec_ms = rp.cmd_propose(ns_ms)["chart_recommendation"]
    assert rec_ms["mode"] != "band_structure"
    st_ms = rec_ms["starter_config"]
    panels_ms = st_ms.get("panels") or []
    units_found = {
        ax.get("unit")
        for pn in panels_ms
        for ax in (pn.get("y1_axis") or {}, pn.get("y2_axis") or {})
        if ax.get("unit")
    }
    assert {"meV", "eV"}.issubset(units_found)


def test_round10_live_origin_band_reopen_grouped_breaks_and_custom_ticks(tmp_path: Path):
    """Low Suggestion #2: Real OriginPro save -> close -> reopen readback of grouped curves, break_before_rows, and custom tick dataset bindings."""
    import json as _json
    import math
    import os
    import subprocess

    if os.name != "nt" or os.environ.get("ORIGINSCI_SKIP_LIVE_ORIGIN") == "1" or os.environ.get("SCIO_SKIP_LIVE") == "1":
        pytest.skip("Live OriginPro COM test requires Windows with OriginPro enabled")
    pytest.importorskip("originpro")
    import origin_builder as ob
    import origin_compat as oc

    out_dir = tmp_path / "live_r10_reopen"
    out_dir.mkdir(parents=True, exist_ok=True)
    k_pts = [0.0, 0.14, 0.28, 0.42, 0.42, 0.68, 0.95, 1.13, 1.32, 1.50]
    cfg_live = {
        "mode": "band_structure",
        "title": "Live_R10_Band_Reopen",
        "output_dir": str(out_dir),
        "energy_reference": "fermi_relative",
        "k": k_pts,
        "band_groups": [
            {
                "name": "Spin-up",
                "color": "#2563EB",
                "line_style": "solid",
                "line_width_pt": 1.6,
                "bands": [
                    [-1.8 + 0.3 * x for x in k_pts],
                    [-0.8 + 0.2 * x for x in k_pts],
                    [0.9 + 0.25 * x for x in k_pts],
                ],
            },
            {
                "name": "Spin-dn",
                "color": "#DC2626",
                "line_style": "dashed",
                "line_width_pt": 1.6,
                "bands": [
                    [-1.6 + 0.28 * x for x in k_pts],
                    [-0.6 + 0.18 * x for x in k_pts],
                    [1.1 + 0.22 * x for x in k_pts],
                ],
            },
        ],
        "k_path": {
            "tick_positions": [0.0, 0.42, 0.95, 1.50],
            "tick_labels": ["Γ", "X|U", "K", "Γ"],
            "break_before_rows": [4],
        },
        "y_limits": [-2.5, 2.5],
        "export": {"formats": ["png"], "dpi": 150},
    }
    cfg_p = out_dir / "task.json"
    cfg_p.write_text(_json.dumps(cfg_live, ensure_ascii=False, indent=2), encoding="utf-8")

    # 1. Run real native CLI end-to-end (fresh subprocess guarantees OriginPro closes completely after save)
    pids_before = oc.list_origin_process_pids()
    proc = subprocess.run(
        [sys.executable, "-B", str(Path(rp.__file__)), "run", str(cfg_p)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert proc.returncode == 0, f"CLI failed: stdout={proc.stdout}\nstderr={proc.stderr}"
    raw_out = proc.stdout.strip()
    res = _json.loads(raw_out[raw_out.index("{") :])
    assert res["status"] == "success", res
    assert res["execution_mode"] == "origin_native", res
    opju_path = Path(res["opju"])
    assert opju_path.is_file()

    # 2. Reopen the saved .opju cold in a brand-new OriginPro session and read back persisted curves, break rows & tick bindings
    with ob.origin_session() as op:
        ob.open_working_project(op, opju_path)
        gpages = list(op.pages("g"))
        assert len(gpages) >= 1, "No graph page found after reopening saved .opju"
        gp = gpages[0]
        ob.activate_layer(op, gp, 1)
        gl = gp[0]

        # 2a. ALL 6 grouped fast-path curves (+ 1 Fermi-level guide line = 7 plots) survived save+reopen with exact Spin-up vs Spin-dn colors & dash codes
        plots = gl.plot_list()
        assert len(plots) == 7, f"Expected 6 band curves + 1 Fermi guide = 7 plots after reopen, got {len(plots)}"
        exp_up_rgb = ot.hex_to_origin_rgb_int("#2563EB")
        exp_dn_rgb = ot.hex_to_origin_rgb_int("#DC2626")
        for idx_1based, exp_rgb, exp_dash in (
            (1, exp_up_rgb, 0),
            (2, exp_up_rgb, 0),
            (3, exp_up_rgb, 0),
            (4, exp_dn_rgb, 1),
            (5, exp_dn_rgb, 1),
            (6, exp_dn_rgb, 1),
        ):
            op.lt_exec(f"range __rr = !{idx_1based}; get __rr -c __r10_c; get __rr -d __r10_d;")
            got_c = int(round(oc.lt_float_safe(op, "__r10_c")))
            got_d = int(round(oc.lt_float_safe(op, "__r10_d")))
            assert got_c == exp_rgb, f"Plot {idx_1based} color mismatch after reopen: {got_c} != {exp_rgb}"
            assert got_d == exp_dash, f"Plot {idx_1based} dash mismatch after reopen: {got_d} != {exp_dash}"

        # 2b. Discontinuous break_before_rows=[4] persisted as a real missing/NaN separator row across ALL 7 columns (X + 6 bands)
        band_wks = None
        for wb_p in op.pages("w"):
            for sh in wb_p:
                if sh.cols >= 7 and sh.rows == len(k_pts) + 1:
                    band_wks = sh
                    break
            if band_wks is not None:
                break
        assert band_wks is not None, "Reopened band worksheet with inserted break row (len=11) not found"
        for col_idx_chk in range(7):
            col_re = band_wks.to_list(col_idx_chk)
            assert len(col_re) == len(k_pts) + 1
            brk_v = col_re[4]
            assert brk_v in (None, "", "--") or (isinstance(brk_v, float) and math.isnan(brk_v)), (
                f"Expected NaN/missing value at break row 4 col {col_idx_chk}, got {brk_v!r}"
            )

        # 2c. Custom quantitative tick dataset bindings survived save+reopen (both label.type=2 dataset AND Scale.MajorTicksFromDataset!)
        lbl_type = int(round(oc.lt_float_safe(op, "layer.x.label.type")))
        op.lt_exec("string __r10_ds$ = layer.x.label.dataset$;")
        lbl_ds = oc.get_lt_str_safe(op, "__r10_ds$").strip()
        assert lbl_type == 2, f"Expected layer.x.label.type==2 (dataset) after reopen, got {lbl_type}"
        assert lbl_ds and __import__("re").search(r"!B(?:$|\"|\()", lbl_ds), (
            f"Expected '!B' label dataset binding in layer.x.label.dataset$, got {lbl_ds!r}"
        )
        tk_tree = oc.get_axis_ticks_dataset(op, gp.name, 0, axis="x")
        assert tk_tree is not None, "Failed to read Axes.X.Scale format tree after reopen"
        assert tk_tree["increment_by"] == 2, f"Expected Scale.IncrementBy==2 after reopen, got {tk_tree}"
        pos_ds = str(tk_tree["dataset_range"]).strip()
        assert pos_ds and __import__("re").search(r"!A(?:$|\"|\()", pos_ds), (
            f"Expected '!A' Scale.MajorTicksFromDataset after reopen, got {tk_tree}"
        )
        assert pos_ds.split("!")[0] == lbl_ds.split("!")[0], f"Position ({pos_ds!r}) and label ({lbl_ds!r}) tick datasets differ"

        # Read back actual persisted tick positions & tick labels from the bound tick worksheet
        m_ds = __import__("re").match(r"^\[([^\]]+)\]([^!]+)!", lbl_ds)
        assert m_ds is not None, f"Unexpected tick dataset range format: {lbl_ds!r}"
        tk_wb = op.find_book("w", m_ds.group(1))
        assert tk_wb is not None, f"Bound tick workbook {m_ds.group(1)!r} missing after reopen"
        tk_sh = tk_wb[m_ds.group(2)]
        re_pos = [float(v) for v in tk_sh.to_list(0)]
        re_lbl = [str(v) for v in tk_sh.to_list(1)]
        assert np.allclose(re_pos, [0.0, 0.42, 0.95, 1.50]), f"Tick positions mismatch after reopen: {re_pos}"
        assert re_lbl == ["\\g(G)", "X|U", "K", "\\g(G)"], f"Tick labels mismatch after reopen: {re_lbl}"

        op.new()
    assert oc.list_origin_process_pids() == pids_before


def test_round11_invariants_bracket_qualifiers_unicode_minus_errbar_units_and_x_label_unit(tmp_path: Path):
    import layout_solver as ls_mod

    # 1. Blocker #3 [high] + Low #3: Bracketed unit followed by qualifier `VB (meV) (mean)` / `CB (meV) (mean)` -> bandgap_ev = 0.76 eV!
    fig_qual_gap = cg.compile_config_to_figure_spec(
        {
            "mode": "band_structure",
            "k": [0.0, 0.5, 1.0],
            "bands": {
                "VB (meV) (mean)": [-20.0, -10.0, -30.0],
                "CB (meV) (mean)": [800.0, 750.0, 820.0],
            },
            "gap": {"mode": "explicit", "vbm": {"band": 0, "row": 1}, "cbm": {"band": 1, "row": 1}},
        }
    )
    assert fig_qual_gap.panels[0].y1_axis.unit == "meV"
    assert abs(fig_qual_gap.summary_metrics["bandgap"] - 760.0) < 1e-12
    assert abs(fig_qual_gap.summary_metrics["bandgap_ev"] - 0.76) < 1e-12

    # DOS `Energy (meV) (mean)` MUST be selected as energy col with unit='meV' and conflict against eV bands
    p_b11 = tmp_path / "b11_ev.csv"
    p_d11_qual = tmp_path / "d11_qual.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB (eV)": [-1.0, -0.5, -1.0], "CB (eV)": [1.0, 0.8, 1.0]}).to_csv(p_b11, index=False)
    pd.DataFrame({"Total": [5.0, 6.0, 7.0], "Energy (meV) (mean)": [-1000.0, 0.0, 1000.0]}).to_csv(p_d11_qual, index=False)
    pre_dq, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r11_dq"),
            "input_file": str(p_b11),
            "dos": {"input_file": str(p_d11_qual)},
        },
        [],
    )
    assert pre_dq["dos"]["energy_unit"] == "meV"
    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        cg.compile_config_to_figure_spec(pre_dq)

    # Low #3: `Energy_meV (rep1)` vs `Energy_meV (rep2)` preserve distinct replicate qualifiers in parsed labels!
    lbl_r1, u_r1, _ = cg.parse_header_label_unit("Energy_meV (rep1)", allow_physical_suffix=True)
    lbl_r2, u_r2, _ = cg.parse_header_label_unit("Energy_meV (rep2)", allow_physical_suffix=True)
    assert (lbl_r1, u_r1) == ("Energy (rep1)", "meV")
    assert (lbl_r2, u_r2) == ("Energy (rep2)", "meV")

    # 2. Blocker #4 [high]: Unicode minus U+2212 DOS header `E−E_F (eV)` MUST NOT be double-shifted when main band uses absolute + fermi_energy=5!
    p_b11_abs = tmp_path / "b11_abs.csv"
    p_d11_umin = tmp_path / "d11_umin.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB (eV)": [4.0, 4.5, 4.0], "CB (eV)": [6.0, 5.8, 6.0]}).to_csv(p_b11_abs, index=False)
    pd.DataFrame({"E\u2212E_F (eV)": [-1.0, 0.0, 1.0], "Total": [2.0, 0.5, 3.0]}).to_csv(p_d11_umin, index=False)
    pre_um, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_r11_um"),
            "input_file": str(p_b11_abs),
            "energy_reference": "absolute",
            "fermi_energy": 5.0,
            "dos": {"input_file": str(p_d11_umin)},
        },
        [],
    )
    assert pre_um["dos"]["energy_reference"] == "fermi_relative"
    fig_um = cg.compile_config_to_figure_spec(pre_um)
    assert np.allclose(fig_um.panels[1].layers[0].series[0].y, [-1.0, 0.0, 1.0])

    # 3. Blocker #5 [high]: Generic propose MUST NOT pair `Energy_meV` with unit-mismatched `SD (eV)`, and explicit preload rejects ERR_UNIT_MISMATCH!
    p_err_mis = tmp_path / "err_unit_mismatch.csv"
    pd.DataFrame(
        {"Time (s)": [0.0, 1.0, 2.0], "Energy_meV": [100.0, 200.0, 300.0], "SD (eV)": [0.01, 0.02, 0.03]}
    ).to_csv(p_err_mis, index=False)
    ns_em = type("Args", (), {"target": str(p_err_mis), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
    rec_em = rp.cmd_propose(ns_em)["chart_recommendation"]
    st_em = rec_em["starter_config"]
    all_ser_em = [
        s
        for pn in (st_em.get("panels") or [])
        for ly in (pn.get("layers") or [])
        for s in (ly.get("series") or [])
    ]
    assert not any(s.get("y_err_col") == "SD (eV)" for s in all_ser_em)
    # Unit-before-SD (`Energy_eV_SD` vs `Energy_meV` or unitless `Energy`) MUST NOT pair, while `Energy_meV_SD` + `Energy_meV` MUST pair!
    assert rp._error_col_unit_compatible("Energy_eV_SD", "Energy_meV") is False
    assert rp._error_col_unit_compatible("Energy_eV_SD", "Energy") is False
    assert rp._error_col_unit_compatible("Energy_meV_SD (eV)", "Energy_meV") is False
    assert rp._error_col_unit_compatible("Energy_meV_SD", "Energy_meV") is True
    assert rp._detect_error_column_stem("Energy_meV_SD") == (True, "Energy", "SD")
    with pytest.raises(ValueError, match="ERR_UNIT_MISMATCH"):
        rp._preload_grammar_config_data(
            {
                "mode": "chart_grammar",
                "output_dir": str(tmp_path / "o_r11_em"),
                "panels": [
                    {
                        "panel_id": "p1",
                        "layers": [
                            {
                                "mark": "line_scatter",
                                "input_file": str(p_err_mis),
                                "x_col": "Time (s)",
                                "series": [{"name": "E", "y_col": "Energy_meV", "y_err_col": "SD (eV)"}],
                            }
                        ],
                    }
                ],
            },
            [],
        )

    # 4. Blocker #6 [high]: k-axis embedded unit in `x_label` checked for conflict against `k (1/nm)`, and omitted `x_label` with k_unit renders `k (1/nm)`!
    p_k11 = tmp_path / "b11_knm.csv"
    pd.DataFrame({"k (1/nm)": [0.0, 0.5, 1.0], "VB (eV)": [-1.0, -0.5, -1.0]}).to_csv(p_k11, index=False)
    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_r11_kconf"),
                "input_file": str(p_k11),
                "x_label": "k (1/Angstrom)",
            },
            [],
        )
    with pytest.raises(ValueError, match="ERR_SHARED_AXIS_CONFLICT"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "k": [0.0, 0.5, 1.0],
                "k_unit": "1/nm",
                "x_label": "k (1/Angstrom)",
                "bands": [[-1.0, -0.5, -1.0]],
            }
        )
    pre_knm, _, _, _ = rp._preload_grammar_config_data(
        {"mode": "band_structure", "output_dir": str(tmp_path / "o_r11_knm"), "input_file": str(p_k11)},
        [],
    )
    fig_knm = cg.compile_config_to_figure_spec(pre_knm)
    assert fig_knm.panels[0].x_axis.label == "k"
    assert fig_knm.panels[0].x_axis.unit == "1/nm"
    assert ls_mod.compose_axis_title_unit(fig_knm.panels[0].x_axis.label, fig_knm.panels[0].x_axis.unit) == "k (1/nm)"


def test_round12_errbar_cross_quantity_bar_units_wavenumber_unicode_dos_energy_ef_panel_mode_and_cat_breaks(
    tmp_path: Path, monkeypatch
):
    """Regression suite for Round-12 blockers #3, #4, #5, #6, and #7."""
    import math
    import pandas as pd
    import chart_grammar as cg
    import origin_renderer as ornd
    import run_pipeline as rp

    # 1. Blocker #3 Path A [high]: `Energy_SD_eV` MUST NOT fall through to `EnergyLoss_eV` when exact `Energy_meV` fails unit check!
    p_cross = tmp_path / "cross_qty_err.csv"
    pd.DataFrame(
        {
            "Time (s)": [0.0, 1.0, 2.0],
            "Energy_meV": [100.0, 200.0, 300.0],
            "EnergyLoss_eV": [1.0, 2.0, 3.0],
            "Energy_SD_eV": [0.05, 0.05, 0.05],
        }
    ).to_csv(p_cross, index=False)
    ns_cross = type("Args", (), {"target": str(p_cross), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
    st_cross = rp.cmd_propose(ns_cross)["chart_recommendation"]["starter_config"]
    all_ser_c = [
        s
        for pn in (st_cross.get("panels") or [])
        for ly in (pn.get("layers") or [])
        for s in (ly.get("series") or [])
    ]
    assert not any(s.get("y_err_col") == "Energy_SD_eV" for s in all_ser_c)

    # 2. Blocker #3 Path B [high]: `bar_grouped_gradient` fast path, slow aggregation path, AND direct loaded_tables ALL reject ERR_UNIT_MISMATCH!
    p_bar_fast = tmp_path / "bar_err_fast.csv"
    pd.DataFrame(
        {"Sample": ["A", "B", "C"], "Energy_meV": [100.0, 200.0, 300.0], "SD (eV)": [0.01, 0.02, 0.03]}
    ).to_csv(p_bar_fast, index=False)
    with pytest.raises(ValueError, match="ERR_UNIT_MISMATCH"):
        rp._preload_grammar_config_data(
            {
                "mode": "bar_grouped_gradient",
                "output_dir": str(tmp_path / "o_bf"),
                "input_file": str(p_bar_fast),
                "x_col": "Sample",
                "series": [{"name": "E", "y_col": "Energy_meV", "y_err_col": "SD (eV)"}],
            },
            [],
        )
    p_bar_agg = tmp_path / "bar_err_agg.csv"
    pd.DataFrame(
        {"Sample": ["A", "A", "B", "B"], "Energy_meV": [100.0, 110.0, 200.0, 210.0], "SD (eV)": [0.01, 0.01, 0.02, 0.02]}
    ).to_csv(p_bar_agg, index=False)
    with pytest.raises(ValueError, match="ERR_UNIT_MISMATCH"):
        rp._preload_grammar_config_data(
            {
                "mode": "bar_grouped_gradient",
                "output_dir": str(tmp_path / "o_ba"),
                "input_file": str(p_bar_agg),
                "x_col": "Sample",
                "series": [{"name": "E", "y_col": "Energy_meV", "y_err_col": "SD (eV)"}],
            },
            [],
        )
    df_direct = pd.read_csv(p_bar_fast)
    with pytest.raises(ValueError, match="ERR_UNIT_MISMATCH"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "bar_grouped_gradient",
                "categories": ["A", "B", "C"],
                "table_key": "t1",
                "series": [{"name": "E", "y_col": "Energy_meV", "y_err_col": "SD (eV)"}],
            },
            loaded_tables={"t1": df_direct},
        )

    # 3. Blocker #4 [high]: `VB (cm−1)` (Unicode minus U+2212) uses canonicalized unit -> Wavenumber / as_provided, NO Fermi line, rejects absolute!
    p_wn = tmp_path / "band_cm_uminus.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB (cm\u22121)": [100.0, 250.0, 400.0]}).to_csv(p_wn, index=False)
    pre_wn, _, _, _ = rp._preload_grammar_config_data(
        {"mode": "band_structure", "output_dir": str(tmp_path / "o_wn"), "input_file": str(p_wn)},
        [],
    )
    fig_wn = cg.compile_config_to_figure_spec(pre_wn)
    assert fig_wn.panels[0].y1_axis.label == "Wavenumber"
    assert not any(g.orientation == "horizontal" and abs(float(g.value)) < 1e-9 for g in fig_wn.panels[0].guides)
    with pytest.raises(ValueError, match="non-energy dispersion"):
        pre_wn_abs = dict(pre_wn, energy_reference="absolute", fermi_energy=5.0)
        cg.compile_config_to_figure_spec(pre_wn_abs)

    # 4. Blocker #5 [high]: Explicit `dos.energy_col="Energy−E_F (eV)"` infers `fermi_relative` (never double-shifted!) and rejects explicit `absolute`!
    p_b12 = tmp_path / "b12_abs.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB (eV)": [4.0, 4.5, 4.0], "CB (eV)": [5.5, 6.0, 5.5]}).to_csv(p_b12, index=False)
    p_d12 = tmp_path / "d12_energy_ef.csv"
    pd.DataFrame({"Energy\u2212E_F (eV)": [-1.0, 0.0, 1.0], "Total": [0.5, 2.0, 0.8]}).to_csv(p_d12, index=False)
    pre_d12, _, _, _ = rp._preload_grammar_config_data(
        {
            "mode": "band_structure",
            "output_dir": str(tmp_path / "o_d12"),
            "input_file": str(p_b12),
            "energy_reference": "absolute",
            "fermi_energy": 5.0,
            "dos": {"input_file": str(p_d12), "energy_col": "Energy\u2212E_F (eV)"},
        },
        [],
    )
    assert pre_d12["dos"]["energy_reference"] == "fermi_relative"
    fig_d12 = cg.compile_config_to_figure_spec(pre_d12)
    assert np.allclose(fig_d12.panels[1].layers[0].series[0].y, [-1.0, 0.0, 1.0])
    with pytest.raises(ValueError, match="Fermi-relative"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_d12_bad"),
                "input_file": str(p_b12),
                "energy_reference": "absolute",
                "fermi_energy": 5.0,
                "dos": {"input_file": str(p_d12), "energy_col": "Energy\u2212E_F (eV)", "energy_reference": "absolute"},
            },
            [],
        )

    # 5. Blocker #6 [high]: `panel_mode="band_structure"` carrying `dos` MUST fail loudly instead of silently dropping DOS!
    with pytest.raises(ValueError, match="ERR_PANEL_MODE_MULTIPANEL"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "chart_grammar",
                "title": "EmbedBandDos",
                "panels": [
                    {
                        "panel_id": "p1",
                        "panel_mode": "band_structure",
                        "k": [0.0, 0.5, 1.0],
                        "bands": [[-1.0, -0.5, -1.0], [1.0, 0.5, 1.0]],
                        "dos": {"energy": [-1.0, 0.0, 1.0], "series": [{"name": "Total", "dos": [0.5, 2.0, 0.8]}]},
                    }
                ],
            }
        )

    # 6. Blocker #7 [medium]: Categorical `break_before_rows=[2]` inserts NaN breaks in Origin native renderer (both `categorical_linked_x=True` AND single-layer categorical string X)!
    class _FakeWksBrk:
        def __init__(self):
            self.name = ""
            self.cols = 0
            self.data: dict[int, list[Any]] = {}
            self.col_types: dict[int, str] = {}

        def from_list(self, idx: int, vals, lname: str = "", axis: str = "Y"):
            self.data[idx] = list(vals)
            self.col_types[idx] = axis

        def cols_axis(self, spec: str):
            pass

        def lt_exec(self, cmd: str):
            pass

    class _FakeBookBrk:
        def __init__(self):
            self.sheets: list[_FakeWksBrk] = [_FakeWksBrk()]

        def __getitem__(self, idx: int):
            return self.sheets[idx]

        def add_sheet(self, name: str = ""):
            w = _FakeWksBrk()
            w.name = name
            self.sheets.append(w)
            return w

    class _FakePlotBrk:
        def __init__(self):
            self.color = 0
            self.transparency = 0
            self.symbol_size = 5
            self.symbol_kind = 0
            self.symbol_interior = 0
            self.symbol_edge_color = 0
            self.symbol_fill_color = 0

        def set_fill_area(self, **kw):
            pass

        def set_int(self, *a, **kw):
            pass

        def set_str(self, *a, **kw):
            pass

    class _FakeGLBrk:
        def __init__(self):
            self.plots: list[_FakePlotBrk] = []

        def add_plot(self, wks, *a, **kw):
            p = _FakePlotBrk()
            self.plots.append(p)
            return p

        def plot_list(self):
            return self.plots

        def lt_exec(self, cmd: str):
            pass

    monkeypatch.setattr(ornd.ob, "activate_layer", lambda op, gp, ln: None)
    monkeypatch.setattr(ornd.ob, "get_tnr_face_dword", lambda op: 1)
    monkeypatch.setattr(ornd.ob, "_hex_to_origin_color", lambda op, h: 1)
    monkeypatch.setattr(ornd.oc, "get_session_capabilities", lambda: type("C", (), {"supports_missing_row_line_break": True})())

    # 6a. Dual-Y right-axis line (`categorical_linked_x=True`)
    fig_dy_brk = cg.compile_config_to_figure_spec(
        {
            "mode": "dual_y_combo",
            "title": "CatDualBrk",
            "categories": ["A", "B", "C", "D"],
            "left_y": {"mark": "bar_grouped_gradient", "series": [{"name": "Bar", "values": [1.0, 2.0, 3.0, 4.0]}]},
            "right_y": {"mark": "line_scatter", "series": [{"name": "LineR", "values": [10.0, 20.0, 30.0, 40.0], "break_before_rows": [2]}]},
        }
    )
    wb_dy = _FakeBookBrk()
    gl_dy = _FakeGLBrk()
    right_ly = next(ly for ly in fig_dy_brk.panels[0].layers if ly.y_axis == "y2")
    ornd._plot_layer_into_glayer(
        None, type("GP", (), {"name": "G1"})(), gl_dy, 2, right_ly, fig_dy_brk.panels[0], wb_dy, set(), tmp_path, categorical_linked_x=True
    )
    wks_dy = wb_dy.sheets[0]
    assert len(wks_dy.data[0]) == 5 and math.isnan(wks_dy.data[0][2]) and math.isnan(wks_dy.data[1][2])
    assert [wks_dy.data[0][0], wks_dy.data[0][1], wks_dy.data[0][3], wks_dy.data[0][4]] == [1.0, 2.0, 3.0, 4.0]
    assert [wks_dy.data[1][0], wks_dy.data[1][1], wks_dy.data[1][3], wks_dy.data[1][4]] == [10.0, 20.0, 30.0, 40.0]

    # 6b. Single-layer categorical string-X line (`categorical_linked_x=False`)
    fig_cat_s = cg.compile_config_to_figure_spec(
        {
            "mode": "chart_grammar",
            "title": "CatSingleBrk",
            "panels": [
                {
                    "panel_id": "p1",
                    "x_axis": {"axis_kind": "categorical", "categories": ["A", "B", "C", "D"]},
                    "layers": [
                        {"mark": "line_scatter", "series": [{"name": "LineC", "x": ["A", "B", "C", "D"], "y": [1.0, 2.0, 3.0, 4.0], "break_before_rows": [2]}]}
                    ],
                }
            ],
        }
    )
    wb_cs = _FakeBookBrk()
    gl_cs = _FakeGLBrk()
    ornd._plot_layer_into_glayer(
        None, type("GP", (), {"name": "G2"})(), gl_cs, 1, fig_cat_s.panels[0].layers[0], fig_cat_s.panels[0], wb_cs, set(), tmp_path, categorical_linked_x=False
    )
    wks_cs = wb_cs.sheets[0]
    assert len(wks_cs.data[0]) == 5 and math.isnan(wks_cs.data[0][2]) and math.isnan(wks_cs.data[1][2])
    # Blocker #7 [high]: MUST NOT mutate panel.x_axis in place (AxisSpec.validate() stays valid!); override lives in panel.meta!
    assert fig_cat_s.panels[0].x_axis.tick_positions is None
    fig_cat_s.panels[0].x_axis.validate()
    assert fig_cat_s.panels[0].meta["_renderer_cat_tick_override"] == {
        "positions": [1.0, 2.0, 3.0, 4.0],
        "labels": ["A", "B", "C", "D"],
    }


def test_round13_errbar_qualifier_neg_iloc_voltage_band_fermi_mhz_and_quant_string_breaks(tmp_path: Path, monkeypatch):
    """Focused regression tests for Round-13 blockers #4, #5, #6, and #7."""
    import math
    import pandas as pd
    import chart_grammar as cg
    import origin_renderer as ornd
    import run_pipeline as rp

    # 1. Blocker #4a [high]: `Energy_meV (mean)` + `EnergyLoss_eV` + `Energy_SD_eV` MUST NOT pair `Energy_SD_eV` to `EnergyLoss_eV`!
    p_qerr = tmp_path / "qual_err_cross.csv"
    pd.DataFrame(
        {
            "Time (s)": [0.0, 1.0, 2.0],
            "Energy_meV (mean)": [100.0, 200.0, 300.0],
            "EnergyLoss_eV": [1.0, 2.0, 3.0],
            "Energy_SD_eV": [0.05, 0.05, 0.05],
        }
    ).to_csv(p_qerr, index=False)
    ns_q = type("Args", (), {"target": str(p_qerr), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
    st_q = rp.cmd_propose(ns_q)["chart_recommendation"]["starter_config"]
    ser_q = [s for pn in (st_q.get("panels") or []) for ly in (pn.get("layers") or []) for s in (ly.get("series") or [])]
    assert not any(s.get("y_err_col") == "Energy_SD_eV" for s in ser_q)

    # 2. Blocker #4b [high]: Direct DataFrame negative iloc index `y_err_col=-1` MUST NOT bypass ERR_UNIT_MISMATCH!
    df_neg = pd.DataFrame({"Sample": ["A", "B", "C"], "Energy_meV": [100.0, 200.0, 300.0], "SD (eV)": [0.01, 0.02, 0.03]})
    with pytest.raises(ValueError, match="ERR_UNIT_MISMATCH"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "bar_grouped_gradient",
                "categories": ["A", "B", "C"],
                "table_key": "tneg",
                "series": [{"name": "E", "y_col": 1, "y_err_col": -1}],
            },
            loaded_tables={"tneg": df_neg},
        )
    with pytest.raises(ValueError, match="ERR_UNIT_MISMATCH"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "chart_grammar",
                "panels": [
                    {
                        "panel_id": "p1",
                        "layers": [
                            {
                                "mark": "line_scatter",
                                "table_key": "tneg",
                                "x_col": 0,
                                "series": [{"name": "E", "y_col": 1, "y_err_col": -1}],
                            }
                        ],
                    }
                ],
            },
            loaded_tables={"tneg": df_neg},
        )

    # 3. Blocker #4c [high]: Electrical/SI suffixes (`Voltage_mV` vs `Voltage_V_SD`) MUST NOT pair, while `Sample_A` stays unitless!
    assert cg.error_col_unit_compatible("Voltage_V_SD", "Voltage_mV") is False
    assert cg.error_col_unit_compatible("Voltage_mV_SD", "Voltage_mV") is True
    assert cg.error_col_unit_compatible("Current_A_SD", "Current_mA") is False
    assert cg.parse_header_label_unit("Sample_A", allow_physical_suffix=True) == ("Sample_A", None, "")
    assert cg.parse_header_label_unit("Error_bar", allow_physical_suffix=True) == ("Error_bar", None, "")
    p_volt = tmp_path / "voltage_err.csv"
    pd.DataFrame(
        {"Time (s)": [0.0, 1.0, 2.0], "Voltage_mV": [100.0, 200.0, 300.0], "Voltage_V_SD": [0.01, 0.02, 0.03]}
    ).to_csv(p_volt, index=False)
    ns_v = type("Args", (), {"target": str(p_volt), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
    st_v = rp.cmd_propose(ns_v)["chart_recommendation"]["starter_config"]
    ser_v = [s for pn in (st_v.get("panels") or []) for ly in (pn.get("layers") or []) for s in (ly.get("series") or [])]
    assert not any(s.get("y_err_col") == "Voltage_V_SD" for s in ser_v)

    # 4. Blocker #5 [high]: Primary band table with `Energy−E_F (eV)` + `energy_reference="absolute", fermi_energy=5.0` MUST fail loudly (never double-shift)!
    p_bf = tmp_path / "band_fermi_rel.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "Energy\u2212E_F (eV)": [-1.0, 0.0, 1.0]}).to_csv(p_bf, index=False)
    with pytest.raises(ValueError, match="Ambiguous band energy reference"):
        rp._preload_grammar_config_data(
            {
                "mode": "band_structure",
                "output_dir": str(tmp_path / "o_bf13"),
                "input_file": str(p_bf),
                "energy_reference": "absolute",
                "fermi_energy": 5.0,
            },
            [],
        )
    with pytest.raises(ValueError, match="Ambiguous band energy reference"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "k": [0.0, 0.5, 1.0],
                "energy_reference": "absolute",
                "fermi_energy": 5.0,
                "bands": {"Energy\u2212E_F (eV)": [-1.0, 0.0, 1.0]},
            }
        )
    # Round-14 Helium Blocker #1: list[dict] forms for `bands` AND `band_groups[*].bands` MUST also reject Fermi-relative + absolute!
    with pytest.raises(ValueError, match="Ambiguous band energy reference"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "k": [0.0, 0.5, 1.0],
                "energy_reference": "absolute",
                "fermi_energy": 5.0,
                "bands": [{"name": "Energy\u2212E_F (eV)", "y": [-1.0, 0.0, 1.0]}],
            }
        )
    with pytest.raises(ValueError, match="Ambiguous band energy reference"):
        cg.compile_config_to_figure_spec(
            {
                "mode": "band_structure",
                "k": [0.0, 0.5, 1.0],
                "energy_reference": "absolute",
                "fermi_energy": 5.0,
                "band_groups": [{"name": "SpinUp", "bands": [{"name": "E - E_F (eV)", "y": [-1.0, 0.0, 1.0]}]}],
            }
        )
    # Round-14 Helium Low #2: `_extract_column_from_table` explicitly rejects `bool` as integer index
    with pytest.raises(KeyError):
        cg._extract_column_from_table(df_neg, True)

    # 5. Blocker #6 [high]: `VB_mHz` suffix resolves identically to `VB (mHz)` -> Frequency (mHz), as_provided, NO Fermi line!
    p_mhz = tmp_path / "band_mhz.csv"
    pd.DataFrame({"k": [0.0, 0.5, 1.0], "VB_mHz": [10.0, 20.0, 30.0]}).to_csv(p_mhz, index=False)
    pre_mhz, _, _, _ = rp._preload_grammar_config_data(
        {"mode": "band_structure", "output_dir": str(tmp_path / "o_mhz"), "input_file": str(p_mhz)},
        [],
    )
    fig_mhz = cg.compile_config_to_figure_spec(pre_mhz)
    assert fig_mhz.panels[0].y1_axis.label == "Frequency"
    assert fig_mhz.panels[0].y1_axis.unit == "mHz"
    assert not any(g.orientation == "horizontal" and abs(float(g.value)) < 1e-9 for g in fig_mhz.panels[0].guides)

    # 6. Blocker #7 [high]: Quantitative numeric-string X `["0.1","1","10","100"]` + `break_before_rows=[2]` preserves real X coordinates `[0.1, 1.0, NaN, 10.0, 100.0]`!
    class _FWks13:
        def __init__(self):
            self.name = ""
            self.cols = 0
            self.data: dict[int, list[Any]] = {}

        def from_list(self, idx: int, vals, lname: str = "", axis: str = "Y"):
            self.data[idx] = list(vals)

        def cols_axis(self, spec: str):
            pass

        def lt_exec(self, cmd: str):
            pass

    class _FBk13:
        def __init__(self):
            self.sheets = [_FWks13()]

        def __getitem__(self, idx: int):
            return self.sheets[idx]

        def add_sheet(self, name: str = ""):
            w = _FWks13()
            self.sheets.append(w)
            return w

    class _FPl13:
        color = 0
        transparency = 0
        symbol_size = 5
        symbol_kind = 0
        symbol_interior = 0
        symbol_edge_color = 0
        symbol_fill_color = 0

        def set_fill_area(self, **kw):
            pass

        def set_int(self, *a, **kw):
            pass

        def set_str(self, *a, **kw):
            pass

    class _FGL13:
        def __init__(self):
            self.plots: list[_FPl13] = []

        def add_plot(self, wks, *a, **kw):
            p = _FPl13()
            self.plots.append(p)
            return p

        def plot_list(self):
            return self.plots

        def lt_exec(self, cmd: str):
            pass

    monkeypatch.setattr(ornd.ob, "activate_layer", lambda op, gp, ln: None)
    monkeypatch.setattr(ornd.ob, "get_tnr_face_dword", lambda op: 1)
    monkeypatch.setattr(ornd.ob, "_hex_to_origin_color", lambda op, h: 1)
    monkeypatch.setattr(ornd.oc, "get_session_capabilities", lambda: type("C", (), {"supports_missing_row_line_break": True})())

    fig_qstr = cg.compile_config_to_figure_spec(
        {
            "mode": "chart_grammar",
            "title": "QuantStrBrk",
            "panels": [
                {
                    "panel_id": "p1",
                    "x_axis": {"axis_kind": "quantitative"},
                    "layers": [
                        {
                            "mark": "line_scatter",
                            "series": [{"name": "Q", "x": ["0.1", "1", "10", "100"], "y": [1.0, 2.0, 3.0, 4.0], "break_before_rows": [2]}],
                        }
                    ],
                }
            ],
        }
    )
    wb_q = _FBk13()
    ornd._plot_layer_into_glayer(
        None, type("GP", (), {"name": "GQ"})(), _FGL13(), 1, fig_qstr.panels[0].layers[0], fig_qstr.panels[0], wb_q, set(), tmp_path, categorical_linked_x=False
    )
    x_written = wb_q.sheets[0].data[0]
    assert len(x_written) == 5 and math.isnan(x_written[2])
    assert [x_written[0], x_written[1], x_written[3], x_written[4]] == [0.1, 1.0, 10.0, 100.0]
    assert "_renderer_cat_tick_override" not in fig_qstr.panels[0].meta
    fig_qstr.panels[0].x_axis.validate()


def test_round13_live_origin_reopen_categorical_and_quant_string_breaks(tmp_path: Path):
    """Low #2: Live OriginPro cold save->exit->reopen readback verifying BOTH quantitative numeric-string X breaks
    (`[0.1, 1.0, NaN, 10.0, 100.0]`) AND categorical string-X breaks (`[1, 2, NaN, 3, 4]` + custom category tick dataset)."""
    import json as _json
    import math
    import os
    import subprocess
    import time

    if os.name != "nt" or os.environ.get("ORIGINSCI_SKIP_LIVE_ORIGIN") == "1" or os.environ.get("SCIO_SKIP_LIVE") == "1":
        pytest.skip("Live OriginPro COM test requires Windows with OriginPro enabled")
    pytest.importorskip("originpro")
    import origin_builder as ob
    import origin_compat as oc

    def _parse_tail_json(txt: str) -> dict[str, Any]:
        dec = _json.JSONDecoder()
        for idx in range(len(txt)):
            if txt[idx] == "{":
                try:
                    obj, _ = dec.raw_decode(txt[idx:])
                    if isinstance(obj, dict) and "execution_mode" in obj:
                        return obj
                except ValueError:
                    continue
        raise AssertionError(f"No top-level JSON payload found in stdout:\n{txt}")

    rendered_cases: list[tuple[str, Path, list[float], list[str] | None]] = []
    for tag, cfg_body, exp_x, exp_cat_lbls in (
        (
            "quant_str_x_brk",
            {
                "mode": "chart_grammar",
                "title": "LiveQStrBrk",
                "output_dir": str(tmp_path / "out_qstr"),
                "panels": [
                    {
                        "panel_id": "p1",
                        "x_axis": {"axis_kind": "quantitative"},
                        "layers": [
                            {
                                "mark": "line_scatter",
                                "series": [{"name": "Q", "x": ["0.1", "1", "10", "100"], "y": [1.0, 2.0, 3.0, 4.0], "break_before_rows": [2]}],
                            }
                        ],
                    }
                ],
            },
            [0.1, 1.0, float("nan"), 10.0, 100.0],
            None,
        ),
        (
            "cat_str_x_brk",
            {
                "mode": "chart_grammar",
                "title": "LiveCatBrk",
                "output_dir": str(tmp_path / "out_cat"),
                "panels": [
                    {
                        "panel_id": "p1",
                        "x_axis": {"axis_kind": "categorical", "categories": ["A", "B", "C", "D"]},
                        "layers": [
                            {
                                "mark": "line_scatter",
                                "series": [{"name": "C", "x": ["A", "B", "C", "D"], "y": [1.0, 2.0, 3.0, 4.0], "break_before_rows": [2]}],
                            }
                        ],
                    }
                ],
            },
            [1.0, 2.0, float("nan"), 3.0, 4.0],
            ["A", "B", "C", "D"],
        ),
    ):
        cfg_p = tmp_path / f"{tag}.json"
        cfg_p.write_text(_json.dumps(cfg_body, indent=2), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "run_pipeline.py"), "run", str(cfg_p), "--auto-heal", "0"],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        assert proc.returncode == 0, f"{tag} failed: {proc.stdout}\n{proc.stderr}"
        payload = _parse_tail_json(proc.stdout)
        assert payload.get("execution_mode") == "origin_native", payload
        opju_p = Path(payload["opju"])
        assert opju_p.is_file()
        rendered_cases.append((tag, opju_p, exp_x, exp_cat_lbls))
        time.sleep(1.0)

    # Reopen BOTH saved .opju files cold in a fresh OriginPro session and read back persisted X/Y breaks & custom category ticks!
    with ob.origin_session() as op:
        for tag, opju_p, exp_x, exp_cat_lbls in rendered_cases:
            ob.open_working_project(op, opju_p)
            data_wks = None
            tk_wks = None
            for wb_cur in op.pages("w"):
                for sh_cur in wb_cur:
                    if str(getattr(sh_cur, "name", "") or "").startswith("XTk"):
                        tk_wks = sh_cur
                    elif data_wks is None and sh_cur.cols >= 2 and sh_cur.rows == 5:
                        data_wks = sh_cur
            assert data_wks is not None, f"{tag}: data worksheet with 5 rows not found"
            col_x = data_wks.to_list(0)
            col_y = data_wks.to_list(1)
            assert len(col_x) == 5 and len(col_y) == 5
            assert col_x[2] in (None, "", "--") or (isinstance(col_x[2], float) and math.isnan(col_x[2]))
            assert col_y[2] in (None, "", "--") or (isinstance(col_y[2], float) and math.isnan(col_y[2]))
            for idx_c in (0, 1, 3, 4):
                assert abs(float(col_x[idx_c]) - exp_x[idx_c]) < 1e-6
            if exp_cat_lbls is not None:
                assert tk_wks is not None, "categorical break custom tick worksheet not found"
                assert [str(v) for v in tk_wks.to_list(1)] == exp_cat_lbls
                gp_list = list(op.pages("g"))
                assert gp_list
                gp_chk = gp_list[0]
                ob.activate_layer(op, gp_chk, 1)
                lbl_type = int(round(oc.lt_float_safe(op, "layer.x.label.type")))
                assert lbl_type == 2, f"Expected layer.x.label.type==2 for categorical breaks, got {lbl_type}"
                tk_read = oc.get_axis_ticks_dataset(op, gp_chk.name, 0, axis="x")
                assert tk_read is not None and tk_read.get("increment_by") == 2, tk_read


