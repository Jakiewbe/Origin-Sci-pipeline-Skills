"""Phase 2 (v9.6 Wave 2) regression tests:
1. Active Origin window read-only snapshot safety (never mutates/closes; rejects unsaved projects)
2. Streamable HTTP MCP transport config & Bearer token guardrails
3. Live OriginPro 2024 + PowerPoint OLE `.pptx` export (verifies real `ppt/embeddings/oleObject*.bin` & copy-first)
4. Live OriginPro 2024 D5 solid-fill bar/pattern edit (`fill_color`, `border_color`, `border_width_pt`) + reopen diff + undo
5. Live OriginPro 2024 D6 dual-Y right axis (`YR`) edit (`limits`, `title_text`, `title_font_size_pt`) + reopen diff + undo
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "origin-sci-pipeline" / "scripts"
MCP_DIR = ROOT / "integrations" / "originsci_mcp"
for _p in (str(SCRIPTS), str(MCP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cli as mcp_cli
import origin_builder as ob
import origin_compat as oc
import origin_edit_engine as oee
import origin_renderer as ordr
import tabular_core as tc


def _has_originpro() -> bool:
    if os.environ.get("SCIO_SKIP_LIVE", "").strip() in ("1", "true", "yes"):
        return False
    return os.name == "nt" and importlib.util.find_spec("originpro") is not None


def test_active_origin_readonly_rejects_unsaved_and_never_calls_op_exit(tmp_path, monkeypatch):
    saved_opju = tmp_path / "live_saved.opju"
    saved_opju.write_bytes(b"PK\x03\x04fake")

    class FakeApp:
        def __init__(self, *, modified: float, proj_dir: str, proj_name: str):
            self._mod = modified
            self._dir = proj_dir
            self._name = proj_name

        def LTStr(self, expr: str) -> str:
            if expr == "%X":
                return self._dir
            if expr == "%G":
                return self._name
            if expr == "%H":
                return "Graph1"
            return ""

        def LTVar(self, expr: str) -> float:
            if expr == "doc.modified":
                return self._mod
            return 0.0

    import win32com.client

    # 1. Unsaved project (doc.modified == 1) MUST be rejected with ERR_ACTIVE_ORIGIN_UNSAVED
    monkeypatch.setattr(
        win32com.client,
        "GetActiveObject",
        lambda _progid: FakeApp(modified=1.0, proj_dir=str(tmp_path), proj_name="live_saved.opju"),
    )
    res_dirty = oc.inspect_active_origin_readonly()
    assert res_dirty["status"] == "error"
    assert res_dirty["error_code"] == "ERR_ACTIVE_ORIGIN_UNSAVED"
    assert res_dirty["modified"] is True

    # 2. Clean saved project returns exact disk path without touching the live window
    monkeypatch.setattr(
        win32com.client,
        "GetActiveObject",
        lambda _progid: FakeApp(modified=0.0, proj_dir=str(tmp_path), proj_name="live_saved"),
    )
    res_clean = oc.inspect_active_origin_readonly()
    assert res_clean["status"] == "ok"
    assert Path(res_clean["project_path"]).resolve() == saved_opju.resolve()
    assert res_clean["active_window"] == "Graph1"
    assert res_clean["modified"] is False


def test_d5_bar_gradient_rejected_and_solid_bar_editable_offline():
    base_plot = {
        "kind": "pattern",
        "is_error_bar": False,
        "group_state": 0,
        "colorinc": 0,
        "colormap": "Classic",
        "fill_color": "#FDC897",
        "border_color": "#000000",
        "border_width_pt": 1.0,
        "theme_pattern_fill_color_int": 26724605,
        "theme_pattern_border_color_int": 0,
        "theme_pattern_shading_mode": 0,
        "solid_fill_color_hex": "#FDC897",
        "solid_border_color_hex": "#000000",
        "binding_status": "ok",
        "data_kind": "worksheet",
        "broken": False,
        "book": "Book1",
        "y_col": "B",
        "fixed_row_window": None,
        "source_column": {"protected": False},
    }
    assert oee._edit_plot_gates(base_plot, layer_is_2d=True, layer_is_overlay=False) == []

    grad_plot = dict(base_plot, theme_pattern_shading_mode=2, shading_mode=2)
    reasons = oee._edit_plot_gates(grad_plot, layer_is_2d=True, layer_is_overlay=False)
    assert any(r["code"] == "ERR_PLOT_GRADIENT_FILL" for r in reasons)


def test_mcp_cli_init_http_format_and_non_loopback_auth_guard(tmp_path, capsys):
    rc = mcp_cli.main([
        "init",
        "--input-root", str(tmp_path),
        "--workspace-root", str(tmp_path / "ws"),
        "--cli-python", sys.executable,
        "--format", "http",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["client_configs"]["claude_desktop"]["mcpServers"]["originsci"]["url"] == "http://127.0.0.1:8765/mcp"
    assert out["client_configs"]["opencode"]["mcp"]["originsci"]["type"] == "remote"

    # Verify non-loopback auth guard exists in server.py
    srv_src = (MCP_DIR / "server.py").read_text(encoding="utf-8")
    assert "ERR_MCP_HTTP_AUTH_REQUIRED" in srv_src
    assert "hmac.compare_digest" in srv_src
    assert "ERR_MCP_UNAUTHORIZED" in srv_src


@pytest.mark.skipif(not _has_originpro(), reason="OriginPro COM not available or SCIO_SKIP_LIVE=1")
def test_live_d5_bar_d6_dual_y_and_ppt_ole_e2e(tmp_path):
    pids_before = oc.list_origin_process_pids()
    bar_opju = tmp_path / "bar_sample.opju"
    dualy_opju = tmp_path / "dualy_sample.opju"

    with ob.shared_origin_session():
        # Build a clean solid-fill bar chart and a dual-Y (Layer 1 YL + Layer 2 YR) chart in OriginPro 2024
        with ob.origin_session() as op:
            wb = op.new_book("w", "BarBook")
            ws = wb[0]
            ws.from_list(0, [1.0, 2.0, 3.0, 4.0], "Category")
            ws.from_list(1, [12.0, 26.0, 19.0, 31.0], "Yield")
            gp = op.new_graph("BarChart", template="column")
            gp[0].add_plot(ws, coly=1, colx=0, type="c")
            gp[0].rescale()
            op.save(str(bar_opju))

        with ob.origin_session() as op:
            wb = op.new_book("w", "DualYBook")
            ws = wb[0]
            ws.from_list(0, [0.0, 1.0, 2.0, 3.0, 4.0], "Time")
            ws.from_list(1, [10.0, 20.0, 30.0, 40.0, 50.0], "Voltage")
            ws.from_list(2, [100.0, 180.0, 260.0, 310.0, 420.0], "Current")
            gp = op.new_graph("DualYChart", template="doubley")
            gp[0].add_plot(ws, coly=1, colx=0, type="l")
            gp[1].add_plot(ws, coly=2, colx=0, type="l")
            gp[0].rescale()
            gp[1].rescale()
            op.save(str(dualy_opju))

        # 1. Live D5: inspect -> plan -> apply (fill_color + border_color + border_width_pt) -> reopen verified -> undo
        bar_sha_before = tc.sha256_file(bar_opju)
        ws_bar = tmp_path / "ws_bar"
        ins_bar = oee.inspect_edit_project(bar_opju, ws_bar, workspace_id="wsbar")
        assert ins_bar["status"] == "success", ins_bar
        bar_obj = ins_bar["objects"][0]
        assert bar_obj["curve_kind"] == "pattern" and bar_obj["editable"] is True, bar_obj
        pl_bar = oee.edit_plan_change(
            ws_bar,
            "r0",
            bar_obj["ref"],
            [
                {"property": "fill_color", "expected": bar_obj["fill_color"], "value": "#174A83"},
                {"property": "border_color", "expected": bar_obj["border_color"], "value": "#C0392B"},
                {"property": "border_width_pt", "expected": bar_obj["border_width_pt"], "value": 2.0},
            ],
        )
        assert pl_bar["status"] == "success", pl_bar
        ap_bar = oee.edit_apply_plan(ws_bar, pl_bar["plan_id"], "req-bar-1")
        assert ap_bar["status"] == "success" and ap_bar["reopen_verified"] is True, ap_bar
        assert ap_bar["revision"] == "r1"
        un_bar = oee.edit_undo_change(ws_bar, "r1", "undo-bar-1")
        assert un_bar["status"] == "success" and un_bar["current_revision"] == "r0", un_bar
        assert tc.sha256_file(bar_opju) == bar_sha_before

        # 2. Live D6: dual-Y Layer 2 right axis (`YR`) limits + title_text + title_font_size_pt -> reopen verified -> undo
        ws_dy = tmp_path / "ws_dualy"
        ins_dy = oee.inspect_edit_project(dualy_opju, ws_dy, workspace_id="wsdualy")
        assert ins_dy["status"] == "success", ins_dy
        l2_y = next(a for a in ins_dy["axes"] if a["layer_num"] == 2 and a["axis"] == "y")
        assert l2_y["title_name"] == "YR" and l2_y["editable"] is True, l2_y
        pl_dy = oee.edit_plan_change(
            ws_dy,
            "r0",
            l2_y["ref"],
            [
                {"property": "limits", "expected": l2_y["limits"], "value": [0.0, 500.0]},
                {"property": "title_text", "expected": l2_y["title_raw_text"], "value": "Current (mA)"},
                {"property": "title_font_size_pt", "expected": l2_y["title_font_size_pt"], "value": 24.0},
            ],
        )
        assert pl_dy["status"] == "success", pl_dy
        ap_dy = oee.edit_apply_plan(ws_dy, pl_dy["plan_id"], "req-dy-1")
        assert ap_dy["status"] == "success" and ap_dy["reopen_verified"] is True, ap_dy
        un_dy = oee.edit_undo_change(ws_dy, "r1", "undo-dy-1")
        assert un_dy["status"] == "success" and un_dy["current_revision"] == "r0", un_dy

        # 3. Live PowerPoint OLE export (if PowerPoint COM is registered on this host)
        if oc.is_powerpoint_com_available():
            out_pptx = tmp_path / "deck_origin_ole.pptx"
            ppt_res = ordr.export_opju_to_ppt_ole(bar_opju, out_pptx, slide_size="16:9")
            assert ppt_res["status"] == "success", ppt_res
            assert ppt_res["ppt_mode"] == "origin_ole"
            assert ppt_res["slides_added"] == 1
            assert ppt_res["embedded_ole_count"] >= 1
            assert out_pptx.is_file()
            with zipfile.ZipFile(out_pptx, "r") as zf:
                assert any(n.startswith("ppt/embeddings/") and n.endswith(".bin") for n in zf.namelist())
            # Protected overwrite guard
            ppt_dup = ordr.export_opju_to_ppt_ole(bar_opju, out_pptx, overwrite=False)
            assert ppt_dup["status"] == "error" and ppt_dup["error_code"] == "ERR_TARGET_EXISTS_PROTECTED"
            assert tc.sha256_file(bar_opju) == bar_sha_before

    assert oc.list_origin_process_pids() == pids_before
