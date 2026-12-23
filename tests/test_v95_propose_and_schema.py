"""v9.5.0 Track C tests: smart `propose`, tolerant schema aliases, self-correcting `validate`,
defensive cross-track hooks, failed QA preview preservation, Golden-Path SKILL.md & MCP sync."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = REPO_ROOT / "skills" / "origin-sci-pipeline"
SCRIPTS = SKILL_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import chart_grammar as cg
import run_pipeline as rp
import validator as va


def _cli(*args, expect_ok: bool = True):
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / "run_pipeline.py"), *map(str, args)],
        capture_output=True,
        env=env,
        timeout=120,
        check=False,
    )
    if expect_ok:
        assert proc.returncode == 0, (proc.stdout.decode("utf-8", "replace")[:800], proc.stderr.decode("utf-8", "replace")[:800])
    out_txt = proc.stdout.decode("utf-8", "replace").strip()
    return proc.returncode, (json.loads(out_txt) if out_txt.startswith("{") else {"raw": out_txt})


# ---------------------------------------------------------------------------
# 1. Real messy CSV cases: cycling_data.csv (150 rows + *_SD) & catalyst_activity.csv
# ---------------------------------------------------------------------------


def test_propose_cycling_csv_pairs_sd_and_avoids_caterpillar(tmp_path):
    cycles = np.arange(1, 151)
    df = pd.DataFrame(
        {
            "Cycle": cycles,
            "Pristine (mAh/g)": 160.0 - 0.35 * cycles,
            "Pristine_SD": np.full(150, 3.2),
            "Coated (mAh/g)": 168.0 - 0.14 * cycles,
            "Coated_SD": np.full(150, 2.5),
            "Doped (mAh/g)": 174.0 - 0.08 * cycles,
            "Doped_SD": np.full(150, 2.1),
        }
    )
    csv_p = tmp_path / "cycling_data.csv"
    df.to_csv(csv_p, index=False)

    cfg_p = tmp_path / "task_config.json"
    rc, res = _cli("propose", csv_p, "-o", cfg_p)
    assert rc == 0 and res["status"] == "ok"
    assert cfg_p.is_file()
    raw_bytes = cfg_p.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf"), "propose -o must write UTF-8 without BOM"

    rec = res["chart_recommendation"]
    assert rec["style_preset"] == "style_electrochem"
    assert rec["journal_spec"] == "nature_single_89mm"
    assert len(rec["paired_error_columns"]) == 3
    assert rec["assumptions"] and any("y_err_col" in a for a in rec["assumptions"])
    assert any(alt["id"] == "sparse_markers" for alt in rec["alternatives"])

    starter = json.loads(raw_bytes.decode("utf-8"))
    assert starter["journal_spec"] == "nature_single_89mm"
    assert len(starter["panels"]) == 1
    p0 = starter["panels"][0]
    assert p0["y1_axis"]["label"] == "Specific Capacity"
    assert p0["y1_axis"]["unit"] == "mAh/g"
    assert len(p0["y1_axis"]["label"]) < 40

    ly0 = p0["layers"][0]
    assert ly0["marker_style"] == "none", "N=150 > 40 must default to pure line"
    assert len(ly0["series"]) == 3, "SD columns must pair as y_err_col, not extra curves"
    assert [s["name"] for s in ly0["series"]] == ["Pristine", "Coated", "Doped"]
    assert [s["y_err_col"] for s in ly0["series"]] == ["Pristine_SD", "Coated_SD", "Doped_SD"]

    # End-to-end validate -> run --skip-origin
    val_res = rp.cmd_validate_config(cfg_p)
    assert val_res["status"] == "valid", val_res
    assert val_res["warning_count"] == 0, val_res["warnings"]

    # Verify compiled FigureSpec actually populated 150-element y_err on all 3 series
    work_cfg, tables, _, _ = rp._preload_grammar_config_data({**starter, "_config_dir": str(tmp_path)}, [])
    fig = cg.compile_config_to_figure_spec(work_cfg, loaded_tables=tables)
    assert fig.panels[0].layers[0].origin_plot_type == 200
    for s in fig.panels[0].layers[0].series:
        assert s.marker_style == "none"
        assert s.y_err is not None and len(s.y_err) == 150

    run_res = rp.cmd_run_config(cfg_p, skip_origin=True, auto_heal=0)
    assert run_res["status"] == "success", run_res
    assert run_res["execution_mode"] == "offline_preview"
    assert run_res["opju"] is None


def test_propose_catalyst_csv_splits_incompatible_units_and_rotates_ticks(tmp_path):
    df = pd.DataFrame(
        {
            "Catalyst": [
                "Pt3Ni/C-Commercial-20wt%",
                "PtCo/N-Doped-Carbon-Nanotube",
                "PtCu/Mesoporous-Graphite",
                "PtFe/Core-Shell-Octahedra",
            ],
            "Mass Activity (A/mg_Pt)": [0.42, 1.15, 0.88, 1.48],
            "Mass Activity_SE": [0.03, 0.08, 0.05, 0.09],
            "Specific Activity (mA/cm^2)": [0.75, 2.30, 1.65, 2.95],
            "Specific Activity_SE": [0.06, 0.14, 0.11, 0.18],
        }
    )
    csv_p = tmp_path / "catalyst_activity.csv"
    df.to_csv(csv_p, index=False)

    cfg_p = tmp_path / "out_dir_cfg" / "catalyst_task.json"
    rc, res = _cli("propose", csv_p, "-o", cfg_p)
    assert rc == 0 and res["status"] == "ok"

    rec = res["chart_recommendation"]
    assert rec["journal_spec"] == "nature_double_183mm"
    assert rec["panel_count"] == 2
    assert rec["horizontal_bar"] is True
    assert len(rec["paired_error_columns"]) == 2
    assert any(alt["id"] == "dual_y_bar_line" for alt in rec["alternatives"])
    assert any(alt["id"] == "horizontal_or_wrapped_categories" for alt in rec["alternatives"])

    starter = json.loads(cfg_p.read_text(encoding="utf-8"))
    assert starter["layout"] == {"type": "grid", "nrows": 1, "ncols": 2}
    assert len(starter["panels"]) == 2
    assert starter["panels"][0]["y1_axis"]["unit"] == "A/mg_Pt"
    assert starter["panels"][1]["y1_axis"]["unit"] == "mA/cm^2"
    for p in starter["panels"]:
        assert p["x_axis"]["tick_policy"]["rotation"] in (35, 45)
        assert p["layers"][0]["series"][0]["y_err_col"].endswith("_SE")
        # Relative path from subfolder back to parent CSV
        assert p["layers"][0]["input_file"] == "../catalyst_activity.csv"

    val_res = rp.cmd_validate_config(cfg_p)
    assert val_res["status"] == "valid", val_res
    run_res = rp.cmd_run_config(cfg_p, skip_origin=True, auto_heal=0)
    assert run_res["status"] == "success", run_res

    # Also test the dual_y_bar_line alternative end-to-end!
    dual_alt = next(a["starter_config"] for a in rec["alternatives"] if a["id"] == "dual_y_bar_line")
    dual_alt["output_dir"] = "./out_dual"
    dual_p = cfg_p.parent / "catalyst_dual.json"
    dual_p.write_text(json.dumps(dual_alt, ensure_ascii=False, indent=2), encoding="utf-8")
    assert rp.cmd_validate_config(dual_p)["status"] == "valid"
    dual_run = rp.cmd_run_config(dual_p, skip_origin=True, auto_heal=0)
    assert dual_run["status"] == "success", dual_run


def test_propose_continuous_dual_y_for_two_incompatible_units(tmp_path):
    df = pd.DataFrame(
        {
            "Cycle": [1, 10, 20, 30, 40, 50],
            "Capacity (mAh/g)": [180.0, 175.0, 171.0, 168.0, 165.0, 163.0],
            "Coulombic Efficiency (%)": [92.5, 99.1, 99.4, 99.5, 99.6, 99.6],
        }
    )
    csv_p = tmp_path / "dual_continuous.csv"
    df.to_csv(csv_p, index=False)
    cfg_p = tmp_path / "dual_cfg.json"
    rc, res = _cli("propose", csv_p, "-o", cfg_p)
    assert rc == 0
    starter = json.loads(cfg_p.read_text(encoding="utf-8"))
    assert starter["journal_spec"] == "nature_single_89mm"
    assert len(starter["panels"]) == 1
    p0 = starter["panels"][0]
    assert p0["y1_axis"]["unit"] == "mAh/g"
    assert p0["y2_axis"]["unit"] == "%"
    assert [ly.get("y_axis", "y1") for ly in p0["layers"]] == ["y1", "y2"]
    assert any(a["id"] == "two_panel_split" for a in res["chart_recommendation"]["alternatives"])
    assert rp.cmd_validate_config(cfg_p)["status"] == "valid"
    assert rp.cmd_run_config(cfg_p, skip_origin=True, auto_heal=0)["status"] == "success"


@pytest.mark.parametrize(
    ("cols", "expected_preset"),
    [
        (["Potential (V)", "Capacity (mAh/g)"], "style_electrochem"),
        (["波数 (cm^-1)", "拉曼强度 (a.u.)"], "style_spectroscopy"),
        (["Strain (%)", "Stress (MPa)"], "style_mechanics"),
        (["Photon_Energy", "Quantum_Efficiency"], "style_photonics"),
        (["Transect", "Species_Biodiversity"], "style_ecology"),
        (["Dose (mg/kg)", "IC50_Inhibition (%)"], "style_pharmacology"),
        (["Depth (m)", "Lithology_Porosity (%)"], "style_geoscience"),
        (["Epoch", "Validation_Loss", "Perplexity"], "style_machine_learning"),
        (["Gene", "Expression_log2FC", "Survival_Hazard"], "style_biomedicine"),
        (["Threshold", "AUROC", "Precision", "Recall"], "style_ai_classification"),
        (["Day", "PM2.5", "Pollutant_Removal (%)"], "style_environment"),
        (["Temperature", "Catalyst_Conversion (%)", "Selectivity (%)"], "style_chemical_engineering"),
        (["Vgs (V)", "MOSFET_Mobility", "Subthreshold"], "style_semiconductor"),
    ],
)
def test_propose_matches_all_13_discipline_presets(tmp_path, cols, expected_preset):
    df = pd.DataFrame({c: [1.0, 2.0, 3.0] for c in cols})
    p = tmp_path / f"{expected_preset}_sample.csv"
    df.to_csv(p, index=False)
    out = rp._inspect_tabular_fallback(p, suggest=True)
    assert out["chart_recommendation"]["style_preset"] == expected_preset


def test_propose_chinese_error_pairing_orphan_safety_and_no_forced_log10(tmp_path):
    # Chinese error columns + positive multi-decade data (must NOT force log10)
    df = pd.DataFrame(
        {
            "时间 (s)": [1, 2, 3, 4],
            "比容量（mAh/g）": [1.0, 50.0, 500.0, 5000.0],
            "比容量_标准差": [0.1, 2.0, 15.0, 120.0],
        }
    )
    csv_p = tmp_path / "zh_err.csv"
    df.to_csv(csv_p, index=False)
    res = rp._inspect_tabular_fallback(csv_p, suggest=True)
    rec = res["chart_recommendation"]
    assert rec["log10"] is True
    p0 = rec["starter_config"]["panels"][0]
    assert p0["y1_axis"].get("scale", "linear") == "linear", "Never silently force log10"
    assert len(p0["layers"][0]["series"]) == 1
    assert p0["layers"][0]["series"][0]["y_err_col"] == "比容量_标准差"

    # Orphan error-named column must NOT be silently dropped
    df_err_only = pd.DataFrame({"Step": [1, 2, 3], "MAE_Error (eV)": [0.5, 0.3, 0.1]})
    p_err = tmp_path / "err_metric.csv"
    df_err_only.to_csv(p_err, index=False)
    res_err = rp._inspect_tabular_fallback(p_err, suggest=True)
    s_list = res_err["chart_recommendation"]["starter_config"]["panels"][0]["layers"][0]["series"]
    assert len(s_list) == 1 and s_list[0]["y_col"] == "MAE_Error (eV)"


# ---------------------------------------------------------------------------
# 2. Tolerant Schema Aliases, y_headroom_pct, marker_every & rotation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_mark", "expected_canon", "expected_marker"),
    [
        ("line", "line_scatter", "none"),
        ("bar", "bar_grouped_gradient", None),
        ("column", "bar_grouped_gradient", None),
        ("stacked_bar", "bar_stacked", None),
        ("box", "stat_box_jitter", None),
        ("boxplot", "stat_box_jitter", None),
        ("violin", "violin_box", None),
        ("heatmap", "matrix_heatmap", None),
        ("errorbar", "line_scatter", None),
        ("error_bar", "line_scatter", None),
        ("area", "line_band", None),
        ("band", "line_band", None),
    ],
)
def test_layer_mark_aliases_normalize_before_validation(raw_mark, expected_canon, expected_marker):
    canon, implied = cg.normalize_layer_mark(raw_mark)
    assert canon == expected_canon
    if expected_marker is not None:
        assert implied.get("marker_style") == expected_marker

    if expected_canon == "matrix_heatmap":
        ly = cg.LayerSpec.from_dict(
            {
                "mark": raw_mark,
                "series": [{"name": "M", "matrix_x": [1, 2], "matrix_y": [1, 2], "matrix_z": [[1, 2], [3, 4]]}],
            }
        )
    else:
        ly = cg.LayerSpec.from_dict(
            {"mark": raw_mark, "series": [{"name": "S1", "x": [1, 2, 3], "y": [2, 4, 6], "y_err": [0.1, 0.2, 0.1]}]}
        )
    assert ly.mark == expected_canon
    if expected_marker == "none":
        assert ly.series[0].marker_style == "none"
        assert ly.origin_plot_type == 200


def test_chart_grammar_line_bar_aliases_headroom_marker_every_and_rotation(tmp_path):
    csv_p = tmp_path / "bars.csv"
    pd.DataFrame({"Cat": ["Alpha_Long_Name", "Beta_Long_Name"], "Val": [10.0, 20.0], "SD": [1.0, 1.5]}).to_csv(
        csv_p, index=False
    )
    bar_cfg = {
        "mode": "chart_grammar",
        "title": "AliasBar",
        "output_dir": "./out_bar",
        "y_headroom_pct": 20,
        "panels": [
            {
                "panel_id": "a",
                "x_axis": {"label": "Cat", "rotation": 40},
                "y1_axis": {"label": "Val"},
                "layers": [
                    {
                        "mark": "bar",
                        "input_file": "./bars.csv",
                        "x_col": "Cat",
                        "series": [{"name": "Val", "y_col": "Val", "yerr_col": "SD"}],
                    }
                ],
            }
        ],
    }
    bar_path = tmp_path / "bar.json"
    bar_path.write_text(json.dumps(bar_cfg), encoding="utf-8")
    assert rp.cmd_validate_config(bar_path)["status"] == "valid"
    work_b, tables_b, _, _ = rp._preload_grammar_config_data({**bar_cfg, "_config_dir": str(tmp_path)}, [])
    fig_b = cg.compile_config_to_figure_spec(work_b, loaded_tables=tables_b)
    assert fig_b.panels[0].layers[0].mark == "bar_grouped_gradient"
    assert fig_b.panels[0].layers[0].series[0].y_err == [1.0, 1.5]
    assert fig_b.panels[0].x_axis.tick_policy["rotation"] == 40.0
    assert fig_b.panels[0].y1_axis.limits is not None
    assert fig_b.panels[0].y1_axis.limits[0] == 0.0
    assert fig_b.panels[0].y1_axis.limits[1] > 21.5

    # Pure line alias + marker_every + data.mark="line"
    line_cfg = {
        "mode": "chart_grammar",
        "title": "AliasLine",
        "output_dir": "./out_line",
        "marker_every": 10,
        "panels": [
            {
                "panel_id": "a",
                "x_axis": {"label": "X"},
                "y1_axis": {"label": "Y", "limits": [0, 100]},  # explicit limits must NOT be overridden by y_headroom_pct
                "y_headroom_pct": 25,
                "layers": [
                    {
                        "mark": "line",
                        "series": [{"name": "C1", "x": [0, 1, 2, 3], "y": [10, 20, 30, 40]}],
                    }
                ],
            }
        ],
    }
    fig_l = cg.compile_config_to_figure_spec(line_cfg)
    ly_l = fig_l.panels[0].layers[0]
    assert ly_l.mark == "line_scatter"
    assert ly_l.series[0].marker_style == "none"
    assert ly_l.origin_plot_type == 200
    assert ly_l.marker_every == 10 and ly_l.series[0].marker_every == 10
    assert fig_l.panels[0].y1_axis.limits == (0.0, 100.0)


# ---------------------------------------------------------------------------
# 3. Self-Correcting `validate` (error_code, field_path, valid_values, fix_hint)
# ---------------------------------------------------------------------------


def test_validate_emits_structured_fix_hints_and_close_matches(tmp_path):
    # 1. Unknown mode typo
    p1 = tmp_path / "bad_mode.json"
    p1.write_text(json.dumps({"mode": "chart_gramar", "output_dir": "./o"}), encoding="utf-8")
    r1 = rp.cmd_validate_config(p1)
    assert r1["status"] == "error"
    assert r1["error_code"] == "ERR_UNSUPPORTED_MODE"
    assert r1["field_path"] == "mode"
    assert r1["valid_values"][0] == "chart_grammar"
    assert "chart_grammar" in r1["fix_hint"]

    # 2. Unknown mark typo
    p2 = tmp_path / "bad_mark.json"
    p2.write_text(
        json.dumps(
            {
                "mode": "chart_grammar",
                "output_dir": "./o",
                "panels": [
                    {
                        "panel_id": "a",
                        "layers": [{"mark": "scater", "series": [{"name": "S", "x": [1, 2], "y": [3, 4]}]}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    r2 = rp.cmd_validate_config(p2)
    assert r2["status"] == "error"
    assert r2["error_code"] == "ERR_INVALID_MARK"
    assert r2["field_path"] == "panels[0].layers[0].mark"
    assert "scatter" in r2["valid_values"]
    assert "scatter" in r2["fix_hint"]

    # 3. Unknown style_preset typo
    p3 = tmp_path / "bad_preset.json"
    p3.write_text(
        json.dumps(
            {
                "mode": "chart_grammar",
                "style_preset": "style_electrochemistry",
                "output_dir": "./o",
                "panels": [
                    {
                        "panel_id": "a",
                        "layers": [{"mark": "line", "series": [{"name": "S", "x": [1, 2], "y": [3, 4]}]}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    r3 = rp.cmd_validate_config(p3)
    assert r3["status"] == "error"
    assert r3["error_code"] == "ERR_STYLE_PRESET_NOT_FOUND"
    assert r3["field_path"] == "style_preset"
    assert r3["valid_values"][0] == "style_electrochem"
    assert "style_electrochem" in r3["fix_hint"]

    # 4. Unknown journal_spec typo (note: 'nature_single' is a valid alias; test a genuine typo)
    p4 = tmp_path / "bad_js.json"
    p4.write_text(
        json.dumps(
            {
                "mode": "chart_grammar",
                "journal_spec": "nature_singl_89",
                "output_dir": "./o",
                "panels": [
                    {
                        "panel_id": "a",
                        "layers": [{"mark": "line", "series": [{"name": "S", "x": [1, 2], "y": [3, 4]}]}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    r4 = rp.cmd_validate_config(p4)
    assert r4["status"] == "error"
    assert r4["error_code"] == "ERR_JOURNAL_SPEC"
    assert r4["field_path"] == "journal_spec"
    assert r4["valid_values"][0] == "nature_single_89mm"
    assert "nature_single_89mm" in r4["fix_hint"]

    # 5. Unknown CSV column typo suggests closest header
    csv_col = tmp_path / "cols.csv"
    pd.DataFrame({"Time (s)": [0, 1, 2], "Voltage (V)": [3.2, 3.5, 3.8]}).to_csv(csv_col, index=False)
    p5 = tmp_path / "bad_col.json"
    p5.write_text(
        json.dumps(
            {
                "mode": "chart_grammar",
                "output_dir": "./o",
                "data": {"source": "./cols.csv", "x": "Time (s)", "y": "Volatge"},
            }
        ),
        encoding="utf-8",
    )
    r5 = rp.cmd_validate_config(p5)
    assert r5["status"] == "error"
    assert r5["error_code"] == "ERR_DATA_COLUMN_NOT_FOUND"
    assert r5["fix_hint"]
    assert "Voltage (V)" in (r5.get("valid_values") or []) or "Voltage (V)" in r5["message"]


# ---------------------------------------------------------------------------
# 4. Cross-track defensive hooks, failed QA preview preservation & doctor flags
# ---------------------------------------------------------------------------


def test_defensive_cross_track_auto_heal_and_vlm_hooks():
    called = {"patch": 0, "cands": 0, "vlm": 0}

    def fake_apply(cfg, hint):
        called["patch"] += 1
        if isinstance(hint, dict) and hint.get("y_headroom_pct"):
            out = dict(cfg)
            out["y_headroom_pct"] = hint["y_headroom_pct"]
            return out, {"y_headroom_pct": hint["y_headroom_pct"]}
        return cfg, {}

    def fake_cands(cfg, audit):
        called["cands"] += 1
        return [{"code": "ERR_VISUAL_LEGEND_COLLISION", "strategy": "headroom", "patch": {"y_headroom_pct": 18}}]

    def fake_vlm(spec=None):
        called["vlm"] += 1
        return {"enabled": True, "kind": "openai_compat", "provider": "qwen", "ready": False, "missing_env": ["QWEN_API_KEY"], "reason": "missing_env"}

    bad_aud = {
        "passed_file_integrity": True,
        "blocking_errors": [{"code": "ERR_VISUAL_LEGEND_COLLISION", "detail": "hit"}],
        "findings": [{"code": "ERR_VISUAL_LEGEND_COLLISION", "level": "ERROR_VISUAL_LEGEND_COLLISION", "detail": "hit"}],
        "aesthetics_hints": [],
        "visual_report": {"score": 60, "verdict": "fail"},
    }
    good_aud = {
        "passed_file_integrity": True,
        "blocking_errors": [],
        "findings": [],
        "aesthetics_hints": [],
        "visual_report": {"score": 100, "verdict": "pass"},
    }
    with (
        mock.patch.object(va, "apply_extended_visual_patch", fake_apply, create=True),
        mock.patch.object(va, "build_auto_heal_candidates", fake_cands, create=True),
        mock.patch.object(va, "resolve_vlm_critic_config", fake_vlm, create=True),
    ):
        best, hist = rp._choose_visual_config(
            {"mode": "chart_grammar"},
            2,
            lambda c: good_aud if c.get("y_headroom_pct") == 18 else bad_aud,
        )
        assert best.get("y_headroom_pct") == 18
        assert called["patch"] >= 1 and called["cands"] >= 1
        assert hist and hist[0]["accepted"] is True

        _, receipt = rp._call_visual_critic("qwen", preview_jpg_path=None, visual_report={}, mode="chart_grammar")
        assert called["vlm"] == 1
        assert receipt["status"] == "error" and receipt["error_code"] == "config_missing"


def test_failed_visual_qa_preserves_preview_outside_sandbox(tmp_path):
    cfg = {
        "mode": "chart_grammar",
        "title": "FailQA_Preview",
        "output_dir": "./failed_out",
        "panels": [
            {
                "panel_id": "a",
                "x_axis": {"label": "X"},
                "y1_axis": {"label": "Y"},
                "layers": [{"mark": "line", "series": [{"name": "S1", "x": [1, 2, 3], "y": [2, 4, 6]}]}],
            }
        ],
    }
    cfg_p = tmp_path / "fail_qa.json"
    cfg_p.write_text(json.dumps(cfg), encoding="utf-8")

    real_audit = va.audit_rendered_deliverables

    def force_visual_fail(files, **kwargs):
        aud = real_audit(files, **kwargs)
        err = {
            "level": "ERROR_VISUAL_TICK_OVERLAP",
            "code": "ERR_VISUAL_TICK_OVERLAP",
            "region": "X_Axis",
            "detail": "Synthetic blocking visual QA failure for preview preservation test.",
        }
        aud["passed"] = False
        aud["status"] = "error"
        aud.setdefault("blocking_errors", []).append(err)
        aud.setdefault("findings", []).append(err)
        return aud

    with mock.patch.object(va, "audit_rendered_deliverables", side_effect=force_visual_fail):
        res = rp.cmd_run_config(cfg_p, skip_origin=True, auto_heal=0)

    assert res["status"] == "error"
    assert res.get("failed_qa_preview"), res
    prev_p = Path(res["failed_qa_preview"])
    assert prev_p.is_file(), f"Failed QA preview must survive sandbox cleanup: {prev_p}"
    assert "_qa_previews" in prev_p.parts
    assert "_failed_preview" in prev_p.name
    assert str((tmp_path / "failed_out").resolve()) in str(prev_p.resolve())

    # Run #2 into the SAME output_dir after fixing must NOT fail with ERR_TARGET_EXISTS_PROTECTED!
    res2 = rp.cmd_run_config(cfg_p, skip_origin=True, auto_heal=0)
    assert res2["status"] == "success", res2
    assert res2.get("error_code") != "ERR_TARGET_EXISTS_PROTECTED"


def test_propose_real_hyphenated_sd_pairing_and_replicated_categories(tmp_path):
    # Exact schema from real cycling_data.csv (hyphenated/compound headers with short *_SD error columns)
    cycles = np.arange(1, 151)
    df_cyc = pd.DataFrame(
        {
            "Cycle Number": cycles,
            "Pristine NCM811 (mAh/g)": 197.0 - 0.30 * cycles,
            "Pristine_SD": np.full(150, 2.2),
            "Al2O3-Coated NCM811 (mAh/g)": 195.0 - 0.14 * cycles,
            "Coated_SD": np.full(150, 1.8),
            "Zr-Doped & Coated NCM811 (mAh/g)": 200.0 - 0.07 * cycles,
            "Doped_SD": np.full(150, 1.5),
        }
    )
    cyc_p = tmp_path / "cycling_real.csv"
    df_cyc.to_csv(cyc_p, index=False)
    cyc_cfg = tmp_path / "cycling_real_cfg.json"
    rc, res_c = _cli("propose", cyc_p, "-o", cyc_cfg)
    assert rc == 0
    rec_c = res_c["chart_recommendation"]
    assert len(rec_c["paired_error_columns"]) == 3
    ly_c = rec_c["starter_config"]["panels"][0]["layers"][0]
    assert len(ly_c["series"]) == 3
    assert [s["y_err_col"] for s in ly_c["series"]] == ["Pristine_SD", "Coated_SD", "Doped_SD"]
    assert ly_c["marker_style"] == "none"
    assert ly_c.get("marker_every") == 8
    val_c = rp.cmd_validate_config(cyc_cfg)
    assert val_c["status"] == "valid" and val_c["warning_count"] == 0, val_c
    run_c = rp.cmd_run_config(cyc_cfg, skip_origin=True, auto_heal=0)
    assert run_c["status"] == "success", run_c

    # Exact schema from real catalyst_activity.csv (replicated long-format categories -> auto mean +/- SD)
    rows = []
    for idx_cat, cat_nm in enumerate(
        [
            "Commercial Pt/C (20 wt%)",
            "Fe-N-C Single Atom (800 C)",
            "FeCo-N-C Dual Atom (800 C)",
            "FeCo-N-C Dual Atom (900 C)",
        ]
    ):
        for r_i in range(1, 7):
            rows.append(
                {
                    "Catalyst Sample": cat_nm,
                    "Replicate": f"R{r_i}",
                    "Mass Activity (A/mg_Pt)": 0.2 * (idx_cat + 1) + 0.01 * r_i,
                    "Specific Activity (mA/cm^2)": 0.35 * (idx_cat + 1) + 0.02 * r_i,
                }
            )
    cat_p = tmp_path / "catalyst_real.csv"
    pd.DataFrame(rows).to_csv(cat_p, index=False)
    cat_cfg = tmp_path / "catalyst_real_cfg.json"
    rc2, res_cat = _cli("propose", cat_p, "-o", cat_cfg)
    assert rc2 == 0
    rec_cat = res_cat["chart_recommendation"]
    assert rec_cat["starter_config"].get("meta", {}).get("error_type") == "SD"
    assert any("replicated" in a.lower() for a in rec_cat["assumptions"])
    val_cat = rp.cmd_validate_config(cat_cfg)
    assert val_cat["status"] == "valid" and val_cat["warning_count"] == 0, val_cat
    run_cat = rp.cmd_run_config(cat_cfg, skip_origin=True, auto_heal=0)
    assert run_cat["status"] == "success", run_cat


def test_doctor_zero_numpy_and_report_and_live_hook(tmp_path):
    # Subprocess check: `doctor --report` stays zero-numpy and writes anonymized report with 0 user paths
    rep_p = tmp_path / "compat_report.json"
    rc, res = _cli("doctor", "--report", rep_p)
    assert rc == 0
    assert rep_p.is_file()
    rep_txt = rep_p.read_text(encoding="utf-8")
    assert str(Path.home()) not in rep_txt
    rep_obj = json.loads(rep_txt)
    assert "python_version" in rep_obj

    # Verify doctor imports 0 numpy and 0 discipline packs
    probe_code = (
        "import sys; sys.argv=['run_pipeline.py','doctor']; "
        "import runpy; "
        "\ntry:\n runpy.run_path(r'" + str(SCRIPTS / "run_pipeline.py") + "', run_name='__main__')\n"
        "except SystemExit:\n pass\n"
        "assert 'numpy' not in sys.modules, 'doctor must not import numpy'\n"
        "assert not any(m.startswith('packs') for m in sys.modules), 'doctor must not import packs'\n"
    )
    proc = subprocess.run([sys.executable, "-B", "-c", probe_code], capture_output=True, text=True, timeout=30, check=False)
    assert proc.returncode == 0, proc.stderr

    # Verify defensive live hook delegation
    fake_oc = mock.MagicMock()
    fake_oc.run_live_doctor_probes.return_value = {"status": "ok", "verification_status": "live_verified", "probes": {}}
    out_live = rp._run_doctor_command(fake_oc, live=True, report=str(rep_p), force_refresh=True)
    assert out_live["verification_status"] == "live_verified"
    fake_oc.run_live_doctor_probes.assert_called_once_with(report_path=str(rep_p), force_refresh=True)


# ---------------------------------------------------------------------------
# 5. SKILL.md byte budget & MCP adapter sync
# ---------------------------------------------------------------------------


def test_skill_md_golden_path_and_byte_budget():
    skill_p = SKILL_ROOT / "SKILL.md"
    ref_p = SKILL_ROOT / "references" / "scientific_guardrails.md"
    s_bytes = skill_p.stat().st_size
    r_bytes = ref_p.stat().st_size
    assert s_bytes <= 6500, f"SKILL.md is {s_bytes} B > 6500 B"
    assert s_bytes + r_bytes <= 6500, f"Combined SKILL.md + references is {s_bytes + r_bytes} B > 6500 B"

    lines = skill_p.read_text(encoding="utf-8").splitlines()
    head18 = "\n".join(lines[:18])
    assert lines[0].strip() == "---"
    for kw in ("doctor", "propose", "run", "spatial_digest"):
        assert kw in head18, f"Golden Path first 18 lines must mention {kw!r}"


def test_mcp_server_sync_and_security_boundaries():
    srv_src = (REPO_ROOT / "integrations" / "originsci_mcp" / "server.py").read_text(encoding="utf-8")
    for token in (
        "_rewrite_starter_data_paths",
        "spatial_digest",
        "Spatial Digest:",
        "ERR_UNKNOWN_FIELD",
        "ERR_FORBIDDEN_CONFIG_KEY",
        "ERR_PATH_OUTSIDE_ROOT",
    ):
        assert token in srv_src, f"MCP server missing expected symbol/guard: {token}"

    # Verify _rewrite_starter_data_paths logic via AST-extracted pure function test (no mcp SDK dependency needed)
    sample_rec = {
        "starter_config": {
            "panels": [
                {"layers": [{"input_file": "./cycling_data.csv"}]},
                {"data": {"source": "./cycling_data.csv"}},
            ]
        },
        "alternatives": [
            {"id": "alt1", "starter_config": {"panels": [{"layers": [{"input_file": "./cycling_data.csv"}]}]}}
        ],
    }
    ns: dict = {}
    import ast

    tree = ast.parse(srv_src)
    fn_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_rewrite_starter_data_paths")
    exec(compile(ast.Module(body=[fn_node], type_ignores=[]), "<mcp>", "exec"), ns)
    ns["_rewrite_starter_data_paths"](sample_rec["starter_config"], "sub/cycling_data.csv")
    ns["_rewrite_starter_data_paths"](sample_rec["alternatives"][0]["starter_config"], "sub/cycling_data.csv")
    assert sample_rec["starter_config"]["panels"][0]["layers"][0]["input_file"] == "sub/cycling_data.csv"
    assert sample_rec["starter_config"]["panels"][1]["data"]["source"] == "sub/cycling_data.csv"
    assert sample_rec["alternatives"][0]["starter_config"]["panels"][0]["layers"][0]["input_file"] == "sub/cycling_data.csv"
