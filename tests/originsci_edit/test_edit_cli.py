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


if __name__ == "__main__":
    unittest.main(verbosity=2)
