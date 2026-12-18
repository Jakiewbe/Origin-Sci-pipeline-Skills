"""Offline checks for the same configurations used to render the README gallery."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from examples.discipline_gallery import configurations, ot
import chart_grammar as cg


@pytest.mark.parametrize("name", configurations())
def test_discipline_style_reaches_compiled_series(name):
    cfg = configurations()[name]
    assert cfg["style_preset"] in ot.DISCIPLINE_STYLES
    spec = cg.compile_config_to_figure_spec(cfg)
    palette = spec.theme["series_palette"]
    assert spec.theme["preset_id"] == cfg["style_preset"]
    assert spec.panels[0].layers[0].series[0].color == palette[0]
    if name == "geoscience":
        assert [p.layers[0].series[0].color for p in spec.panels] == palette[:3]
        assert all(p.y1_axis.invert for p in spec.panels)
    if name == "pharmacology":
        panel = spec.panels[0]
        assert [s.color for s in panel.layers[0].series] == [palette[0]] * 2 + [palette[1]] * 2
        assert [g.color for g in panel.guides if g.meta.get("guide_role") == "ic50_drop"] == palette[:2]
        assert [f["color"] for f in panel.meta["curve_fits"]] == palette[:2]
    if name == "electrochem":
        x = spec.panels[0].layers[0].series[0].x
        assert x[0] == x[-1] == -0.5 and max(x) == 0.8
    if name == "spectroscopy":
        assert all(max(s.y) == 1 for s in spec.panels[0].layers[0].series)


def test_gallery_covers_presets_and_preserves_explicit_colors():
    configs = configurations()
    assert {cfg["style_preset"] for cfg in configs.values()} == set(ot.DISCIPLINE_STYLES)
    cfg = configs["geoscience"]
    cfg["tracks"][1]["color"] = "#123456"
    spec = cg.compile_config_to_figure_spec(cfg)
    assert spec.panels[1].layers[0].series[0].color == "#123456"
    assert "_preset_palette" not in ot.load_theme("style_arial_clean")


def test_single_fit_preserves_top_level_color_on_points_curve_and_guide():
    cfg = configurations()["pharmacology"]
    sample = cfg.pop("series")[0]
    cfg.update(x=sample["x"], y=sample["y"], color="#123456")
    panel = cg.compile_config_to_figure_spec(cfg).panels[0]
    assert [s.color for s in panel.layers[0].series] == ["#123456", "#123456"]
    assert [g.color for g in panel.guides if g.meta.get("guide_role") == "ic50_drop"] == ["#123456"]


def test_track_color_can_be_overridden_by_unnamed_nested_series():
    cfg = configurations()["geoscience"]
    track = cfg["tracks"][1]
    track["color"] = "#112233"
    track["series"] = [{"x": track["x"], "color": "#123456"}, {"x": track["x"]}]
    panel = cg.compile_config_to_figure_spec(cfg).panels[1]
    assert [s.color for s in panel.layers[0].series] == ["#123456", "#112233"]


def test_transistor_sweeps_agree_at_all_nine_shared_bias_points():
    left, right = cg.compile_config_to_figure_spec(configurations()["semiconductor"]).panels
    assert left.y1_axis.limits == right.y1_axis.limits
    assert left.y1_axis.label and not right.y1_axis.label
    for transfer, vd in zip(left.layers[0].series, (0.5, 1, 3), strict=True):
        for output, vg in zip(right.layers[0].series, (2, 3, 4), strict=True):
            assert transfer.y[transfer.x.index(vg)] == output.y[output.x.index(vd)]
            assert output.y[0] == 0


def test_gallery_roc_has_visible_edges_and_neutral_reference():
    panel = cg.compile_config_to_figure_spec(configurations()["ai_classification"]).panels[0]
    first, second, chance = panel.layers[0].series
    assert first.line_style != second.line_style
    assert chance.meta["is_chance_line"] and chance.color == "#888888"
    for axis in (panel.x_axis, panel.y1_axis):
        assert axis.limits[0] < 0 and axis.limits[1] > 1
    for series in (first, second):
        assert 0.5 < series.meta["auroc"] < 1.0
        assert min(series.x + series.y) == 0 and max(series.x + series.y) == 1


def test_violin_brackets_clear_the_rendered_upper_tail():
    panel = cg.compile_config_to_figure_spec(configurations()["biomedicine"]).panels[0]
    brackets = sorted(g.value for g in panel.guides if g.kind == "sig_bracket")
    # Origin 2024 renders the orange violin tip near 1.70 on this fixture.
    assert len(brackets) == 3 and brackets[0] > 1.74
    assert min(b - a for a, b in zip(brackets, brackets[1:])) > 0.09
