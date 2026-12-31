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
