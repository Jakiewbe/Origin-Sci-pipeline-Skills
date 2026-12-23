"""Comprehensive offline tests for OriginSci v9.5.0 Track B:
- Relative journal-scale font auto-heal (never enlarging 6.5/7.0pt journal fonts)
- Severe unrotated categorical X-tick overlap blocking (ERR_VISUAL_TICK_OVERLAP) & rotation heal
- 4 new deterministic visual QA checks (axis-title clearance, data-label overlap/clip,
  dense ink overload 'caterpillar', peakarr text audit + SPECTRUM1 colorbar edge clip)
- Extended auto-heal patch engine & multi-corner legend cycling + y_headroom_pct
- Blind spatial_digest in visual_report (<=12 lines, <2000B total visual_report)
- VLM critic opt-in preset resolution & secret redaction (zero-network default)
- Unified visual QA hookup across all 14 procedural domain modes (offline & mocked native Origin)
"""
from __future__ import annotations

import ast
import copy
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import domain_workflows as dw  # noqa: E402
import origin_builder as ob  # noqa: E402
import origin_theme as ot  # noqa: E402
import validator as va  # noqa: E402


def _make_vo(box, kind="text", name="Obj", *, plain_text=None, frame=False, fsize_pt=None):
    rec = {"kind": kind, "name": name, "box_frame": frame, "bbox_page_pct": list(box)}
    if plain_text is not None:
        rec["plain_text"] = plain_text
    if fsize_pt is not None:
        rec["fsize_pt"] = fsize_pt
    return rec


def _make_snapshot_audit(
    *objects,
    x=None,
    y=None,
    xaxis=None,
    yaxis=None,
    connect=True,
    page_in=(3.504, 2.628),
    rect_pct=(20.0, 12.0, 62.0, 62.0),
    fig_spec=None,
    export_spec=None,
    files=(),
    data_labels=None,
    plots=None,
):
    axis_base = {"from": 0.0, "to": 10.0, "scale": "linear", "invert": False}
    layer = {
        "layer_num": 1,
        "rect_page_pct": list(rect_pct),
        "visual_objects": list(objects),
        "axes": {
            "x": {**axis_base, **(xaxis or {})},
            "y": {**axis_base, **(yaxis or {})},
        },
        "plots": plots
        if plots is not None
        else [{"name": "Signal", "x": x or [0.0, 10.0], "y": y or [0.0, 10.0], "connect": connect}],
    }
    if data_labels is not None:
        layer["data_labels"] = list(data_labels)
    graph = {
        "graph_name": "G1",
        "page_width_in": page_in[0],
        "page_height_in": page_in[1],
        "layers": [layer],
    }
    return va.audit_rendered_deliverables(
        list(files),
        fig_spec=fig_spec,
        export_spec=export_spec,
        opju_snapshot={"graphs": [graph]},
        offline_mode=True,
    )


def _codes(audit_res):
    return {f["code"] for f in audit_res.get("findings") or []}


# ---------------------------------------------------------------------------
# 1. Relative journal-scale font shrinking (NEVER enlarge smaller fonts!)
# ---------------------------------------------------------------------------


def test_journal_scale_relative_font_shrinking_never_enlarges():
    # Nature single column: tick=7.0pt, legend=6.5pt, callout=6.5pt
    fig_nature = {
        "mode": "chart_grammar",
        "journal_spec": "nature_single_89mm",
        "style_overrides": {"typography": {"tick_label_pt": 6.5, "legend_pt": 6.5, "callout_pt": 6.5}},
    }
    # Trigger WARN_VISUAL_TICK_CROWDING, WARN_VISUAL_LABEL_DATA_COLLISION, ERR_VISUAL_TEXT_OVERFLOW
    overflow_leg = _make_vo([70, 15, 95, 30], kind="legend", name="Legend", fsize_pt=6.5)
    hit_callout = _make_vo([45, 38, 60, 50], kind="text", name="Callout1", plain_text="Peak", fsize_pt=6.5)
    res = _make_snapshot_audit(
        overflow_leg,
        hit_callout,
        xaxis={"major_step": 0.2, "tick_label_pt": 6.5},
        fig_spec=fig_nature,
    )
    hints_by_code = {h["code"]: h["config_patch_hint"] for h in res["aesthetics_hints"]}

    assert "WARN_VISUAL_TICK_CROWDING" in hints_by_code
    tick_patch_pt = hints_by_code["WARN_VISUAL_TICK_CROWDING"]["style_overrides"]["typography"]["tick_label_pt"]
    assert 5.5 <= tick_patch_pt < 6.5, f"Expected strictly shrunk tick_label_pt < 6.5, got {tick_patch_pt}"

    assert "WARN_VISUAL_LABEL_DATA_COLLISION" in hints_by_code
    callout_patch_pt = hints_by_code["WARN_VISUAL_LABEL_DATA_COLLISION"]["style_overrides"]["typography"]["callout_pt"]
    assert 5.5 <= callout_patch_pt < 6.5, f"Expected strictly shrunk callout_pt < 6.5, got {callout_patch_pt}"

    assert "ERR_VISUAL_TEXT_OVERFLOW" in hints_by_code
    leg_patch_pt = hints_by_code["ERR_VISUAL_TEXT_OVERFLOW"]["style_overrides"]["typography"]["legend_pt"]
    assert 5.5 <= leg_patch_pt < 6.5, f"Expected strictly shrunk legend_pt < 6.5, got {leg_patch_pt}"

    # Already at 5.5pt floor: MUST NOT enlarge back to 9.0/10.0/16.0!
    fig_floor = {
        "mode": "chart_grammar",
        "journal_spec": "science_single_55mm",
        "style_overrides": {"typography": {"tick_label_pt": 5.5, "legend_pt": 5.5, "callout_pt": 5.5}},
    }
    hints_floor = va._build_aesthetics_hints(
        [{"code": "ERR_VISUAL_TEXT_OVERFLOW"}],
        [{"code": "WARN_VISUAL_LABEL_DATA_COLLISION"}, {"code": "WARN_VISUAL_TICK_CROWDING"}],
        fig_spec=fig_floor,
    )
    f_map = {h["code"]: h["config_patch_hint"] for h in hints_floor}
    assert "style_overrides" not in (f_map["ERR_VISUAL_TEXT_OVERFLOW"] or {})
    assert f_map["WARN_VISUAL_LABEL_DATA_COLLISION"] is None
    assert "typography" not in ((f_map["WARN_VISUAL_TICK_CROWDING"] or {}).get("style_overrides") or {})

    # shrink_only=True in apply_extended_visual_patch strictly blocks enlarging 6.5pt -> 9.0/16.0
    trial, patch = va.apply_extended_visual_patch(
        fig_nature,
        {"style_overrides": {"typography": {"tick_label_pt": 9.0, "legend_pt": 16.0, "callout_pt": 10.0}}},
        shrink_only=True,
    )
    assert patch == {}
    assert trial == fig_nature


# ---------------------------------------------------------------------------
# 2. Severe categorical X-tick overlap blocking + rotation auto-heal
# ---------------------------------------------------------------------------


def test_severe_categorical_x_tick_overlap_blocks_and_heals_via_rotation():
    cats = [
        "Commercial Pt/C (20 wt%)",
        "Pt-Co/NC-800 core-shell",
        "Pt3Ni/C octahedral",
        "Pt-Fe/C annealed",
    ]
    cfg = {
        "mode": "chart_grammar",
        "journal_spec": "nature_single_89mm",
        "panels": [
            {
                "panel_id": "a",
                "x_axis": {"axis_kind": "categorical", "categories": cats},
                "y1_axis": {"label": "Activity"},
                "layers": [{"mark": "bar_grouped_gradient", "series": [{"name": "S1", "x": cats, "y": [1.0, 2.0, 3.0, 2.5]}]}],
            }
        ],
    }
    bad_audit = _make_snapshot_audit(
        xaxis={"axis_kind": "categorical", "categories": cats, "tick_label_pt": 7.0, "rotation": 0.0},
        fig_spec=cfg,
    )
    assert "ERR_VISUAL_TICK_OVERLAP" in _codes(bad_audit)
    assert bad_audit["status"] == "error"
    assert bad_audit["passed"] is False
    assert bad_audit["visual_report"]["verdict"] == "fail"
    assert bad_audit["visual_report"]["score"] < 97

    # Auto-heal candidates must propose rotating X ticks 45 degrees
    cands = va.build_auto_heal_candidates(cfg, bad_audit)
    assert cands, "Expected auto-heal candidates for severe tick overlap"
    rot_cand = next((c for c in cands if c["code"] == "ERR_VISUAL_TICK_OVERLAP" and c["patch"].get("x_axis")), None)
    assert rot_cand is not None
    assert rot_cand["patch"]["x_axis"]["tick_policy"]["rotation"] == 45

    healed_cfg, applied = va.apply_extended_visual_patch(cfg, rot_cand["patch"])
    assert applied == {"x_axis": {"tick_policy": {"rotation": 45}}}
    assert healed_cfg["panels"][0]["x_axis"]["tick_policy"]["rotation"] == 45
    assert cfg["panels"][0]["x_axis"].get("tick_policy") is None  # Original cfg untouched

    # Re-audit with rotated X ticks -> overlap cleared and chart passes!
    good_audit = _make_snapshot_audit(
        xaxis={"axis_kind": "categorical", "categories": cats, "tick_label_pt": 7.0, "rotation": 45.0},
        fig_spec=healed_cfg,
    )
    assert "ERR_VISUAL_TICK_OVERLAP" not in _codes(good_audit)
    assert "WARN_VISUAL_TICK_CROWDING" not in _codes(good_audit)
    assert good_audit["passed"] is True
    assert good_audit["visual_report"]["verdict"] == "pass"

    # Multi-line wrapped categories measure widest line, not concatenated string
    wrapped_cats = ["Pt/C\n20%", "Pt-Co\n800C", "Pt3Ni\noct.", "Pt-Fe\nann."]
    wrapped_audit = _make_snapshot_audit(
        xaxis={"axis_kind": "categorical", "categories": wrapped_cats, "tick_label_pt": 7.0, "rotation": 0.0},
        fig_spec=cfg,
    )
    assert "ERR_VISUAL_TICK_OVERLAP" not in _codes(wrapped_audit)


# ---------------------------------------------------------------------------
# 3. Four new deterministic checks
# ---------------------------------------------------------------------------


def test_axis_title_clearance_geometric_and_pixel_band(tmp_path):
    # (a) Geometric XB colliding directly with X ticks below frame bottom (12 + 62 = 74%)
    xb_collide = _make_vo([35, 74.2, 65, 79.0], kind="axis_title", name="XB", plain_text="Cycle Number")
    yl_collide = _make_vo([17.5, 30, 19.6, 55], kind="axis_title", name="YL", plain_text="Capacity")
    bad = _make_snapshot_audit(
        xb_collide,
        yl_collide,
        xaxis={"tick_labels": ["0", "50", "100"], "tick_label_pt": 7.0},
        yaxis={"tick_labels": ["0", "500", "1000"], "tick_label_pt": 7.0},
    )
    assert "ERR_VISUAL_AXIS_TITLE_COLLISION" in _codes(bad)
    hit_axes = {f.get("axis") for f in bad["blocking_errors"] if f["code"] == "ERR_VISUAL_AXIS_TITLE_COLLISION"}
    assert {"x", "y"} <= hit_axes

    # Clean XB and YL with proper clearance pass with 0 findings
    xb_clean = _make_vo([35, 84.0, 65, 89.0], kind="axis_title", name="XB", plain_text="Cycle Number")
    yl_clean = _make_vo([2.0, 30, 7.0, 55], kind="axis_title", name="YL", plain_text="Capacity")
    clean = _make_snapshot_audit(
        xb_clean,
        yl_clean,
        xaxis={"tick_labels": ["0", "50", "100"], "tick_label_pt": 7.0},
        yaxis={"tick_labels": ["0", "500", "1000"], "tick_label_pt": 7.0},
    )
    assert "ERR_VISUAL_AXIS_TITLE_COLLISION" not in _codes(clean)
    assert "WARN_VISUAL_AXIS_TITLE_COLLISION" not in _codes(clean)

    # (b) Pixel-band check: raster with continuous ink bridge between ticks and XB box
    def _make_frame_png(path: Path, *, bridge: bool) -> Path:
        im = Image.new("RGB", (400, 300), (255, 255, 255))
        dr = ImageDraw.Draw(im)
        # 2D frame box: x=[80..328], y=[36..222] (matches rect_pct=[20, 12, 62, 62])
        dr.rectangle([80, 36, 328, 222], outline=(0, 0, 0), width=2)
        dr.line([90, 200, 310, 50], fill=(30, 90, 180), width=3)
        # Tick band right below spine: y=[227..237]
        for tx in (100, 160, 220, 280):
            dr.rectangle([tx, 227, tx + 24, 237], fill=(20, 20, 20))
        if bridge:
            # Continuous ink bridging directly into XB box y=[244..260] (no white gap)
            dr.rectangle([140, 235, 270, 256], fill=(20, 20, 20))
        else:
            # Clean white gap y=[238..249], then XB at y=[250..264]
            dr.rectangle([140, 250, 270, 264], fill=(20, 20, 20))
        im.save(path, format="PNG", dpi=(300, 300))
        return path

    # Place XB geometrically just past the 0.72*band threshold so geometric passes, exercising pixel bridge!
    xb_borderline = _make_vo([35, 81.0, 67, 86.0], kind="axis_title", name="XB", plain_text="Time (s)")
    p_bridge = _make_frame_png(tmp_path / "bridge.png", bridge=True)
    p_clean = _make_frame_png(tmp_path / "clean.png", bridge=False)

    res_bridge = _make_snapshot_audit(
        xb_borderline,
        xaxis={"tick_labels": ["0", "5", "10"], "tick_label_pt": 7.0},
        files=[p_bridge],
        export_spec={"crop": "page"},
    )
    assert "WARN_VISUAL_AXIS_TITLE_COLLISION" in _codes(res_bridge)

    res_clean = _make_snapshot_audit(
        xb_borderline,
        xaxis={"tick_labels": ["0", "5", "10"], "tick_label_pt": 7.0},
        files=[p_clean],
        export_spec={"crop": "page"},
    )
    assert "WARN_VISUAL_AXIS_TITLE_COLLISION" not in _codes(res_clean)


def test_data_label_overlap_and_frame_clipping():
    # (a) Snapshot-reported data labels overlapping & clipping top frame (ft=12%)
    dls = [
        {"name": "L1", "bbox_page_pct": [30.0, 20.0, 42.0, 25.0]},
        {"name": "L2", "bbox_page_pct": [34.0, 20.5, 46.0, 25.5]},
        {"name": "L3", "bbox_page_pct": [38.0, 21.0, 50.0, 26.0]},
        {"name": "L_top", "bbox_page_pct": [60.0, 9.0, 72.0, 14.0]},  # clips above ft=12%
    ]
    res_snap = _make_snapshot_audit(data_labels=dls)
    assert "ERR_VISUAL_DATA_LABEL_OVERLAP" in _codes(res_snap)
    assert "WARN_VISUAL_DATA_LABEL_CLIP" in _codes(res_snap)
    hints_map = {h["code"]: h["config_patch_hint"] for h in res_snap["aesthetics_hints"]}
    assert hints_map["WARN_VISUAL_DATA_LABEL_CLIP"] == {"y_headroom_pct": 18.0}

    # (b) fig_spec show_value_labels=True on cramped grouped bars near Y top
    fig_bar = {
        "mode": "chart_grammar",
        "journal_spec": "nature_single_89mm",
        "panels": [
            {
                "panel_id": "a",
                "x_axis": {"axis_kind": "categorical", "categories": ["A", "B", "C", "D"]},
                "y1_axis": {"limits": [0.0, 10.0]},
                "layers": [
                    {
                        "mark": "bar_grouped_gradient",
                        "show_value_labels": True,
                        "series": [
                            {"name": "S1", "x": ["A", "B", "C", "D"], "y": [9.85, 8.12, 7.34, 6.21], "show_value_labels": True},
                            {"name": "S2", "x": ["A", "B", "C", "D"], "y": [9.50, 7.90, 6.80, 5.40], "show_value_labels": True},
                            {"name": "S3", "x": ["A", "B", "C", "D"], "y": [8.80, 7.20, 6.10, 4.90], "show_value_labels": True},
                        ],
                    }
                ],
            }
        ],
    }
    res_bar = va.audit_rendered_deliverables([], fig_spec=fig_bar, offline_mode=True)
    assert "WARN_VISUAL_DATA_LABEL_OVERLAP" in _codes(res_bar)
    assert "WARN_VISUAL_DATA_LABEL_CLIP" in _codes(res_bar)


def test_dense_ink_overload_caterpillar_and_thinning_heal():
    xs = list(range(150))
    ys = [100.0 - 0.1 * i for i in xs]
    yerrs = [2.0] * 150
    cfg = {
        "mode": "chart_grammar",
        "journal_spec": "nature_single_89mm",
        "panels": [
            {
                "panel_id": "a",
                "x_axis": {"label": "Cycle"},
                "y1_axis": {"label": "Capacity"},
                "layers": [
                    {
                        "mark": "line_scatter",
                        "series": [
                            {
                                "name": "Pristine",
                                "x": xs,
                                "y": ys,
                                "y_err": yerrs,
                                "marker_style": "circle_solid",
                                "marker_size_pt": 5.0,
                            }
                        ],
                    }
                ],
            }
        ],
    }
    res = va.audit_rendered_deliverables([], fig_spec=cfg, offline_mode=True)
    assert "WARN_VISUAL_INK_OVERLOAD" in _codes(res)

    cands = va.build_auto_heal_candidates(cfg, res)
    me_cand = next((c for c in cands if c["code"] == "WARN_VISUAL_INK_OVERLOAD" and "marker_every" in c["patch"]), None)
    lo_cand = next((c for c in cands if c["code"] == "WARN_VISUAL_INK_OVERLOAD" and c["patch"].get("line_only")), None)
    assert me_cand is not None and lo_cand is not None

    # Applying marker_every clears WARN_VISUAL_INK_OVERLOAD
    healed_me, applied_me = va.apply_extended_visual_patch(cfg, me_cand["patch"])
    assert applied_me["marker_every"] >= 5
    res_me = va.audit_rendered_deliverables([], fig_spec=healed_me, offline_mode=True)
    assert "WARN_VISUAL_INK_OVERLOAD" not in _codes(res_me)

    # Applying line_only switches marker_style to "none" and keeps line_style
    healed_lo, _ = va.apply_extended_visual_patch(cfg, lo_cand["patch"])
    assert healed_lo["panels"][0]["layers"][0]["series"][0]["marker_style"] == "none"


def test_peakarr_text_audited_pure_arrows_skipped_and_colorbar_clip():
    # Two overlapping PeakArr text labels MUST be caught (previously skipped at validator.py:5044!)
    p1 = _make_vo([30, 30, 45, 38], kind="text", name="PeakArr_1", plain_text="C-C 284.8 eV")
    p2 = _make_vo([36, 31, 51, 39], kind="text", name="PeakArr_2", plain_text="C-O 286.2 eV")
    res_ov = _make_snapshot_audit(p1, p2)
    assert "ERR_VISUAL_TEXT_OVERLAP" in _codes(res_ov)

    # Single PeakArr text label hitting curve -> WARN_VISUAL_LABEL_DATA_COLLISION
    p_hit = _make_vo([45, 38, 60, 48], kind="text", name="PeakArr_Hit", plain_text="G-band")
    res_hit = _make_snapshot_audit(p_hit)
    assert "WARN_VISUAL_LABEL_DATA_COLLISION" in _codes(res_hit)

    # Pure non-text vector arrow lines stay excluded (zero false positives)
    arr1 = _make_vo([30, 30, 45, 38], kind="arrow", name="PeakArr_Line1", plain_text="")
    arr2 = _make_vo([32, 31, 47, 39], kind="arrow", name="PeakArr_Line2", plain_text="")
    circ = _make_vo([45, 38, 55, 48], kind="shape", name="Circ_1", plain_text="")
    res_vec = _make_snapshot_audit(arr1, arr2, circ)
    assert not _codes(res_vec)

    # Colorbar SPECTRUM1 clipping outside right page edge -> ERR_VISUAL_COLORBAR_CLIP
    cb_err = _make_vo([95.0, 15.0, 102.0, 75.0], kind="colorscale", name="SPECTRUM1")
    res_cb_err = _make_snapshot_audit(cb_err)
    assert "ERR_VISUAL_COLORBAR_CLIP" in _codes(res_cb_err)
    assert res_cb_err["passed"] is False

    # Colorbar flush against edge -> WARN_VISUAL_COLORBAR_CLIP
    cb_warn = _make_vo([93.0, 15.0, 99.1, 75.0], kind="colorscale", name="SPECTRUM1")
    res_cb_warn = _make_snapshot_audit(cb_warn)
    assert "WARN_VISUAL_COLORBAR_CLIP" in _codes(res_cb_warn)

    # Clean colorbar -> passes cleanly
    cb_ok = _make_vo([85.0, 15.0, 90.0, 75.0], kind="colorscale", name="SPECTRUM1")
    res_cb_ok = _make_snapshot_audit(cb_ok)
    assert "ERR_VISUAL_COLORBAR_CLIP" not in _codes(res_cb_ok)
    assert "WARN_VISUAL_COLORBAR_CLIP" not in _codes(res_cb_ok)


# ---------------------------------------------------------------------------
# 4. Extended auto-heal: multi-corner legend cycling, y_headroom & guardrails
# ---------------------------------------------------------------------------


def test_extended_auto_heal_multi_corner_legend_y_headroom_and_guardrails():
    # Diagonal curve from (0,0) -> (10,10) occupies bottom-left & top-right;
    # upper-left and lower-right are completely clean!
    leg_hit = _make_vo([45, 38, 60, 48], kind="legend", name="Legend", frame=True)
    cfg = {
        "mode": "chart_grammar",
        "legend_style": "corner_upper_right",
        "data": {"source": "raw.csv"},
        "fit": {"model": "linear"},
        "panels": [{"panel_id": "a", "legend_style": "corner_upper_right", "layers": [{"mark": "line_scatter", "series": [{"name": "S", "x": [0, 10], "y": [0, 10]}]}]}],
    }
    orig = copy.deepcopy(cfg)
    aud = _make_snapshot_audit(leg_hit, x=[0.0, 10.0], y=[0.0, 10.0], fig_spec=cfg)
    assert "ERR_VISUAL_LEGEND_COLLISION" in _codes(aud)

    cands = va.build_auto_heal_candidates(cfg, aud)
    leg_styles = [c["patch"].get("legend_style") for c in cands if "legend_style" in c["patch"]]
    assert "interior_top" in leg_styles
    assert "corner_upper_left" in leg_styles
    assert "corner_lower_right" in leg_styles
    assert "shared_band" in leg_styles
    # Must not propose the already-active corner_upper_right alone
    assert not any(c["patch"] == {"legend_style": "corner_upper_right"} for c in cands)
    # Must include y_headroom_pct candidate
    assert any(c["patch"].get("y_headroom_pct") in (18.0, 20.0) for c in cands)

    # Verify apply_extended_visual_patch ignores unsafe/data keys and never mutates cfg
    trial, patch = va.apply_extended_visual_patch(
        cfg,
        {
            "legend_style": "corner_lower_right",
            "y_headroom_pct": 20.0,
            "x_axis": {"rotation": 35},
            "data": {"source": "hacked.csv"},
            "fit": {"model": "hacked"},
            "origin_extension": {"kind": "evil"},
            "marker_every": True,  # bool must be rejected!
        },
    )
    assert cfg == orig
    assert patch == {
        "legend_style": "corner_lower_right",
        "x_axis": {"tick_policy": {"rotation": 35}},
        "y_headroom_pct": 20.0,
    }
    assert trial["data"] == orig["data"]
    assert trial["fit"] == orig["fit"]
    assert "origin_extension" not in trial
    assert trial["panels"][0]["legend_style"] == "corner_lower_right"
    assert trial["panels"][0]["x_axis"]["tick_policy"]["rotation"] == 35
    assert "x_axis.rotation" in va.VISUAL_PATCH_ALLOWED_KEYS
    assert "y_headroom_pct" in va.VISUAL_PATCH_ALLOWED_KEYS
    assert "marker_every" in va.VISUAL_PATCH_ALLOWED_KEYS

    # WARN_DATA_COMPRESSED is NEVER auto-healed
    comp_aud = _make_snapshot_audit(yaxis={"to": 100.0})
    assert "WARN_DATA_COMPRESSED" in _codes(comp_aud)
    assert va.build_auto_heal_candidates(cfg, comp_aud) == []


def test_build_auto_heal_candidates_primary_hint_first_and_breadth_first():
    # (1) Primary aesthetics_hints patch (with extra safe leaves) MUST be emitted first while stripping unsafe keys
    leg_hit = _make_vo([45, 38, 60, 48], kind="legend", name="Legend", frame=True)
    aud_single = _make_snapshot_audit(leg_hit, x=[0.0, 10.0], y=[0.0, 10.0])
    aud_single["aesthetics_hints"][0]["config_patch_hint"].update(
        data={"x_unit": "V"},
        fit={"model": "bad"},
        style_overrides={"typography": {"legend_pt": 9.0, "model": "bad"}},
    )
    cfg_plain = {"mode": "chart_grammar", "style_overrides": {"typography": {"font_family": "Arial"}}}
    cands_single = va.build_auto_heal_candidates(cfg_plain, aud_single)
    assert cands_single[0]["code"] == "ERR_VISUAL_LEGEND_COLLISION"
    assert cands_single[0]["patch"] == {
        "legend_style": "interior_top",
        "style_overrides": {"typography": {"legend_pt": 9.0}},
    }

    # (2) Multi-defect audit MUST order breadth-first across distinct defect codes before secondary legend fallbacks
    fig_yellow = {"panels": [{"layers": [{"series": [{"name": "S", "color": "#FFFF00"}]}]}]}
    aud_both = _make_snapshot_audit(leg_hit, x=[0.0, 10.0], y=[0.0, 10.0], fig_spec=fig_yellow)
    cands_both = va.build_auto_heal_candidates({}, aud_both)
    assert len(cands_both) >= 3
    assert cands_both[0]["code"] == "ERR_VISUAL_LEGEND_COLLISION"
    assert cands_both[0]["patch"] == {"legend_style": "interior_top"}
    assert cands_both[1]["code"] == "WARN_PALETTE_LOW_CONTRAST"
    assert "series_palette" in cands_both[1]["patch"].get("style_overrides", {})
    # Secondary legend fallback (e.g. y_headroom_pct / empty corner) follows in Pass 2
    assert cands_both[2]["code"] == "ERR_VISUAL_LEGEND_COLLISION"


# ---------------------------------------------------------------------------
# 5. Blind Spatial Digest (<=12 lines, compact, actionable for text-only LLMs)
# ---------------------------------------------------------------------------


def test_spatial_digest_content_line_limit_and_size_budget():
    leg_hit = _make_vo([45, 38, 60, 48], kind="legend", name="Legend", frame=True)
    aud = _make_snapshot_audit(
        leg_hit,
        x=[0.0, 10.0],
        y=[0.0, 10.0],
        xaxis={"categories": ["Very long category name"] * 5, "tick_label_pt": 7.0},
    )
    vr = aud["visual_report"]
    assert "spatial_digest" in vr and isinstance(vr["spatial_digest"], str)
    lines = vr["spatial_digest"].splitlines()
    assert 4 <= len(lines) <= 12
    assert len(json.dumps(vr, ensure_ascii=False)) < 2000
    digest = vr["spatial_digest"]
    assert "plot_area=" in digest
    assert "margins" in digest
    assert "Legend:" in digest and "empty_corners:" in digest
    assert "x_crowd=" in digest
    assert "Ink:" in digest
    assert "Patch 1 (" in digest


# ---------------------------------------------------------------------------
# 6. VLM Critic Preset Env Resolution & Secret Redaction
# ---------------------------------------------------------------------------


def test_vlm_critic_preset_env_resolution_and_redaction():
    # Zero-network default
    dflt = va.resolve_vlm_critic_config(None, env={})
    assert dflt["enabled"] is False
    assert dflt["network_required"] is False
    assert dflt["kind"] == "disabled"
    assert dflt["ready"] is False

    # Domestic & global presets: doubao, qwen, glm, gemini, openai_compat
    secret_q = "sk-qwen-secret-token-xyz987654"
    qwen_cfg = va.resolve_vlm_critic_config("qwen:qwen-vl-max", env={"DASHSCOPE_API_KEY": secret_q})
    assert qwen_cfg["enabled"] is True
    assert qwen_cfg["kind"] == "openai_compat"
    assert qwen_cfg["provider"] == "qwen"
    assert qwen_cfg["ready"] is True
    assert qwen_cfg["model"] == "qwen-vl-max"
    assert "dashscope.aliyuncs.com" in qwen_cfg["base_url"]
    assert qwen_cfg["api_key_present"] is True
    assert qwen_cfg["api_key_env"] == "DASHSCOPE_API_KEY"
    assert qwen_cfg["api_key_redacted"] == "[REDACTED]"
    # Raw secret MUST NEVER appear anywhere in the returned config dict
    assert secret_q not in json.dumps(qwen_cfg)

    for spec, env_key, exp_provider, url_sub in (
        ("doubao", "ARK_API_KEY", "doubao", "volces.com"),
        ("glm", "ZHIPUAI_API_KEY", "glm", "bigmodel.cn"),
        ("gemini", "GEMINI_API_KEY", "gemini", "googleapis.com"),
    ):
        sec = f"sk-test-{spec}-123456"
        res = va.resolve_vlm_critic_config(spec, env={env_key: sec})
        assert res["ready"] is True and res["provider"] == exp_provider
        assert url_sub in res["base_url"]
        assert res["api_key_env"] == env_key
        assert res["api_key_redacted"] == "[REDACTED]"
        assert sec not in json.dumps(res)

    # Missing key -> ready=False with actionable missing_env
    miss = va.resolve_vlm_critic_config("openai_compat", env={})
    assert miss["enabled"] is True and miss["ready"] is False and miss["reason"] == "config_missing"
    assert "ORIGINSCI_CRITIC_API_KEY" in miss["missing_env"]

    # Local cmd:... adapter & MCP prohibition
    cmd_ok = va.resolve_vlm_critic_config("cmd:python critic.py", env={})
    assert cmd_ok["kind"] == "cmd" and cmd_ok["network_required"] is False and cmd_ok["ready"] is True
    cmd_mcp = va.resolve_vlm_critic_config("cmd:python critic.py", env={"ORIGINSCI_MCP_CALL": "1"})
    assert cmd_mcp["mcp_forbidden"] is True and cmd_mcp["ready"] is False and cmd_mcp["reason"] == "mcp_cmd_forbidden"

    # redact_vlm_text strips provider env keys and Bearer tokens
    leaked = f"HTTP 401 for key {secret_q} with header Bearer tok-abc-999"
    redacted = va.redact_vlm_text(leaked, env={"DASHSCOPE_API_KEY": secret_q})
    assert secret_q not in redacted and "tok-abc-999" not in redacted
    assert "[REDACTED]" in redacted


# ---------------------------------------------------------------------------
# 7. Domain Workflows Unified Visual QA Hookup (offline + mocked native Origin)
# ---------------------------------------------------------------------------


def test_domain_workflows_all_14_modes_route_through_unified_qa_and_seam():
    src = (SCRIPTS_DIR / "domain_workflows.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    # Must NOT do `from validator import audit_rendered_deliverables` (preserves validator. mock seam)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "validator":
            assert all(a.name != "audit_rendered_deliverables" for a in node.names)

    # Every return inside run_domain_mode goes through _finish (14 modes) and ZERO direct finalize_audit
    run_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run_domain_mode")
    finish_returns = 0
    direct_finalize_calls = 0
    for node in ast.walk(run_fn):
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Call):
            if isinstance(node.value.func, ast.Name) and node.value.func.id == "_finish":
                finish_returns += 1
        if isinstance(node, ast.Attribute) and node.attr == "finalize_audit":
            direct_finalize_calls += 1
    assert finish_returns == 14, f"Expected all 14 domain modes to call _finish(), found {finish_returns}"
    assert direct_finalize_calls == 0


def test_domain_workflow_offline_and_mocked_native_emit_real_visual_report(tmp_path, monkeypatch):
    csv_p = tmp_path / "curve.csv"
    csv_p.write_text("x,y\n0,1\n1,3\n2,6\n3,10\n", encoding="utf-8")

    # (a) Real offline execution (--skip-origin): populates offline_preview_audit + spatial_digest
    out_off = tmp_path / "out_off"
    raw_off = out_off / "raw"
    out_off.mkdir()
    raw_off.mkdir()
    cfg = {
        "mode": "xy_trend",
        "title": "DomainOfflineQA",
        "x_label": "Time (s)",
        "y_label": "Signal (a.u.)",
        "series": [{"name": "SampleA", "file": str(csv_p)}],
    }
    res_off = dw.run_domain_mode(cfg, "xy_trend", out_off, raw_off, skip_origin=True, findings=[])
    assert res_off["status"] == "success"
    assert res_off["execution_mode"] == "offline_preview"
    assert "offline_preview_audit" in res_off
    assert res_off["offline_preview_audit"]["status"] in ("pass", "warn")
    assert res_off["offline_preview_audit"]["files"], "Expected audited raster files in offline_preview_audit"
    assert res_off["rendered_audit"]["status"] == "skipped"
    vr_off = res_off["visual_report"]
    assert "spatial_digest" in vr_off and "fg=" in vr_off["spatial_digest"]
    assert "fg=n/a" not in vr_off["spatial_digest"]  # Real raster ink was measured!
    qa_off = json.loads((out_off / "quality_audit.json").read_text(encoding="utf-8"))
    assert qa_off["visual_report"] == vr_off
    assert "offline_preview_audit" in qa_off

    # (b) Mocked native Origin execution (ZERO real Origin COM!): verifies snapshot + validator. seam
    out_nat = tmp_path / "out_nat"
    raw_nat = out_nat / "raw"
    out_nat.mkdir()
    raw_nat.mkdir()

    def _fake_build_xy(series_list, opju_dest, *, export_dir=None, export_stem="XY", exported_figures_out=None, **_kw):
        opju_p = Path(opju_dest)
        opju_p.write_bytes(b"CPYUA\x00\x00\x00" + b"\x00" * 1024)
        png_p = Path(export_dir) / f"{export_stem}.png"
        im = Image.new("RGB", (320, 240), (255, 255, 255))
        dr = ImageDraw.Draw(im)
        dr.rectangle([50, 30, 280, 190], outline=(0, 0, 0), width=2)
        dr.line([60, 180, 270, 40], fill=(30, 80, 180), width=3)
        im.save(png_p, format="PNG", dpi=(600, 600))
        if isinstance(exported_figures_out, dict):
            exported_figures_out["png"] = str(png_p)
        return str(opju_p)

    @contextmanager
    def _fake_session():
        yield object()

    snap_called = {"count": 0}
    audit_spy = {"calls": 0, "got_snapshot": False}
    real_audit = va.audit_rendered_deliverables

    def _fake_snapshot(_op):
        snap_called["count"] += 1
        return {
            "graphs": [
                {
                    "graph_name": "DomainG",
                    "page_width_in": 4.0,
                    "page_height_in": 3.0,
                    "layers": [
                        {
                            "layer_num": 1,
                            "rect_page_pct": [15.0, 12.0, 72.0, 66.0],
                            "axes": {
                                "x": {"from": 0.0, "to": 3.0, "scale": "linear", "invert": False, "tick_label_pt": 7.0},
                                "y": {"from": 0.0, "to": 10.0, "scale": "linear", "invert": False, "tick_label_pt": 7.0},
                            },
                            "plots": [{"name": "SampleA", "x": [0.0, 3.0], "y": [1.0, 10.0], "connect": True}],
                            "visual_objects": [
                                _make_vo([45, 38, 60, 48], kind="legend", name="Legend", frame=True),
                            ],
                        }
                    ],
                }
            ]
        }

    def _spy_audit(*args, **kwargs):
        audit_spy["calls"] += 1
        if kwargs.get("opju_snapshot"):
            audit_spy["got_snapshot"] = True
        return real_audit(*args, **kwargs)

    monkeypatch.setattr(ob, "build_xy_trend_opju", _fake_build_xy)
    monkeypatch.setattr(ob, "origin_session", _fake_session)
    monkeypatch.setattr(ob, "open_working_project", lambda _op, _p, readonly=False: None)
    monkeypatch.setattr(ob, "snapshot_origin_project", _fake_snapshot)
    monkeypatch.setattr(va, "audit_rendered_deliverables", _spy_audit)

    cfg_nat = {
        **cfg,
        "title": "DomainNativeQA",
        "export": {"formats": ["png"], "dpi": 600, "build_opju": True},
    }
    res_nat = dw.run_domain_mode(cfg_nat, "xy_trend", out_nat, raw_nat, skip_origin=False, findings=[])
    assert snap_called["count"] == 1
    assert audit_spy["calls"] == 1 and audit_spy["got_snapshot"] is True
    assert "rendered_audit" in res_nat
    assert "ERR_VISUAL_LEGEND_COLLISION" in _codes(res_nat["rendered_audit"])
    assert res_nat["visual_report"]["verdict"] == "fail"
    assert "COLLIDES" in res_nat["visual_report"]["spatial_digest"]
    assert res_nat["status"] == "error"
