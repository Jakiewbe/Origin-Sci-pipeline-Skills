"""Offline (COM-free) contract, preview-audit and fault-injection tests for the edit workspace engine.

Run:  <py311> -B -m unittest tests.originsci_edit.test_edit_offline -v
      (or via tests/originsci_edit/run_edit_tests.py --offline)
"""
from __future__ import annotations

import json
import pickle
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _wk_fixture as fx  # noqa: E402

import origin_native_ops as ono  # noqa: E402
import origin_project_io as pio  # noqa: E402


def _rev_dirs(ws_dir: Path):
    return sorted(p.name for p in (ws_dir / "revisions").iterdir() if p.is_dir())


def _receipt(ws_dir: Path, rid: str):
    p = ws_dir / "requests" / f"{rid}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


class _Base(unittest.TestCase):
    pages = 1

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="originsci_edit_offline_"))
        self.ws, self.src = fx.make_workspace(self.tmp, pages=self.pages)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _apply(self, plan_id, request_id, stub=None, **stub_kw):
        stub = stub or fx.make_stub_execute(self.pages, **stub_kw)
        with mock.patch.object(ono, "_edit_execute_staged_change", stub):
            return ono.edit_apply_plan(self.ws, plan_id, request_id)


class TestPlanValidation(_Base):
    def _plan(self, changes, target="r0-g1-l1-p1", base="r0"):
        return ono.edit_plan_change(self.ws, base, target, changes)

    def assertRejected(self, res, code):
        self.assertEqual(res.get("status"), "rejected", res)
        self.assertEqual(res.get("error_code"), code, res)

    def test_01_valid_plan_reports_old_new_and_binding(self):
        res = self._plan([{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}])
        self.assertEqual(res["status"], "success")
        self.assertRegex(res["plan_id"], r"^pl-[0-9a-f]{16}$")
        self.assertEqual(res["old_values"], {"line_color": "#FF0000"})
        self.assertEqual(res["new_values"], {"line_color": "#174A83"})
        self.assertEqual(res["target"]["binding_fingerprint"], "fp-1")

    def test_02_unknown_target_ref_rejected(self):
        res = self._plan([{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}], target="r0-g1-l1-p9")
        self.assertRejected(res, "ERR_TARGET_NOT_FOUND")

    def test_03_page_ref_not_editable(self):
        res = self._plan([{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}], target="r0-g1")
        self.assertRejected(res, "ERR_TARGET_NOT_EDITABLE")

    def test_04_unknown_base_revision_rejected(self):
        res = self._plan([{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}], base="r1")
        self.assertRejected(res, "ERR_REVISION_MISSING")

    def test_05_unknown_field_in_change(self):
        res = self._plan([{"property": "line_color", "expected": "#FF0000", "value": "#174A83", "bogus": 1}])
        self.assertRejected(res, "ERR_UNKNOWN_FIELD")

    def test_06_missing_field_in_change(self):
        res = self._plan([{"property": "line_color", "expected": "#FF0000"}])
        self.assertRejected(res, "ERR_MISSING_FIELD")

    def test_07_unsupported_property(self):
        res = self._plan([{"property": "line_style", "expected": 0, "value": 1}])
        self.assertRejected(res, "ERR_UNSUPPORTED_PROPERTY")

    def test_08_invalid_color_format(self):
        res = self._plan([{"property": "line_color", "expected": "#FF0000", "value": "blue"}])
        self.assertRejected(res, "ERR_INVALID_COLOR")

    def test_09_pure_black_rejected(self):
        res = self._plan([{"property": "line_color", "expected": "#FF0000", "value": "#000000"}])
        self.assertRejected(res, "ERR_UNSUPPORTED_COLOR")

    def test_10_noop_change_rejected(self):
        res = self._plan([{"property": "line_color", "expected": "#FF0000", "value": "#ff0000"}])
        self.assertRejected(res, "ERR_NO_OP")

    def test_11_expected_value_mismatch(self):
        res = self._plan([{"property": "line_color", "expected": "#00FF00", "value": "#174A83"}])
        self.assertRejected(res, "ERR_EXPECTED_VALUE_MISMATCH")

    def test_12_width_out_of_range(self):
        res = self._plan([{"property": "line_width_pt", "expected": 0.5, "value": 99.0}])
        self.assertRejected(res, "ERR_OUT_OF_RANGE")

    def test_13_width_not_on_half_point_step(self):
        # 0.501 pt is not representable in Origin's 1/500 pt steps (0.501*500 = 250.5)
        res = self._plan([{"property": "line_width_pt", "expected": 0.5, "value": 0.501}])
        self.assertRejected(res, "ERR_OUT_OF_RANGE")

    def test_14_duplicate_property_rejected(self):
        res = self._plan([
            {"property": "line_color", "expected": "#FF0000", "value": "#174A83"},
            {"property": "line_color", "expected": "#FF0000", "value": "#174A84"},
        ])
        self.assertRejected(res, "ERR_DUPLICATE_CHANGE")

    def test_15_empty_changes_rejected(self):
        res = self._plan([])
        self.assertRejected(res, "ERR_INVALID_CHANGES")

    def test_16_valid_width_plan(self):
        res = self._plan([{"property": "line_width_pt", "expected": 0.5, "value": 2.0}])
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["new_values"], {"line_width_pt": 2.0})


class TestPreviewPrimitives(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="originsci_edit_prev_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_missing_or_corrupt_preview_not_comparable(self):
        a = self.tmp / "a.jpg"
        fx.write_preview(a)
        res = ono._edit_compare_preview_images(None, a)
        self.assertFalse(res["comparable"])
        self.assertIn("missing", res["error"])
        res = ono._edit_compare_preview_images(a, self.tmp / "nope.jpg")
        self.assertFalse(res["comparable"])
        bad = self.tmp / "bad.jpg"
        bad.write_bytes(b"not-a-jpeg")
        res = ono._edit_compare_preview_images(a, bad)
        self.assertFalse(res["comparable"])
        self.assertIn("unreadable", res["error"])

    def test_02_identical_and_band_changed(self):
        a = self.tmp / "a.jpg"
        fx.write_preview(a)
        res = ono._edit_compare_preview_images(a, a)
        self.assertTrue(res["comparable"] and res["byte_identical"])
        self.assertEqual(res["changed_pixels"], 0)
        b = self.tmp / "b.jpg"
        fx.write_preview(b, draw_band=True)
        res = ono._edit_compare_preview_images(a, b)
        self.assertTrue(res["comparable"])
        self.assertFalse(res["byte_identical"])
        self.assertGreater(res["changed_pixels"], 0)
        self.assertIsNotNone(res["changed_bbox_pct"])

    def test_03_shape_change_is_explicit_not_zero_change(self):
        a = self.tmp / "a.jpg"
        b = self.tmp / "b.jpg"
        fx.write_preview(a)
        fx.write_preview(b, w=fx.IMG_W + 10)
        res = ono._edit_compare_preview_images(a, b)
        self.assertTrue(res["comparable"])
        self.assertTrue(res["shape_changed"])
        self.assertIsNone(res["changed_fraction"])

    def test_04_region_audit_accepts_band_and_rejects_outside(self):
        a = self.tmp / "a.jpg"
        fx.write_preview(a)
        ok_b = self.tmp / "ok.jpg"
        fx.write_preview(ok_b, draw_band=True)
        regions = [[9.0, 48.0, 71.0, 62.0]]
        res = ono._edit_preview_region_audit(a, ok_b, regions)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["outside_allowed_pixels"], 0)
        bad = self.tmp / "bad.jpg"
        fx.write_preview(bad, draw_band=True, extra_bands=[(fx.OUTSIDE_ROWS[0], fx.OUTSIDE_ROWS[1], fx.OUTSIDE_X[0], fx.OUTSIDE_X[1])])
        res = ono._edit_preview_region_audit(a, bad, regions)
        self.assertFalse(res["ok"])
        self.assertGreater(res["outside_allowed_pixels"], 0)

    def test_05_region_audit_rejects_no_visible_change(self):
        a = self.tmp / "a.jpg"
        b = self.tmp / "b.jpg"
        fx.write_preview(a)
        fx.write_preview(b)
        res = ono._edit_preview_region_audit(a, b, [[9.0, 48.0, 71.0, 62.0]])
        self.assertFalse(res["ok"])
        self.assertIn("no visible pixel change", res.get("error", ""))


class TestApplyLifecycle(_Base):
    def test_20_apply_commit_and_idempotent_replay(self):
        plan = fx.plan_color(self.ws)
        res = self._apply(plan["plan_id"], "req-1")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["revision"], "r1")
        self.assertFalse(res["idempotent_replay"])
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1"])
        rd = _receipt(self.ws, "req-1")
        self.assertEqual(rd["status"], "committed")
        ws = pio.edit_ws_load(self.ws)
        self.assertEqual(ws["current_revision"], "r1")
        # replay same request
        res2 = self._apply(plan["plan_id"], "req-1")
        self.assertEqual(res2["status"], "success")
        self.assertTrue(res2["idempotent_replay"])
        self.assertEqual(res2["revision"], "r1")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1"])

    def test_21_same_request_id_different_content_conflict(self):
        p1 = fx.plan_color(self.ws)
        self.assertEqual(self._apply(p1["plan_id"], "req-x")["status"], "success")
        p2 = ono.edit_plan_change(self.ws, "r1", "r1-g1-l1-p1",
                                  [{"property": "line_color", "expected": "#174A83", "value": "#00AA00"}])
        res = self._apply(p2["plan_id"], "req-x")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_REQUEST_ID_CONFLICT")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1"])

    def test_22_stale_plan_after_edit(self):
        p1 = fx.plan_color(self.ws)
        p_stale = fx.plan_color(self.ws, value="#00AA00")  # also bound to r0
        self.assertEqual(self._apply(p1["plan_id"], "req-1")["status"], "success")
        res = self._apply(p_stale["plan_id"], "req-stale")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_PLAN_STALE")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1"])

    def test_23_source_changed_blocks_apply(self):
        plan = fx.plan_color(self.ws)
        self.src.write_bytes(b"USER-EDITED-SOURCE")
        res = self._apply(plan["plan_id"], "req-src")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_SOURCE_CHANGED")
        self.assertEqual(_rev_dirs(self.ws), ["r0"])

    def test_24_stub_native_failure_no_promotion_then_retry(self):
        plan = fx.plan_color(self.ws)
        res = self._apply(plan["plan_id"], "req-fail", fail=("ERR_EDIT_READBACK_MISMATCH", "stub readback failed"))
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_EDIT_READBACK_MISMATCH")
        self.assertFalse(res["promoted"])
        self.assertEqual(_rev_dirs(self.ws), ["r0"])
        self.assertEqual(_receipt(self.ws, "req-fail")["status"], "failed")
        self.assertEqual(list((self.ws / "staging").iterdir()), [])
        res2 = self._apply(plan["plan_id"], "req-fail")
        self.assertEqual(res2["status"], "success", res2)
        self.assertEqual(res2["revision"], "r1")

    def test_25_audit_failure_no_promotion(self):
        plan = fx.plan_color(self.ws)
        bad_audit = {"passed": False, "status": "error",
                     "blocking_errors": [{"code": "ERR_AUDIT_X", "detail": "stub audit failure"}], "warnings": []}
        res = self._apply(plan["plan_id"], "req-audit", audit=bad_audit)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_EDIT_AUDIT_FAILED")
        self.assertEqual(_rev_dirs(self.ws), ["r0"])
        self.assertEqual(_receipt(self.ws, "req-audit")["status"], "failed")

    def test_26_preview_export_error_no_promotion(self):
        plan = fx.plan_color(self.ws)
        res = self._apply(plan["plan_id"], "req-prev-err", preview_mode="error")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_UNEXPECTED_PREVIEW_CHANGE")
        self.assertIn("preview export failed", res["detail"])
        self.assertEqual(_rev_dirs(self.ws), ["r0"])

    def test_27_preview_missing_no_promotion(self):
        plan = fx.plan_color(self.ws)
        res = self._apply(plan["plan_id"], "req-prev-miss", preview_mode="missing")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_UNEXPECTED_PREVIEW_CHANGE")
        self.assertEqual(_rev_dirs(self.ws), ["r0"])

    def test_28_preview_shape_change_no_promotion(self):
        plan = fx.plan_color(self.ws)
        res = self._apply(plan["plan_id"], "req-prev-shape", preview_mode="size_change")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_UNEXPECTED_PREVIEW_CHANGE")
        self.assertIn("dimensions changed", res["detail"])
        self.assertEqual(_rev_dirs(self.ws), ["r0"])

    def test_29_pixel_change_outside_allowed_region_fails(self):
        plan = fx.plan_color(self.ws)
        res = self._apply(plan["plan_id"], "req-prev-out", outside_change=True)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_UNEXPECTED_PREVIEW_CHANGE")
        self.assertIn("outside", res["detail"])
        self.assertEqual(_rev_dirs(self.ws), ["r0"])

    def test_30_width_plan_applies_and_keeps_preview_gate(self):
        p1 = fx.plan_color(self.ws)
        self.assertEqual(self._apply(p1["plan_id"], "req-1")["status"], "success")
        p2 = fx.plan_width(self.ws, base_rev="r1", target_ref="r1-g1-l1-p1", expected=0.5, value=2.0)
        res = self._apply(p2["plan_id"], "req-2")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["revision"], "r2")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1", "r2"])


class TestApplyFaultInjection(_Base):
    def test_40_crash_after_native_save_before_promotion(self):
        plan = fx.plan_color(self.ws)
        stub = fx.make_stub_execute(self.pages)
        with mock.patch.object(ono, "_edit_execute_staged_change", stub), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("simulated crash before promotion")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan["plan_id"], "req-crash1")
        self.assertEqual(_rev_dirs(self.ws), ["r0"])
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r0")
        self.assertIsNone(_receipt(self.ws, "req-crash1"))
        # retry succeeds with the same request id and produces a single revision
        res = self._apply(plan["plan_id"], "req-crash1")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["revision"], "r1")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1"])

    def test_41_crash_after_dir_promotion_before_ledger(self):
        plan = fx.plan_color(self.ws)
        orig_aw = pio.edit_ws_atomic_write_json
        state = {"fired": False}

        def flaky_aw(path, payload):
            if (not state["fired"]) and str(path).replace("\\", "/").endswith("workspace.json") and (self.ws / "revisions" / "r1").is_dir():
                state["fired"] = True
                raise RuntimeError("simulated crash after revision dir promotion")
            return orig_aw(path, payload)

        stub = fx.make_stub_execute(self.pages)
        with mock.patch.object(ono, "_edit_execute_staged_change", stub), \
                mock.patch.object(pio, "edit_ws_atomic_write_json", side_effect=flaky_aw):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan["plan_id"], "req-crash2")
        self.assertTrue(state["fired"])
        self.assertTrue((self.ws / "revisions" / "r1" / "project.opju").is_file())
        ws_before = pio.edit_ws_load(self.ws, verify_files=False)
        self.assertEqual(ws_before["current_revision"], "r0")
        self.assertNotIn("r1", ws_before["revisions"])
        res = self._apply(plan["plan_id"], "req-crash2")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["recovered"], "orphan_revision_registered")
        self.assertEqual(res["revision"], "r1")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1"])
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r1")
        self.assertEqual(_receipt(self.ws, "req-crash2")["status"], "committed")

    def test_42_crash_after_ledger_before_receipt(self):
        plan = fx.plan_color(self.ws)
        orig_save = pio.edit_ws_save_request
        state = {"fired": False}

        def flaky_save(ws_root, request_id, receipt):
            if (not state["fired"]) and receipt.get("status") == "committed" and receipt.get("kind") == "apply":
                state["fired"] = True
                raise RuntimeError("simulated crash before receipt write")
            return orig_save(ws_root, request_id, receipt)

        stub = fx.make_stub_execute(self.pages)
        with mock.patch.object(ono, "_edit_execute_staged_change", stub), \
                mock.patch.object(pio, "edit_ws_save_request", side_effect=flaky_save):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan["plan_id"], "req-crash3")
        self.assertTrue(state["fired"])
        ws_mid = pio.edit_ws_load(self.ws)
        self.assertEqual(ws_mid["current_revision"], "r1")
        self.assertNotIn("req-crash3", [p.stem for p in (self.ws / "requests").glob("*.json")])
        res = self._apply(plan["plan_id"], "req-crash3")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["recovered"], "registered_revision_receipt_rebuilt")
        self.assertTrue(res["idempotent_replay"])
        self.assertEqual(res["revision"], "r1")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1"])
        self.assertEqual(_receipt(self.ws, "req-crash3")["status"], "committed")
        # replay again is stable
        res3 = self._apply(plan["plan_id"], "req-crash3")
        self.assertTrue(res3["idempotent_replay"])
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1"])

    def test_43_response_lost_then_retry(self):
        plan = fx.plan_color(self.ws)
        first = self._apply(plan["plan_id"], "req-lost")
        self.assertEqual(first["status"], "success")
        again = self._apply(plan["plan_id"], "req-lost")
        self.assertEqual(again["status"], "success")
        self.assertTrue(again["idempotent_replay"])
        self.assertEqual(again["revision"], first["revision"])
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1"])


class TestUndoLifecycle(_Base):
    def _make_two_edits(self):
        p1 = fx.plan_color(self.ws)
        self.assertEqual(self._apply(p1["plan_id"], "req-e1")["status"], "success")
        p2 = ono.edit_plan_change(self.ws, "r1", "r1-g1-l1-p1",
                                  [{"property": "line_color", "expected": "#174A83", "value": "#00AA00"}])
        self.assertEqual(self._apply(p2["plan_id"], "req-e2")["status"], "success")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1", "r2"])

    def test_50_undo_chain_and_no_double_step(self):
        self._make_two_edits()
        r1 = ono.edit_undo_change(self.ws, "r2", "undo-1")
        self.assertEqual(r1["status"], "success")
        self.assertEqual(r1["revision"], "r1")
        self.assertFalse(r1["idempotent_replay"])
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r1")
        # replay same request id must not step back again
        r1b = ono.edit_undo_change(self.ws, "r2", "undo-1")
        self.assertTrue(r1b["idempotent_replay"])
        self.assertEqual(r1b["revision"], "r1")
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r1")
        r0 = ono.edit_undo_change(self.ws, "r1", "undo-2")
        self.assertEqual(r0["status"], "success")
        self.assertEqual(r0["revision"], "r0")
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r0")
        no_parent = ono.edit_undo_change(self.ws, "r0", "undo-3")
        self.assertEqual(no_parent["status"], "error")
        self.assertEqual(no_parent["error_code"], "ERR_UNDO_NO_PARENT")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1", "r2"])
        # old revision files remain openable bytes
        for rev in ("r0", "r1", "r2"):
            self.assertTrue((self.ws / "revisions" / rev / "project.opju").is_file())

    def test_51_wrong_expected_current_rejected(self):
        self._make_two_edits()
        res = ono.edit_undo_change(self.ws, "r1", "undo-bad")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_REVISION_CONFLICT")
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r2")

    def test_52_edit_after_undo_does_not_overwrite_branch(self):
        self._make_two_edits()
        ono.edit_undo_change(self.ws, "r2", "undo-1")
        p3 = ono.edit_plan_change(self.ws, "r1", "r1-g1-l1-p1",
                                  [{"property": "line_color", "expected": "#174A83", "value": "#112233"}])
        res = self._apply(p3["plan_id"], "req-e3")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["revision"], "r3")
        self.assertEqual(res["parent_revision"], "r1")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1", "r2", "r3"])
        ws = pio.edit_ws_load(self.ws)
        self.assertEqual(ws["revisions"]["r3"]["parent"], "r1")
        self.assertEqual(ws["revisions"]["r2"]["parent"], "r1")

    def test_53_tampered_revision_blocks_undo(self):
        self._make_two_edits()
        proj = self.ws / "revisions" / "r1" / "project.opju"
        proj.write_bytes(proj.read_bytes() + b"-hand-edit")
        with self.assertRaises(ValueError) as ctx:
            ono.edit_undo_change(self.ws, "r2", "undo-tamper")
        self.assertIn("ERR_REVISION_TAMPERED", str(ctx.exception))
        self.assertEqual(pio.edit_ws_load(self.ws, verify_files=False)["current_revision"], "r2")

    def test_54_crash_after_pointer_switch_then_retry(self):
        self._make_two_edits()
        orig_save = pio.edit_ws_save_request
        state = {"fired": False}

        def flaky_save(ws_root, request_id, receipt):
            if (not state["fired"]) and receipt.get("status") == "committed" and receipt.get("kind") == "undo":
                state["fired"] = True
                raise RuntimeError("simulated crash after pointer switch")
            return orig_save(ws_root, request_id, receipt)

        with mock.patch.object(pio, "edit_ws_save_request", side_effect=flaky_save):
            with self.assertRaises(RuntimeError):
                ono.edit_undo_change(self.ws, "r2", "undo-crash1")
        self.assertTrue(state["fired"])
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r1")
        self.assertEqual(_receipt(self.ws, "undo-crash1")["status"], "pending")
        res = ono.edit_undo_change(self.ws, "r2", "undo-crash1")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["recovered"], "pending_undo_receipt_finalized")
        self.assertEqual(res["revision"], "r1")
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r1")
        self.assertEqual(_receipt(self.ws, "undo-crash1")["status"], "committed")
        # third call must not step back to r0
        res3 = ono.edit_undo_change(self.ws, "r2", "undo-crash1")
        self.assertEqual(res3["revision"], "r1")
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r1")

    def test_55_crash_before_pointer_switch_then_retry(self):
        self._make_two_edits()
        with mock.patch.object(pio, "edit_ws_switch_current", side_effect=RuntimeError("simulated crash before switch")):
            with self.assertRaises(RuntimeError):
                ono.edit_undo_change(self.ws, "r2", "undo-crash2")
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r2")
        self.assertEqual(_receipt(self.ws, "undo-crash2")["status"], "pending")
        res = ono.edit_undo_change(self.ws, "r2", "undo-crash2")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["revision"], "r1")
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r1")


class TestTwoPagePreviewIsolation(_Base):
    pages = 2

    def test_60_non_target_page_pixel_change_fails(self):
        plan = fx.plan_color(self.ws)
        res = self._apply(plan["plan_id"], "req-2p", non_target_changed=True)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_UNEXPECTED_PREVIEW_CHANGE")
        self.assertIn("non-target page", res["detail"])
        self.assertEqual(_rev_dirs(self.ws), ["r0"])

    def test_61_two_page_apply_ok(self):
        plan = fx.plan_color(self.ws)
        res = self._apply(plan["plan_id"], "req-2p-ok")
        self.assertEqual(res["status"], "success", res)
        pc = res["preview_comparison"]
        self.assertTrue(pc["FakePage"]["target_page"])
        self.assertTrue(pc["FakePage2"]["byte_identical"])
        self.assertEqual(pc["FakePage2"]["changed_pixels"], 0)


class TestWorkspaceLocking(_Base):
    def test_70_busy_workspace_reports_busy(self):
        holder_code = (
            "import sys, time\n"
            f"sys.path.insert(0, {str(fx.SCRIPTS_DIR)!r})\n"
            "import origin_project_io as pio\n"
            f"with pio.delivery_dir_lock({str(self.ws)!r}, timeout_sec=2.0):\n"
            "    print('LOCKED', flush=True)\n"
            "    time.sleep(4)\n"
        )
        proc = subprocess.Popen([sys.executable, "-B", "-c", holder_code], stdout=subprocess.PIPE, text=True)
        try:
            line = proc.stdout.readline().strip()
            self.assertEqual(line, "LOCKED")
            with self.assertRaises(Exception) as ctx:
                ono.edit_plan_change(
                    self.ws, "r0", "r0-g1-l1-p1",
                    [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
                    timeout_sec=0.5,
                )
            self.assertIn("ERR_WORKSPACE_BUSY", str(ctx.exception))
        finally:
            proc.kill()
            proc.wait(timeout=10)

    def test_71_member_path_traversal_rejected(self):
        for bad in ("../x", "a/../../b", "/abs", "C:/x", ""):
            with self.assertRaises(ValueError) as ctx:
                pio.edit_ws_member_path(self.ws, bad)
            self.assertIn("ERR_PATH_TRAVERSAL", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
