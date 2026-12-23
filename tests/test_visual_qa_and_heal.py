"""Visual QA regression cases use hand-placed page rectangles and independent color references."""
import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/origin-sci-pipeline/scripts"
sys.path.insert(0, str(SCRIPTS))
import run_pipeline as rp
import validator as va
import origin_theme as theme


def obj(box, kind="legend", name="Legend", frame=True):
    return {"kind": kind, "name": name, "box_frame": frame, "bbox_page_pct": box}


def audit(*objects, x=None, y=None, xaxis=None, yaxis=None, connect=True, colors=()):
    axis = {"from": 0, "to": 10, "scale": "linear", "invert": False}
    layer = {"layer_num": 1, "rect_page_pct": [10, 10, 80, 80], "visual_objects": list(objects),
             "axes": {"x": {**axis, **(xaxis or {})}, "y": {**axis, **(yaxis or {})}},
             "plots": [{"name": "Signal", "x": x or [0, 10], "y": y or [0, 10], "connect": connect}]}
    graph = {"graph_name": "G", "page_width_in": 4, "page_height_in": 3, "layers": [layer]}
    series = [{"name": str(i), "color": c} for i, c in enumerate(colors)]
    fig = {"panels": [{"layers": [{"series": series}]}]} if colors else None
    return va.audit_rendered_deliverables([], opju_snapshot={"graphs": [graph]}, fig_spec=fig, offline_mode=True)


def codes(a):
    return {f["code"] for f in a["findings"]}


@pytest.mark.parametrize("frame", [True, False])
def test_sparse_segment_hits_without_raster(frame):
    hit = obj([45, 45, 55, 55], frame=frame)
    result = audit(hit)
    assert "ERR_VISUAL_LEGEND_COLLISION" in codes(result)
    assert "Signal" in result["visual_report"]["summary"]
    assert result["visual_report"]["top_actions"][0]["config_patch_hint"] == {"legend_style": "interior_top"}
    assert not codes(audit(hit, connect=False))
    assert not codes(audit(hit, x=[0, 5, 10], y=[0, None, 10]))
    assert not codes(audit(obj([12, 12, 25, 25], frame=frame)))


def test_log_and_inverted_axes():
    # x=10 on inverted 1..10000 is 70% of page, y=8 maps to 26%.
    kwargs = dict(x=[1, 10, 10000], y=[2, 8, 4], connect=False,
                  xaxis={"scale": "log10", "from": 1, "to": 10000, "invert": True})
    assert "ERR_VISUAL_LEGEND_COLLISION" in codes(audit(obj([68, 24, 72, 28]), **kwargs))
    assert not codes(audit(obj([28, 24, 32, 28]), **kwargs))


def test_native_unknown_plot_type_uses_bound_rows_and_declared_connectivity():
    # Origin 2024 reports type 0 on live pages. Worksheet rows drive geometry, not the
    # declared coordinates. The mark determines whether the two points are connected.
    axis = {"from": 0, "to": 10, "scale": "linear", "invert": False}
    layer = {"rect_page_pct": [10, 10, 80, 80], "axes": {"x": axis, "y": axis},
             "plots": [{"plot_type_code": 0, "x": [0, 10], "y": [0, 10], "connect": None}],
             "visual_objects": [obj([45, 45, 55, 55])]}
    snap = {"graphs": [{"graph_name": "Live", "layers": [layer]}]}
    for mark in ("line_scatter", "scatter"):
        declared = {"mark": mark, "series": [{"name": "Control", "x": [0, 10], "y": [0, 1]}]}
        result = va.audit_rendered_deliverables([], fig_spec={"panels": [{"layers": [declared]}]},
                                                opju_snapshot=snap)
        assert ("ERR_VISUAL_LEGEND_COLLISION" in codes(result)) == (mark == "line_scatter")
        assert result["graphs"]["Live"]["plot_count"] == 1


def test_text_core_and_callout():
    a = obj([10, 10, 20, 20], "text", "A")
    assert "ERR_VISUAL_TEXT_OVERLAP" in codes(audit(a, obj([16, 10, 26, 20], "text", "B")))
    assert not codes(audit(a, obj([18, 10, 28, 20], "text", "B")))
    assert "WARN_VISUAL_LABEL_DATA_COLLISION" in codes(audit(obj([40, 40, 60, 60], "text", "Peak")))
    assert not codes(audit(a))


@pytest.mark.parametrize("axis", [{"categories": ["Very long sample description"] * 6},
                                  {"major_step": .1}, {"tick_labels": ["0.00000001", "0.00000002"]}])
def test_ticks(axis):
    assert "WARN_VISUAL_TICK_CROWDING" in codes(audit(xaxis=axis))
    assert not codes(audit(xaxis={"categories": ["A", "B", "C"]}))


def test_data_span():
    assert "WARN_DATA_COMPRESSED" in codes(audit(yaxis={"to": 100}))
    assert "WARN_DATA_COMPRESSED" in codes(audit(y=[1, 1000], yaxis={"to": 1000}))
    assert not codes(audit(y=[1, 1000], yaxis={"from": 1, "to": 1000, "scale": "log10"}))
    assert not codes(audit(yaxis={"to": 50}))


def test_color_reference_and_score():
    # Published sRGB red D65 Lab coordinates and WCAG black/white ratio.
    assert theme.visual_color_metrics("#FF0000")[1] == pytest.approx((53.24, 80.09, 67.20), abs=.02)
    assert theme.visual_color_metrics("#000000")[0] == pytest.approx(21)
    clean = audit(colors=["#164F80", "#A02333"])
    light = audit(colors=["#FFFF00", "#EEEEEE"])
    same = audit(colors=["#224466", "#234567"])
    severe = audit(obj([45, 45, 55, 55]), colors=["#FFFF00", "#EEEEEE"])
    assert not codes(clean)
    assert "WARN_PALETTE_LOW_CONTRAST" in codes(light)
    assert "WARN_PALETTE_LOW_SEPARATION" in codes(same)
    cards = [a["visual_report"] for a in (clean, light, severe)]
    assert cards[0]["score"] == 100 > cards[1]["score"] > cards[2]["score"]
    assert [c["verdict"] for c in cards] == ["pass", "needs_attention", "fail"]
    assert set(cards[0]["subscores"]) == {"layout", "legend", "typography", "data_utilization", "palette"}
    assert len(cards[-1]["top_actions"]) <= 3 and len(json.dumps(cards[-1])) < 2000


@pytest.mark.parametrize("outcome", ["pass", "tie", "worse"])
def test_strict_best_and_safe_leaves(outcome):
    cfg = {"mode": "chart_grammar", "fit": {"model": "fixed"}, "data": {"x_unit": "s", "y": [1, 2]},
           "style_overrides": {"typography": {"font_family": "Arial"}}}
    original = copy.deepcopy(cfg)
    red = audit(obj([45, 45, 55, 55]))
    red["aesthetics_hints"][0]["config_patch_hint"].update(
        data={"x_unit": "V"}, fit={"model": "changed"}, export={"formats": ["png"]},
        style_overrides={"typography": {"legend_pt": 9., "model": "bad"}, "data": [0]})
    calls = []

    def draft(candidate):
        calls.append(candidate)
        if len(calls) == 1 or outcome == "tie":
            return red
        return audit() if outcome == "pass" else audit(obj([45, 45, 55, 55]), colors=["#FFFF00"])

    best, history = rp._choose_visual_config(cfg, 2, draft)
    if outcome == "pass":
        assert len(calls) == 2 and len(history) == 1 and history[0]["accepted"] is True
    else:
        # v9.5 multi-candidate fallback cycling tries round 2 within budget=2 and rejects all non-improving candidates
        assert len(calls) == 3 and len(history) == 2 and all(not h["accepted"] for h in history)
        assert best == original
    assert cfg == original and all(c["fit"] == cfg["fit"] and c["data"] == cfg["data"] for c in calls[1:])
    assert calls[1]["style_overrides"] == {"typography": {"font_family": "Arial", "legend_pt": 9.}}
    assert "export" not in calls[1]
    assert best.get("legend_style") == ("interior_top" if outcome == "pass" else None)
    assert rp._choose_visual_config(cfg, 0, lambda _: pytest.fail("draft called")) == (cfg, [])


def cli(*args):
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    p = subprocess.run([sys.executable, "-B", str(SCRIPTS / "run_pipeline.py"), *map(str, args)],
                       capture_output=True, env=env, timeout=100)
    assert p.returncode == 0, (p.stdout[:500], p.stderr[:500])
    return json.loads(p.stdout.decode("utf-8"))


@pytest.mark.parametrize("kind", ["wide", "category", "decades"])
def test_suggest_portable_starter(tmp_path, kind):
    if kind == "wide":
        path = tmp_path / "wide.tsv"
        pd.DataFrame({"Time (s)": [1, 2, 3], **{f"Voltage {i}": [1, 2, 4] for i in range(7)}}).to_csv(path, sep="\t", index=False)
    elif kind == "category":
        path = tmp_path / "samples.xlsx"
        pd.DataFrame({"Sample": ["Very long group A", "Very long group B"], "Mass (g)": [1, 2]}).to_excel(path, index=False)
    else:
        path = tmp_path / "data.csv"
        path.write_text("Time,Current\n0,1\n1,100\n2,10000\n", encoding="utf8")
    result = cli("inspect", path, "--suggest")
    rec = result["chart_recommendation"]
    assert rec["facet"] == (kind == "wide")
    assert rec["horizontal_bar"] == (kind == "category")
    assert rec["log10"] == (kind == "decades")
    starter = rec["starter_config"]
    assert str(tmp_path) not in json.dumps(starter)
    panel = starter["panels"][0]
    assert panel["x_axis"]["label"] == result["columns"][0]
    assert [s["y_col"] for s in panel["layers"][0]["series"]] == result["columns"][1:]
    cfg = tmp_path / "starter.json"
    cfg.write_text(json.dumps(starter), encoding="utf8")
    assert rp.cmd_validate_config(cfg)["status"] == "valid"
    if kind == "wide":
        assert rec["style_preset"] == "style_electrochem"
        assert "chart_recommendation" not in cli("inspect", path)


def test_real_offline_heal_and_cli_precedence(tmp_path):
    data = [{"name": "A", "x": [0, 1, 2, 3, 4], "y": [9, 9, 7, 3, 1]},
            {"name": "B", "x": [0, 1, 2, 3, 4], "y": [8, 8, 6, 2, 0]}]
    cfg = {"mode": "chart_grammar", "legend_style": "corner_upper_left", "auto_heal": 0,
           "output_dir": "./healed", "panels": [{"layers": [{"mark": "line_scatter", "series": data}]}]}
    path = tmp_path / "input.json"
    path.write_text(json.dumps(cfg), encoding="utf8")
    result = cli("run", path, "--skip-origin", "--auto-heal", 2)
    assert result["execution_mode"] == "offline_preview" and result["opju"] is None
    assert result["auto_heal_history"][0]["accepted"] and result["visual_report"]["verdict"] == "pass"
    saved = json.loads((tmp_path / "healed/quality_audit.json").read_text(encoding="utf8"))
    for key in ("visual_report", "auto_heal_history"):
        assert saved[key] == result[key]
    assert json.loads(path.read_text()) == cfg
    cfg.update(output_dir="./disabled", auto_heal=2, legend_style="none")
    path.write_text(json.dumps(cfg), encoding="utf8")
    assert cli("run", path, "--skip-origin", "--auto-heal", 0)["auto_heal_history"] == []


def test_manual_limits_hint_is_never_applied():
    panel = {"x_axis": {"scale": "linear", "limits": [0, 1000]},
             "layers": [{"mark": "line", "series": [{"x": [0, 10], "y": [0, 9]}]}]}
    cfg = {"mode": "chart_grammar", "panels": [panel]}
    report = va.audit_rendered_deliverables([], fig_spec=cfg)
    hint = report["visual_report"]["top_actions"][0]
    assert hint["config_patch_hint"] == {"op": "remove", "path": "/panels/0/x_axis/limits"}
    assert rp._choose_visual_config(cfg, 2, lambda _: report) == (cfg, [])


def test_palette_validate_and_actual_repair(tmp_path):
    cfg = {"mode": "chart_grammar", "output_dir": "./out", "style_preset": "style_electrochem",
           "panels": [{"layers": [{"mark": "line_scatter", "series": [
               {"name": "A", "x": [1, 2, 3], "y": [2, 3, 4], "color": "#FFFF00"}]}]}]}
    path = tmp_path / "p.json"
    path.write_text(json.dumps(cfg), encoding="utf8")
    validation = rp.cmd_validate_config(path)
    assert "WARN_PALETTE_LOW_CONTRAST" in codes(validation)
    assert validation["summary"]["aesthetics_hints"][0]["config_patch_hint"]["style_overrides"]["series_palette"]
    res = rp.cmd_run_config(path, skip_origin=True)
    assert res["status"] == "success" and res["auto_heal_history"][0]["accepted"]
    assert res["visual_report"]["subscores"]["palette"] == 100
    assert json.loads(path.read_text()) == cfg
    assert not list((tmp_path / "out").rglob("*.opju"))


def test_draft_contract_and_invalid_budgets():
    options = rp.origin_builder.draft_export_options({"crop": "page", "target_width_mm": 89, "dpi": 600})
    assert options["formats"] == ["png"] and options["dpi"] == 120
    assert not any(options[k] for k in ("export_tif", "export_pdf", "build_opju", "make_qa_preview"))
    assert options["target_width_mm"] == 89
    for bad in (-1, True, "2", 1.2):
        with pytest.raises(ValueError):
            rp._heal_budget(bad)


def test_rejected_second_change_keeps_first_improvement():
    red = audit(obj([45, 45, 55, 55]), colors=["#FFFF00"])
    yellow = audit(colors=["#FFFF00"])
    drafts = iter([red, yellow, yellow])
    best, history = rp._choose_visual_config({}, 2, lambda _: next(drafts))
    assert best == {"legend_style": "interior_top"}
    assert [h["accepted"] for h in history] == [True, False]


def test_rejected_first_hint_still_tries_second_hint():
    both = audit(obj([45, 45, 55, 55]), colors=["#FFFF00"])
    only_legend = audit(obj([45, 45, 55, 55]))

    def draft(candidate):
        if candidate.get("style_overrides", {}).get("series_palette"):
            return only_legend
        return both

    best, history = rp._choose_visual_config({}, 2, draft)
    assert [h["trigger"] for h in history] == ["ERR_VISUAL_LEGEND_COLLISION", "WARN_PALETTE_LOW_CONTRAST"]
    assert [h["accepted"] for h in history] == [False, True]
    assert best.get("style_overrides", {}).get("series_palette")
    assert "legend_style" not in best


def test_palette_non_adjacent_separation_and_malformed_color_guard():
    non_adjacent = audit(colors=["#224466", "#A02333", "#234567"])
    assert "WARN_PALETTE_LOW_SEPARATION" in codes(non_adjacent)
    malformed = audit(colors=["not-a-color", "#164F80", "#A02333"])
    assert not codes(malformed)
