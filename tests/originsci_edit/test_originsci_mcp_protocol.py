"""MCP stdio protocol tests for `integrations/originsci_mcp/server.py` (raw JSON-RPC client, no SDK in the client).

Run:  <py311> -B -m unittest tests.originsci_edit.test_originsci_mcp_protocol -v
Requires ORIGINSCI_MCP_PYTHON (an interpreter with `mcp==2.3.0`) for the server; the native flow additionally
requires ORIGINSCI_PYTHON (or the test interpreter) to import originpro for the CLI subprocess.
"""
from __future__ import annotations

import base64
import copy
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
from mcp_stdio_client import McpRpcError, StdioMcpClient, text_payload  # noqa: E402

SERVER_PY = REPO_ROOT / "integrations" / "originsci_mcp" / "server.py"


def _mcp_python() -> str | None:
    env = os.environ.get("ORIGINSCI_MCP_PYTHON", "").strip()
    if env and Path(env).is_file():
        return env
    return None


def _cli_python() -> str | None:
    env = os.environ.get("ORIGINSCI_PYTHON", "").strip()
    if env and Path(env).is_file():
        return env
    try:
        import originpro  # noqa: F401

        return sys.executable
    except Exception:
        return None


def _server_cmd() -> list[str]:
    mcp_py = _mcp_python()
    assert mcp_py, "ORIGINSCI_MCP_PYTHON not set"
    return [mcp_py, "-B", str(SERVER_PY)]


class _McpBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if _mcp_python() is None:
            raise unittest.SkipTest("ORIGINSCI_MCP_PYTHON (mcp==2.3.0 interpreter) is not configured")
        cls.tmp = Path(tempfile.mkdtemp(prefix="originsci_mcp_proto_"))
        cls.input_root = cls.tmp / "input"
        cls.ws_root = cls.tmp / "workspaces"
        cls.input_root.mkdir(parents=True)
        cls.ws_root.mkdir(parents=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _start(self, *, cli_python: str | None = None, persistent_worker: str | None = None) -> StdioMcpClient:
        env = dict(os.environ)
        env["ORIGINSCI_MCP_INPUT_ROOT"] = str(self.input_root)
        env["ORIGINSCI_MCP_WORKSPACE_ROOT"] = str(self.ws_root)
        env["ORIGINSCI_MCP_NO_SAVED_ENV"] = "1"
        if persistent_worker is not None:
            env["ORIGINSCI_MCP_PERSISTENT_WORKER"] = persistent_worker
        cp = cli_python or _cli_python()
        if cp:
            env["ORIGINSCI_PYTHON"] = cp
        return StdioMcpClient(_server_cmd(), env=env, cwd=str(REPO_ROOT))


class TestMcpProtocolAndGuardrails(_McpBase):
    def test_01_handshake_and_tool_enumeration(self):
        c = self._start()
        try:
            init = c.initialize()
            self.assertEqual(init.get("protocolVersion"), "2025-06-18")
            self.assertEqual((init.get("serverInfo") or {}).get("name"), "originsci")
            self.assertIn("tools", (init.get("capabilities") or {}))
            tools = c.list_tools()
            names = sorted(t["name"] for t in tools)
            self.assertEqual(
                names,
                [
                    "apply_edit",
                    "audit_opju",
                    "audit_paper",
                    "export_compose",
                    "export_ppt",
                    "extract_style",
                    "inspect_data",
                    "inspect_project",
                    "list_plot_catalog",
                    "plan_edit",
                    "preview_graph",
                    "propose_plot",
                    "render_batch",
                    "render_plot",
                    "scaffold_plot_config",
                    "sync_layout",
                    "undo_edit",
                    "validate_plot_config",
                ],
            )
            by_name = {t["name"]: t for t in tools}
            self.assertEqual(
                sorted((by_name["plan_edit"]["inputSchema"].get("required") or [])),
                ["base_revision", "target_ref", "workspace_id"],
            )
            pl_props = (by_name["plan_edit"]["inputSchema"].get("properties") or {})
            self.assertIn("changes", pl_props)
            self.assertIn("copy_from", pl_props)
            ch_def = ((by_name["plan_edit"]["inputSchema"].get("$defs") or {}).get("ChangeItem") or {})
            self.assertEqual(sorted(ch_def.get("required") or []), ["expected", "property", "value"])
            self.assertIn("plot_job_id", (by_name["inspect_project"]["inputSchema"].get("properties") or {}))
            self.assertEqual(
                sorted((by_name["apply_edit"]["inputSchema"].get("required") or [])),
                ["plan_id", "request_id", "workspace_id"],
            )
            # JSON-RPC error for unknown method (protocol level, not a tool error)
            with self.assertRaises(McpRpcError) as ctx:
                c.request("does/not_exist", {})
            self.assertEqual(ctx.exception.code, -32601)
        finally:
            c.close()

    def test_02_path_confinement_and_unknown_fields(self):
        # put a sentinel file outside the input root that must never be readable
        outside = self.tmp / "secret.opju"
        outside.write_bytes(b"SECRET")
        c = self._start()
        try:
            c.initialize()
            # traversal, absolute, drive-relative, wrong extension, missing file
            for bad in ("../secret.opju", str(outside), "C:/Windows/win.ini", "notes.txt", "nope.opju", "a\\..\\b.opju"):
                res = c.call_tool("inspect_project", {"project_path": bad})
                self.assertTrue(res.get("isError"), bad)
                pay = text_payload(res)
                self.assertEqual(pay.get("status"), "error", bad)
                self.assertIn(pay.get("error_code"), ("ERR_PATH_OUTSIDE_ROOT", "ERR_INVALID_ARGUMENT", "ERR_SOURCE_NOT_FOUND"), bad)
            # unknown workspace id rejected
            res = c.call_tool("preview_graph", {"workspace_id": "nosuch_ws", "revision": "r0", "page_ref": "r0-g1"})
            self.assertTrue(res.get("isError"))
            self.assertEqual(text_payload(res)["error_code"], "ERR_WORKSPACE_MISSING")
            # invalid workspace id characters (including trailing dot on Windows)
            for bad_ws in ("../escape", "ws-trailing."):
                res = c.call_tool("inspect_project", {"workspace_id": bad_ws})
                self.assertTrue(res.get("isError"), bad_ws)
                self.assertIn(text_payload(res)["error_code"], ("ERR_INVALID_ARGUMENT", "ERR_PATH_OUTSIDE_ROOT"), bad_ws)
            # trailing-dot request_id is allowed for legacy receipt replay (fails on missing workspace, not ERR_INVALID_ARGUMENT)
            res_dot_rid = c.call_tool("undo_edit", {"workspace_id": "nosuch_ws", "expect_current_revision": "r1", "request_id": "undo-1."})
            self.assertTrue(res_dot_rid.get("isError"))
            self.assertEqual(text_payload(res_dot_rid)["error_code"], "ERR_WORKSPACE_MISSING", text_payload(res_dot_rid))
            # unknown extra argument must be rejected before any CLI call
            res = c.call_tool("plan_edit", {
                "workspace_id": "nosuch_ws", "base_revision": "r0", "target_ref": "r0-g1-l1-p1",
                "changes": [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
                "shell": "whoami",
            })
            self.assertTrue(res.get("isError"))
            self.assertEqual(text_payload(res)["error_code"], "ERR_UNKNOWN_FIELD")
            # workspace_id-only inspect must re-check source.path against authorized input roots
            escaped_ws = self.ws_root / "escapedws"
            escaped_ws.mkdir(parents=True, exist_ok=True)
            (escaped_ws / "workspace.json").write_text(
                json.dumps({"schema_version": 1, "workspace_id": "escapedws", "source": {"path": str(outside)}}),
                encoding="utf-8",
            )
            res_esc = c.call_tool("inspect_project", {"workspace_id": "escapedws"})
            self.assertTrue(res_esc.get("isError"))
            self.assertEqual(text_payload(res_esc)["error_code"], "ERR_PATH_OUTSIDE_ROOT")
            # unknown tool
            res = c.call_tool("run_shell", {"cmd": "whoami"})
            self.assertTrue(res.get("isError"))
        finally:
            c.close()

    def test_03_single_flight_lock_returns_busy(self):
        ws = self.ws_root / "lockws"
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "workspace.json").write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
        c = self._start()
        held = False
        try:
            c.initialize()
            import msvcrt

            fd = os.open(str(self.ws_root / ".mcp_native_op.lock"), os.O_RDWR | os.O_CREAT, 0o600)
            if os.fstat(fd).st_size < 1:
                os.write(fd, b"\0")
            os.lseek(fd, 0, 0)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            held = True
            # mutating native edit tool MUST respect .mcp_native_op.lock -> ERR_MCP_BUSY
            res_busy = c.call_tool(
                "apply_edit",
                {"workspace_id": "lockws", "plan_id": "pl-0123456789abcdef", "request_id": "lock-req-1"},
            )
            self.assertTrue(res_busy.get("isError"))
            pay = text_payload(res_busy)
            self.assertEqual(pay["error_code"], "ERR_MCP_BUSY", pay)
            # read-only / offline tools MUST NOT be blocked by the native lock
            res_pv = c.call_tool("preview_graph", {"workspace_id": "lockws", "revision": "r0", "page_ref": "r0-g1"})
            self.assertNotEqual(text_payload(res_pv).get("error_code"), "ERR_MCP_BUSY")
            res_cat = c.call_tool("list_plot_catalog", {"query": "chart_grammar"})
            self.assertFalse(res_cat.get("isError"), res_cat)
            os.lseek(fd, 0, 0)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            held = False
            # now lock is free: apply_edit proceeds to CLI (fails on missing plan/workspace manifest, not busy)
            res2 = c.call_tool(
                "apply_edit",
                {"workspace_id": "lockws", "plan_id": "pl-0123456789abcdef", "request_id": "lock-req-1"},
            )
            self.assertTrue(res2.get("isError"))
            self.assertNotEqual(text_payload(res2).get("error_code"), "ERR_MCP_BUSY")
        finally:
            if held:
                try:
                    import msvcrt

                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    os.close(fd)
                except Exception:
                    pass
            c.close()

    def test_04_invalid_utf8_cli_output_returns_encoding_error(self):
        """Non-UTF-8 bytes emitted by the CLI child must yield ERR_MCP_CLI_ENCODING, never ERR_MCP_INTERNAL."""
        bad_py = self.tmp / "emit_bad_utf8.cmd"
        bad_py.write_text(
            f'@echo off\r\n"{sys.executable}" -B -c "import sys; sys.stdout.buffer.write(b\'\\x80\\xff\')"\r\n',
            encoding="ascii",
        )
        ws = self.ws_root / "badutf8ws"
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "workspace.json").write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
        c = self._start(cli_python=str(bad_py))
        try:
            c.initialize()
            res = c.call_tool("preview_graph", {"workspace_id": "badutf8ws", "revision": "r0", "page_ref": "r0-g1"})
            self.assertTrue(res.get("isError"))
            pay = text_payload(res)
            self.assertEqual(pay.get("error_code"), "ERR_MCP_CLI_ENCODING", pay)
        finally:
            c.close()

    def test_05_windows_ntfs_junction_rejected_even_pointing_inside_root(self):
        """Windows NTFS directory junctions (mklink /J) must be rejected on both project_path and workspace_id paths."""
        if os.name != "nt":
            self.skipTest("Windows NTFS junction test")
        real_sub = self.input_root / "real_sub"
        real_sub.mkdir(parents=True, exist_ok=True)
        (real_sub / "sample.opju").write_bytes(b"FAKE-OPJU")
        junc_sub = self.input_root / "junc_sub"
        real_ws_dir = self.tmp / "real_ws_target"
        real_ws_dir.mkdir(parents=True, exist_ok=True)
        (real_ws_dir / "workspace.json").write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
        junc_ws_dir = self.ws_root / "junc_ws_dir"
        import subprocess as _sp

        mk = _sp.run(["cmd", "/c", "mklink", "/J", str(junc_sub), str(real_sub)], capture_output=True, text=True)
        mk2 = _sp.run(["cmd", "/c", "mklink", "/J", str(junc_ws_dir), str(real_ws_dir)], capture_output=True, text=True)
        if mk.returncode != 0 or mk2.returncode != 0:
            self.skipTest(f"mklink /J unavailable: {mk.stderr} {mk2.stderr}")
        try:
            junc_ws = self.ws_root / "juncws"
            junc_ws.mkdir(parents=True, exist_ok=True)
            (junc_ws / "workspace.json").write_text(
                json.dumps({"schema_version": 1, "workspace_id": "juncws", "source": {"path": str(junc_sub / "sample.opju")}}),
                encoding="utf-8",
            )
            c = self._start()
            try:
                c.initialize()
                r1 = c.call_tool("inspect_project", {"project_path": "junc_sub/sample.opju"})
                self.assertTrue(r1.get("isError"), r1)
                self.assertIn(text_payload(r1).get("error_code"), ("ERR_PATH_OUTSIDE_ROOT", "ERR_SOURCE_NOT_FOUND"))
                r2 = c.call_tool("inspect_project", {"workspace_id": "juncws"})
                self.assertTrue(r2.get("isError"), r2)
                self.assertEqual(text_payload(r2).get("error_code"), "ERR_PATH_OUTSIDE_ROOT", text_payload(r2))
                # workspace directory itself is an NTFS junction -> must be rejected
                r3 = c.call_tool("preview_graph", {"workspace_id": "junc_ws_dir", "revision": "r0", "page_ref": "r0-g1"})
                self.assertTrue(r3.get("isError"), r3)
                self.assertEqual(text_payload(r3).get("error_code"), "ERR_PATH_OUTSIDE_ROOT", text_payload(r3))
            finally:
                c.close()
        finally:
            _sp.run(["cmd", "/c", "rmdir", str(junc_sub)], capture_output=True)
            _sp.run(["cmd", "/c", "rmdir", str(junc_ws_dir)], capture_output=True)

    def test_06_legend_and_axis_plan_edit_over_mcp_stdio(self):
        """MCP stdio protocol smoke for legend and axis preview_graph + plan_edit without COM."""
        import _wk_fixture as fx  # noqa: E402

        stage_root = self.tmp / "legax_stage"
        ws_src, _ = fx.make_workspace(
            stage_root,
            legend_editable=True,
            axes_editable=True,
            xlim=(0.0, 10.0),
            ylim=(0.0, 10.0),
            workspace_id="mcplegax",
        )
        ws_dst = self.ws_root / "mcplegax"
        shutil.move(str(ws_src), str(ws_dst))
        lref = fx.legend_ref(ws_dst, "r0", 1, 1)
        xref = fx.axis_ref(ws_dst, "r0", 1, 1, "x")
        c = self._start()
        try:
            c.initialize()
            pv_ax = c.call_tool("preview_graph", {"workspace_id": "mcplegax", "revision": "r0", "page_ref": xref})
            self.assertFalse(pv_ax.get("isError"), pv_ax)
            self.assertEqual(text_payload(pv_ax)["page_short_name"], "FakePage")

            pl_leg = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "mcplegax",
                    "base_revision": "r0",
                    "target_ref": lref,
                    "changes": [
                        {"property": "position_preset", "expected": "top_right", "value": "bottom_left"},
                        {"property": "font_size_pt", "expected": 18.0, "value": 15.0},
                    ],
                },
            )
            self.assertFalse(pl_leg.get("isError"), pl_leg)
            pay_leg = text_payload(pl_leg)
            self.assertEqual(pay_leg["target"]["kind"], "legend")
            self.assertEqual(pay_leg["new_values"], {"position_preset": "bottom_left", "font_size_pt": 15.0})

            pl_ax = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "mcplegax",
                    "base_revision": "r0",
                    "target_ref": xref,
                    "changes": [
                        {"property": "limits", "expected": [0.0, 10.0], "value": [1.0, 8.0]},
                        {"property": "title_text", "expected": "%(?X)", "value": "Potential (V)"},
                        {"property": "title_font_size_pt", "expected": 22.0, "value": 16.5},
                    ],
                },
            )
            self.assertFalse(pl_ax.get("isError"), pl_ax)
            pay_ax = text_payload(pl_ax)
            self.assertEqual(pay_ax["target"]["kind"], "axis")
            self.assertEqual(pay_ax["new_values"]["limits"], [1.0, 8.0])
            self.assertEqual(pay_ax["new_values"]["title_text"], "Potential (V)")
        finally:
            c.close()

    def test_07_d4_copy_from_mcp_guardrails_and_cross_workspace(self):
        """Offline MCP stdio tests for cross-workspace copy_from and path/field guardrails."""
        import _wk_fixture as fx  # noqa: E402
        import subprocess as _sp  # noqa: E402

        src_proj_in = self.input_root / "d4_src_proj.opju"
        tgt_proj_in = self.input_root / "d4_tgt_proj.opju"
        src_proj_in.write_bytes(b"FAKE-SRC-OPJU")
        tgt_proj_in.write_bytes(b"FAKE-TGT-OPJU")

        ws_src, _ = fx.make_workspace(
            self.tmp / "d4_mcp_src",
            color="#174A83",
            line_style="dash",
            source_bytes=b"FAKE-SRC-OPJU",
            axes_editable=True,
            x_title_fsize=17.0,
            workspace_id="mcpsrcws",
        )
        ws_tgt, _ = fx.make_workspace(
            self.tmp / "d4_mcp_tgt",
            color="#FF0000",
            line_style="solid",
            source_bytes=b"FAKE-TGT-OPJU",
            axes_editable=True,
            x_title_fsize=22.0,
            workspace_id="mcptgtws",
        )
        for ws_tmp, authorized_p in ((ws_src, src_proj_in), (ws_tgt, tgt_proj_in)):
            meta_p = ws_tmp / "workspace.json"
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
            meta["source"]["path"] = str(authorized_p)
            meta_p.write_text(json.dumps(meta, indent=2), encoding="utf-8")

        shutil.move(str(ws_src), str(self.ws_root / "mcpsrcws"))
        shutil.move(str(ws_tgt), str(self.ws_root / "mcptgtws"))
        src_p = fx.plot_ref(self.ws_root / "mcpsrcws", "r0", 1, 1, 1)
        tgt_p = fx.plot_ref(self.ws_root / "mcptgtws", "r0", 1, 1, 1)

        # Outside workspace symlink/junction check on source_workspace_id
        real_out = self.tmp / "outside_src_ws"
        real_out.mkdir(parents=True, exist_ok=True)
        junc_sw = self.ws_root / "juncsrcws"
        mk = _sp.run(["cmd", "/c", "mklink", "/J", str(junc_sw), str(real_out)], capture_output=True, text=True)

        c = self._start()
        try:
            c.initialize()
            # Valid cross-workspace copy_from via MCP stdio
            ok_cf = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "mcptgtws",
                    "base_revision": "r0",
                    "target_ref": tgt_p,
                    "copy_from": {"source_ref": src_p, "source_workspace_id": "mcpsrcws"},
                },
            )
            self.assertFalse(ok_cf.get("isError"), ok_cf)
            pay = text_payload(ok_cf)
            self.assertEqual(pay["new_values"], {"line_color": "#174A83", "line_style": "dash"})
            self.assertTrue(pay["source_provenance"]["cross_workspace"])

            # Both changes & copy_from -> ERR_CONFLICTING_CHANGES
            both_r = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "mcptgtws",
                    "base_revision": "r0",
                    "target_ref": tgt_p,
                    "changes": [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
                    "copy_from": {"source_ref": src_p, "source_workspace_id": "mcpsrcws"},
                },
            )
            self.assertTrue(both_r.get("isError"))
            self.assertEqual(text_payload(both_r)["error_code"], "ERR_CONFLICTING_CHANGES")

            # Unknown key in copy_from -> ERR_UNKNOWN_FIELD (including explicit null value)
            unk_r = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "mcptgtws",
                    "base_revision": "r0",
                    "target_ref": tgt_p,
                    "copy_from": {"source_ref": src_p, "source_workspace": str(self.ws_root / "mcpsrcws")},
                },
            )
            self.assertTrue(unk_r.get("isError"))
            self.assertEqual(text_payload(unk_r)["error_code"], "ERR_UNKNOWN_FIELD")

            unk_null = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "mcptgtws",
                    "base_revision": "r0",
                    "target_ref": tgt_p,
                    "copy_from": {"source_ref": src_p, "bogus": None},
                },
            )
            self.assertTrue(unk_null.get("isError"))
            self.assertEqual(text_payload(unk_null)["error_code"], "ERR_UNKNOWN_FIELD")

            # Path traversal on source_workspace_id -> ERR_INVALID_ARGUMENT
            trav_r = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "mcptgtws",
                    "base_revision": "r0",
                    "target_ref": tgt_p,
                    "copy_from": {"source_ref": src_p, "source_workspace_id": "../escape"},
                },
            )
            self.assertTrue(trav_r.get("isError"))
            self.assertEqual(text_payload(trav_r)["error_code"], "ERR_INVALID_ARGUMENT")

            if mk.returncode == 0:
                jr = c.call_tool(
                    "plan_edit",
                    {
                        "workspace_id": "mcptgtws",
                        "base_revision": "r0",
                        "target_ref": tgt_p,
                        "copy_from": {"source_ref": src_p, "source_workspace_id": "juncsrcws"},
                    },
                )
                self.assertTrue(jr.get("isError"))
                self.assertEqual(text_payload(jr)["error_code"], "ERR_PATH_OUTSIDE_ROOT")
        finally:
            c.close()
            if mk.returncode == 0:
                _sp.run(["cmd", "/c", "rmdir", str(junc_sw)], capture_output=True)

    def test_08_from_scratch_plotting_tools_and_guardrails(self):
        """Offline MCP stdio tests for catalog, data inspect, scaffold, validate, offline render & security bounds."""
        csv_rel = "exp/sample_plot.csv"
        csv_abs = self.input_root / "exp" / "sample_plot.csv"
        csv_abs.parent.mkdir(parents=True, exist_ok=True)
        csv_abs.write_text(
            "Time_s,Voltage_mV,Sample\n0,1.2,A\n1,2.4,A\n2,3.1,A\n0,1.5,B\n1,2.8,B\n2,3.9,B\n",
            encoding="utf-8",
        )
        outside_csv = self.tmp / "outside_secret.csv"
        outside_csv.write_text("x,y\n1,2\n", encoding="utf-8")

        c = self._start()
        try:
            c.initialize()
            # 1. list_plot_catalog
            cat = text_payload(c.call_tool("list_plot_catalog", {"query": "chart_grammar"}))
            self.assertEqual(cat["status"], "ok")
            self.assertIn("chart_grammar", cat["grammar_modes"])
            self.assertIn("nature_single_89mm", cat["journal_specs"])
            self.assertNotIn("user_files_dir", cat)
            styles = text_payload(c.call_tool("list_plot_catalog", {"query": "ELECTROCHEM"}))
            self.assertEqual(styles["style_presets"], ["style_electrochem"])

            # 2. inspect_data + path guardrails
            ins_d = text_payload(c.call_tool("inspect_data", {"data_path": csv_rel}))
            self.assertEqual(ins_d["status"], "ok", ins_d)
            self.assertEqual(ins_d["columns"], ["Time_s", "Voltage_mV", "Sample"])
            self.assertEqual(ins_d["rows"], 6)
            self.assertNotIn(str(self.input_root), json.dumps(ins_d, ensure_ascii=False))

            self.assertNotIn("chart_recommendation", ins_d)
            suggested = text_payload(c.call_tool("inspect_data", {"data_path": csv_rel, "suggest": True}))
            starter = suggested["chart_recommendation"]["starter_config"]
            self.assertNotIn(str(self.input_root), json.dumps(starter, ensure_ascii=False))
            self.assertIn(csv_rel, json.dumps(starter))
            validated = text_payload(c.call_tool("validate_plot_config", {"config": starter}))
            self.assertEqual(validated["status"], "valid", validated)

            for bad_dp in ("../outside_secret.csv", str(outside_csv), "C:/Windows/win.ini"):
                bad_res = c.call_tool("inspect_data", {"data_path": bad_dp})
                self.assertTrue(bad_res.get("isError"), bad_dp)
                self.assertIn(text_payload(bad_res)["error_code"], ("ERR_PATH_OUTSIDE_ROOT", "ERR_SOURCE_NOT_FOUND"))

            # inspect_data must reject .opju/.opj before CLI/COM
            dummy_opju = self.input_root / "dummy.opju"
            dummy_opju.write_bytes(b"FAKEOPJU")
            opju_in_data = c.call_tool("inspect_data", {"data_path": "dummy.opju"})
            self.assertTrue(opju_in_data.get("isError"))
            self.assertEqual(text_payload(opju_in_data)["error_code"], "ERR_INVALID_ARGUMENT")

            # 3. scaffold_plot_config (including series[0].file injection and built-in .json preset)
            sc = text_payload(c.call_tool("scaffold_plot_config", {"mode": "chart_grammar", "data_path": csv_rel}))
            self.assertEqual(sc["status"], "ok", sc)
            cfg = sc["config"]
            cfg["title"] = "Offline_Smoke_Fig"
            cfg["style_preset"] = "style_electrochem"
            cfg["data"]["x"] = "Time_s"
            cfg["data"]["y"] = "Voltage_mV"
            cfg["data"]["group"] = "Sample"

            sc_wf = text_payload(c.call_tool("scaffold_plot_config", {"mode": "waterfall", "data_path": csv_rel}))
            self.assertEqual(sc_wf["status"], "ok", sc_wf)
            self.assertEqual(sc_wf["config"]["series"][0]["file"], csv_rel)

            sc_ms = text_payload(c.call_tool("scaffold_plot_config", {"mode": "model_sensitivity"}))
            self.assertEqual(sc_ms["status"], "ok", sc_ms)
            self.assertEqual(sc_ms["config"]["preset_file"], "xps_deconvolution_presets.json")
            sc_ms_cfg = sc_ms["config"]
            sc_ms_cfg["input_file"] = csv_rel
            val_ms = c.call_tool("validate_plot_config", {"config": sc_ms_cfg})
            self.assertNotEqual(text_payload(val_ms).get("error_code"), "ERR_SOURCE_NOT_FOUND", val_ms)

            # 4. validate_plot_config (valid + forbidden keys + path escapes across modes)
            val_ok = text_payload(c.call_tool("validate_plot_config", {"config": cfg, "journal_spec": "nature_single_89mm"}))
            self.assertEqual(val_ok["status"], "valid", val_ok)
            self.assertNotIn("config_file", val_ok)
            self.assertNotIn("resolved_output_dir", val_ok)

            for fk in ("origin_extension", "writeback", "delivery"):
                bad_cfg = copy.deepcopy(cfg)
                bad_cfg[fk] = {"enabled": True}
                bad_r = c.call_tool("validate_plot_config", {"config": bad_cfg})
                self.assertTrue(bad_r.get("isError"), fk)
                self.assertEqual(text_payload(bad_r)["error_code"], "ERR_FORBIDDEN_CONFIG_KEY")

            esc_cfg = copy.deepcopy(cfg)
            esc_cfg["output_dir"] = str(self.tmp / "escape_out")
            esc_r = c.call_tool("validate_plot_config", {"config": esc_cfg})
            self.assertTrue(esc_r.get("isError"))
            self.assertEqual(text_payload(esc_r)["error_code"], "ERR_PATH_OUTSIDE_ROOT")

            # Blocking #1 regressions: compose_figure source_image, render_template top-level template/theme,
            # contour_pseudocolor_2d path/curves[*].path, and 2-hop paper_style base_theme escapes
            outside_img = self.tmp / "outside_img.png"
            outside_img.write_bytes(b"\x89PNG\r\n\x1a\n")
            outside_theme = self.tmp / "outside_theme.json"
            outside_theme.write_text("{}", encoding="utf-8")
            bad_ps = self.input_root / "bad_paper_style.json"
            bad_ps.write_text(json.dumps({"paper_id": "p1", "base_theme": str(outside_theme)}), encoding="utf-8")
            bad_ps_alias = self.input_root / "bad_paper_style_alias.json"
            bad_ps_alias.write_text(json.dumps({"paper_id": "p2", "style_preset": str(outside_theme)}), encoding="utf-8")
            nested_theme_ps = self.input_root / "nested_theme_ps.json"
            nested_theme_ps.write_text(
                json.dumps({"preset_id": "nt1", "paper_style": {"base_theme": str(outside_theme)}}),
                encoding="utf-8",
            )
            nested_theme_sp = self.input_root / "nested_theme_sp.json"
            nested_theme_sp.write_text(
                json.dumps({"preset_id": "nt2", "paper_style": {"style_preset": str(outside_theme)}}),
                encoding="utf-8",
            )

            escape_cases = [
                ("compose_source_image", {"mode": "compose_figure", "panels": [{"panel_id": "a", "kind": "image", "source_image": str(outside_img)}]}),
                ("render_template_str", {"mode": "render_template", "template": "../outside.otpu", "theme": str(outside_theme)}),
                ("contour_top_path", {"mode": "contour_pseudocolor_2d", "path": str(outside_csv)}),
                ("contour_curves_path", {"mode": "contour_pseudocolor_2d", "curves": [{"path": "../outside_secret.csv"}]}),
                ("contour_curves_str", {"mode": "contour_pseudocolor_2d", "curves": [str(outside_csv), "../outside_secret.csv"]}),
                ("contour_series_str", {"mode": "contour_pseudocolor_2d", "series": ["../outside_secret.csv"]}),
                ("paper_style_2hop_base_theme", {**copy.deepcopy(cfg), "paper_style": "bad_paper_style.json"}),
                ("paper_style_2hop_style_preset", {**copy.deepcopy(cfg), "paper_style": "bad_paper_style_alias.json"}),
                ("theme_nested_ps_via_style_preset", {**copy.deepcopy(cfg), "style_preset": "nested_theme_ps.json"}),
                ("theme_nested_ps_via_base_theme", {**copy.deepcopy(cfg), "base_theme": "nested_theme_ps.json"}),
                ("theme_nested_ps_via_theme", {**copy.deepcopy(cfg), "theme": "nested_theme_ps.json"}),
                ("theme_nested_ps_alias", {**copy.deepcopy(cfg), "style_preset": "nested_theme_sp.json"}),
            ]
            for label_ec, bad_cfg in escape_cases:
                r_ec = c.call_tool("validate_plot_config", {"config": bad_cfg})
                self.assertTrue(r_ec.get("isError"), label_ec)
                self.assertEqual(text_payload(r_ec)["error_code"], "ERR_PATH_OUTSIDE_ROOT", (label_ec, r_ec))

            # Cycle detection & internal _source_dir spoofing rejection
            cyc_a = self.input_root / "theme_cycle_a.json"
            cyc_b = self.input_root / "theme_cycle_b.json"
            cyc_a.write_text(json.dumps({"preset_id": "ca", "base_theme": "theme_cycle_b.json"}), encoding="utf-8")
            cyc_b.write_text(json.dumps({"preset_id": "cb", "base_theme": "theme_cycle_a.json"}), encoding="utf-8")
            r_cyc = c.call_tool("validate_plot_config", {"config": {**copy.deepcopy(cfg), "style_preset": "theme_cycle_a.json"}})
            self.assertTrue(r_cyc.get("isError"))
            self.assertEqual(text_payload(r_cyc)["error_code"], "ERR_INVALID_ARGUMENT", r_cyc)

            r_spoof = c.call_tool(
                "validate_plot_config",
                {
                    "config": {
                        **copy.deepcopy(cfg),
                        "paper_style": {"paper_id": "spoof", "_source_dir": str(self.tmp), "base_theme": "outside_theme.json"},
                    }
                },
            )
            self.assertTrue(r_spoof.get("isError"))
            self.assertEqual(text_payload(r_spoof)["error_code"], "ERR_FORBIDDEN_CONFIG_KEY", r_spoof)

            # Advisory #1 regression: UTF-8-with-BOM paper_style.json referencing an authorized relative theme JSON
            local_theme = self.input_root / "local_theme.json"
            local_theme.write_text(json.dumps({"preset_id": "local_ok", "font_family": "Arial"}), encoding="utf-8")
            bom_ps = self.input_root / "bom_paper_style.json"
            bom_ps.write_text(
                json.dumps({"paper_id": "bom_ok", "base_theme": "local_theme.json"}),
                encoding="utf-8-sig",
            )
            val_bom = text_payload(
                c.call_tool(
                    "validate_plot_config",
                    {"config": {**copy.deepcopy(cfg), "paper_style": "bom_paper_style.json"}, "journal_spec": "nature_single_89mm"},
                )
            )
            self.assertEqual(val_bom["status"], "valid", val_bom)

            # Advisory #2 regression: edit-tool errors scrub embedded host ws_root / input_root paths
            for bad_edit in (
                ("inspect_project", {"project_path": "missing_proj.opju"}),
                ("plan_edit", {"workspace_id": "missing_ws_id", "base_revision": "r0", "target_ref": "r0-g0-l1-p1", "changes": [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]}),
            ):
                r_be = c.call_tool(bad_edit[0], bad_edit[1])
                self.assertTrue(r_be.get("isError"))
                be_dump = json.dumps(text_payload(r_be), ensure_ascii=False)
                self.assertNotIn(str(self.ws_root), be_dump)
                self.assertNotIn(str(self.input_root), be_dump)

            fake_ws = self.ws_root / "errws"
            fake_ws.mkdir(parents=True, exist_ok=True)
            (fake_ws / "workspace.json").write_text(
                json.dumps({"workspace_id": "errws", "current_revision": "r0", "revisions": {"r0": {}}, "source": {"path": str(dummy_opju)}}),
                encoding="utf-8",
            )
            r_pv_err = c.call_tool("preview_graph", {"workspace_id": "errws", "revision": "r0", "page_ref": "r0-g0"})
            self.assertTrue(r_pv_err.get("isError"))
            pv_err_dump = json.dumps(text_payload(r_pv_err), ensure_ascii=False)
            self.assertNotIn(str(self.ws_root), pv_err_dump)
            self.assertNotIn(str(self.input_root), pv_err_dump)

            # S3 regression: CLI error details must scrub embedded host-absolute input/ws root paths
            bad_col_cfg = copy.deepcopy(cfg)
            bad_col_cfg["data"]["y"] = "NonExistentColumn"
            r_err = c.call_tool("validate_plot_config", {"config": bad_col_cfg})
            self.assertTrue(r_err.get("isError"))
            err_dump = json.dumps(text_payload(r_err), ensure_ascii=False)
            self.assertNotIn(str(self.ws_root), err_dump)
            self.assertNotIn(str(self.input_root), err_dump)

            # 5. render_plot (skip_origin=True offline smoke) + duplicate job_id rejection
            rp_r = c.call_tool(
                "render_plot",
                {"config": cfg, "job_id": "offline-job-1", "skip_origin": True, "include_preview": True, "auto_heal": 0},
                timeout=120,
            )
            self.assertFalse(rp_r.get("isError"), rp_r)
            rp = text_payload(rp_r)
            self.assertEqual(rp["status"], "success")
            self.assertEqual(rp["auto_heal_history"], [])
            self.assertEqual(rp["quality_audit"]["visual_report"], rp["visual_report"])
            self.assertEqual(rp["plot_job_id"], "offline-job-1")
            self.assertIsNone(rp["opju_rel"])
            self.assertTrue(rp["image_included"])
            self.assertTrue((self.ws_root / "_plots" / "offline-job-1" / "plot_manifest.json").is_file())
            self.assertNotIn(str(self.ws_root), json.dumps(rp, ensure_ascii=False))
            self.assertNotIn(str(self.input_root), json.dumps(rp, ensure_ascii=False))

            # Duplicate job_id must fail copy-first with ERR_JOB_EXISTS
            dup_r = c.call_tool("render_plot", {"config": cfg, "job_id": "offline-job-1", "skip_origin": True})
            self.assertTrue(dup_r.get("isError"))
            self.assertEqual(text_payload(dup_r)["error_code"], "ERR_JOB_EXISTS")

            # inspect_project(plot_job_id=...) on offline job returns ERR_NO_OPJU_OUTPUT cleanly
            no_opju = c.call_tool("inspect_project", {"plot_job_id": "offline-job-1"})
            self.assertTrue(no_opju.get("isError"))
            self.assertEqual(text_payload(no_opju)["error_code"], "ERR_NO_OPJU_OUTPUT")

            # S2 regression: plot_manifest.json pointing to another job's .opju must be rejected
            other_dir = self.ws_root / "_plots" / "other-job"
            other_dir.mkdir(parents=True, exist_ok=True)
            (other_dir / "foreign.opju").write_bytes(b"FAKEOPJU")
            tamper_dir = self.ws_root / "_plots" / "tampered-job"
            tamper_dir.mkdir(parents=True, exist_ok=True)
            (tamper_dir / "plot_manifest.json").write_text(
                json.dumps({"plot_job_id": "tampered-job", "opju_rel": "_plots/other-job/foreign.opju"}),
                encoding="utf-8",
            )
            tamper_r = c.call_tool("inspect_project", {"plot_job_id": "tampered-job"})
            self.assertTrue(tamper_r.get("isError"))
            self.assertEqual(text_payload(tamper_r)["error_code"], "ERR_PATH_OUTSIDE_ROOT")
        finally:
            c.close()


@unittest.skipUnless(_cli_python() is not None, "CLI python with originpro is not available")
class TestMcpNativeFlow(_McpBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        scripts_dir = str(REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import origin_builder as ob

        spec = importlib.util.spec_from_file_location("build_edit_samples", REPO_ROOT / "examples" / "build_edit_samples.py")
        assert spec and spec.loader
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        cls.s1_rel = "S1/双图工程 [S1].opju"
        s1_abs = cls.input_root / "S1" / "双图工程 [S1].opju"
        with ob.origin_session() as op:
            builder.build_s1(op, s1_abs)
        cls.s1_sha = __import__("hashlib").sha256(s1_abs.read_bytes()).hexdigest()

    def test_10_full_demo_flow_over_mcp_stdio(self):
        c = self._start()
        try:
            c.initialize()
            # 1. inspect_project on the Chinese relative path
            r = c.call_tool("inspect_project", {"project_path": self.s1_rel, "workspace_id": "mcpdemo"}, timeout=180)
            self.assertFalse(r.get("isError"), r)
            ins = text_payload(r)
            self.assertEqual(ins["status"], "success")
            self.assertEqual(ins["revision"], "r0")
            self.assertNotIn("workspace_path", ins)
            self.assertNotIn("path", ins.get("source", {}))
            self.assertEqual(len(ins["pages"]), 2)
            self.assertTrue(all(o["editable"] for o in ins["objects"]))
            # strict UTF-8 Chinese metadata round-trip (no mojibake / replacement chars)
            self.assertEqual(ins["pages"][0]["long_name"], "循环曲线 A")
            self.assertEqual(ins["pages"][1]["long_name"], "循环曲线 B")
            self.assertEqual(ins["objects"][1]["display_name"], "样品 B")
            self.assertNotIn("\ufffd", json.dumps(ins, ensure_ascii=False))
            g2_ref = ins["pages"][1]["ref"]
            g1_p2_ref = next(o["ref"] for o in ins["objects"] if o["page_short_name"] == "CycleA" and o["plot_num"] == 2)
            # re-read existing workspace via workspace_id only
            r_re = c.call_tool("inspect_project", {"workspace_id": "mcpdemo"}, timeout=60)
            self.assertEqual(text_payload(r_re)["revision"], "r0")
            # 2. preview_graph returns image block + relative path
            r_pv = c.call_tool("preview_graph", {"workspace_id": "mcpdemo", "revision": "r0", "page_ref": g2_ref})
            self.assertFalse(r_pv.get("isError"), r_pv)
            blocks = r_pv.get("content") or []
            img_blocks = [b for b in blocks if b.get("type") == "image"]
            self.assertEqual(len(img_blocks), 1)
            self.assertEqual(img_blocks[0].get("mimeType"), "image/jpeg")
            raw = base64.b64decode(img_blocks[0]["data"])
            self.assertTrue(raw[:2] == b"\xff\xd8")
            pv_pay = text_payload(r_pv)
            self.assertTrue(pv_pay["image_included"])
            self.assertTrue(pv_pay["preview_rel"].startswith("revisions/r0/previews/"))
            # 3. plan_edit
            r_pl = c.call_tool("plan_edit", {
                "workspace_id": "mcpdemo", "base_revision": "r0", "target_ref": g1_p2_ref,
                "changes": [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
            })
            self.assertFalse(r_pl.get("isError"), r_pl)
            pl = text_payload(r_pl)
            self.assertEqual(pl["status"], "success")
            self.assertEqual(pl["old_values"], {"line_color": "#FF0000"})
            self.assertEqual(pl["new_values"], {"line_color": "#174A83"})
            self.assertTrue(pl["linked_objects"][0]["type"] == "legend_line_swatch")
            plan_id = pl["plan_id"]
            # 4. apply_edit
            r_ap = c.call_tool("apply_edit", {"workspace_id": "mcpdemo", "plan_id": plan_id, "request_id": "mcp-req-1"}, timeout=300)
            self.assertFalse(r_ap.get("isError"), r_ap)
            ap = text_payload(r_ap)
            self.assertEqual(ap["status"], "success")
            self.assertEqual(ap["revision"], "r1")
            self.assertTrue(ap["reopen_verified"])
            self.assertTrue(ap["audit"]["passed"])
            self.assertTrue(ap["preview_comparison"]["CycleA"]["region_audit"]["ok"])
            self.assertTrue(ap["preview_comparison"]["CycleB"]["byte_identical"])
            self.assertIn("r1", ap["previews"]["after"]["CycleA"]["preview_rel"])
            self.assertEqual((ap.get("current_refs") or {}).get("revision"), "r1")
            self.assertTrue(
                any(o.get("line_color") == "#174A83" for o in (ap.get("current_refs") or {}).get("objects", []))
            )
            # replay
            r_ap2 = c.call_tool("apply_edit", {"workspace_id": "mcpdemo", "plan_id": plan_id, "request_id": "mcp-req-1"}, timeout=120)
            self.assertTrue(text_payload(r_ap2)["idempotent_replay"])
            # 5. undo_edit + replay
            r_un = c.call_tool("undo_edit", {"workspace_id": "mcpdemo", "expect_current_revision": "r1", "request_id": "mcp-undo-1"})
            self.assertFalse(r_un.get("isError"), r_un)
            un = text_payload(r_un)
            self.assertEqual(un["revision"], "r0")
            self.assertEqual((un.get("current_refs") or {}).get("revision"), "r0")
            r_un2 = c.call_tool("undo_edit", {"workspace_id": "mcpdemo", "expect_current_revision": "r1", "request_id": "mcp-undo-1"})
            un2 = text_payload(r_un2)
            self.assertTrue(un2["idempotent_replay"])
            self.assertEqual(un2["current_revision"], "r0")
            # source project never modified
            s1_abs = self.input_root / "S1" / "双图工程 [S1].opju"
            self.assertEqual(__import__("hashlib").sha256(s1_abs.read_bytes()).hexdigest(), self.s1_sha)
            # server call log recorded the chain
            log_p = self.ws_root / "_mcp_logs" / "calls.jsonl"
            self.assertTrue(log_p.is_file())
            tools_logged = [json.loads(l)["tool"] for l in log_p.read_text(encoding="utf-8").splitlines() if l.strip()]
            for expected in ("inspect_project", "preview_graph", "plan_edit", "apply_edit", "undo_edit"):
                self.assertIn(expected, tools_logged)
        finally:
            c.close()

    def test_11_concurrent_apply_same_request_single_revision(self):
        """Two MCP server processes submitting the same request concurrently: exactly one revision, no duplicates."""
        # prepare an inspected workspace directly through the CLI-independent fixture path (MCP inspect once)
        c0 = self._start()
        try:
            c0.initialize()
            r = c0.call_tool("inspect_project", {"project_path": self.s1_rel, "workspace_id": "concdemo"}, timeout=180)
            self.assertFalse(r.get("isError"), r)
            ins_c = text_payload(r)
            g2_p2_c = next(o["ref"] for o in ins_c["objects"] if o["page_short_name"] == "CycleB" and o["plot_num"] == 2)
            r_pl = c0.call_tool("plan_edit", {
                "workspace_id": "concdemo", "base_revision": "r0", "target_ref": g2_p2_c,
                "changes": [{"property": "line_color", "expected": "#FF0000", "value": "#C00000"}],
            })
            plan_id = text_payload(r_pl)["plan_id"]
        finally:
            c0.close()
        results = {}

        def worker(tag: str):
            cl = self._start()
            try:
                cl.initialize()
                res = cl.call_tool("apply_edit", {"workspace_id": "concdemo", "plan_id": plan_id,
                                                  "request_id": "conc-req-1"}, timeout=240)
                results[tag] = (res.get("isError"), text_payload(res))
            except Exception as exc:  # protocol/timeout error
                results[tag] = ("exc", str(exc))
            finally:
                cl.close()

        threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=260)
        self.assertEqual(sorted(results.keys()), ["w0", "w1"])
        revs = sorted(p.name for p in (self.ws_root / "concdemo" / "revisions").iterdir() if p.is_dir())
        self.assertEqual(revs, ["r0", "r1"], results)
        ok_payloads = [p for err, p in results.values() if err is False and isinstance(p, dict) and p.get("status") == "success"]
        busy_or_stale = [p for err, p in results.values() if isinstance(p, dict) and p.get("status") == "error"
                         and p.get("error_code") in ("ERR_MCP_BUSY", "ERR_PLAN_STALE", "ERR_WORKSPACE_BUSY")]
        # either one succeeded and the other was busy/stale, or both returned the same committed revision (replay)
        self.assertTrue(ok_payloads or busy_or_stale, results)
        for _, p in results.values():
            if isinstance(p, dict) and p.get("status") == "error":
                self.assertIn(p.get("error_code"), ("ERR_MCP_BUSY", "ERR_PLAN_STALE", "ERR_WORKSPACE_BUSY", "ERR_PLAN_NOT_FOUND"))

    def test_12_concurrent_apply_different_request_ids_single_winner(self):
        """Two MCP clients concurrently submitting DIFFERENT request_ids for the same base revision: only 1 winner."""
        c0 = self._start()
        try:
            c0.initialize()
            r = c0.call_tool("inspect_project", {"project_path": self.s1_rel, "workspace_id": "concdiff"}, timeout=180)
            self.assertFalse(r.get("isError"), r)
            ins_c = text_payload(r)
            g2_p2_c = next(o["ref"] for o in ins_c["objects"] if o["page_short_name"] == "CycleB" and o["plot_num"] == 2)
            p_a = text_payload(c0.call_tool("plan_edit", {
                "workspace_id": "concdiff", "base_revision": "r0", "target_ref": g2_p2_c,
                "changes": [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
            }))["plan_id"]
            p_b = text_payload(c0.call_tool("plan_edit", {
                "workspace_id": "concdiff", "base_revision": "r0", "target_ref": g2_p2_c,
                "changes": [{"property": "line_color", "expected": "#FF0000", "value": "#008000"}],
            }))["plan_id"]
        finally:
            c0.close()
        results = {}

        def worker(tag: str, pid: str, rid: str):
            cl = self._start()
            try:
                cl.initialize()
                res = cl.call_tool("apply_edit", {"workspace_id": "concdiff", "plan_id": pid, "request_id": rid}, timeout=240)
                results[tag] = (res.get("isError"), text_payload(res))
            except Exception as exc:
                results[tag] = ("exc", str(exc))
            finally:
                cl.close()

        t0 = threading.Thread(target=worker, args=("a", p_a, "conc-diff-a"))
        t1 = threading.Thread(target=worker, args=("b", p_b, "conc-diff-b"))
        t0.start()
        t1.start()
        t0.join(timeout=260)
        t1.join(timeout=260)
        revs = sorted(p.name for p in (self.ws_root / "concdiff" / "revisions").iterdir() if p.is_dir())
        self.assertEqual(revs, ["r0", "r1"], results)
        winners = [p for err, p in results.values() if err is False and isinstance(p, dict) and p.get("status") == "success"]
        losers = [p for err, p in results.values() if isinstance(p, dict) and p.get("status") == "error"]
        self.assertEqual(len(winners), 1, results)
        self.assertEqual(len(losers), 1, results)
        self.assertIn(losers[0].get("error_code"), ("ERR_MCP_BUSY", "ERR_PLAN_STALE", "ERR_WORKSPACE_BUSY"), results)

    def test_13_legend_and_axis_e2e_over_mcp_stdio(self):
        """Full OriginPro 2024 native MCP stdio round-trip for D2 legend and D3 axis edits + undo."""
        c = self._start()
        try:
            c.initialize()
            r = c.call_tool("inspect_project", {"project_path": self.s1_rel, "workspace_id": "mcpd2d3"}, timeout=180)
            self.assertFalse(r.get("isError"), r)
            ins = text_payload(r)
            self.assertGreaterEqual(len(ins.get("legends") or []), 2)
            self.assertGreaterEqual(len(ins.get("axes") or []), 4)
            leg1 = next(lg for lg in ins["legends"] if lg["page_short_name"] == "CycleA")
            ax_x1 = next(ax for ax in ins["axes"] if ax["page_short_name"] == "CycleA" and ax["axis"] == "x")
            self.assertTrue(leg1["editable"], leg1)
            self.assertTrue(ax_x1["editable"], ax_x1)

            # 1. Legend edit r0 -> r1
            pl_leg = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "mcpd2d3",
                    "base_revision": "r0",
                    "target_ref": leg1["ref"],
                    "changes": [
                        {"property": "position_preset", "expected": leg1["position_preset"], "value": "bottom_right"},
                        {"property": "font_size_pt", "expected": leg1["font_size_pt"], "value": 15.0},
                    ],
                },
            )
            self.assertFalse(pl_leg.get("isError"), pl_leg)
            ap_leg = c.call_tool(
                "apply_edit",
                {"workspace_id": "mcpd2d3", "plan_id": text_payload(pl_leg)["plan_id"], "request_id": "mcp-leg-1"},
                timeout=300,
            )
            self.assertFalse(ap_leg.get("isError"), ap_leg)
            ap_leg_pay = text_payload(ap_leg)
            self.assertEqual(ap_leg_pay["revision"], "r1")
            self.assertTrue(ap_leg_pay["preview_comparison"]["CycleA"]["region_audit"]["ok"])
            self.assertEqual(ap_leg_pay["preview_comparison"]["CycleA"]["region_audit"]["outside_allowed_pixels"], 0)
            self.assertTrue(ap_leg_pay["preview_comparison"]["CycleB"]["byte_identical"])

            # 2. Axis edit r1 -> r2 (limits + XB Chinese title + font size)
            ax_x1_r1 = ax_x1["ref"].replace("-r0-", "-r1-")
            pl_ax = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "mcpd2d3",
                    "base_revision": "r1",
                    "target_ref": ax_x1_r1,
                    "changes": [
                        {"property": "limits", "expected": ax_x1["limits"], "value": [0.5, 5.5]},
                        {"property": "title_text", "expected": ax_x1["title_raw_text"], "value": "循环周数 Cycle"},
                        {"property": "title_font_size_pt", "expected": ax_x1["title_font_size_pt"], "value": 16.0},
                    ],
                },
            )
            self.assertFalse(pl_ax.get("isError"), pl_ax)
            ap_ax = c.call_tool(
                "apply_edit",
                {"workspace_id": "mcpd2d3", "plan_id": text_payload(pl_ax)["plan_id"], "request_id": "mcp-ax-1"},
                timeout=300,
            )
            self.assertFalse(ap_ax.get("isError"), ap_ax)
            ap_ax_pay = text_payload(ap_ax)
            self.assertEqual(ap_ax_pay["revision"], "r2")
            self.assertTrue(ap_ax_pay["reopen_verified"])
            self.assertTrue(ap_ax_pay["audit"]["passed"])
            self.assertTrue(ap_ax_pay["preview_comparison"]["CycleA"]["region_audit"]["ok"])
            self.assertEqual(ap_ax_pay["preview_comparison"]["CycleA"]["region_audit"]["outside_allowed_pixels"], 0)
            self.assertTrue(ap_ax_pay["preview_comparison"]["CycleB"]["byte_identical"])

            # 3. Undo r2 -> r1
            un = c.call_tool("undo_edit", {"workspace_id": "mcpd2d3", "expect_current_revision": "r2", "request_id": "mcp-d3-undo"})
            self.assertFalse(un.get("isError"), un)
            self.assertEqual(text_payload(un)["revision"], "r1")
        finally:
            c.close()

    def test_14_d4_copy_style_e2e_over_mcp_stdio(self):
        """Real OriginPro 2024 cross-graph & cross-workspace style copy + undo over MCP stdio."""
        import origin_builder as ob  # noqa: E402

        src_opju = self.input_root / "d4_mcp_style_src.opju"
        with ob.origin_session() as op:
            op.new()
            wb = op.new_book("w", "StyleSrcData")
            wks = wb[0]
            wks.from_list(0, [0.0, 1.0, 2.0, 3.0], lname="Time", axis="X")
            wks.from_list(1, [1.0, 3.0, 2.0, 4.0], lname="RefCurve", axis="Y")
            gp = op.new_graph("StyleRef")
            gl = gp[0]
            gl.add_plot(wks, coly=1, colx=0, type="l")
            gl.rescale()
            ob.activate_layer(op, gp, 1)
            gl.lt_exec("range rp=[StyleRef]1!1; set rp -c color(#174A83); set rp -w 1000; set rp -d 2; del -v rp;")
            gl.lt_exec("XB.fsize=17;")
            op.wait("r")
            ob.save_working_project(op, src_opju)

        c = self._start()
        try:
            c.initialize()
            ins_s_r = c.call_tool("inspect_project", {"project_path": "d4_mcp_style_src.opju", "workspace_id": "d4stylesrc"}, timeout=180)
            ins_t_r = c.call_tool("inspect_project", {"project_path": self.s1_rel, "workspace_id": "d4target"}, timeout=180)
            self.assertFalse(ins_s_r.get("isError"), ins_s_r)
            self.assertFalse(ins_t_r.get("isError"), ins_t_r)
            ins_s = text_payload(ins_s_r)
            ins_t = text_payload(ins_t_r)

            src_curve = ins_s["objects"][0]
            src_ax = next(a for a in ins_s["axes"] if a["axis"] == "x")
            tgt_curve = next(o for o in ins_t["objects"] if o["page_short_name"] == "CycleB" and o["plot_num"] == 2)
            tgt_ax = next(a for a in ins_t["axes"] if a["page_short_name"] == "CycleB" and a["axis"] == "x")

            # 1. Cross-workspace curve copy r0 -> r1
            pl_c = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "d4target",
                    "base_revision": "r0",
                    "target_ref": tgt_curve["ref"],
                    "copy_from": {"source_ref": src_curve["ref"], "source_workspace_id": "d4stylesrc"},
                },
            )
            self.assertFalse(pl_c.get("isError"), pl_c)
            pl_c_pay = text_payload(pl_c)
            self.assertTrue(pl_c_pay["source_provenance"]["cross_workspace"])
            self.assertEqual(pl_c_pay["new_values"]["line_color"], "#174A83")
            ap_c = c.call_tool(
                "apply_edit",
                {"workspace_id": "d4target", "plan_id": pl_c_pay["plan_id"], "request_id": "mcp-d4-curve"},
                timeout=300,
            )
            self.assertFalse(ap_c.get("isError"), ap_c)
            ap_c_pay = text_payload(ap_c)
            self.assertEqual(ap_c_pay["revision"], "r1")
            self.assertTrue(ap_c_pay["preview_comparison"]["CycleA"]["byte_identical"])
            self.assertEqual(ap_c_pay["preview_comparison"]["CycleB"]["region_audit"]["outside_allowed_pixels"], 0)

            # 2. Cross-workspace axis title_font_size_pt copy r1 -> r2 (limits & title_text preserved)
            tgt_ax_r1 = tgt_ax["ref"].replace("-r0-", "-r1-")
            pl_a = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "d4target",
                    "base_revision": "r1",
                    "target_ref": tgt_ax_r1,
                    "copy_from": {"source_ref": src_ax["ref"], "source_workspace_id": "d4stylesrc"},
                },
            )
            self.assertFalse(pl_a.get("isError"), pl_a)
            self.assertEqual(text_payload(pl_a)["new_values"], {"title_font_size_pt": 17.0})
            ap_a = c.call_tool(
                "apply_edit",
                {"workspace_id": "d4target", "plan_id": text_payload(pl_a)["plan_id"], "request_id": "mcp-d4-ax"},
                timeout=300,
            )
            self.assertFalse(ap_a.get("isError"), ap_a)
            self.assertEqual(text_payload(ap_a)["revision"], "r2")

            # 3. Same-workspace cross-graph curve copy r2 -> r3 (CycleB.p2 -> CycleA.p2) + undo r3 -> r2
            cyc_a_p2_r2 = next(o["ref"] for o in ins_t["objects"] if o["page_short_name"] == "CycleA" and o["plot_num"] == 2).replace("-r0-", "-r2-")
            cyc_b_p2_r2 = tgt_curve["ref"].replace("-r0-", "-r2-")
            pl_same = c.call_tool(
                "plan_edit",
                {
                    "workspace_id": "d4target",
                    "base_revision": "r2",
                    "target_ref": cyc_a_p2_r2,
                    "copy_from": {"source_ref": cyc_b_p2_r2},
                },
            )
            self.assertFalse(pl_same.get("isError"), pl_same)
            ap_s = c.call_tool(
                "apply_edit",
                {"workspace_id": "d4target", "plan_id": text_payload(pl_same)["plan_id"], "request_id": "mcp-d4-same"},
                timeout=300,
            )
            self.assertFalse(ap_s.get("isError"), ap_s)
            self.assertEqual(text_payload(ap_s)["revision"], "r3")

            un = c.call_tool("undo_edit", {"workspace_id": "d4target", "expect_current_revision": "r3", "request_id": "mcp-d4-undo"})
            self.assertFalse(un.get("isError"), un)
            self.assertEqual(text_payload(un)["revision"], "r2")
        finally:
            c.close()

    def test_15_from_scratch_plot_to_edit_handoff_over_mcp_stdio(self):
        """Native E2E: CSV -> inspect_data -> scaffold -> validate -> render_plot -> inspect_project(plot_job_id) -> edit."""
        csv_rel = "native_plot_data.csv"
        csv_abs = self.input_root / csv_rel
        csv_abs.write_text(
            "Time_s,Potential_V,Sample\n"
            "0,1.0,Sample_A\n1,1.8,Sample_A\n2,2.5,Sample_A\n3,3.1,Sample_A\n"
            "0,0.8,Sample_B\n1,1.4,Sample_B\n2,2.0,Sample_B\n3,2.6,Sample_B\n",
            encoding="utf-8",
        )
        c = self._start()
        try:
            c.initialize()
            ins_d = text_payload(c.call_tool("inspect_data", {"data_path": csv_rel}))
            self.assertEqual(ins_d["status"], "ok")

            cfg = text_payload(c.call_tool("scaffold_plot_config", {"mode": "chart_grammar", "data_path": csv_rel}))["config"]
            cfg["title"] = "MCP_Native_Plot"
            cfg["data"]["x"] = "Time_s"
            cfg["data"]["y"] = "Potential_V"
            cfg["data"]["group"] = "Sample"
            cfg["data"]["x_unit"] = "s"
            cfg["data"]["y_unit"] = "V"
            cfg["data"]["mark"] = "line_scatter"

            val = text_payload(c.call_tool("validate_plot_config", {"config": cfg, "journal_spec": "nature_single_89mm"}))
            self.assertEqual(val["status"], "valid", val)

            rp_r = c.call_tool(
                "render_plot",
                {"config": cfg, "job_id": "nat-plot-1", "journal_spec": "nature_single_89mm", "skip_origin": False, "include_preview": True},
                timeout=300,
            )
            self.assertFalse(rp_r.get("isError"), rp_r)
            rp = text_payload(rp_r)
            self.assertEqual(rp["status"], "success")
            self.assertEqual(rp["execution_mode"], "origin_native", rp)
            self.assertTrue(rp["opju_rel"], rp)
            self.assertTrue(rp["image_included"], rp)
            img_blocks = [b for b in (rp_r.get("content") or []) if b.get("type") == "image"]
            self.assertEqual(len(img_blocks), 1)

            # Seamless handoff to interactive edit workspace via plot_job_id
            ins_p = text_payload(
                c.call_tool("inspect_project", {"plot_job_id": "nat-plot-1", "workspace_id": "natplotedit"}, timeout=180)
            )
            self.assertEqual(ins_p["status"], "success", ins_p)
            editable_plots = [o for o in ins_p["objects"] if o.get("editable")]
            self.assertGreaterEqual(len(editable_plots), 2, ins_p["objects"])
            target_p2 = editable_plots[1]

            pl = text_payload(
                c.call_tool(
                    "plan_edit",
                    {
                        "workspace_id": "natplotedit",
                        "base_revision": "r0",
                        "target_ref": target_p2["ref"],
                        "changes": [
                            {"property": "line_color", "expected": target_p2["line_color"], "value": "#174A83"},
                            {"property": "line_style", "expected": target_p2["line_style"], "value": "dash"},
                        ],
                    },
                )
            )
            self.assertEqual(pl["status"], "success", pl)
            ap = text_payload(
                c.call_tool(
                    "apply_edit",
                    {"workspace_id": "natplotedit", "plan_id": pl["plan_id"], "request_id": "nat-plot-edit-1"},
                    timeout=300,
                )
            )
            self.assertEqual(ap["status"], "success", ap)
            self.assertEqual(ap["revision"], "r1")
            self.assertTrue(ap["reopen_verified"])
            self.assertEqual((ap.get("current_refs") or {}).get("revision"), "r1")
            upd_p2 = next(o for o in ap["current_refs"]["objects"] if o["plot_num"] == target_p2["plot_num"])
            self.assertEqual(upd_p2["line_color"], "#174A83")
            self.assertEqual(upd_p2["line_style"], "dash")

            # Blocking #3 regression: current_refs.axes[*].title_text must equal title_raw_text
            # (incl. rich text / dynamic placeholder) and chain into plan_edit without ERR_EXPECTED_VALUE_MISMATCH
            ins_ax_x = next(a for a in ins_p["axes"] if a["axis"] == "x")
            cr_ax_x = next(a for a in ap["current_refs"]["axes"] if a["axis"] == "x")
            self.assertEqual(cr_ax_x["title_text"], ins_ax_x["title_raw_text"])
            pl_ax_chain = text_payload(
                c.call_tool(
                    "plan_edit",
                    {
                        "workspace_id": "natplotedit",
                        "base_revision": "r1",
                        "target_ref": cr_ax_x["ref"],
                        "changes": [
                            {"property": "title_text", "expected": cr_ax_x["title_text"], "value": "Time (s)"},
                        ],
                    },
                )
            )
            self.assertEqual(pl_ax_chain["status"], "success", pl_ax_chain)
        finally:
            c.close()

    def test_08_phase1_new_tools_offline_and_guardrails(self):
        """Verify propose_plot, extract_style (offline .pal -> render_plot), audit_opju, audit_paper, and doctor."""
        csv_rel = "phase1_data.csv"
        (self.input_root / csv_rel).write_text(
            "Time (s),Voltage (V),Voltage_SD\n0,1.0,0.05\n1,1.4,0.06\n2,1.9,0.04\n3,2.3,0.05\n",
            encoding="utf-8",
        )
        pal_rel = "lab_palette.pal"
        (self.input_root / pal_rel).write_text(
            "JASC-PAL\n0100\n3\n23 74 131\n192 57 43\n46 134 193\n",
            encoding="utf-8",
        )
        triage_dir = self.input_root / "triage_box"
        triage_dir.mkdir(exist_ok=True)
        outside_secret = self.tmp / "outside_escape.json"
        outside_secret.write_text('{"secret": true}\n', encoding="utf-8")
        bad_manifest_rel = "bad_manifest.json"
        (self.input_root / bad_manifest_rel).write_text(
            json.dumps({
                "journal_spec": "nature_single_89mm",
                "paper_style": "../outside_escape.json",
                "sample_registry": {},
                "figures": [],
            }),
            encoding="utf-8",
        )

        c = self._start()
        try:
            c.initialize()
            # 1. list_plot_catalog with include_doctor=True (offline static doctor)
            cat_doc = text_payload(c.call_tool("list_plot_catalog", {"query": "chart_grammar", "include_doctor": True}))
            self.assertEqual(cat_doc["status"], "ok")
            self.assertIsInstance(cat_doc.get("doctor"), dict)
            self.assertIn("recommended_execution_mode", cat_doc["doctor"])

            # 2. propose_plot (auto-pairs Voltage_SD -> y_err_col, returns portable starter_config)
            prop_r = c.call_tool("propose_plot", {"data_path": csv_rel, "journal_spec": "nature_single_89mm"})
            self.assertFalse(prop_r.get("isError"), prop_r)
            prop = text_payload(prop_r)
            starter = ((prop.get("chart_recommendation") or {}).get("starter_config") or {})
            self.assertTrue(starter, prop)
            self.assertNotIn("output_dir", starter)

            # 3. extract_style offline from .pal -> _styles/<id>/style_preset.json -> validate_plot_config
            ext_r = c.call_tool(
                "extract_style",
                {"source_paths": [pal_rel], "style_id": "lab_pal_v1", "skip_origin": True},
            )
            self.assertFalse(ext_r.get("isError"), ext_r)
            ext = text_payload(ext_r)
            self.assertEqual(ext.get("style_id"), "lab_pal_v1")
            self.assertEqual(ext.get("style_file_rel"), "_styles/lab_pal_v1/style_preset.json")
            starter["style_preset"] = ext["style_file_rel"]
            val_r = c.call_tool("validate_plot_config", {"config": starter, "journal_spec": "nature_single_89mm"})
            self.assertFalse(val_r.get("isError"), val_r)

            # Duplicate style_id must be rejected
            dup_r = c.call_tool("extract_style", {"source_paths": [pal_rel], "style_id": "lab_pal_v1", "skip_origin": True})
            self.assertTrue(dup_r.get("isError"))
            self.assertEqual(text_payload(dup_r).get("error_code"), "ERR_STYLE_EXISTS")

            # 4. audit_opju offline directory scan
            aud_r = c.call_tool("audit_opju", {"target_path": "triage_box", "skip_origin": True})
            self.assertFalse(aud_r.get("isError"), aud_r)

            # 5. audit_paper rejects traversal inside manifest.paper_style before calling CLI
            bad_p = c.call_tool("audit_paper", {"manifest_path": bad_manifest_rel})
            self.assertTrue(bad_p.get("isError"))
            self.assertEqual(text_payload(bad_p).get("error_code"), "ERR_PATH_OUTSIDE_ROOT")

            # 6. export_ppt rejects missing/multi source and invalid slide_size before COM
            bad_ppt = c.call_tool("export_ppt", {})
            self.assertTrue(bad_ppt.get("isError"))
            self.assertEqual(text_payload(bad_ppt).get("error_code"), "ERR_INVALID_ARGUMENT")
            bad_ppt2 = c.call_tool("export_ppt", {"project_path": "../escape.opju"})
            self.assertTrue(bad_ppt2.get("isError"))
            self.assertIn(text_payload(bad_ppt2).get("error_code"), ("ERR_PATH_OUTSIDE_ROOT", "ERR_SOURCE_NOT_FOUND"))
        finally:
            c.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
