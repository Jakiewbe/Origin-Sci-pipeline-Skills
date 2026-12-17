"""CLI contract tests for the edit-workspace subcommands (offline: no OriginPro COM needed).

Run:  <py311> -B -m unittest tests.originsci_edit.test_edit_cli -v
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _wk_fixture as fx  # noqa: E402

RUN_PIPELINE = fx.SCRIPTS_DIR / "run_pipeline.py"


def _run(args, timeout=90):
    proc = subprocess.run(
        [sys.executable, "-B", str(RUN_PIPELINE)] + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    payload = None
    try:
        payload = json.loads(proc.stdout) if proc.stdout.strip() else None
    except ValueError:
        payload = None
    return proc.returncode, payload, proc.stdout, proc.stderr


class TestEditCli(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="originsci_edit_cli_"))
        self.ws, self.src = fx.make_workspace(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_help_lists_new_subcommands(self):
        rc, _, out, _ = _run(["--help"])
        self.assertEqual(rc, 0)
        for cmd in ("inspect-project", "preview-graph", "plan-edit", "apply-edit", "undo-edit"):
            self.assertIn(cmd, out)

    def test_02_preview_graph_ok_and_errors(self):
        pref = fx.page_ref(self.ws, "r0", 1)
        rc, pay, _, err = _run(["preview-graph", "--workspace", str(self.ws), "--revision", "r0", "--page", pref])
        self.assertEqual(rc, 0, err)
        self.assertEqual(pay["status"], "success")
        self.assertEqual(pay["page_long_name"], "循环曲线 A")
        self.assertNotIn("\ufffd", pay["page_long_name"])
        self.assertTrue(Path(pay["preview_path"]).is_file())
        rc, pay, _, _ = _run(["preview-graph", "--workspace", str(self.ws), "--revision", "r0", "--page", "FakePage"])
        self.assertEqual(rc, 0)
        self.assertEqual(pay["page_ref"], pref)
        rc, pay, _, _ = _run(["preview-graph", "--workspace", str(self.ws), "--revision", "r0", "--page", fx.page_ref(self.ws, "r0", 9)])
        self.assertEqual(rc, 2)
        rc, pay, _, _ = _run(["preview-graph", "--workspace", str(self.ws), "--revision", "r0", "--page", "../x"])
        self.assertEqual(rc, 2)

    def test_03_plan_edit_success_and_rejection_exit_codes(self):
        tref = fx.plot_ref(self.ws, "r0", 1, 1, 1)
        changes = json.dumps([{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}])
        rc, pay, out, err = _run([
            "plan-edit", "--workspace", str(self.ws), "--base-revision", "r0",
            "--target", tref, "--changes", changes,
        ])
        self.assertEqual(rc, 0, err or out)
        self.assertEqual(pay["status"], "success")
        self.assertRegex(pay["plan_id"], r"^pl-[0-9a-f]{16}$")
        # rejected request -> exit 2 with JSON body
        rc, pay, _, _ = _run([
            "plan-edit", "--workspace", str(self.ws), "--base-revision", "r0",
            "--target", tref, "--changes",
            json.dumps([{"property": "line_color", "expected": "#123456", "value": "#174A83"}]),
        ])
        self.assertEqual(rc, 2)
        self.assertEqual(pay["status"], "rejected")
        self.assertEqual(pay["error_code"], "ERR_EXPECTED_VALUE_MISMATCH")
        # malformed JSON -> non-zero, exact canonical error contract
        rc, pay, _, _ = _run([
            "plan-edit", "--workspace", str(self.ws), "--base-revision", "r0",
            "--target", tref, "--changes", "{not json",
        ])
        self.assertEqual(rc, 2)
        self.assertIsNotNone(pay)
        self.assertEqual(pay.get("error_code"), "ERR_CONFIG_JSON_SYNTAX")
        self.assertIn("hint", pay)

    def test_04_apply_missing_plan_and_undo_no_parent(self):
        rc, pay, _, _ = _run(["apply-edit", "--workspace", str(self.ws), "--plan-id", "pl-0000000000000000",
                              "--request-id", "cli-req-1"])
        self.assertEqual(rc, 2)
        self.assertIn("ERR_PLAN_NOT_FOUND", json.dumps(pay))
        rc, pay, _, _ = _run(["undo-edit", "--workspace", str(self.ws), "--expect-current", "r0",
                              "--request-id", "cli-undo-1"])
        self.assertEqual(rc, 2)
        self.assertEqual(pay["error_code"], "ERR_UNDO_NO_PARENT")

    def test_05_inspect_missing_source_rejected_before_com(self):
        rc, pay, _, _ = _run(["inspect-project", str(self.tmp / "nope.opju"), "--workspace", str(self.tmp / "ws2")])
        self.assertEqual(rc, 2)
        self.assertIn("ERR_SOURCE_NOT_FOUND", json.dumps(pay))
        self.assertFalse((self.tmp / "ws2" / "revisions").exists())

    def test_06_offline_edit_cli_zero_numpy_pandas_isolation(self):
        """Offline edit CLI commands (`preview-graph`, `plan-edit`, `undo-edit`) must not import numpy/pandas/matplotlib."""
        pref = fx.page_ref(self.ws, "r0", 1)
        tref = fx.plot_ref(self.ws, "r0", 1, 1, 1)
        cases = [
            (["preview-graph", "--workspace", str(self.ws), "--revision", "r0", "--page", pref], 0),
            (
                [
                    "plan-edit", "--workspace", str(self.ws), "--base-revision", "r0",
                    "--target", tref, "--changes",
                    json.dumps([{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]),
                ],
                0,
            ),
            (["undo-edit", "--workspace", str(self.ws), "--expect-current", "r0", "--request-id", "iso-undo-1"], 2),
        ]
        for cli_args, expected_rc in cases:
            probe_src = (
                "import json, runpy, sys\n"
                f"sys.argv = [{str(RUN_PIPELINE)!r}, *{cli_args!r}]\n"
                "try:\n"
                f"    runpy.run_path({str(RUN_PIPELINE)!r}, run_name='__main__')\n"
                "    rc = 0\n"
                "except SystemExit as exc:\n"
                "    rc = int(exc.code) if isinstance(exc.code, int) else (0 if exc.code is None else 1)\n"
                "heavy = sorted(m for m in ('numpy', 'pandas', 'scipy', 'matplotlib', 'PIL', 'origin_builder') if m in sys.modules)\n"
                "sys.stderr.write('EDIT_ISO=' + json.dumps({'rc': rc, 'heavy': heavy}) + '\\n')\n"
            )
            proc = subprocess.run(
                [sys.executable, "-B", "-c", probe_src],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            marker = next((ln for ln in reversed(proc.stderr.splitlines()) if ln.startswith("EDIT_ISO=")), "")
            self.assertTrue(marker, f"No probe marker for {cli_args}: {proc.stderr}")
            info = json.loads(marker[len("EDIT_ISO="):])
            self.assertEqual(info["rc"], expected_rc, f"{cli_args}: {info} stdout={proc.stdout}")
            self.assertEqual(info["heavy"], [], f"{cli_args} leaked heavy modules: {info['heavy']}")

    def test_07_legend_plan_edit_cli_and_preview_graph(self):
        ws_leg, _ = fx.make_workspace(self.tmp / "leg_ws", legend_editable=True, workspace_id="legcli")
        lref = fx.legend_ref(ws_leg, "r0", 1, 1)
        rc_pv, pay_pv, _, err_pv = _run(["preview-graph", "--workspace", str(ws_leg), "--revision", "r0", "--page", lref])
        self.assertEqual(rc_pv, 0, err_pv)
        self.assertEqual(pay_pv["page_short_name"], "FakePage")
        changes = json.dumps([
            {"property": "position_preset", "expected": "top_right", "value": "bottom_left"},
            {"property": "font_size_pt", "expected": 18.0, "value": 14.5},
        ])
        rc_pl, pay_pl, out_pl, err_pl = _run([
            "plan-edit", "--workspace", str(ws_leg), "--base-revision", "r0",
            "--target", lref, "--changes", changes,
        ])
        self.assertEqual(rc_pl, 0, err_pl or out_pl)
        self.assertEqual(pay_pl["status"], "success")
        self.assertEqual(pay_pl["target"]["kind"], "legend")
        self.assertEqual(pay_pl["new_values"], {"position_preset": "bottom_left", "font_size_pt": 14.5})

    def test_08_axis_plan_edit_cli_preview_and_zero_numpy_isolation(self):
        ws_ax, _ = fx.make_workspace(self.tmp / "ax_ws", axes_editable=True, workspace_id="axcli")
        xref = fx.axis_ref(ws_ax, "r0", 1, 1, "x")
        rc_pv, pay_pv, _, err_pv = _run(["preview-graph", "--workspace", str(ws_ax), "--revision", "r0", "--page", xref])
        self.assertEqual(rc_pv, 0, err_pv)
        self.assertEqual(pay_pv["page_short_name"], "FakePage")
        changes = json.dumps([
            {"property": "limits", "expected": [0.0, 10.0], "value": [1.0, 9.0]},
            {"property": "title_text", "expected": "%(?X)", "value": "Potential (V)"},
            {"property": "title_font_size_pt", "expected": 22.0, "value": 16.5},
        ])
        probe_src = (
            "import json, runpy, sys\n"
            f"argv = [{str(RUN_PIPELINE)!r}, 'plan-edit', '--workspace', {str(ws_ax)!r}, '--base-revision', 'r0', '--target', {xref!r}, '--changes', {changes!r}]\n"
            "sys.argv = argv\n"
            "try:\n"
            f"    runpy.run_path({str(RUN_PIPELINE)!r}, run_name='__main__')\n"
            "    rc = 0\n"
            "except SystemExit as exc:\n"
            "    rc = int(exc.code) if isinstance(exc.code, int) else (0 if exc.code is None else 1)\n"
            "heavy = sorted(m for m in ('numpy', 'pandas', 'scipy', 'matplotlib', 'PIL', 'origin_builder') if m in sys.modules)\n"
            "sys.stderr.write('AXIS_ISO=' + json.dumps({'rc': rc, 'heavy': heavy}) + '\\n')\n"
        )
        proc = subprocess.run([sys.executable, "-B", "-c", probe_src], capture_output=True, text=True, encoding="utf-8", timeout=30)
        marker = next((ln for ln in reversed(proc.stderr.splitlines()) if ln.startswith("AXIS_ISO=")), "")
        self.assertTrue(marker, proc.stderr)
        info = json.loads(marker[len("AXIS_ISO="):])
        self.assertEqual(info["rc"], 0, proc.stdout or proc.stderr)
        self.assertEqual(info["heavy"], [], info)
        pay_pl = json.loads(proc.stdout)
        self.assertEqual(pay_pl["status"], "success")
        self.assertEqual(pay_pl["target"]["kind"], "axis")
        self.assertEqual(pay_pl["new_values"]["limits"], [1.0, 9.0])
        self.assertEqual(pay_pl["new_values"]["title_text"], "Potential (V)")
        self.assertEqual(pay_pl["new_values"]["title_font_size_pt"], 16.5)

    def test_09_d4_copy_from_cli_and_zero_numpy_isolation(self):
        ws_src, _ = fx.make_workspace(
            self.tmp / "copy_src_ws",
            color="#174A83",
            line_style="dash",
            legend_editable=True,
            legend_fsize_pt=14.0,
            axes_editable=True,
            x_title_fsize=17.0,
            workspace_id="copysrc",
        )
        ws_tgt, _ = fx.make_workspace(
            self.tmp / "copy_tgt_ws",
            color="#FF0000",
            line_style="solid",
            legend_editable=True,
            legend_fsize_pt=18.0,
            axes_editable=True,
            x_title_fsize=22.0,
            workspace_id="copytgt",
        )
        src_p = fx.plot_ref(ws_src, "r0", 1, 1, 1)
        tgt_p = fx.plot_ref(ws_tgt, "r0", 1, 1, 1)
        probe_src = (
            "import json, runpy, sys\n"
            f"argv = [{str(RUN_PIPELINE)!r}, 'plan-edit', '--workspace', {str(ws_tgt)!r}, '--base-revision', 'r0', '--target', {tgt_p!r}, "
            f"'--copy-from-ref', {src_p!r}, '--copy-from-workspace', {str(ws_src)!r}, '--copy-properties', 'line_color,line_style']\n"
            "sys.argv = argv\n"
            "try:\n"
            f"    runpy.run_path({str(RUN_PIPELINE)!r}, run_name='__main__')\n"
            "    rc = 0\n"
            "except SystemExit as exc:\n"
            "    rc = int(exc.code) if isinstance(exc.code, int) else (0 if exc.code is None else 1)\n"
            "heavy = sorted(m for m in ('numpy', 'pandas', 'scipy', 'matplotlib', 'PIL', 'origin_builder') if m in sys.modules)\n"
            "sys.stderr.write('D4_ISO=' + json.dumps({'rc': rc, 'heavy': heavy}) + '\\n')\n"
        )
        proc = subprocess.run([sys.executable, "-B", "-c", probe_src], capture_output=True, text=True, encoding="utf-8", timeout=30)
        marker = next((ln for ln in reversed(proc.stderr.splitlines()) if ln.startswith("D4_ISO=")), "")
        self.assertTrue(marker, proc.stderr)
        info = json.loads(marker[len("D4_ISO="):])
        self.assertEqual(info["rc"], 0, proc.stdout or proc.stderr)
        self.assertEqual(info["heavy"], [], info)
        pay = json.loads(proc.stdout)
        self.assertEqual(pay["status"], "success")
        self.assertEqual(pay["new_values"], {"line_color": "#174A83", "line_style": "dash"})
        self.assertTrue(pay["source_provenance"]["cross_workspace"])

        # Same-workspace copy-from rejected with ERR_COPY_PROPERTY_FORBIDDEN for limits
        rc_bad, pay_bad, _, _ = _run([
            "plan-edit", "--workspace", str(ws_tgt), "--base-revision", "r0",
            "--target", fx.axis_ref(ws_tgt, "r0", 1, 1, "x"),
            "--copy-from-ref", fx.axis_ref(ws_src, "r0", 1, 1, "x"),
            "--copy-from-workspace", str(ws_src),
            "--copy-properties", '["limits"]',
        ])
        self.assertNotEqual(rc_bad, 0)
        self.assertEqual(pay_bad["error_code"], "ERR_COPY_PROPERTY_FORBIDDEN")


if __name__ == "__main__":
    unittest.main(verbosity=2)
