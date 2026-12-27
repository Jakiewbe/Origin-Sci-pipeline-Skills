"""Regression tests for v9.6.1 real-world plotting & MCP friction optimizations."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
INTEGRATIONS_DIR = REPO_ROOT / "integrations"
for _p in (str(SCRIPTS_DIR), str(INTEGRATIONS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import origin_builder as ob  # noqa: E402
import origin_compat as oc  # noqa: E402
import origin_edit_engine as oee  # noqa: E402
import run_pipeline as rp  # noqa: E402
import validator as va  # noqa: E402


def test_mcp_normalize_benign_leading_dot_slash_and_block_traversal():
    """Benign leading './' from CLI propose configs must work, while '..', internal '.', and abs paths stay blocked."""
    pytest.importorskip("mcp")
    import originsci_mcp.server as srv  # noqa: E402

    assert srv._normalize_safe_rel_segments("./data.csv", label="data_path") == ("data.csv", ["data.csv"])
    assert srv._normalize_safe_rel_segments("./sub/fig2.csv", label="data_path") == ("sub/fig2.csv", ["sub", "fig2.csv"])
    assert srv._normalize_safe_rel_segments(".\\sub\\fig2.csv", label="data_path") == ("sub/fig2.csv", ["sub", "fig2.csv"])

    for bad in ("..", ".", "./", "../secret.csv", "a/../b.csv", "a/./b.csv", "a//b.csv", "/abs/x.csv", "C:/abs/x.csv"):
        with pytest.raises(srv.McpToolError) as exc_info:
            srv._normalize_safe_rel_segments(bad, label="data_path")
        assert exc_info.value.code == "ERR_PATH_OUTSIDE_ROOT", (bad, exc_info.value.code)


def test_mcp_not_configured_error_includes_actionable_init_hint(monkeypatch):
    pytest.importorskip("mcp")
    import originsci_mcp.server as srv  # noqa: E402

    monkeypatch.setenv("ORIGINSCI_MCP_INPUT_ROOT", "")
    monkeypatch.setenv("ORIGINSCI_MCP_NO_SAVED_ENV", "1")
    with pytest.raises(srv.McpToolError) as exc_info:
        srv._input_roots()
    assert exc_info.value.code == "ERR_MCP_NOT_CONFIGURED"
    assert "originsci-mcp init" in exc_info.value.detail


def test_legend_collision_prefers_clean_empty_corner_when_already_at_interior_top():
    """Historical fig3_raman_multi regression: when legend already sits at interior_top and collides,
    auto-heal must immediately prioritize verified clean empty corners and shared_band within 2 rounds."""
    aud = {
        "blocking_errors": [
            {
                "code": "ERR_VISUAL_LEGEND_COLLISION",
                "detail": "Graph1.L1: legend 'Legend' covers 'Annealed 900C' at page x=34-69%, y=15-34%.",
            }
        ],
        "findings": [
            {
                "level": "error",
                "code": "ERR_VISUAL_LEGEND_COLLISION",
                "detail": "Graph1.L1: legend 'Legend' covers 'Annealed 900C' at page x=34-69%, y=15-34%.",
            }
        ],
        "aesthetics_hints": [
            {
                "code": "ERR_VISUAL_LEGEND_COLLISION",
                "action": "Move the legend to interior_top or an empty corner.",
                "config_patch_hint": {"legend_style": "interior_top"},
            }
        ],
        "spatial_metrics": {
            "legend": {"name": "Legend", "bbox": [33.9, 14.5, 68.9, 34.0], "collides": True},
            "empty_corners": [
                {"corner": "corner_upper_left", "hits": 0, "density": 0.0062, "clean": True},
                {"corner": "corner_upper_right", "hits": 0, "density": 0.0093, "clean": True},
                {"corner": "corner_lower_right", "hits": 1, "density": 0.1172, "clean": False},
            ],
        },
        "visual_report": {"score": 92},
    }
    cands = va.build_auto_heal_candidates({"mode": "chart_grammar"}, aud)
    assert len(cands) >= 3
    assert cands[0]["patch"] == {"legend_style": "corner_upper_left"}
    assert cands[1]["patch"] == {"legend_style": "shared_band"}
    assert cands[2]["patch"] == {"legend_style": "corner_upper_right"}


def test_single_build_auto_heal_fast_path_avoids_redundant_second_render(tmp_path):
    """When draft_gate passes cleanly on round 0, _run_grammar_mode must invoke render_figure_spec_origin ONCE, not twice."""
    csv_p = tmp_path / "curves.csv"
    csv_p.write_text("X,Y\n0,1\n1,2\n2,3\n", encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    cfg = {
        "mode": "chart_grammar",
        "title": "FastPathSingleBuild",
        "output_dir": str(out_dir),
        "data": {"source": str(csv_p), "x": "X", "y": "Y", "mark": "line"},
        "export": {"formats": ["tif"], "dpi": 300, "compression": "lzw", "crop": "page"},
    }
    call_count = {"n": 0}
    fake_tif = out_dir / "FastPathSingleBuild.tif"
    fake_opju = out_dir / "FastPathSingleBuild.opju"

    def fake_render(fig_spec, out_dir, out_opju=None, export_images=True, export_pdf=None, *, origin_extension=None, draft_gate=None):
        call_count["n"] += 1
        assert draft_gate is not None
        d_png = Path(draft_gate["draft_dir"]) / "draft.png"
        d_png.write_bytes(b"PNG")
        aud_d, finalize_now = draft_gate["audit_and_decide"]([str(d_png)], {"primary_graph": "Graph1", "graphs": []})
        assert finalize_now is True
        from PIL import Image

        Image.new("RGB", (32, 32), color=(255, 255, 255)).save(fake_tif, format="TIFF", compression="tiff_lzw", dpi=(300, 300))
        fake_opju.write_bytes(b"CPYUA" + b"\x00" * 600)
        return {
            "opju": str(fake_opju),
            "primary_figures": {"tif": str(fake_tif)},
            "panel_figures": {},
            "all_exported_files": [str(fake_tif)],
            "graph_pages": ["Graph1"],
            "opju_snapshot": {"primary_graph": "Graph1", "graphs": []},
            "origin_compat": {"warnings": []},
            "draft_only": False,
            "draft_audit": aud_d,
            "finalized_in_place": True,
        }

    clean_audit = {
        "status": "pass",
        "passed": True,
        "passed_file_integrity": True,
        "blocking_errors": [],
        "warnings": [],
        "findings": [],
        "aesthetics_hints": [],
        "visual_report": {"score": 100, "verdict": "pass", "subscores": {}},
    }

    with (
        mock.patch.object(ob, "shared_origin_session", side_effect=lambda *a, **k: mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *e: None)),
        mock.patch.object(ob, "get_shared_origin_session_stats", return_value={"cold_starts": 1, "reuses": 1}),
        mock.patch.object(rp.origin_renderer, "render_figure_spec_origin", new=fake_render),
        mock.patch.object(va, "audit_rendered_deliverables", return_value=clean_audit),
    ):
        res = rp._run_grammar_mode(cfg, out_dir, out_dir, False, [], auto_heal=2)

    assert res["status"] == "success", res
    assert res["opju"] == str(fake_opju)
    assert call_count["n"] == 1, f"Expected single build, got {call_count['n']} calls"


def test_safe_origin_exit_drains_owned_pids():
    """_safe_origin_exit must wait briefly until owned headless Origin64.exe PIDs disappear."""
    fake_op = mock.MagicMock()
    fake_op.po = True
    poll_seq = iter([[2336, 99999], [2336, 99999], [2336]])

    with mock.patch.object(oc, "list_origin_process_pids", side_effect=lambda: next(poll_seq, [2336])):
        err = ob._safe_origin_exit(fake_op, owned_pids={99999}, drain_timeout_sec=1.0)
    assert err is None
    assert fake_op.exit.called


def test_fatal_com_error_detects_originext_system_error():
    """OriginExt C++ wrapper SystemError ('returned a result with an exception set') must trigger COM recovery."""
    fake_op = mock.MagicMock()
    fake_op.po = True
    exc = SystemError("<function GraphPage.GetWidth at 0x123> returned a result with an exception set")
    assert ob._is_fatal_origin_com_error(exc, fake_op) is True
    assert ob._is_fatal_origin_com_error(ValueError("bad column name"), fake_op) is False


def test_inspect_view_exposes_flat_editable_targets(tmp_path):
    """inspect_edit_project must expose flat editable_targets with plan-edit-ready `current` maps."""
    sys.path.insert(0, str(REPO_ROOT / "tests" / "originsci_edit"))
    import _wk_fixture as fx  # noqa: E402

    ws, src = fx.make_workspace(tmp_path / "ws_flat", legend_editable=True, axes_editable=True, workspace_id="wsflat")
    view = oee.inspect_edit_project(src, ws)
    targets = view.get("editable_targets")
    assert isinstance(targets, list) and len(targets) >= 3
    kinds = {t["kind"] for t in targets}
    assert {"plot", "legend", "axis"}.issubset(kinds)
    ax_t = next(t for t in targets if t["kind"] == "axis" and t.get("axis") == "x")
    assert "title_text" in ax_t["current"]
    assert "limits" in ax_t["current"]
    pl_t = next(t for t in targets if t["kind"] == "plot")
    assert "line_color" in pl_t["current"]
    assert "line_width_pt" in pl_t["current"]
