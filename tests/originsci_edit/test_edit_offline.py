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

import origin_edit_engine as ono  # noqa: E402
import origin_project_io as pio  # noqa: E402


def _rev_dirs(ws_dir: Path):
    return sorted(p.name for p in (ws_dir / "revisions").iterdir() if p.is_dir())


def _receipt(ws_dir: Path, rid: str):
    return pio.edit_ws_load_request(ws_dir, rid)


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
    def _plan(self, changes, target=None, base="r0"):
        ref = target if target is not None else fx.plot_ref(self.ws, base, 1, 1, 1)
        return ono.edit_plan_change(self.ws, base, ref, changes)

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
        res = self._plan([{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}], target=fx.plot_ref(self.ws, "r0", 1, 1, 9))
        self.assertRejected(res, "ERR_TARGET_NOT_FOUND")

    def test_03_page_ref_not_editable(self):
        res = self._plan([{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}], target=fx.page_ref(self.ws, "r0", 1))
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
        res = self._plan([{"property": "symbol_shape", "expected": 1, "value": 2}])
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

    def test_17_pure_black_expected_allowed_for_recoloring(self):
        ws_blk, _ = fx.make_workspace(self.tmp / "blk", color="#000000", workspace_id="blkws")
        ref_blk = fx.plot_ref(ws_blk, "r0", 1, 1, 1)
        ok = ono.edit_plan_change(
            ws_blk, "r0", ref_blk, [{"property": "line_color", "expected": "#000000", "value": "#174A83"}]
        )
        self.assertEqual(ok["status"], "success", ok)
        self.assertEqual(ok["old_values"], {"line_color": "#000000"})
        self.assertEqual(ok["new_values"], {"line_color": "#174A83"})
        # target value=#000000 remains rejected
        bad = ono.edit_plan_change(
            self.ws, "r0", fx.plot_ref(self.ws, "r0", 1, 1, 1),
            [{"property": "line_color", "expected": "#FF0000", "value": "#000000"}],
        )
        self.assertRejected(bad, "ERR_UNSUPPORTED_COLOR")

    def test_18_cross_workspace_ref_rejected(self):
        ws_other, _ = fx.make_workspace(self.tmp / "other", color="#FF0000", workspace_id="otherws")
        other_ref = fx.plot_ref(ws_other, "r0", 1, 1, 1)
        res = ono.edit_plan_change(
            self.ws, "r0", other_ref, [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]
        )
        self.assertRejected(res, "ERR_TARGET_SCOPE_MISMATCH")
        # unscoped legacy ref is also rejected on scoped workspace
        res2 = ono.edit_plan_change(
            self.ws, "r0", "r0-g1-l1-p1", [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]
        )
        self.assertRejected(res2, "ERR_TARGET_SCOPE_MISMATCH")
        # two distinct directories with IDENTICAL workspace_id + identical source bytes must still produce distinct refs
        ws_dup_a, _ = fx.make_workspace(self.tmp / "dirA", color="#FF0000", workspace_id="ws")
        ws_dup_b, _ = fx.make_workspace(self.tmp / "dirB", color="#FF0000", workspace_id="ws")
        ref_a = fx.plot_ref(ws_dup_a, "r0", 1, 1, 1)
        ref_b = fx.plot_ref(ws_dup_b, "r0", 1, 1, 1)
        self.assertNotEqual(ref_a, ref_b)
        res_dup = ono.edit_plan_change(
            ws_dup_b, "r0", ref_a, [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]
        )
        self.assertRejected(res_dup, "ERR_TARGET_SCOPE_MISMATCH")
        # legacy manifest lacking scope_token must be rejected by plan, preview, AND inspect
        man_p = ws_dup_b / "revisions" / "r0" / "manifest.json"
        man = json.loads(man_p.read_text(encoding="utf-8"))
        man["inventory"].pop("scope_token", None)
        man_sha = pio.edit_ws_atomic_write_json(man_p, man)
        ws_json = pio.edit_ws_load(ws_dup_b, verify_files=False)
        ws_json["revisions"]["r0"]["manifest_sha256"] = man_sha
        pio.edit_ws_atomic_write_json(ws_dup_b / "workspace.json", ws_json)
        res_leg = ono.edit_plan_change(
            ws_dup_b, "r0", "r0-g1-l1-p1", [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]
        )
        self.assertRejected(res_leg, "ERR_TARGET_SCOPE_MISMATCH")
        with self.assertRaises(ValueError) as ctx_pv:
            ono.edit_preview_graph(ws_dup_b, "r0", "FakePage")
        self.assertIn("ERR_TARGET_SCOPE_MISMATCH", str(ctx_pv.exception))
        with self.assertRaises(ValueError) as ctx_ins:
            ono.inspect_edit_project(self.tmp / "dirB" / "source.opju", ws_dup_b)
        self.assertIn("ERR_TARGET_SCOPE_MISMATCH", str(ctx_ins.exception))

    def test_19_missing_y_bounds_fails_closed_no_full_layer_fallback(self):
        page = {"height_in": 6.0}
        layer = {"rect_page_pct": [10.0, 10.0, 60.0, 60.0], "ylim": [0.0, 10.0], "legend": {"show": False}}
        plot = {"line_width_pt": 0.5, "y_data_bounds": None}
        regions, err = ono._edit_target_page_allowed_regions(page, layer, plot, [])
        self.assertIsNone(regions)
        self.assertIsNotNone(err)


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
        p2 = ono.edit_plan_change(self.ws, "r1", fx.plot_ref(self.ws, "r1", 1, 1, 1),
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
        p2 = fx.plan_width(self.ws, base_rev="r1", target_ref=fx.plot_ref(self.ws, "r1", 1, 1, 1), expected=0.5, value=2.0)
        res = self._apply(p2["plan_id"], "req-2")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["revision"], "r2")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1", "r2"])

    def test_31_tampered_plan_digest_rejected(self):
        plan = fx.plan_color(self.ws)
        pp = self.ws / "plans" / f"{plan['plan_id']}.json"
        obj = json.loads(pp.read_text(encoding="utf-8"))
        obj["changes"][0]["value"] = "#00AA00"
        pp.write_text(json.dumps(obj), encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            self._apply(plan["plan_id"], "req-tamper-plan")
        self.assertIn("ERR_INVALID_PLAN", str(ctx.exception))

    def test_32_retry_limit_and_ambiguous_staging_preserved(self):
        plan = fx.plan_color(self.ws)
        r1 = self._apply(plan["plan_id"], "req-lim", fail=("ERR_REOPEN_FAIL", "ambiguous post-save"), fail_stage="reopen")
        self.assertEqual(r1["status"], "error")
        self.assertEqual(r1["attempt_count"], 1)
        self.assertTrue(r1.get("preserved_staging_rel"))
        self.assertTrue((self.ws / r1["preserved_staging_rel"]).is_dir())
        # single automatic retry allowed (attempt 2)
        r2 = self._apply(plan["plan_id"], "req-lim", fail=("ERR_REOPEN_FAIL", "still failing"), fail_stage="reopen")
        self.assertEqual(r2["status"], "error")
        self.assertEqual(r2["attempt_count"], 2)
        # 3rd attempt blocked by retry cap
        r3 = self._apply(plan["plan_id"], "req-lim")
        self.assertEqual(r3["status"], "error")
        self.assertEqual(r3["error_code"], "ERR_RETRY_LIMIT_EXCEEDED")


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
        rec_mid = _receipt(self.ws, "req-crash1")
        self.assertIsNotNone(rec_mid)
        self.assertEqual(rec_mid["status"], "in_progress")
        self.assertEqual(rec_mid["attempt_count"], 1)
        # single automatic recovery retry succeeds with the same request id and produces a single revision
        res = self._apply(plan["plan_id"], "req-crash1")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["revision"], "r1")
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1"])

    def test_40b_repeated_crash_before_promotion_hits_retry_limit(self):
        plan = fx.plan_color(self.ws)
        stub = fx.make_stub_execute(self.pages)
        calls = {"n": 0}

        def counting_stub(**kwargs):
            calls["n"] += 1
            return stub(**kwargs)

        with mock.patch.object(ono, "_edit_execute_staged_change", counting_stub), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash before promotion")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan["plan_id"], "req-crash-lim")
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan["plan_id"], "req-crash-lim")
        self.assertEqual(calls["n"], 2)
        # 3rd attempt must be blocked without invoking the native callback again
        with mock.patch.object(ono, "_edit_execute_staged_change", counting_stub):
            res3 = ono.edit_apply_plan(self.ws, plan["plan_id"], "req-crash-lim")
        self.assertEqual(calls["n"], 2)
        self.assertEqual(res3["status"], "error")
        self.assertEqual(res3["error_code"], "ERR_RETRY_LIMIT_EXCEEDED")

    def test_40c_interrupted_requests_isolate_staging_dirs(self):
        """Requests A and B interrupting before promotion must never claim each other's staging directories."""
        plan_a = fx.plan_color(self.ws, value="#174A83")
        plan_b = fx.plan_color(self.ws, value="#008800")

        def make_marker_stub(marker: bytes):
            base_stub = fx.make_stub_execute(self.pages)

            def _wrapped(**kwargs):
                res = base_stub(**kwargs)
                Path(kwargs["staged_proj"]).write_bytes(marker)
                return res

            return _wrapped

        with mock.patch.object(ono, "_edit_execute_staged_change", make_marker_stub(b"STAGED-A")), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash A")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-iso-a")
        with mock.patch.object(ono, "_edit_execute_staged_change", make_marker_stub(b"STAGED-B")), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash B")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_b["plan_id"], "req-iso-b")
        # Both staging dirs exist independently under per-attempt hashed Windows-safe stage keys
        sk_a = pio.edit_ws_stage_key("r1", "req-iso-a", attempt=1)
        sk_b = pio.edit_ws_stage_key("r1", "req-iso-b", attempt=1)
        self.assertRegex(sk_a, r"^r1___[0-9a-f]{16}_t1$")
        self.assertNotEqual(pio.edit_ws_stage_key("r1", "req-A", attempt=1), pio.edit_ws_stage_key("r1", "req-a", attempt=1))
        self.assertNotEqual(pio.edit_ws_stage_key("r1", "req-A", attempt=1), pio.edit_ws_stage_key("r1", "req-A", attempt=2))
        self.assertNotEqual(pio.edit_ws_request_filename("req-A"), pio.edit_ws_request_filename("req-a"))
        # Workspace IDs still reject trailing '.' (Windows dir name), while request_ids allow it (hashed filenames)
        with self.assertRaises(ValueError):
            pio.edit_ws_validate_workspace_id("ws-bad.")
        self.assertEqual(pio.edit_ws_validate_request_id("undo-1."), "undo-1.")
        self.assertEqual((self.ws / "staging" / sk_a / "project.opju").read_bytes(), b"STAGED-A")
        self.assertEqual((self.ws / "staging" / sk_b / "project.opju").read_bytes(), b"STAGED-B")
        # Retrying A stages into `_t2`, preserves `_t1` in place without renaming, and leaves B untouched
        with mock.patch.object(ono, "_edit_execute_staged_change", make_marker_stub(b"STAGED-A2")), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash A2")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-iso-a")
        rec_a = _receipt(self.ws, "req-iso-a")
        self.assertEqual(rec_a.get("preserved_staging_rel"), f"staging/{sk_a}")
        self.assertEqual((self.ws / rec_a["preserved_staging_rel"] / "project.opju").read_bytes(), b"STAGED-A")
        self.assertEqual(
            (self.ws / "staging" / pio.edit_ws_stage_key("r1", "req-iso-a", attempt=2) / "project.opju").read_bytes(),
            b"STAGED-A2",
        )
        self.assertEqual((self.ws / "staging" / sk_b / "project.opju").read_bytes(), b"STAGED-B")

    def test_40d_case_distinct_request_ids_end_to_end_on_windows_ntfs(self):
        """Case-distinct IDs (`req-A` vs `req-a`) must have independent receipts and staging dirs on case-insensitive FS."""
        plan_upper = fx.plan_color(self.ws, value="#174A83")
        plan_lower = fx.plan_color(self.ws, value="#008800")

        def make_marker_stub(marker: bytes):
            base_stub = fx.make_stub_execute(self.pages)

            def _wrapped(**kwargs):
                res = base_stub(**kwargs)
                Path(kwargs["staged_proj"]).write_bytes(marker)
                return res

            return _wrapped

        with mock.patch.object(ono, "_edit_execute_staged_change", make_marker_stub(b"UPPER")), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash upper")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_upper["plan_id"], "req-A")
        # Different plan with case-distinct `req-a` must NOT hit ERR_REQUEST_ID_CONFLICT or touch `req-A`
        res_lower = self._apply(plan_lower["plan_id"], "req-a")
        self.assertEqual(res_lower["status"], "success", res_lower)
        self.assertEqual(res_lower["revision"], "r1")
        rec_upper = _receipt(self.ws, "req-A")
        rec_lower = _receipt(self.ws, "req-a")
        self.assertEqual(rec_upper["request_id"], "req-A")
        self.assertEqual(rec_upper["status"], "in_progress")
        self.assertEqual(rec_lower["request_id"], "req-a")
        self.assertEqual(rec_lower["status"], "committed")
        self.assertEqual(
            (self.ws / "staging" / pio.edit_ws_stage_key("r1", "req-A", attempt=1) / "project.opju").read_bytes(),
            b"UPPER",
        )
        # Separate on-disk receipt files exist under requests/
        self.assertTrue((self.ws / "requests" / pio.edit_ws_request_filename("req-A")).is_file())
        self.assertTrue((self.ws / "requests" / pio.edit_ws_request_filename("req-a")).is_file())

    def test_40e_legacy_receipts_replay_and_leave_unknown_stage_dirs_untouched(self):
        """Pre-upgrade `<rid>.json` receipts (incl. trailing-dot `undo-1.`) stay readable while unknown stage dirs are untouched."""
        plan = fx.plan_color(self.ws, value="#174A83")
        eff_digest = ono._edit_sha(
            {
                "base_revision": "r0",
                "target_ref": plan["target_ref"],
                "changes": plan["changes"],
            }
        )
        # 1. Pre-upgrade legacy `in_progress` receipt at `requests/req-a.json` with non-hashed stage_key
        legacy_skey = f"r1__h{pio.edit_ws_stage_key('r1', 'req-a').split('___')[1]}"
        legacy_stage_dir = self.ws / "staging" / legacy_skey
        legacy_stage_dir.mkdir(parents=True, exist_ok=True)
        (legacy_stage_dir / "project.opju").write_bytes(b"LEGACY-UNTOUCHED")
        # Literal `h<16hex>` request_id never collides with `req-a`'s triple-underscore `r1___<16hex>`
        literal_h_rid = legacy_skey.split("__", 1)[1]
        self.assertNotEqual(pio.edit_ws_stage_key("r1", "req-a"), legacy_skey)
        self.assertNotEqual(pio.edit_ws_stage_key("r1", literal_h_rid), pio.edit_ws_stage_key("r1", "req-a"))
        legacy_rec = {
            "schema_version": ono.EDIT_REQUEST_SCHEMA,
            "kind": "apply",
            "workspace_id": pio.edit_ws_load(self.ws, verify_files=False)["workspace_id"],
            "request_id": "req-a",
            "request_digest": eff_digest,
            "plan_id": plan["plan_id"],
            "status": "in_progress",
            "attempt_count": 1,
            "execution_mode": "origin_native",
            "base_revision": "r0",
            "target_revision": "r1",
            "stage_key": legacy_skey,
            "started_at": ono._edit_now_iso(),
        }
        (self.ws / "requests").mkdir(parents=True, exist_ok=True)
        (self.ws / "requests" / "req-a.json").write_text(json.dumps(legacy_rec), encoding="utf-8")
        # Case-distinct `req-A` must NOT read legacy `req-a.json` on Windows NTFS
        self.assertIsNone(pio.edit_ws_load_request(self.ws, "req-A"))
        self.assertEqual(pio.edit_ws_load_request(self.ws, "req-a")["stage_key"], legacy_skey)
        # Retrying `req-a` stages into its disjoint `r1___<16hex>` dir without touching/deleting `legacy_stage_dir`
        with mock.patch.object(ono, "_edit_execute_staged_change", fx.make_stub_execute(self.pages)), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash retry")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan["plan_id"], "req-a")
        rec_after = _receipt(self.ws, "req-a")
        self.assertEqual(rec_after["attempt_count"], 2)
        self.assertIsNone(rec_after.get("preserved_staging_rel"))
        self.assertEqual((legacy_stage_dir / "project.opju").read_bytes(), b"LEGACY-UNTOUCHED")
        # 2. Legacy trailing-dot receipt (`undo-1.`) committed at `requests/undo-1..json` replays cleanly
        res_apply = self._apply(plan["plan_id"], "req-dot.")
        self.assertEqual(res_apply["status"], "success", res_apply)
        res_undo = ono.edit_undo_change(self.ws, "r1", "undo-1.")
        self.assertEqual(res_undo["status"], "success", res_undo)
        hashed_undo = self.ws / "requests" / pio.edit_ws_request_filename("undo-1.")
        legacy_undo = self.ws / "requests" / "undo-1..json"
        hashed_undo.rename(legacy_undo)
        res_undo_replay = ono.edit_undo_change(self.ws, "r1", "undo-1.")
        self.assertEqual(res_undo_replay["status"], "success", res_undo_replay)
        self.assertTrue(res_undo_replay["idempotent_replay"])
        self.assertEqual(res_undo_replay["revision"], "r0")

    def test_40f_retry_after_undo_preserves_prior_rev_stage_dir(self):
        """After A interrupts on r1, B commits r1, and undo returns to r0, A's retry (target r2) preserves r1___<hash>."""
        plan_a = fx.plan_color(self.ws, value="#174A83")
        plan_b = fx.plan_color(self.ws, value="#008800")

        def make_marker_stub(marker: bytes):
            base_stub = fx.make_stub_execute(self.pages)

            def _wrapped(**kwargs):
                res = base_stub(**kwargs)
                Path(kwargs["staged_proj"]).write_bytes(marker)
                return res

            return _wrapped

        # 1. Request A interrupts on r1 -> stages into `staging/r1___<hash(A)>_t1`
        with mock.patch.object(ono, "_edit_execute_staged_change", make_marker_stub(b"A-TRY1-R1")), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash A r1")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-undo-retry-a")
        sk_a_r1 = pio.edit_ws_stage_key("r1", "req-undo-retry-a", attempt=1)
        self.assertEqual((self.ws / "staging" / sk_a_r1 / "project.opju").read_bytes(), b"A-TRY1-R1")
        # 2. Same-rev retry crashes BEFORE receipt write (no rename happens!), THEN B commits r1 & undoes to r0
        with mock.patch.object(pio, "edit_ws_save_request", side_effect=RuntimeError("crash same-rev before receipt")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-undo-retry-a")
        res_b = self._apply(plan_b["plan_id"], "req-undo-retry-b")
        self.assertEqual(res_b["status"], "success", res_b)
        self.assertEqual(res_b["revision"], "r1")
        res_undo = ono.edit_undo_change(self.ws, "r1", "undo-for-retry")
        self.assertEqual(res_undo["status"], "success", res_undo)
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r0")
        self.assertEqual(pio.edit_ws_next_revision_id(pio.edit_ws_load(self.ws)), "r2")
        # 3. Retrying A (now targeting r2) keeps `r1___<hash(A)>_t1` intact and survives another crash before receipt write
        with mock.patch.object(pio, "edit_ws_save_request", side_effect=RuntimeError("crash cross-rev before receipt")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-undo-retry-a")
        with mock.patch.object(ono, "_edit_execute_staged_change", make_marker_stub(b"A-TRY2-R2")), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash A r2")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-undo-retry-a")
        rec_a = _receipt(self.ws, "req-undo-retry-a")
        self.assertEqual(rec_a["attempt_count"], 2)
        self.assertEqual(rec_a["target_revision"], "r2")
        self.assertEqual(rec_a["stage_key"], pio.edit_ws_stage_key("r2", "req-undo-retry-a", attempt=2))
        self.assertEqual(rec_a.get("preserved_staging_rel"), f"staging/{sk_a_r1}")
        self.assertEqual((self.ws / rec_a["preserved_staging_rel"] / "project.opju").read_bytes(), b"A-TRY1-R1")
        # 4. PermissionError inspecting older-rev stage dir must NOT block the r3 retry
        with mock.patch.object(ono, "_edit_execute_staged_change", make_marker_stub(b"C-TRY1-R2")), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash C r2")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-undo-retry-c")
        sk_c_r2 = pio.edit_ws_stage_key("r2", "req-undo-retry-c", attempt=1)
        res_d = self._apply(plan_b["plan_id"], "req-undo-retry-d")
        self.assertEqual(res_d["revision"], "r2")
        ono.edit_undo_change(self.ws, "r2", "undo-for-retry-2")
        orig_member = pio.edit_ws_member_path

        def deny_old_member(ws_root, rel):
            if rel == f"staging/{sk_c_r2}":
                raise PermissionError("simulated permission error inspecting older rev dir")
            return orig_member(ws_root, rel)

        with mock.patch.object(pio, "edit_ws_member_path", side_effect=deny_old_member), \
                mock.patch.object(ono, "_edit_execute_staged_change", make_marker_stub(b"C-TRY2-R3")), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash C r3")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-undo-retry-c")
        rec_c = _receipt(self.ws, "req-undo-retry-c")
        self.assertEqual(rec_c["attempt_count"], 2)
        self.assertEqual(rec_c["target_revision"], "r3")
        self.assertIsNone(rec_c.get("preserved_staging_rel"))
        self.assertEqual((self.ws / "staging" / sk_c_r2 / "project.opju").read_bytes(), b"C-TRY1-R2")
        # 5. Same-rev retry crashing before receipt write preserves `_t1` cleanly and commits `_t2`
        with mock.patch.object(ono, "_edit_execute_staged_change", make_marker_stub(b"E-TRY1-R3")), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash E r3")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-same-rev-e")
        with mock.patch.object(pio, "edit_ws_save_request", side_effect=RuntimeError("crash before receipt")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-same-rev-e")
        with mock.patch.object(ono, "_edit_execute_staged_change", make_marker_stub(b"E-TRY2-R3")), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash E r3 try2")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-same-rev-e")
        sk_e_r3 = pio.edit_ws_stage_key("r3", "req-same-rev-e", attempt=1)
        rec_e = _receipt(self.ws, "req-same-rev-e")
        self.assertEqual(rec_e["attempt_count"], 2)
        self.assertEqual(rec_e.get("preserved_staging_rel"), f"staging/{sk_e_r3}")
        self.assertEqual((self.ws / rec_e["preserved_staging_rel"] / "project.opju").read_bytes(), b"E-TRY1-R3")
        # 6. Pre-attempt-suffix `r3___<hash>` receipt whose dir was already renamed to `_interrupted_..._try1` recovers cleanly
        ws_id = pio.edit_ws_load(self.ws, verify_files=False)["workspace_id"]
        eff_a = ono._edit_sha(
            {"base_revision": "r0", "target_ref": plan_a["target_ref"], "changes": plan_a["changes"]}
        )
        sk_f_old = pio.edit_ws_stage_key("r3", "req-upgraded-f")
        int_f_dir = self.ws / "staging" / f"_interrupted_{sk_f_old}_try1"
        int_f_dir.mkdir(parents=True, exist_ok=True)
        (int_f_dir / "project.opju").write_bytes(b"F-PRE-UPGRADE-RENAMED")
        pio.edit_ws_save_request(
            self.ws,
            "req-upgraded-f",
            {
                "schema_version": ono.EDIT_REQUEST_SCHEMA,
                "kind": "apply",
                "workspace_id": ws_id,
                "request_id": "req-upgraded-f",
                "request_digest": eff_a,
                "plan_id": plan_a["plan_id"],
                "status": "in_progress",
                "attempt_count": 1,
                "execution_mode": "origin_native",
                "base_revision": "r0",
                "target_revision": "r3",
                "stage_key": sk_f_old,
                "started_at": ono._edit_now_iso(),
            },
        )
        with mock.patch.object(ono, "_edit_execute_staged_change", make_marker_stub(b"F-TRY2-R3")), \
                mock.patch.object(pio, "edit_ws_commit_revision", side_effect=RuntimeError("crash F r3 try2")):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan_a["plan_id"], "req-upgraded-f")
        rec_f = _receipt(self.ws, "req-upgraded-f")
        self.assertEqual(rec_f["attempt_count"], 2)
        self.assertEqual(rec_f.get("preserved_staging_rel"), f"staging/_interrupted_{sk_f_old}_try1")
        self.assertEqual((self.ws / rec_f["preserved_staging_rel"] / "project.opju").read_bytes(), b"F-PRE-UPGRADE-RENAMED")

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
        self.assertEqual(_receipt(self.ws, "req-crash3")["status"], "in_progress")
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

    def test_42b_recovery_verifies_preview_presence_and_staged_seal_rejects_missing_preview(self):
        plan = fx.plan_color(self.ws)
        orig_save = pio.edit_ws_save_request
        state = {"fired": False}

        def flaky_save(ws_root, request_id, receipt):
            if (not state["fired"]) and receipt.get("status") == "committed" and receipt.get("kind") == "apply":
                state["fired"] = True
                raise RuntimeError("crash before receipt")
            return orig_save(ws_root, request_id, receipt)

        stub = fx.make_stub_execute(self.pages)
        with mock.patch.object(ono, "_edit_execute_staged_change", stub), \
                mock.patch.object(pio, "edit_ws_save_request", side_effect=flaky_save):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan["plan_id"], "req-rec-pv")
        # delete r1 preview before recovery -> must fail closed just like normal replay
        man_r1 = pio.edit_ws_read_revision_manifest(self.ws, pio.edit_ws_load(self.ws, verify_files=False), "r1")
        pv_rel = man_r1["previews"]["FakePage"]["preview_rel"]
        (self.ws / "revisions" / "r1" / pv_rel).unlink()
        rec_res = self._apply(plan["plan_id"], "req-rec-pv")
        self.assertEqual(rec_res["status"], "error")
        self.assertEqual(rec_res["error_code"], "ERR_RECEIPT_ARTIFACTS_MISSING")
        # pre-promotion preview hash collection also rejects a missing staged preview
        with self.assertRaises(FileNotFoundError):
            pio._edit_ws_collect_preview_hashes(self.ws / "revisions" / "r1", man_r1)

    def test_43_response_lost_then_retry(self):
        plan = fx.plan_color(self.ws)
        first = self._apply(plan["plan_id"], "req-lost")
        self.assertEqual(first["status"], "success")
        again = self._apply(plan["plan_id"], "req-lost")
        self.assertEqual(again["status"], "success")
        self.assertTrue(again["idempotent_replay"])
        self.assertEqual(again["revision"], first["revision"])
        self.assertEqual(_rev_dirs(self.ws), ["r0", "r1"])

    def test_44_unsealed_or_tampered_orphan_rejected(self):
        plan = fx.plan_color(self.ws)
        orig_aw = pio.edit_ws_atomic_write_json
        state = {"fired": False}

        def flaky_aw(path, payload):
            if (not state["fired"]) and str(path).replace("\\", "/").endswith("workspace.json") and (self.ws / "revisions" / "r1").is_dir():
                state["fired"] = True
                raise RuntimeError("simulated crash after promotion")
            return orig_aw(path, payload)

        stub = fx.make_stub_execute(self.pages)
        with mock.patch.object(ono, "_edit_execute_staged_change", stub), \
                mock.patch.object(pio, "edit_ws_atomic_write_json", side_effect=flaky_aw):
            with self.assertRaises(RuntimeError):
                ono.edit_apply_plan(self.ws, plan["plan_id"], "req-tamper-orphan")
        # Tamper with orphan project bytes -> pre-promotion seal MUST reject it
        proj = self.ws / "revisions" / "r1" / "project.opju"
        proj.write_bytes(proj.read_bytes() + b"-tampered")
        res = self._apply(plan["plan_id"], "req-tamper-orphan")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_REVISION_TAMPERED")
        # Removing pre-promotion seal altogether -> also rejected (never blindly re-hashed)
        pio.edit_ws_clear_pending_commit(self.ws, "r1")
        res2 = self._apply(plan["plan_id"], "req-tamper-orphan")
        self.assertEqual(res2["status"], "error")
        self.assertEqual(res2["error_code"], "ERR_WORKSPACE_CORRUPT")

    def test_45_r0_crash_after_rename_recovers_via_seal(self):
        ws2_root = self.tmp / "r0crash"
        ws2_root.mkdir(parents=True)
        src2 = ws2_root / "source.opju"
        src2.write_bytes(b"FAKE-OPJU-R0-CRASH")
        ws2_dir = ws2_root / "ws"
        ws2 = pio.edit_ws_create(ws2_dir, src2, workspace_id="r0crashws")
        staged = ws2_dir / "staging" / "r0"
        staged.mkdir(parents=True)
        (staged / "project.opju").write_bytes(b"FAKE-OPJU-R0-CRASH")
        inv = fx.fake_inventory("r0", scope_token=ono._edit_workspace_scope_token(ws2))
        previews = fx._preview_entries_for(staged, 1)
        manifest = ono._edit_build_manifest("r0", kind="source_snapshot", parent=None, ws=ws2, inventory=inv, previews=previews)
        orig_aw = pio.edit_ws_atomic_write_json
        fired = {"v": False}

        def crash_r0_ledger(path, payload):
            if (not fired["v"]) and str(path).replace("\\", "/").endswith("workspace.json") and (ws2_dir / "revisions" / "r0").is_dir():
                fired["v"] = True
                raise RuntimeError("crash after r0 rename")
            return orig_aw(path, payload)

        with mock.patch.object(pio, "edit_ws_atomic_write_json", side_effect=crash_r0_ledger):
            with self.assertRaises(RuntimeError):
                pio.edit_ws_commit_revision(
                    ws2_dir, ws2, rev_id="r0", staged_project=staged / "project.opju",
                    manifest=manifest, kind="source_snapshot", parent=None, set_current=True,
                )
        self.assertTrue(fired["v"])
        # Recovery succeeds via pre-promotion seal
        ws_loaded = pio.edit_ws_load(ws2_dir, verify_files=False)
        ws_rec, did_rec = pio.edit_ws_recover_pending_r0(ws2_dir, ws_loaded)
        self.assertTrue(did_rec)
        self.assertEqual(ws_rec["current_revision"], "r0")
        self.assertIsNone(pio.edit_ws_load_pending_commit(ws2_dir, "r0"))

    def test_46_committed_replay_verifies_preview_exists_and_hash(self):
        plan = fx.plan_color(self.ws)
        first = self._apply(plan["plan_id"], "req-pv-check")
        self.assertEqual(first["status"], "success")
        pv_rel = first["previews"]["after"]["FakePage"]["preview_rel"]
        pv_path = self.ws / pv_rel
        # Corrupt preview bytes -> replay must detect tampering
        pv_path.write_bytes(b"CORRUPT-JPG")
        res_tamper = self._apply(plan["plan_id"], "req-pv-check")
        self.assertEqual(res_tamper["status"], "error")
        self.assertEqual(res_tamper["error_code"], "ERR_REVISION_TAMPERED")
        # Delete preview -> replay must detect missing artifact
        pv_path.unlink()
        res_miss = self._apply(plan["plan_id"], "req-pv-check")
        self.assertEqual(res_miss["status"], "error")
        self.assertEqual(res_miss["error_code"], "ERR_RECEIPT_ARTIFACTS_MISSING")

    def test_47_capture_bounds_error_fails_closed(self):
        class _FakeSheet:
            name = "Run1"

            def to_list(self, ci):
                return [1.0, 2.0, 3.0]

        class _FakeBook:
            name = "Bk1"

            def __iter__(self):
                return iter([_FakeSheet()])

        class _FakeOp:
            def pages(self, kind):
                return [_FakeBook()] if kind == "w" else []

        fake_snap = {
            "graphs": {},
            "workbooks": {
                "Bk1": {"sheets": {"Run1": {"columns": [{"short_name": "A", "row_count": 0, "bounds_error": True}]}}}
            },
            "operations": [],
        }
        import origin_builder as ob_mod

        with mock.patch.object(ob_mod, "snapshot_origin_project", return_value=fake_snap):
            with self.assertRaises(RuntimeError) as ctx:
                ono._edit_capture_project_state(_FakeOp(), self.tmp, "r0")
        self.assertIn("ERR_CAPTURE_INCOMPLETE", str(ctx.exception))


class TestUndoLifecycle(_Base):
    def _make_two_edits(self):
        p1 = fx.plan_color(self.ws)
        self.assertEqual(self._apply(p1["plan_id"], "req-e1")["status"], "success")
        p2 = ono.edit_plan_change(self.ws, "r1", fx.plot_ref(self.ws, "r1", 1, 1, 1),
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
        p3 = ono.edit_plan_change(self.ws, "r1", fx.plot_ref(self.ws, "r1", 1, 1, 1),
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

    def test_54b_pending_undo_recovery_fails_when_target_preview_missing(self):
        self._make_two_edits()
        orig_save = pio.edit_ws_save_request
        state = {"fired": False}

        def flaky_save(ws_root, request_id, receipt):
            if (not state["fired"]) and receipt.get("status") == "committed" and receipt.get("kind") == "undo":
                state["fired"] = True
                raise RuntimeError("crash after pointer switch")
            return orig_save(ws_root, request_id, receipt)

        with mock.patch.object(pio, "edit_ws_save_request", side_effect=flaky_save):
            with self.assertRaises(RuntimeError):
                ono.edit_undo_change(self.ws, "r2", "undo-pv-miss")
        man_r1 = pio.edit_ws_read_revision_manifest(self.ws, pio.edit_ws_load(self.ws, verify_files=False), "r1")
        pv_rel = man_r1["previews"]["FakePage"]["preview_rel"]
        (self.ws / "revisions" / "r1" / pv_rel).unlink()
        res = ono.edit_undo_change(self.ws, "r2", "undo-pv-miss")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_RECEIPT_ARTIFACTS_MISSING")

    def test_54c_undo_missing_preview_does_not_switch_pointer_first_or_pending(self):
        self._make_two_edits()
        man_r1 = pio.edit_ws_read_revision_manifest(self.ws, pio.edit_ws_load(self.ws, verify_files=False), "r1")
        pv_rel = man_r1["previews"]["FakePage"]["preview_rel"]
        pv_path = self.ws / "revisions" / "r1" / pv_rel
        # (a) First-time undo with missing parent preview -> fails AND pointer remains r2
        pv_bytes = pv_path.read_bytes()
        pv_path.unlink()
        res_first = ono.edit_undo_change(self.ws, "r2", "undo-first-nopv")
        self.assertEqual(res_first["status"], "error")
        self.assertEqual(res_first["error_code"], "ERR_RECEIPT_ARTIFACTS_MISSING")
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r2")
        # (b) Crash before switch (pending receipt persisted), then preview deleted -> retry MUST NOT switch pointer
        pv_path.write_bytes(pv_bytes)
        with mock.patch.object(pio, "edit_ws_switch_current", side_effect=RuntimeError("crash before switch")):
            with self.assertRaises(RuntimeError):
                ono.edit_undo_change(self.ws, "r2", "undo-pend-nopv")
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r2")
        pv_path.unlink()
        res_pend = ono.edit_undo_change(self.ws, "r2", "undo-pend-nopv")
        self.assertEqual(res_pend["status"], "error")
        self.assertEqual(res_pend["error_code"], "ERR_RECEIPT_ARTIFACTS_MISSING")
        self.assertEqual(pio.edit_ws_load(self.ws)["current_revision"], "r2")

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
                    self.ws, "r0", fx.plot_ref(self.ws, "r0", 1, 1, 1),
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


class TestD1LineStyleAndScatter(_Base):
    def _plan(self, changes, *, base="r0", target=None):
        ref = target if target is not None else fx.plot_ref(self.ws, base, 1, 1, 1)
        return ono.edit_plan_change(self.ws, base, ref, changes)

    def assertRejected(self, res, code):
        self.assertEqual(res["status"], "rejected", res)
        self.assertEqual(res["error_code"], code, res)

    def test_72_line_style_plan_validation_and_normalization(self):
        ok = self._plan([{"property": "line_style", "expected": "Solid", "value": "Dash_Dot"}])
        self.assertEqual(ok["status"], "success", ok)
        self.assertEqual(ok["old_values"], {"line_style": "solid"})
        self.assertEqual(ok["new_values"], {"line_style": "dash_dot"})
        bad_type = self._plan([{"property": "line_style", "expected": 0, "value": 1}])
        self.assertRejected(bad_type, "ERR_INVALID_LINE_STYLE")
        bad_val = self._plan([{"property": "line_style", "expected": "solid", "value": "zigzag"}])
        self.assertRejected(bad_val, "ERR_INVALID_LINE_STYLE")
        noop = self._plan([{"property": "line_style", "expected": "solid", "value": "SOLID"}])
        self.assertRejected(noop, "ERR_NO_OP")
        mismatch = self._plan([{"property": "line_style", "expected": "dash", "value": "dot"}])
        self.assertRejected(mismatch, "ERR_EXPECTED_VALUE_MISMATCH")

    def test_73_cross_kind_property_applicability_rejected(self):
        # Plain line rejects symbol properties
        for ch in (
            {"property": "symbol_color", "expected": "#FF0000", "value": "#174A83"},
            {"property": "symbol_size_pt", "expected": 9.0, "value": 12.0},
        ):
            res = self._plan([ch])
            self.assertRejected(res, "ERR_PROPERTY_NOT_APPLICABLE")
        # Plain scatter rejects line properties
        ws_sc, _ = fx.make_workspace(
            self.tmp / "sc", color="#2E7D32", curve_kind="scatter", symbol_size_pt=9.0, workspace_id="scws"
        )
        ref_sc = fx.plot_ref(ws_sc, "r0", 1, 1, 1)
        for ch in (
            {"property": "line_color", "expected": "#2E7D32", "value": "#174A83"},
            {"property": "line_width_pt", "expected": 0.5, "value": 2.0},
            {"property": "line_style", "expected": "solid", "value": "dash"},
        ):
            res = ono.edit_plan_change(ws_sc, "r0", ref_sc, [ch])
            self.assertRejected(res, "ERR_PROPERTY_NOT_APPLICABLE")

    def test_74_scatter_color_size_plan_and_pure_black_expected(self):
        ws_sc, _ = fx.make_workspace(
            self.tmp / "sc_blk", color="#000000", curve_kind="scatter", symbol_size_pt=9.0, workspace_id="scblk"
        )
        ref_sc = fx.plot_ref(ws_sc, "r0", 1, 1, 1)
        ok = ono.edit_plan_change(
            ws_sc,
            "r0",
            ref_sc,
            [
                {"property": "symbol_color", "expected": "#000000", "value": "#174A83"},
                {"property": "symbol_size_pt", "expected": 9.0, "value": 12.5},
            ],
        )
        self.assertEqual(ok["status"], "success", ok)
        self.assertEqual(ok["old_values"], {"symbol_color": "#000000", "symbol_size_pt": 9.0})
        self.assertEqual(ok["new_values"], {"symbol_color": "#174A83", "symbol_size_pt": 12.5})
        self.assertEqual(ok["target"]["editable_properties"], ["symbol_color", "symbol_size_pt"])
        # Target pure black still rejected; invalid symbol sizes rejected
        bad_blk = ono.edit_plan_change(
            ws_sc, "r0", ref_sc, [{"property": "symbol_color", "expected": "#000000", "value": "#000000"}]
        )
        self.assertRejected(bad_blk, "ERR_UNSUPPORTED_COLOR")
        for bad_sz in (0.5, 50.0, 9.123):
            rej = ono.edit_plan_change(
                ws_sc, "r0", ref_sc, [{"property": "symbol_size_pt", "expected": 9.0, "value": bad_sz}]
            )
            self.assertRejected(rej, "ERR_OUT_OF_RANGE")

    def test_75_line_symbol_combined_plan_and_diff_whitelist(self):
        ws_ls, _ = fx.make_workspace(
            self.tmp / "ls",
            color="#FF0000",
            curve_kind="line_symbol",
            line_style="solid",
            symbol_color="#2E7D32",
            symbol_size_pt=8.0,
            workspace_id="lsws",
        )
        ref_ls = fx.plot_ref(ws_ls, "r0", 1, 1, 1)
        ok = ono.edit_plan_change(
            ws_ls,
            "r0",
            ref_ls,
            [
                {"property": "line_color", "expected": "#FF0000", "value": "#174A83"},
                {"property": "line_style", "expected": "solid", "value": "dash"},
                {"property": "symbol_color", "expected": "#2E7D32", "value": "#D95F02"},
                {"property": "symbol_size_pt", "expected": 8.0, "value": 10.25},
            ],
        )
        self.assertEqual(ok["status"], "success", ok)
        self.assertEqual(
            ok["target"]["editable_properties"],
            ["line_color", "line_width_pt", "line_style", "symbol_color", "symbol_size_pt"],
        )
        # Diff whitelist for symbol_color on line_symbol must NOT allow line_color/primary_color drift
        sym_only = ono.edit_plan_change(
            ws_ls, "r0", ref_ls, [{"property": "symbol_color", "expected": "#2E7D32", "value": "#D95F02"}]
        )
        self.assertEqual(sym_only["status"], "success", sym_only)
        meta = sym_only["target"]
        self.assertTrue(
            ono._edit_diff_allowed(
                {"path": "pages.1.layers.1.plots.1.symbol_color", "base": "#2E7D32", "candidate": "#D95F02"},
                sym_only,
                meta,
            )
        )
        self.assertFalse(
            ono._edit_diff_allowed(
                {"path": "pages.1.layers.1.plots.1.primary_color", "base": "#FF0000", "candidate": "#D95F02"},
                sym_only,
                meta,
            )
        )
        self.assertFalse(
            ono._edit_diff_allowed(
                {"path": "pages.1.layers.1.plots.1.symbol_interior", "base": 0, "candidate": 2},
                sym_only,
                meta,
            )
        )

    def test_76_plot_gates_for_scatter_and_line_symbol_safety(self):
        base_scatter = {
            "kind": "scatter",
            "is_error_bar": False,
            "group_state": 0,
            "colorinc": 0,
            "colormap": "Classic",
            "symbol_color": "#2E7D32",
            "solid_symbol_color_hex": "#2E7D32",
            "symbol_size_pt": 9.0,
            "theme_symbol_fill_color_int": -9,
            "theme_symbol_type": 0,
            "theme_symbol_size_unit": 0,
            "binding_status": "ok",
            "data_kind": "worksheet",
            "broken": False,
            "book": "Book1",
            "y_col": "B",
            "fixed_row_window": None,
            "source_column": {},
        }
        self.assertEqual(ono._edit_plot_gates(base_scatter, layer_is_2d=True, layer_is_overlay=False), [])

        cases = [
            ({"theme_symbol_fill_color_int": 16777471}, "ERR_PLOT_SYMBOL_CUSTOM_FILL"),
            ({"theme_symbol_type": 2}, "ERR_PLOT_SYMBOL_UNSUPPORTED"),
            ({"theme_symbol_size_unit": 1}, "ERR_PLOT_SYMBOL_SIZE_DYNAMIC"),
            ({"solid_symbol_color_hex": None}, "ERR_PLOT_COLOR_NOT_SOLID"),
            ({"kind": "pattern"}, "ERR_PLOT_KIND_UNSUPPORTED"),
        ]
        for patch, code in cases:
            p = dict(base_scatter, **patch)
            codes = [r["code"] for r in ono._edit_plot_gates(p, layer_is_2d=True, layer_is_overlay=False)]
            self.assertIn(code, codes, (patch, codes))

        # Disabled line connection rejected on line_symbol
        base_ls = dict(
            base_scatter,
            kind="line_symbol",
            line_color="#FF0000",
            line_width_pt=0.5,
            line_style_code=0,
            theme_line_color_int=16777471,
            solid_color_hex="#FF0000",
            theme_line_connect=0,
        )
        codes_ls = [r["code"] for r in ono._edit_plot_gates(base_ls, layer_is_2d=True, layer_is_overlay=False)]
        self.assertIn("ERR_PLOT_LINE_DISABLED", codes_ls)

    def test_77_scatter_allowed_region_pads_x_and_y_for_marker_radius(self):
        page = {"width_in": 8.0, "height_in": 6.0}
        layer = {"rect_page_pct": [15.0, 15.0, 70.0, 70.0], "ylim": [0.0, 10.0], "legend": {"show": False}}
        line_plot = {"kind": "line", "line_width_pt": 0.5, "y_data_bounds": [4.0, 6.0]}
        scat_plot = {"kind": "scatter", "symbol_size_pt": 18.0, "y_data_bounds": [4.0, 6.0]}
        r_line, err1 = ono._edit_target_page_allowed_regions(page, layer, line_plot, [])
        r_scat, err2 = ono._edit_target_page_allowed_regions(page, layer, scat_plot, [])
        self.assertIsNone(err1)
        self.assertIsNone(err2)
        assert r_line is not None and r_scat is not None
        # Scatter marker padding widens both X and Y strictly beyond plain thin line padding
        self.assertLess(r_scat[0][0], r_line[0][0])
        self.assertGreater(r_scat[0][2], r_line[0][2])
        self.assertLess(r_scat[0][1], r_line[0][1])
        self.assertGreater(r_scat[0][3], r_line[0][3])

    def test_78_missing_origin_builder_fails_clean_without_dirty_in_progress_receipt(self):
        plan = fx.plan_color(self.ws)
        self.assertEqual(plan["status"], "success", plan)
        real_import = __import__

        def _deny_ob(name, *args, **kwargs):
            if name == "origin_builder":
                raise ModuleNotFoundError("No module named 'origin_builder'")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=_deny_ob):
            with self.assertRaises(ModuleNotFoundError):
                ono.edit_apply_plan(self.ws, plan["plan_id"], "req-missing-ob")
        # No dirty in_progress receipt and no staging dir left behind
        self.assertIsNone(pio.edit_ws_load_request(self.ws, "req-missing-ob"))
        self.assertEqual(list((self.ws / "staging").iterdir()), [])


class TestD1HardeningAndD2Legend(_Base):
    def assertRejected(self, res, code):
        self.assertEqual(res["status"], "rejected", res)
        self.assertEqual(res["error_code"], code, res)

    def test_79_symbol_size_tolerance_tightened_to_0005_pt(self):
        ws_sc, _ = fx.make_workspace(
            self.tmp / "sc_tol", color="#2E7D32", curve_kind="scatter", symbol_size_pt=9.0, workspace_id="sctol"
        )
        ref_sc = fx.plot_ref(ws_sc, "r0", 1, 1, 1)
        bad = ono.edit_plan_change(
            ws_sc, "r0", ref_sc, [{"property": "symbol_size_pt", "expected": 9.04, "value": 12.0}]
        )
        self.assertRejected(bad, "ERR_EXPECTED_VALUE_MISMATCH")
        ok = ono.edit_plan_change(
            ws_sc, "r0", ref_sc, [{"property": "symbol_size_pt", "expected": 9.0, "value": 12.0}]
        )
        self.assertEqual(ok["status"], "success", ok)
        self.assertFalse(
            ono._edit_diff_allowed(
                {"path": "pages.1.layers.1.plots.1.symbol_size_pt", "base": 9.0, "candidate": 12.04},
                ok,
                ok["target"],
            )
        )
        rb_ok, _ = ono._edit_verify_readback(ok, {"symbol_size_pt": 12.04}, {"kind": "scatter", "theme_symbol_size_pt": 12.04})
        self.assertFalse(rb_ok)

    def test_80_plan_stale_checks_line_style_symbol_color_and_symbol_size(self):
        ws_ls, _ = fx.make_workspace(
            self.tmp / "ls_stale",
            color="#FF0000",
            curve_kind="line_symbol",
            line_style="solid",
            symbol_color="#2E7D32",
            symbol_size_pt=8.0,
            workspace_id="lsstale",
        )
        ref_ls = fx.plot_ref(ws_ls, "r0", 1, 1, 1)
        pl = ono.edit_plan_change(
            ws_ls, "r0", ref_ls, [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]
        )
        self.assertEqual(pl["status"], "success", pl)
        plan_path = Path(pl["plan_path"])
        for field, mutated in (("line_style", "dash"), ("symbol_color", "#174A83"), ("symbol_size_pt", 11.0)):
            tampered = json.loads(plan_path.read_text(encoding="utf-8"))
            tampered["target"][field] = mutated
            plan_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
            res = ono.edit_apply_plan(ws_ls, pl["plan_id"], f"stale-{field}")
            self.assertEqual(res["status"], "error", (field, res))
            self.assertEqual(res["error_code"], "ERR_PLAN_STALE", (field, res))

    def test_81_unmapped_line_style_filtered_and_symbol_gates_fail_closed_on_none(self):
        inv = fx.fake_inventory("r0", curve_kind="line")
        inv["pages"][0]["layers"][0]["plots"][0]["line_style"] = None
        inv["pages"][0]["layers"][0]["plots"][0]["line_style_code"] = 7
        props = ono._edit_plot_editable_properties("line", True, None)
        self.assertEqual(props, ["line_color", "line_width_pt"])
        pl_ref = next(k for k, v in inv["refs"].items() if v.get("kind") == "plot")
        inv["refs"][pl_ref]["line_style"] = None
        inv["refs"][pl_ref]["editable_properties"] = props
        tgt = ono._edit_plan_target_from_ref(inv, pl_ref)
        assert tgt is not None
        self.assertEqual(tgt["editable_properties"], ["line_color", "line_width_pt"])
        _, err = ono._edit_validate_changes([{"property": "line_style", "expected": "solid", "value": "dash"}], tgt)
        self.assertIsNotNone(err)
        self.assertEqual(err["code"], "ERR_PROPERTY_NOT_APPLICABLE")

        base_scatter = {
            "kind": "scatter",
            "is_error_bar": False,
            "group_state": 0,
            "colorinc": 0,
            "colormap": "Classic",
            "symbol_color": "#2E7D32",
            "solid_symbol_color_hex": "#2E7D32",
            "symbol_size_pt": 9.0,
            "theme_symbol_fill_color_int": -9,
            "theme_symbol_type": 0,
            "theme_symbol_size_unit": 0,
            "binding_status": "ok",
            "data_kind": "worksheet",
            "broken": False,
            "book": "Book1",
            "y_col": "B",
            "fixed_row_window": None,
            "source_column": {},
        }
        for key in ("theme_symbol_fill_color_int", "theme_symbol_type", "theme_symbol_size_unit"):
            bad = dict(base_scatter)
            bad[key] = None
            codes = [r["code"] for r in ono._edit_plot_gates(bad, layer_is_2d=True, layer_is_overlay=False)]
            self.assertIn("ERR_PLOT_READBACK_UNKNOWN", codes, (key, codes))

    def test_82_line_symbol_auto_edge_color_decoupling_note_in_linked_objects(self):
        ws_ls, _ = fx.make_workspace(
            self.tmp / "ls_auto",
            color="#AA3377",
            curve_kind="line_symbol",
            line_style="solid",
            symbol_color="#AA3377",
            symbol_size_pt=8.0,
            theme_symbol_edge_color_int=-9,
            workspace_id="lsauto",
        )
        ref_ls = fx.plot_ref(ws_ls, "r0", 1, 1, 1)
        pl = ono.edit_plan_change(
            ws_ls, "r0", ref_ls, [{"property": "line_color", "expected": "#AA3377", "value": "#174A83"}]
        )
        self.assertEqual(pl["status"], "success", pl)
        types = [it.get("type") for it in pl["linked_objects"]]
        self.assertIn("line_symbol_color_decoupling", types, pl["linked_objects"])

    def test_83_legend_gates_reject_invalid_and_ambiguous_states(self):
        base_leg = {
            "present": True,
            "legend_count": 1,
            "legend_names": ["Legend"],
            "extra_swatch_names": [],
            "show": True,
            "raw_text": "\\l(1) %(1)",
            "plain_text": "%(1)",
            "has_live_swatch": True,
            "font_size_pt": 18.0,
            "anchor_page_pct": [52.0, 14.0],
            "lt_bbox_pct": [52.0, 14.0, 66.0, 22.0],
            "size_page_pct": [14.0, 8.0],
            "attach": 0,
            "layer_fixed": 0,
            "layer_scale_k": 1.0,
            "rotate_deg": 0,
            "h_align": 0,
            "v_align": 0,
        }
        rect = [10.0, 10.0, 60.0, 60.0]
        self.assertEqual(
            ono._edit_legend_gates(base_leg, layer_is_2d=True, layer_is_overlay=False, rect_page_pct=rect),
            [],
        )
        cases = [
            ({"present": False, "legend_count": 0}, True, False, rect, "ERR_LEGEND_NOT_FOUND"),
            ({"legend_count": 2}, True, False, rect, "ERR_LEGEND_MULTIPLE"),
            ({"show": False}, True, False, rect, "ERR_LEGEND_HIDDEN"),
            ({"raw_text": "", "plain_text": ""}, True, False, rect, "ERR_LEGEND_EMPTY"),
            ({"raw_text": "Note", "plain_text": "Note", "has_live_swatch": False}, True, False, rect, "ERR_LEGEND_NO_LIVE_SWATCH"),
            ({"raw_text": "\\l(1) \\f:Arial(A)"}, True, False, rect, "ERR_LEGEND_INLINE_FONT_OVERRIDE"),
            ({"raw_text": "\\l(1) \\p80(A)"}, True, False, rect, "ERR_LEGEND_INLINE_FONT_OVERRIDE"),
            ({"rotate_deg": 90}, True, False, rect, "ERR_LEGEND_ROTATED"),
            ({"h_align": 1}, True, False, rect, "ERR_LEGEND_UNSUPPORTED_ALIGNMENT"),
            ({"v_align": 2}, True, False, rect, "ERR_LEGEND_UNSUPPORTED_ALIGNMENT"),
            ({"font_size_pt": None}, True, False, rect, "ERR_LEGEND_READBACK_UNKNOWN"),
            ({}, False, False, rect, "ERR_LAYER_NOT_2D_CARTESIAN"),
            ({}, True, True, rect, "ERR_LAYER_NOT_2D_CARTESIAN"),
        ]
        for patch, is2d, is_ov, rc, want in cases:
            g = dict(base_leg, **patch)
            codes = [r["code"] for r in ono._edit_legend_gates(g, layer_is_2d=is2d, layer_is_overlay=is_ov, rect_page_pct=rc)]
            self.assertIn(want, codes, (patch, codes))

    def test_84_legend_plan_validation_diff_whitelist_and_pixel_union(self):
        ws_leg, _ = fx.make_workspace(self.tmp / "leg_plan", legend_editable=True, workspace_id="legplan")
        lref = fx.legend_ref(ws_leg, "r0", 1, 1)

        ok_pos = ono.edit_plan_change(
            ws_leg,
            "r0",
            lref,
            [
                {"property": "position_preset", "expected": "top_right", "value": "bottom_left"},
                {"property": "font_size_pt", "expected": 18.0, "value": 14.5},
            ],
        )
        self.assertEqual(ok_pos["status"], "success", ok_pos)
        self.assertIn("legend_coordinate_system", [x.get("type") for x in ok_pos["linked_objects"]])

        ok_anch = ono.edit_plan_change(
            ws_leg,
            "r0",
            lref,
            [{"property": "anchor_page_pct", "expected": [52.0, 14.0], "value": [20.0, 55.0]}],
        )
        self.assertEqual(ok_anch["status"], "success", ok_anch)

        # Rejections
        self.assertRejected(
            ono.edit_plan_change(
                ws_leg,
                "r0",
                lref,
                [
                    {"property": "position_preset", "expected": "top_right", "value": "bottom_left"},
                    {"property": "anchor_page_pct", "expected": [52.0, 14.0], "value": [20.0, 55.0]},
                ],
            ),
            "ERR_CONFLICTING_CHANGES",
        )
        self.assertRejected(
            ono.edit_plan_change(
                ws_leg, "r0", lref, [{"property": "font_size_pt", "expected": 18.0, "value": 18.0}]
            ),
            "ERR_NO_OP",
        )
        self.assertRejected(
            ono.edit_plan_change(
                ws_leg, "r0", lref, [{"property": "font_size_pt", "expected": 18.0, "value": 14.55}]
            ),
            "ERR_OUT_OF_RANGE",
        )
        self.assertRejected(
            ono.edit_plan_change(
                ws_leg, "r0", lref, [{"property": "anchor_page_pct", "expected": [52.0, 14.0], "value": [95.0, 95.0]}]
            ),
            "ERR_OUT_OF_RANGE",
        )
        self.assertRejected(
            ono.edit_plan_change(
                ws_leg, "r0", lref, [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]
            ),
            "ERR_PROPERTY_NOT_APPLICABLE",
        )

        # Diff whitelist: legend & visual_objects[0] allowed, raw_text/plain_text/plot rejected
        b_inv = json.loads((ws_leg / "revisions" / "r0" / "manifest.json").read_text(encoding="utf-8"))["inventory"]
        c_inv = json.loads(json.dumps(b_inv))
        meta = ok_pos["target"]
        self.assertTrue(
            ono._edit_diff_allowed(
                {"path": "pages.1.layers.1.legend.position_preset", "base": "top_right", "candidate": "bottom_left"},
                ok_pos,
                meta,
                base_inv=b_inv,
                cand_inv=c_inv,
            )
        )
        self.assertTrue(
            ono._edit_diff_allowed(
                {"path": "pages.1.layers.1.legend.font_size_pt", "base": 18.0, "candidate": 14.5},
                ok_pos,
                meta,
                base_inv=b_inv,
                cand_inv=c_inv,
            )
        )
        self.assertTrue(
            ono._edit_diff_allowed(
                {"path": "pages.1.layers.1.visual_objects[0].fsize_pt", "base": 18.0, "candidate": 14.5},
                ok_pos,
                meta,
                base_inv=b_inv,
                cand_inv=c_inv,
            )
        )
        for bad_path, bad_val in (
            ("pages.1.layers.1.legend.raw_text", "\\l(1) mutated"),
            ("pages.1.layers.1.legend.plain_text", "mutated"),
            ("pages.1.layers.1.visual_objects[0].plain_text", "mutated"),
            ("pages.1.layers.1.plots.1.line_color", "#174A83"),
        ):
            self.assertFalse(
                ono._edit_diff_allowed(
                    {"path": bad_path, "base": "x", "candidate": bad_val},
                    ok_pos,
                    meta,
                    base_inv=b_inv,
                    cand_inv=c_inv,
                ),
                bad_path,
            )

        # Region audit: strictly old_box union new_box (rejects unrelated pixels inside same layer frame)
        base_ly = b_inv["pages"][0]["layers"][0]
        cand_ly = json.loads(json.dumps(base_ly))
        cand_ly["legend"]["attach"] = 1
        cand_ly["legend"]["lt_bbox_pct"] = [12.0, 56.0, 26.0, 64.0]
        regs, rerr = ono._edit_legend_allowed_regions(base_ly, cand_ly)
        self.assertIsNone(rerr)
        assert regs is not None
        p_a = self.tmp / "leg_a.jpg"
        p_b = self.tmp / "leg_b.jpg"
        p_bad = self.tmp / "leg_bad.jpg"
        fx.write_preview(p_a, draw_band=False, extra_bands=[(21, 33, 104, 132)], color=(20, 20, 20))
        fx.write_preview(p_b, draw_band=False, extra_bands=[(84, 96, 24, 52)], color=(20, 20, 20))
        # Stray pixel block at center of layer frame (y 40..45%, x 35..40%) -> inside frame, outside old U new!
        fx.write_preview(p_bad, draw_band=False, extra_bands=[(84, 96, 24, 52), (60, 68, 70, 80)], color=(20, 20, 20))
        self.assertTrue(ono._edit_preview_region_audit(p_a, p_b, regs)["ok"])
        bad_audit = ono._edit_preview_region_audit(p_a, p_bad, regs)
        self.assertFalse(bad_audit["ok"], bad_audit)
        self.assertGreater(bad_audit["outside_allowed_pixels"], 0)

        # ERR_PLAN_STALE for legend target
        plan_path = Path(ok_pos["plan_path"])
        tampered = json.loads(plan_path.read_text(encoding="utf-8"))
        tampered["target"]["raw_text"] = "\\l(1) stale"
        plan_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
        stale = ono.edit_apply_plan(ws_leg, ok_pos["plan_id"], "leg-stale-1")
        self.assertEqual(stale["status"], "error")
        self.assertEqual(stale["error_code"], "ERR_PLAN_STALE")


class TestD2HardeningAndD3Axis(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edit_d3_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def assertRejected(self, res: dict, code: str):
        self.assertEqual(res.get("status"), "rejected", res)
        self.assertEqual(res.get("error_code"), code, res)

    def test_85_d2_hardening_anchor_readback_corner_inference_and_overflow_precheck(self):
        # D2-H1: computed_anchor mismatch must fail even if corner preset matches
        plan_pos = {
            "changes": [{"property": "position_preset", "expected": "custom", "value": "top_right"}],
        }
        rect = [10.0, 10.0, 60.0, 60.0]
        live_drifted = {
            "raw_text": "\\l(1) %(1)",
            "lt_bbox_pct": [54.0, 11.0, 68.0, 19.0],  # still top_right corner, but anchor drifted > 0.15%
            "anchor_page_pct": [54.0, 11.0],
        }
        ok_rb, checks_rb = ono._edit_verify_legend_readback(
            plan_pos,
            live_drifted,
            orig_raw_text="\\l(1) %(1)",
            rect_page_pct=rect,
            computed_anchor=[53.5, 11.0],
        )
        self.assertFalse(ok_rb, checks_rb)

        # D2-H2: interior center-right legend must infer "custom" rather than "top_right"
        self.assertEqual(
            ono._edit_infer_legend_position_preset(rect, [38.0, 32.0, 50.0, 39.0]),
            "custom",
        )
        ws_cust, _ = fx.make_workspace(
            self.tmp / "leg_cust",
            legend_editable=True,
            legend_anchor=(38.0, 32.0),
            workspace_id="legcust",
        )
        lref_c = fx.legend_ref(ws_cust, "r0", 1, 1)
        pl_snap = ono.edit_plan_change(
            ws_cust, "r0", lref_c, [{"property": "position_preset", "expected": "custom", "value": "top_right"}]
        )
        self.assertEqual(pl_snap["status"], "success", pl_snap)

        # D2-H5: standalone font_size_pt enlargement overflowing page bounds fails at plan-edit
        ws_edge, _ = fx.make_workspace(
            self.tmp / "leg_edge",
            legend_editable=True,
            legend_fsize_pt=18.0,
            legend_anchor=(82.0, 14.0),  # 82 + 14*2 = 110 > 99.5
            workspace_id="legedge",
        )
        lref_e = fx.legend_ref(ws_edge, "r0", 1, 1)
        self.assertRejected(
            ono.edit_plan_change(
                ws_edge, "r0", lref_e, [{"property": "font_size_pt", "expected": 18.0, "value": 36.0}]
            ),
            "ERR_OUT_OF_RANGE",
        )

    def test_86_d2_hardening_legacy_diff_and_degraded_capture(self):
        # D2-H3: legacy pre-D2/pre-D3 r0 manifest missing new schema metadata keys diffs cleanly against upgraded inventory
        base_inv = fx.fake_inventory("r0", scope_token="w12345678")
        # Strip legend to bare D1 snapshot shape and ensure no axis_objects
        base_inv["pages"][0]["layers"][0]["legend"] = {
            "show": True,
            "raw_text": "\\l(1) %(1)",
            "plain_text": "%(1)",
            "fsize": 18.0,
            "bbox_page_pct": [52.0, 14.0, 66.0, 22.0],
        }
        cand_inv = json.loads(json.dumps(base_inv, default=str))
        cand_inv["pages"][0]["layers"][0]["legend"].update(
            {
                "present": True,
                "legend_count": 1,
                "binding_fingerprint": "legfp-1",
                "position_preset": "top_right",
                "editable": True,
            }
        )
        cand_inv["pages"][0]["layers"][0]["axis_objects"] = {"x": {"ref": "w12345678-r1-g1-l1-axis-x", "limits": [0.0, 10.0]}}
        self.assertEqual(ono._edit_diff_inventories(base_inv, cand_inv), [])

        # Real mutation on legend.raw_text must still trigger a diff
        cand_mut = json.loads(json.dumps(cand_inv))
        cand_mut["pages"][0]["layers"][0]["legend"]["raw_text"] = "\\l(1) mutated"
        diffs = ono._edit_diff_inventories(base_inv, cand_mut)
        self.assertTrue(any(d["path"].endswith("legend.raw_text") for d in diffs), diffs)

        # D2-H4: capture_error degrades only the affected legend/axis without breaking inventory
        leg_reasons = ono._edit_legend_gates(
            {"present": False, "legend_count": 0, "capture_error": "COM timeout"},
            layer_is_2d=True,
            layer_is_overlay=False,
            rect_page_pct=[10.0, 10.0, 60.0, 60.0],
        )
        self.assertEqual([r["code"] for r in leg_reasons], ["ERR_LEGEND_READBACK_UNKNOWN"])
        ax_props, ax_reasons = ono._edit_axis_gates(
            {"axis": "x", "title_name": "XB", "capture_error": "LabTalk error"},
            layer_is_2d=True,
            layer_is_overlay=False,
            rect_page_pct=[10.0, 10.0, 60.0, 60.0],
        )
        self.assertEqual(ax_props, [])
        self.assertEqual([r["code"] for r in ax_reasons], ["ERR_AXIS_READBACK_UNKNOWN"])

    def test_87_d3_axis_gates_and_partial_editability(self):
        rect = [15.0, 12.0, 65.0, 68.0]
        base_ax = {
            "axis": "x",
            "title_name": "XB",
            "limits": [0.0, 10.0],
            "scale": "linear",
            "invert": False,
            "opposite_synced": True,
            "linked": False,
            "linked_unknown": False,
            "layer_fixed": 0,
            "layer_scale_k": 1.0,
            "title_present": True,
            "title_show": True,
            "title_raw_text": "%(?X)",
            "title_plain_text": "%(?X)",
            "title_font_size_pt": 22.0,
            "title_rotate_deg": 0,
        }
        props, reasons = ono._edit_axis_gates(base_ax, layer_is_2d=True, layer_is_overlay=False, rect_page_pct=rect)
        self.assertEqual(props, ["limits", "title_text", "title_font_size_pt"])
        self.assertEqual(reasons, [])

        # Partial: linked limits still allow editing XB title
        props_l, r_l = ono._edit_axis_gates(
            dict(base_ax, linked=True), layer_is_2d=True, layer_is_overlay=False, rect_page_pct=rect
        )
        self.assertEqual(props_l, ["title_text", "title_font_size_pt"])
        self.assertIn("ERR_AXIS_LINKED", [r["code"] for r in r_l])

        # Partial: hidden XB still allows editing limits
        props_h, r_h = ono._edit_axis_gates(
            dict(base_ax, title_show=False), layer_is_2d=True, layer_is_overlay=False, rect_page_pct=rect
        )
        self.assertEqual(props_h, ["limits"])
        self.assertIn("ERR_AXIS_TITLE_HIDDEN", [r["code"] for r in r_h])

        # Full gate matrix
        cases = [
            ({"axis": "x"}, False, False, "ERR_LAYER_NOT_2D_CARTESIAN"),
            ({"axis": "x"}, True, True, "ERR_LAYER_NOT_2D_CARTESIAN"),
            ({"scale": "ln"}, True, False, "ERR_AXIS_SCALE_UNSUPPORTED"),
            ({"opposite_synced": False}, True, False, "ERR_AXIS_OPPOSITE_INDEPENDENT"),
            ({"title_raw_text": "\\f:Arial(Voltage)"}, True, False, "ERR_AXIS_TITLE_INLINE_FONT_OVERRIDE"),
            ({"title_rotate_deg": 45}, True, False, "ERR_AXIS_TITLE_UNSUPPORTED_ANGLE"),
        ]
        for patch, is2d, isov, want in cases:
            g = dict(base_ax, **patch)
            _p, rs = ono._edit_axis_gates(g, layer_is_2d=is2d, layer_is_overlay=isov, rect_page_pct=rect)
            self.assertIn(want, [r["code"] for r in rs], (patch, rs))

    def test_88_d3_axis_plan_validation_and_linked_objects(self):
        ws_ax, _ = fx.make_workspace(
            self.tmp / "ax_ws",
            axes_editable=True,
            xlim=(0.0, 10.0),
            ylim=(0.0, 10.0),
            workspace_id="axplan",
        )
        xref = fx.axis_ref(ws_ax, "r0", 1, 1, "x")
        pl = ono.edit_plan_change(
            ws_ax,
            "r0",
            xref,
            [
                {"property": "limits", "expected": [0.0, 10.0], "value": [10.0, 0.0]},
                {"property": "title_text", "expected": "%(?X)", "value": "Time (s)"},
                {"property": "title_font_size_pt", "expected": 22.0, "value": 16.5},
            ],
        )
        self.assertEqual(pl["status"], "success", pl)
        types = {it.get("type") for it in pl["linked_objects"]}
        self.assertEqual(types, {"opposite_axis_sync", "axis_title_auto_link_decoupling"})

        # Rejections: no-op, mismatch, lo==hi, dynamic placeholder value, newline, inline font, wrong property
        self.assertRejected(
            ono.edit_plan_change(ws_ax, "r0", xref, [{"property": "limits", "expected": [0.0, 10.0], "value": [0.0, 10.0]}]),
            "ERR_NO_OP",
        )
        self.assertRejected(
            ono.edit_plan_change(ws_ax, "r0", xref, [{"property": "limits", "expected": [0.0, 5.0], "value": [1.0, 8.0]}]),
            "ERR_EXPECTED_VALUE_MISMATCH",
        )
        self.assertRejected(
            ono.edit_plan_change(ws_ax, "r0", xref, [{"property": "limits", "expected": [0.0, 10.0], "value": [5.0, 5.0]}]),
            "ERR_OUT_OF_RANGE",
        )
        self.assertRejected(
            ono.edit_plan_change(ws_ax, "r0", xref, [{"property": "title_text", "expected": "%(?X)", "value": "%(?Y)"}]),
            "ERR_INVALID_TITLE_TEXT",
        )
        self.assertRejected(
            ono.edit_plan_change(ws_ax, "r0", xref, [{"property": "title_text", "expected": "%(?X)", "value": "A\nB"}]),
            "ERR_INVALID_TITLE_TEXT",
        )
        self.assertRejected(
            ono.edit_plan_change(ws_ax, "r0", xref, [{"property": "title_text", "expected": "%(?X)", "value": "\\f:Arial(A)"}]),
            "ERR_INVALID_TITLE_TEXT",
        )
        self.assertRejected(
            ono.edit_plan_change(ws_ax, "r0", xref, [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]),
            "ERR_PROPERTY_NOT_APPLICABLE",
        )

        # log10 axis rejects non-positive limits
        ws_log, _ = fx.make_workspace(
            self.tmp / "ax_log",
            axes_editable=True,
            xlim=(1.0, 100.0),
            x_scale="log10",
            workspace_id="axlog",
        )
        lref_x = fx.axis_ref(ws_log, "r0", 1, 1, "x")
        self.assertRejected(
            ono.edit_plan_change(ws_log, "r0", lref_x, [{"property": "limits", "expected": [1.0, 100.0], "value": [0.0, 100.0]}]),
            "ERR_OUT_OF_RANGE",
        )

        # ERR_PLAN_STALE on tampered axis target limits
        p_file = Path(pl["plan_path"])
        tampered = json.loads(p_file.read_text(encoding="utf-8"))
        tampered["target"]["limits"] = [99.0, 100.0]
        p_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
        stale = ono.edit_apply_plan(ws_ax, pl["plan_id"], "ax-stale-1")
        self.assertEqual(stale["status"], "error")
        self.assertEqual(stale["error_code"], "ERR_PLAN_STALE")

    def test_89_d3_axis_diff_whitelist_and_visual_object_insertion(self):
        base_inv = fx.fake_inventory("r0", scope_token="w12345678", legend_editable=True, axes_editable=True)
        cand_inv = json.loads(json.dumps(base_inv, default=str))
        b_lay = base_inv["pages"][0]["layers"][0]
        c_lay = cand_inv["pages"][0]["layers"][0]
        # Simulate %(?X) -> static text adding XB at index 0 BEFORE Legend in visual_objects!
        c_lay["visual_objects"].insert(
            0,
            {
                "name": "XB",
                "kind": "axis_title",
                "layer_num": 1,
                "plain_text": "Time (s)",
                "fsize_pt": 16.5,
                "angle_deg": 0,
            },
        )
        c_lay["axis_titles"]["XB"].update({"raw_text": "Time (s)", "plain_text": "Time (s)", "fsize": 16.5})
        c_lay["axis_objects"]["x"].update(
            {
                "title_raw_text": "Time (s)",
                "title_plain_text": "Time (s)",
                "title_font_size_pt": 16.5,
                "title_effective_physical_pt": 16.5,
            }
        )
        c_lay["xlim"] = [1.0, 8.0]
        c_lay["axes"]["x"].update({"from": 1.0, "to": 8.0})
        c_lay["axes"]["x2"].update({"from": 1.0, "to": 8.0})
        c_lay["axis_objects"]["x"]["limits"] = [1.0, 8.0]

        plan = {
            "target": dict(b_lay["axis_objects"]["x"], kind="axis", page_index=1, layer_num=1),
            "changes": [
                {"property": "limits", "expected": [0.0, 10.0], "value": [1.0, 8.0]},
                {"property": "title_text", "expected": "%(?X)", "value": "Time (s)"},
                {"property": "title_font_size_pt", "expected": 22.0, "value": 16.5},
            ],
        }
        diffs = ono._edit_diff_inventories(base_inv, cand_inv)
        unexpected = [
            d for d in diffs if not ono._edit_diff_allowed(d, plan, plan["target"], base_inv=base_inv, cand_inv=cand_inv)
        ]
        self.assertEqual(unexpected, [], unexpected)

        # Mutate Legend inside visual_objects -> must reject!
        cand_bad = json.loads(json.dumps(cand_inv))
        cand_bad["pages"][0]["layers"][0]["visual_objects"][1]["plain_text"] = "MUTATED"
        diffs_bad = ono._edit_diff_inventories(base_inv, cand_bad)
        unexpected_bad = [
            d for d in diffs_bad if not ono._edit_diff_allowed(d, plan, plan["target"], base_inv=base_inv, cand_inv=cand_bad)
        ]
        self.assertTrue(unexpected_bad)

        # X limits edit with static YL/XB in visual_objects: X-coord UNITS_SCALE shift allowed on YL,
        # while Y-coord shift, text change, or Legend shift must reject.
        base_stat = fx.fake_inventory("r0", scope_token="w12345678", legend_editable=True, axes_editable=True)
        bs_lay = base_stat["pages"][0]["layers"][0]
        bs_lay["visual_objects"].insert(
            0,
            {
                "name": "YL",
                "kind": "axis_title",
                "layer_num": 1,
                "plain_text": "Y",
                "fsize_pt": 16.5,
                "angle_deg": 90,
                "is_interior": False,
                "anchor_page_pct": [11.3, 45.0],
                "bbox_page_pct": [10.0, 40.0, 12.6, 50.0],
            },
        )
        cs_ok = json.loads(json.dumps(base_stat))
        cl_ok = cs_ok["pages"][0]["layers"][0]
        cl_ok["xlim"] = [0.5, 5.5]
        cl_ok["axes"]["x"].update({"from": 0.5, "to": 5.5})
        cl_ok["axes"]["x2"].update({"from": 0.5, "to": 5.5})
        cl_ok["axis_objects"]["x"]["limits"] = [0.5, 5.5]
        cl_ok["visual_objects"][0]["anchor_page_pct"][0] = -2.05
        cl_ok["visual_objects"][0]["bbox_page_pct"][0] = -3.35
        cl_ok["visual_objects"][0]["bbox_page_pct"][2] = -0.75
        plan_lim = {
            "target": dict(bs_lay["axis_objects"]["x"], kind="axis", page_index=1, layer_num=1),
            "changes": [{"property": "limits", "expected": [0.0, 10.0], "value": [0.5, 5.5]}],
        }
        d_lim = ono._edit_diff_inventories(base_stat, cs_ok)
        self.assertEqual(
            [d for d in d_lim if not ono._edit_diff_allowed(d, plan_lim, plan_lim["target"], base_inv=base_stat, cand_inv=cs_ok)],
            [],
        )
        for idx, sub_mut in (
            (0, ("anchor_page_pct", 1, 99.0)),
            (1, ("anchor_page_pct", 0, 12.0)),
        ):
            cs_bad = json.loads(json.dumps(cs_ok))
            cs_bad["pages"][0]["layers"][0]["visual_objects"][idx][sub_mut[0]][sub_mut[1]] = sub_mut[2]
            d_bad2 = ono._edit_diff_inventories(base_stat, cs_bad)
            self.assertTrue(
                any(not ono._edit_diff_allowed(d, plan_lim, plan_lim["target"], base_inv=base_stat, cand_inv=cs_bad) for d in d_bad2),
                (idx, sub_mut),
            )

    def test_90_d3_axis_pixel_regions_and_tightened_curve_x_mask(self):
        # 1. Axis pixel regions isolate XB title vs frame interior
        base_inv = fx.fake_inventory("r0", scope_token="w12345678", axes_editable=True)
        pg = base_inv["pages"][0]
        ly = pg["layers"][0]
        regs_xb, err_xb = ono._edit_axis_allowed_regions(
            pg, ly, "x", [{"property": "title_text", "expected": "%(?X)", "value": "Time (s)"}]
        )
        self.assertIsNone(err_xb)
        assert regs_xb is not None
        p0 = self.tmp / "p0.jpg"
        p_ok = self.tmp / "p_ok.jpg"
        p_frame_leak = self.tmp / "p_leak.jpg"
        # Image is 200x150, layer frame is x 10..70%, y 10..70% -> rows 15..105, cols 20..140.
        # XB exterior band is y 70.5..100% -> rows 108..120, cols 40..100.
        fx.write_preview(p0, draw_band=False)
        fx.write_preview(p_ok, draw_band=False, extra_bands=[(110, 120, 45, 95)], color=(20, 20, 20))
        fx.write_preview(p_frame_leak, draw_band=False, extra_bands=[(110, 120, 45, 95), (50, 58, 60, 75)], color=(20, 20, 20))
        self.assertTrue(ono._edit_preview_region_audit(p0, p_ok, regs_xb)["ok"])
        bad_xb = ono._edit_preview_region_audit(p0, p_frame_leak, regs_xb)
        self.assertFalse(bad_xb["ok"])
        self.assertGreater(bad_xb["outside_allowed_pixels"], 0)

        # 2. Tightened curve X-band rejects stray pixel inside same frame outside x_data_bounds
        plot_narrow = dict(ly["plots"][0], x_data_bounds=[2.0, 4.0], y_data_bounds=[2.0, 3.0], legend_swatch=False)
        # x [2,4] in xlim [0,10] under rect [10,10,60,60] maps to x = [22%, 34%] (cols 44..68).
        regs_c, err_c = ono._edit_target_page_allowed_regions(
            pg, ly, plot_narrow, [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]
        )
        self.assertIsNone(err_c)
        assert regs_c is not None
        p_curve_ok = self.tmp / "c_ok.jpg"
        p_curve_xleak = self.tmp / "c_xleak.jpg"
        fx.write_preview(p_curve_ok, draw_band=False, extra_bands=[(80, 86, 46, 66)], color=(23, 74, 131))
        # Cols 110..126 is x 55..63% (inside layer frame x 10..70% and same y rows, but outside curve x-band 22..34%!)
        fx.write_preview(p_curve_xleak, draw_band=False, extra_bands=[(80, 86, 46, 66), (80, 86, 110, 126)], color=(23, 74, 131))
        self.assertTrue(ono._edit_preview_region_audit(p0, p_curve_ok, regs_c)["ok"])
        bad_c = ono._edit_preview_region_audit(p0, p_curve_xleak, regs_c)
        self.assertFalse(bad_c["ok"])
        self.assertGreater(bad_c["outside_allowed_pixels"], 0)

    def test_91_d3_axis_audit_reconcile_preserves_real_overflow(self):
        ws_rec, _ = fx.make_workspace(self.tmp / "ws_rec", axes_editable=True)
        ws_meta = ono.pio.edit_ws_load(ws_rec)
        base_inv = ono.pio.edit_ws_read_revision_manifest(ws_rec, ws_meta, "r0")["inventory"]
        base_inv["pages"][0]["layers"][0]["visual_objects"].extend(
            [
                {
                    "name": "XB",
                    "kind": "axis_title",
                    "plain_text": "Time (s)",
                    "fsize_pt": 14.0,
                    "anchor_page_pct": [40.0, 88.0],
                    "bbox_page_pct": [30.0, 85.0, 50.0, 91.0],
                },
                {
                    "name": "YL",
                    "kind": "axis_title",
                    "plain_text": "Response",
                    "fsize_pt": 14.0,
                    "anchor_page_pct": [4.0, 40.0],
                    "bbox_page_pct": [2.0, 30.0, 6.0, 50.0],
                },
            ]
        )
        xref = fx.axis_ref(ws_rec, "r0", 1, 1, "x")
        plan_res = ono.edit_plan_change(
            ws_rec,
            "r0",
            xref,
            [{"property": "limits", "expected": [0.0, 10.0], "value": [2.0, 8.0]}],
        )
        self.assertEqual(plan_res.get("status"), "success", plan_res)
        plan_lim = json.loads(Path(plan_res["plan_path"]).read_text("utf-8"))

        # Simulate Origin UNITS_SCALE phantom X-shift on XB & YL after xlim change,
        # while keeping Legend untouched and verifying orthogonal Y coordinates remain untouched.
        cand_inv = json.loads(json.dumps(base_inv, default=str))
        gsnap = {
            "graph_name": "FakePage",
            "short_name": "FakePage",
            "layers": [
                {
                    "layer_num": 1,
                    "rect_page_pct": [10.0, 10.0, 60.0, 60.0],
                    "axes": {
                        "x": {"min": 2.0, "max": 8.0, "scale": "linear"},
                        "y": {"min": 0.0, "max": 100.0, "scale": "linear"},
                    },
                    "visual_objects": [
                        {
                            "name": "XB",
                            "kind": "axis_title",
                            "plain_text": "Time (s)",
                            "fsize_pt": 14.0,
                            "anchor_page_pct": [18.0, 88.0],
                            "bbox_page_pct": [8.0, 85.0, 28.0, 91.0],
                        },
                        {
                            "name": "YL",
                            "kind": "axis_title",
                            "plain_text": "Response",
                            "fsize_pt": 14.0,
                            "anchor_page_pct": [-2.06, 40.0],
                            "bbox_page_pct": [-4.06, 30.0, -0.06, 50.0],
                        },
                        {
                            "name": "Legend",
                            "kind": "legend",
                            "plain_text": "Series 1",
                            "fsize_pt": 12.0,
                            "anchor_page_pct": [15.0, 15.0],
                            "bbox_page_pct": [12.0, 12.0, 28.0, 20.0],
                        },
                    ],
                }
            ],
        }
        rec = ono._edit_reconcile_axis_audit_gsnap(gsnap, base_inv=base_inv, plan=plan_lim, page_index=1)
        vos = {v["name"]: v for v in rec["layers"][0]["visual_objects"]}
        # YL restores phantom X-anchor (-2.06 -> base 4.0) while preserving width (4.0) and orthogonal Y (40.0 / [30, 50])
        self.assertAlmostEqual(vos["YL"]["anchor_page_pct"][0], 4.0, places=4)
        self.assertAlmostEqual(vos["YL"]["anchor_page_pct"][1], 40.0, places=4)
        self.assertAlmostEqual(vos["YL"]["bbox_page_pct"][0], 2.0, places=4)
        self.assertAlmostEqual(vos["YL"]["bbox_page_pct"][2], 6.0, places=4)
        self.assertEqual(vos["YL"]["bbox_page_pct"][1], 30.0)
        self.assertEqual(vos["YL"]["bbox_page_pct"][3], 50.0)
        # XB restores base X-anchor (40.0) while preserving span 20.0
        self.assertAlmostEqual(vos["XB"]["anchor_page_pct"][0], 40.0, places=4)
        self.assertAlmostEqual(vos["XB"]["bbox_page_pct"][2] - vos["XB"]["bbox_page_pct"][0], 20.0, places=4)
        # Legend remains completely untouched
        self.assertEqual(vos["Legend"], gsnap["layers"][0]["visual_objects"][2])

        # Fallback when base_vo is absent uses frame center (rect [10, 10, 60, 60] -> X center = 40.0),
        # and a genuinely oversized XB (bw = 110%) still overflows page canvas [-2.5%, 102.5%].
        base_no_xb = json.loads(json.dumps(base_inv, default=str))
        base_no_xb["pages"][0]["layers"][0]["visual_objects"] = [
            v for v in base_no_xb["pages"][0]["layers"][0]["visual_objects"] if v.get("name") != "XB"
        ]
        gsnap_wide = json.loads(json.dumps(gsnap))
        gsnap_wide["layers"][0]["visual_objects"][0]["anchor_page_pct"] = [18.0, 88.0]
        gsnap_wide["layers"][0]["visual_objects"][0]["bbox_page_pct"] = [-37.0, 85.0, 73.0, 91.0]
        rec_wide = ono._edit_reconcile_axis_audit_gsnap(gsnap_wide, base_inv=base_no_xb, plan=plan_lim, page_index=1)
        xb_wide = {v["name"]: v for v in rec_wide["layers"][0]["visual_objects"]}["XB"]
        self.assertAlmostEqual(xb_wide["anchor_page_pct"][0], 40.0, places=4)
        self.assertAlmostEqual(xb_wide["bbox_page_pct"][0], -15.0, places=4)
        self.assertAlmostEqual(xb_wide["bbox_page_pct"][2], 95.0, places=4)
        self.assertLess(xb_wide["bbox_page_pct"][0], -2.5)

        # Verify _edit_audit_reopened forwards reconciled graph_entries into validator.audit_rendered_deliverables
        captured: list[dict] = []

        def _fake_audit(files, *, opju_snapshot=None, **_kw):
            captured.append(opju_snapshot)
            vos_out = (opju_snapshot or {}).get("graphs", [{}])[0].get("layers", [{}])[0].get("visual_objects", [])
            errs = [
                {"code": "ERR_VISUAL_TEXT_OVERFLOW", "object_name": v["name"]}
                for v in vos_out
                if v["bbox_page_pct"][0] < -2.5 or v["bbox_page_pct"][2] > 102.5
            ]
            return {"passed": not errs, "status": "ok" if not errs else "error", "blocking_errors": errs, "warnings": []}

        with unittest.mock.patch("validator.audit_rendered_deliverables", side_effect=_fake_audit):
            ok_audit = ono._edit_audit_reopened(
                cand_inv,
                {"graph_snaps": {"FakePage": gsnap}},
                self.tmp / "cand.opju",
                {},
                base_inv=base_inv,
                plan=plan_lim,
            )
            self.assertTrue(ok_audit["passed"], ok_audit)
            bad_audit = ono._edit_audit_reopened(
                cand_inv,
                {"graph_snaps": {"FakePage": gsnap_wide}},
                self.tmp / "cand.opju",
                {},
                base_inv=base_no_xb,
                plan=plan_lim,
            )
            self.assertFalse(bad_audit["passed"])
            self.assertEqual(bad_audit["blocking_errors"][0]["object_name"], "XB")
            self.assertEqual(len(captured), 2)

    def test_92_d3_small_magnitude_si_axis_limits_and_safety_fixes(self):
        # 1. log10 small-magnitude SI axis [1e-12, 1e-6] -> [1e-11, 1e-6]
        ws_log, _ = fx.make_workspace(
            self.tmp / "ws_si_log",
            axes_editable=True,
            xlim=(1e-12, 1e-6),
            x_scale="log10",
            workspace_id="silog",
        )
        ref_log = fx.axis_ref(ws_log, "r0", 1, 1, "x")
        res_log = ono.edit_plan_change(
            ws_log,
            "r0",
            ref_log,
            [{"property": "limits", "expected": [1e-12, 1e-6], "value": [1e-11, 1e-6]}],
        )
        self.assertEqual(res_log.get("status"), "success", res_log)
        plan_log = json.loads(Path(res_log["plan_path"]).read_text("utf-8"))

        # Readback must reject unchanged [1e-12, 1e-6] and drifted [1e-9, 1e-6], while accepting 1e-7 rel drift
        ok_rb, _ = ono._edit_verify_axis_readback(plan_log, {"xlim": [1.0000001e-11, 1e-6], "x_invert": False}, {}, "x")
        self.assertTrue(ok_rb)
        for bad_lim in ([1e-12, 1e-6], [1e-9, 1e-6]):
            bad_rb, _ = ono._edit_verify_axis_readback(plan_log, {"xlim": bad_lim, "x_invert": False}, {}, "x")
            self.assertFalse(bad_rb, bad_lim)

        ws_meta = ono.pio.edit_ws_load(ws_log)
        base_log = ono.pio.edit_ws_read_revision_manifest(ws_log, ws_meta, "r0")["inventory"]
        for cand_lim, want_ok in (([1.0000001e-11, 1e-6], True), ([1e-12, 1e-6], False), ([1e-9, 1e-6], False)):
            cand_log = fx.fake_inventory(
                "r1",
                scope_token=ono._edit_workspace_scope_token(ws_meta, ws_log),
                axes_editable=True,
                xlim=cand_lim,
                x_scale="log10",
            )
            self.assertEqual(ono._edit_target_applied(plan_log, cand_log), want_ok, cand_lim)
            diffs_log = ono._edit_diff_inventories(base_log, cand_log)
            if want_ok:
                self.assertTrue(
                    all(
                        ono._edit_diff_allowed(d, plan_log, plan_log["target"], base_inv=base_log, cand_inv=cand_log)
                        for d in diffs_log
                    ),
                    diffs_log,
                )
            elif diffs_log:
                self.assertFalse(
                    all(
                        ono._edit_diff_allowed(d, plan_log, plan_log["target"], base_inv=base_log, cand_inv=cand_log)
                        for d in diffs_log
                    ),
                    cand_lim,
                )

        # 2. Linear tiny span [-5e-10, 5e-10] -> [-2e-10, 2e-10] plans cleanly & expected mismatch catches 0..3e-10 vs 0..1e-9
        ws_lin, _ = fx.make_workspace(
            self.tmp / "ws_si_lin",
            axes_editable=True,
            xlim=(-5e-10, 5e-10),
            workspace_id="silin",
        )
        res_lin = ono.edit_plan_change(
            ws_lin,
            "r0",
            fx.axis_ref(ws_lin, "r0", 1, 1, "x"),
            [{"property": "limits", "expected": [-5e-10, 5e-10], "value": [-2e-10, 2e-10]}],
        )
        self.assertEqual(res_lin.get("status"), "success", res_lin)

        ws_zero_small, _ = fx.make_workspace(
            self.tmp / "ws_si_z",
            axes_editable=True,
            xlim=(0.0, 3e-10),
            workspace_id="sizero",
        )
        self.assertRejected(
            ono.edit_plan_change(
                ws_zero_small,
                "r0",
                fx.axis_ref(ws_zero_small, "r0", 1, 1, "x"),
                [{"property": "limits", "expected": [0.0, 1e-9], "value": [0.0, 2e-9]}],
            ),
            "ERR_EXPECTED_VALUE_MISMATCH",
        )

        # 3. Span-scaled zero endpoint tolerance: [0, 10] accepts [1e-15, 10]; [0, 1e-9] rejects [1e-12, 1e-9]
        self.assertTrue(
            ono._edit_limits_close(
                [0.0, 10.0],
                [1e-15, 10.0],
                rel_tol=ono._EDIT_AXIS_LIMIT_READBACK_REL_TOL,
                zero_span_tol=ono._EDIT_AXIS_LIMIT_READBACK_ZERO_SPAN_TOL,
            )
        )
        self.assertFalse(ono._edit_limits_close([0.0, 1e-9], [1e-12, 1e-9]))
        self.assertFalse(
            ono._edit_limits_close(
                [0.0, 1e-9],
                [1e-12, 1e-9],
                rel_tol=ono._EDIT_AXIS_LIMIT_READBACK_REL_TOL,
                zero_span_tol=ono._EDIT_AXIS_LIMIT_READBACK_ZERO_SPAN_TOL,
            )
        )

        # 4. _edit_annotate_page_axis_links marks x_linked_unknown when layer_link >= 1 and x_link is None
        layers_lnk = [
            {"layer_num": 1, "axis_live": {"layer_link": 0, "x_link": 0, "y_link": 0}},
            {"layer_num": 2, "axis_live": {"layer_link": 1, "x_link": None, "y_link": 0}},
        ]
        ono._edit_annotate_page_axis_links(layers_lnk)
        self.assertTrue(layers_lnk[0]["axis_live"]["x_linked_unknown"])
        self.assertTrue(layers_lnk[1]["axis_live"]["x_linked_unknown"])
        self.assertFalse(layers_lnk[1]["axis_live"]["y_linked_unknown"])

        # 5. Shrinking standalone legend font_size_pt when anchor_page_pct[0] < 0.5 succeeds
        ws_leg, _ = fx.make_workspace(
            self.tmp / "ws_leg_shrink",
            legend_editable=True,
            legend_fsize_pt=18.0,
            legend_anchor=(0.2, 14.0),
            workspace_id="legshr",
        )
        res_shrink = ono.edit_plan_change(
            ws_leg,
            "r0",
            fx.legend_ref(ws_leg, "r0", 1, 1),
            [{"property": "font_size_pt", "expected": 18.0, "value": 12.0}],
        )
        self.assertEqual(res_shrink.get("status"), "success", res_shrink)

        # 6. pad_x_pct includes half_extent_pt even for symbol-free lines on narrow pages
        inv_narrow = fx.fake_inventory("r0", scope_token="wnarrow01")
        pg_n = dict(inv_narrow["pages"][0], width_in=3.4)
        ly_n = pg_n["layers"][0]
        plot_n = dict(ly_n["plots"][0], line_width_pt=4.0, x_data_bounds=[2.0, 4.0], y_data_bounds=[2.0, 3.0], legend_swatch=False)
        regs_n, err_n = ono._edit_target_page_allowed_regions(
            pg_n, ly_n, plot_n, [{"property": "line_width_pt", "expected": 4.0, "value": 4.0}]
        )
        self.assertIsNone(err_n)
        assert regs_n is not None
        # Exact tight 0.3% would give x_min = 22.0 - 0.3 = 21.7%; with half_extent_pt=(2.0+2.5=4.5pt -> 1.84% on 3.4in), x_min < 20.5%
        self.assertLess(regs_n[0][0], 20.5)

    def test_93_d3_large_offset_axis_tolerance_and_reconciled_flag(self):
        # 1. Large-offset, small-span axes: [1e6, 1e6+10] -> [1e6+0.5, 1e6+10] & date [45000, 45001] -> [45000.2, 45001]
        for label, lim0, lim1, stale_drift in (
            ("large_off", (1_000_000.0, 1_000_010.0), [1_000_000.5, 1_000_010.0], [1_000_000.0, 1_000_010.0]),
            ("date_axis", (45000.0, 45001.0), [45000.2, 45001.0], [45000.0, 45001.0]),
        ):
            ws_o, _ = fx.make_workspace(
                self.tmp / f"ws_{label}",
                axes_editable=True,
                xlim=lim0,
                workspace_id=f"w{label}",
            )
            xref = fx.axis_ref(ws_o, "r0", 1, 1, "x")
            res_p = ono.edit_plan_change(
                ws_o, "r0", xref, [{"property": "limits", "expected": list(lim0), "value": lim1}]
            )
            self.assertEqual(res_p.get("status"), "success", (label, res_p))
            plan_o = json.loads(Path(res_p["plan_path"]).read_text("utf-8"))

            # Readback/applied reject unchanged old values (1e-5 * 1e6 = 10 would have passed without span cap!)
            ok_rb_jit, _ = ono._edit_verify_axis_readback(
                plan_o, {"xlim": [lim1[0] + 1e-9, lim1[1]], "x_invert": False}, {}, "x"
            )
            self.assertTrue(ok_rb_jit, label)
            bad_rb, _ = ono._edit_verify_axis_readback(
                plan_o, {"xlim": stale_drift, "x_invert": False}, {}, "x"
            )
            self.assertFalse(bad_rb, label)

            ws_m = ono.pio.edit_ws_load(ws_o)
            base_o = ono.pio.edit_ws_read_revision_manifest(ws_o, ws_m, "r0")["inventory"]
            cand_stale = fx.fake_inventory(
                "r1", scope_token=ono._edit_workspace_scope_token(ws_m, ws_o), axes_editable=True, xlim=tuple(stale_drift)
            )
            self.assertFalse(ono._edit_target_applied(plan_o, cand_stale), label)
            cand_ok = fx.fake_inventory(
                "r1",
                scope_token=ono._edit_workspace_scope_token(ws_m, ws_o),
                axes_editable=True,
                xlim=(lim1[0] + 1e-9, lim1[1]),
            )
            self.assertTrue(ono._edit_target_applied(plan_o, cand_ok), label)
            diffs_ok = ono._edit_diff_inventories(base_o, cand_ok)
            self.assertTrue(
                all(ono._edit_diff_allowed(d, plan_o, plan_o["target"], base_inv=base_o, cand_inv=cand_ok) for d in diffs_ok),
                diffs_ok,
            )

        # 2. _edit_audit_reopened records axis_title_reconciled=True/False explicitly
        ws_a, _ = fx.make_workspace(self.tmp / "ws_aud_flag", axes_editable=True, workspace_id="audflg")
        ws_am = ono.pio.edit_ws_load(ws_a)
        base_a = ono.pio.edit_ws_read_revision_manifest(ws_a, ws_am, "r0")["inventory"]
        base_a["pages"][0]["layers"][0]["visual_objects"].append(
            {
                "name": "YL",
                "kind": "axis_title",
                "plain_text": "Y",
                "fsize_pt": 14.0,
                "anchor_page_pct": [4.0, 40.0],
                "bbox_page_pct": [2.0, 30.0, 6.0, 50.0],
            }
        )
        pl_a = ono.edit_plan_change(
            ws_a, "r0", fx.axis_ref(ws_a, "r0", 1, 1, "x"), [{"property": "limits", "expected": [0.0, 10.0], "value": [2.0, 8.0]}]
        )
        plan_a = json.loads(Path(pl_a["plan_path"]).read_text("utf-8"))
        cand_a = json.loads(json.dumps(base_a, default=str))
        gsnap_shift = {
            "graph_name": "FakePage",
            "short_name": "FakePage",
            "layers": [
                {
                    "layer_num": 1,
                    "rect_page_pct": [10.0, 10.0, 60.0, 60.0],
                    "visual_objects": [
                        {
                            "name": "YL",
                            "kind": "axis_title",
                            "plain_text": "Y",
                            "fsize_pt": 14.0,
                            "anchor_page_pct": [-2.06, 40.0],
                            "bbox_page_pct": [-4.06, 30.0, -0.06, 50.0],
                        }
                    ],
                }
            ],
        }
        gsnap_plain = {"graph_name": "FakePage", "short_name": "FakePage", "layers": [{"layer_num": 1, "visual_objects": []}]}
        with unittest.mock.patch(
            "validator.audit_rendered_deliverables",
            side_effect=lambda *_a, **_kw: {"passed": True, "status": "ok", "blocking_errors": [], "warnings": []},
        ):
            a_rec = ono._edit_audit_reopened(
                cand_a, {"graph_snaps": {"FakePage": gsnap_shift}}, self.tmp / "c1.opju", {}, base_inv=base_a, plan=plan_a
            )
            self.assertTrue(a_rec["axis_title_reconciled"], a_rec)
            self.assertEqual(len(a_rec["axis_title_reconciled_details"]), 1)
            a_no = ono._edit_audit_reopened(
                cand_a, {"graph_snaps": {"FakePage": gsnap_plain}}, self.tmp / "c2.opju", {}, base_inv=base_a, plan=plan_a
            )
            self.assertFalse(a_no["axis_title_reconciled"], a_no)
            self.assertNotIn("axis_title_reconciled_details", a_no)

    def test_94_d4_copy_from_same_and_cross_workspace_semantics(self):
        # Source workspace A: 2 pages, styled line_symbol curve on g1, custom-legend / black curve on g2
        ws_a, _ = fx.make_workspace(
            self.tmp / "ws_a",
            pages=2,
            color="#174A83",
            curve_kind="line_symbol",
            line_style="dash",
            symbol_color="#008000",
            symbol_size_pt=12.0,
            legend_editable=True,
            legend_fsize_pt=15.0,
            legend_anchor=(50.0, 14.0),  # bottom-left preset? Wait let's let fixture compute or override in inv
            axes_editable=True,
            x_title_fsize=17.0,
            workspace_id="srca",
        )
        # Target workspace B: editable 2D line on g1, same legend top_right fsize 18, axis x title fsize 22
        ws_b, _ = fx.make_workspace(
            self.tmp / "ws_b",
            pages=2,
            color="#FF0000",
            curve_kind="line",
            line_style="solid",
            legend_editable=True,
            legend_fsize_pt=18.0,
            axes_editable=True,
            x_title_fsize=22.0,
            workspace_id="tgtb",
        )
        # 1. Cross-workspace omitted-properties intersection: line_symbol (src_a) -> line (tgt_b)
        src_p = fx.plot_ref(ws_a, "r0", 1, 1, 1)
        tgt_p = fx.plot_ref(ws_b, "r0", 1, 1, 1)
        res_x = ono.edit_plan_change(
            ws_b,
            "r0",
            tgt_p,
            copy_from={"source_ref": src_p, "source_workspace": str(ws_a)},
        )
        self.assertEqual(res_x.get("status"), "success", res_x)
        self.assertEqual(res_x["new_values"], {"line_color": "#174A83", "line_style": "dash"})
        self.assertEqual(sorted(res_x["copied_properties"]), ["line_color", "line_style"])
        skip_map = {s["property"]: s["reason"] for s in res_x["skipped_properties"]}
        self.assertEqual(skip_map.get("line_width_pt"), "already_matches_target")
        self.assertEqual(skip_map.get("symbol_color"), "not_applicable_to_target")
        self.assertEqual(skip_map.get("symbol_size_pt"), "not_applicable_to_target")
        self.assertTrue(res_x["source_provenance"]["cross_workspace"])
        self.assertEqual(res_x["source_provenance"]["source_ref"], src_p)

        # Applying this D4 cross-workspace plan through fake executor commits cleanly & preserves non-target data
        tgt_stub = fx.make_stub_execute(pages=2, target_page_index=1)
        with mock.patch.object(ono, "_edit_execute_staged_change", tgt_stub):
            ap_x = ono.edit_apply_plan(ws_b, res_x["plan_id"], "d4-xws-apply")
        self.assertEqual(ap_x["status"], "success", ap_x)
        inv_r1_x = ono.pio.edit_ws_read_revision_manifest(ws_b, ono.pio.edit_ws_load(ws_b), "r1")["inventory"]
        pl_after_x = inv_r1_x["pages"][0]["layers"][0]["plots"][0]
        self.assertEqual(pl_after_x["line_color"], "#174A83")
        self.assertEqual(pl_after_x["line_style"], "dash")

        # 2. Same-workspace cross-page legend + axis copy (explicit properties & omitted properties)
        # Re-read ws_b at r1
        src_leg_b = fx.legend_ref(ws_b, "r1", 2, 1)
        tgt_leg_b = fx.legend_ref(ws_b, "r1", 1, 1)
        res_leg_same = ono.edit_plan_change(
            ws_b,
            "r1",
            tgt_leg_b,
            copy_from={"source_ref": src_leg_b},
        )
        # Both pages on ws_b started identical (fsize=18.0, top_right) -> omitted copy returns ERR_NO_OP
        self.assertRejected(res_leg_same, "ERR_NO_OP")

        # Copy legend from ws_a (fsize=15.0) to ws_b r1 legend (fsize=18.0, top_right)
        res_leg_x = ono.edit_plan_change(
            ws_b,
            "r1",
            tgt_leg_b,
            copy_from={"source_ref": fx.legend_ref(ws_a, "r0", 1, 1), "source_workspace": str(ws_a), "properties": ["font_size_pt"]},
        )
        self.assertEqual(res_leg_x.get("status"), "success", res_leg_x)
        self.assertEqual(res_leg_x["new_values"], {"font_size_pt": 15.0})

        # Copy axis title_font_size_pt from ws_a (17.0) to ws_b r1 (22.0), never limits or title_text
        res_ax_x = ono.edit_plan_change(
            ws_b,
            "r1",
            fx.axis_ref(ws_b, "r1", 1, 1, "x"),
            copy_from={"source_ref": fx.axis_ref(ws_a, "r0", 1, 1, "x"), "source_workspace": str(ws_a)},
        )
        self.assertEqual(res_ax_x.get("status"), "success", res_ax_x)
        self.assertEqual(res_ax_x["new_values"], {"title_font_size_pt": 17.0})

        # 3. Formula-backed solid source curve still readable as copy source
        ws_frm, _ = fx.make_workspace(self.tmp / "ws_frm", color="#008000", workspace_id="srcfrm")
        ws_fm = ono.pio.edit_ws_load(ws_frm)
        mf = ono.pio.edit_ws_read_revision_manifest(ws_frm, ws_fm, "r0")
        mf["inventory"]["pages"][0]["layers"][0]["plots"][0].update({"editable": False, "formula_or_locked": True})
        mf_p = ws_frm / "revisions" / "r0" / "manifest.json"
        ono.pio.edit_ws_atomic_write_json(mf_p, mf)
        ws_fm["revisions"]["r0"]["manifest_sha256"] = ono.tc.sha256_file(mf_p)
        ono.pio.edit_ws_atomic_write_json(ws_frm / "workspace.json", ws_fm)
        res_frm_src = ono.edit_plan_change(
            ws_b,
            "r1",
            fx.plot_ref(ws_b, "r1", 2, 1, 1),
            copy_from={"source_ref": fx.plot_ref(ws_frm, "r0", 1, 1, 1), "source_workspace": str(ws_frm), "properties": ["line_color"]},
        )
        self.assertEqual(res_frm_src.get("status"), "success", res_frm_src)
        self.assertEqual(res_frm_src["new_values"], {"line_color": "#008000"})

        # 4. Guardrails & rejections
        # 4a. Pure black source curve -> ERR_UNSUPPORTED_COLOR (no silent #010101 conversion; hints #010101)
        ws_blk, _ = fx.make_workspace(self.tmp / "ws_blk", color="#000000", workspace_id="srcblk")
        res_blk = ono.edit_plan_change(
            ws_b,
            "r1",
            fx.plot_ref(ws_b, "r1", 2, 1, 1),
            copy_from={"source_ref": fx.plot_ref(ws_blk, "r0", 1, 1, 1), "source_workspace": str(ws_blk), "properties": ["line_color"]},
        )
        self.assertRejected(res_blk, "ERR_UNSUPPORTED_COLOR")
        self.assertIn("#010101", res_blk.get("detail", ""))
        # 4b. Forbidden properties (limits, title_text) -> ERR_COPY_PROPERTY_FORBIDDEN
        for bad_prop in ("limits", "title_text"):
            self.assertRejected(
                ono.edit_plan_change(
                    ws_b,
                    "r1",
                    fx.axis_ref(ws_b, "r1", 1, 1, "x"),
                    copy_from={"source_ref": fx.axis_ref(ws_a, "r0", 1, 1, "x"), "source_workspace": str(ws_a), "properties": [bad_prop]},
                ),
                "ERR_COPY_PROPERTY_FORBIDDEN",
            )
        # 4c. Incompatible property on explicit list (line_symbol -> line symbol_size_pt) -> ERR_PROPERTY_NOT_APPLICABLE
        self.assertRejected(
            ono.edit_plan_change(
                ws_b,
                "r1",
                fx.plot_ref(ws_b, "r1", 2, 1, 1),
                copy_from={"source_ref": src_p, "source_workspace": str(ws_a), "properties": ["symbol_size_pt"]},
            ),
            "ERR_PROPERTY_NOT_APPLICABLE",
        )
        # 4d. Cross-family copy (axis -> legend) -> ERR_COPY_INCOMPATIBLE_TARGET
        self.assertRejected(
            ono.edit_plan_change(
                ws_b,
                "r1",
                tgt_leg_b,
                copy_from={"source_ref": fx.axis_ref(ws_a, "r0", 1, 1, "x"), "source_workspace": str(ws_a)},
            ),
            "ERR_COPY_INCOMPATIBLE_TARGET",
        )
        # 4e. Legend custom position skipped cleanly when properties omitted, rejected when explicitly requested
        ws_cust, _ = fx.make_workspace(
            self.tmp / "ws_cust",
            legend_editable=True,
            legend_fsize_pt=14.0,
            legend_anchor=(32.0, 28.0),
            workspace_id="srccust",
        )
        self.assertRejected(
            ono.edit_plan_change(
                ws_b,
                "r1",
                tgt_leg_b,
                copy_from={"source_ref": fx.legend_ref(ws_cust, "r0", 1, 1), "source_workspace": str(ws_cust), "properties": ["position_preset"]},
            ),
            "ERR_COPY_SOURCE_UNSUPPORTED",
        )
        res_cust_auto = ono.edit_plan_change(
            ws_b,
            "r1",
            tgt_leg_b,
            copy_from={"source_ref": fx.legend_ref(ws_cust, "r0", 1, 1), "source_workspace": str(ws_cust)},
        )
        self.assertEqual(res_cust_auto.get("status"), "success", res_cust_auto)
        self.assertEqual(res_cust_auto["new_values"], {"font_size_pt": 14.0})
        self.assertEqual(
            {s["property"]: s["reason"] for s in res_cust_auto["skipped_properties"]}.get("position_preset"),
            "source_custom_position_requires_explicit_anchor_page_pct",
        )
        # 4f. Both changes and copy_from -> ERR_CONFLICTING_CHANGES; unknown keys -> ERR_UNKNOWN_FIELD; self-copy -> ERR_NO_OP
        self.assertRejected(
            ono.edit_plan_change(
                ws_b,
                "r1",
                tgt_leg_b,
                [{"property": "font_size_pt", "expected": 18.0, "value": 15.0}],
                copy_from={"source_ref": fx.legend_ref(ws_a, "r0", 1, 1), "source_workspace": str(ws_a)},
            ),
            "ERR_CONFLICTING_CHANGES",
        )
        self.assertRejected(
            ono.edit_plan_change(
                ws_b,
                "r1",
                tgt_leg_b,
                copy_from={"source_ref": fx.legend_ref(ws_a, "r0", 1, 1), "bad_key": 1},
            ),
            "ERR_UNKNOWN_FIELD",
        )
        self.assertRejected(
            ono.edit_plan_change(
                ws_b,
                "r1",
                tgt_leg_b,
                copy_from={"source_ref": tgt_leg_b},
            ),
            "ERR_NO_OP",
        )

    def test_95_d3_limits_reconcile_persists_across_subsequent_edits(self):
        ws_p, _ = fx.make_workspace(
            self.tmp / "ws_persist",
            pages=2,
            axes_editable=True,
            xlim=(0.0, 10.0),
            workspace_id="persist",
        )
        ws_m = ono.pio.edit_ws_load(ws_p)
        base_inv = ono.pio.edit_ws_read_revision_manifest(ws_p, ws_m, "r0")["inventory"]
        p1_name = base_inv["pages"][0]["short_name"]
        p2_name = base_inv["pages"][1]["short_name"]
        # Seed realistic Page1 YL/XB visual_objects before D3 x.limits edit
        p1_vo_init = [
            {
                "name": "YL",
                "kind": "axis_title",
                "plain_text": "Voltage (mV)",
                "fsize_pt": 14.0,
                "anchor_page_pct": [11.333, 47.25],
                "bbox_page_pct": [9.58, 39.83, 13.086, 54.67],
            },
            {
                "name": "XB",
                "kind": "axis_title",
                "plain_text": "Cycle",
                "fsize_pt": 14.0,
                "anchor_page_pct": [52.0, 92.44],
                "bbox_page_pct": [47.5, 90.11, 56.5, 94.78],
            },
        ]
        base_inv["pages"][0]["layers"][0]["visual_objects"] = json.loads(json.dumps(p1_vo_init))
        p2_vo_init = [
            {
                "name": "YL",
                "kind": "axis_title",
                "plain_text": "Voltage (mV)",
                "fsize_pt": 14.0,
                "anchor_page_pct": [11.333, 47.25],
                "bbox_page_pct": [9.58, 39.83, 13.086, 54.67],
            },
        ]

        pl_d3 = ono.edit_plan_change(
            ws_p,
            "r0",
            fx.axis_ref(ws_p, "r0", 1, 1, "x"),
            [{"property": "limits", "expected": [0.0, 10.0], "value": [0.5, 5.5]}],
        )
        self.assertEqual(pl_d3["status"], "success", pl_d3)
        plan_d3 = json.loads(Path(pl_d3["plan_path"]).read_text("utf-8"))

        # Reopened snapshot after D3 x.limits edit has phantom YL at [-2.062, 47.25] (bbox [-3.816, -0.309])
        p1_vo_phantom = [
            {
                "name": "YL",
                "kind": "axis_title",
                "plain_text": "Voltage (mV)",
                "fsize_pt": 14.0,
                "anchor_page_pct": [-2.062, 47.25],
                "bbox_page_pct": [-3.816, 39.83, -0.309, 54.67],
            },
            {
                "name": "XB",
                "kind": "axis_title",
                "plain_text": "Cycle",
                "fsize_pt": 14.0,
                "anchor_page_pct": [79.271, 92.44],
                "bbox_page_pct": [74.771, 90.11, 83.771, 94.78],
            },
        ]
        gsnap_p1_phantom = {
            "graph_name": p1_name,
            "short_name": p1_name,
            "layers": [{"layer_num": 1, "rect_page_pct": [17.92, 11.58, 68.17, 71.83], "visual_objects": json.loads(json.dumps(p1_vo_phantom))}],
        }
        gsnap_p2 = {
            "graph_name": p2_name,
            "short_name": p2_name,
            "layers": [{"layer_num": 1, "rect_page_pct": [17.92, 11.58, 68.17, 71.83], "visual_objects": json.loads(json.dumps(p2_vo_init))}],
        }

        def _fake_overflow_audit(files, *, opju_snapshot=None, **_kw):
            errs = []
            for g in (opju_snapshot or {}).get("graphs") or []:
                for ly in g.get("layers") or []:
                    for v in ly.get("visual_objects") or []:
                        bb = v.get("bbox_page_pct") or [0, 0, 0, 0]
                        if bb[0] < -2.5 or bb[2] > 102.5 or bb[1] < -2.5 or bb[3] > 102.5:
                            errs.append({"code": "ERR_VISUAL_TEXT_OVERFLOW", "graph": g.get("short_name"), "object_name": v.get("name")})
            return {"passed": not errs, "status": "ok" if not errs else "error", "blocking_errors": errs, "warnings": []}

        cand_r1 = json.loads(json.dumps(base_inv, default=str))
        cand_r1["revision"] = "r1"
        cand_r1["pages"][0]["layers"][0]["visual_objects"] = json.loads(json.dumps(p1_vo_phantom))

        # 1. r0 -> r1 (D3 limits): passes and persists p1_name.1 YL/XB x baselines
        rec_r1: dict = {}
        with unittest.mock.patch("validator.audit_rendered_deliverables", side_effect=_fake_overflow_audit):
            aud_r1 = ono._edit_audit_reopened(
                cand_r1,
                {"graph_snaps": {p1_name: gsnap_p1_phantom, p2_name: gsnap_p2}},
                self.tmp / "r1.opju",
                {},
                base_inv=base_inv,
                plan=plan_d3,
                out_reconciled=rec_r1,
            )
        self.assertTrue(aud_r1["passed"], aud_r1)
        self.assertTrue(aud_r1["axis_title_reconciled"], aud_r1)
        self.assertEqual(rec_r1[p1_name]["1"]["YL"]["x"], 11.333)
        self.assertEqual(rec_r1[p1_name]["1"]["XB"]["x"], 52.0)

        # 2. r1 -> r2 (D4 copy_from on p2_name while p1_name YL still carries phantom -3.816):
        #    without base_reconciled_axis_titles -> FAILS ERR_VISUAL_TEXT_OVERFLOW; with it -> PASSES (inherited=True)
        pl_d4 = {
            "target": {"kind": "plot", "page_index": 2, "layer_num": 1, "plot_num": 1},
            "changes": [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
        }
        with unittest.mock.patch("validator.audit_rendered_deliverables", side_effect=_fake_overflow_audit):
            aud_r2_no_carry = ono._edit_audit_reopened(
                cand_r1,
                {"graph_snaps": {p1_name: gsnap_p1_phantom, p2_name: gsnap_p2}},
                self.tmp / "r2a.opju",
                {},
                base_inv=cand_r1,
                plan=pl_d4,
            )
            self.assertFalse(aud_r2_no_carry["passed"])
            self.assertEqual(aud_r2_no_carry["blocking_errors"][0]["code"], "ERR_VISUAL_TEXT_OVERFLOW")

            rec_r2: dict = {}
            aud_r2_carry = ono._edit_audit_reopened(
                cand_r1,
                {"graph_snaps": {p1_name: gsnap_p1_phantom, p2_name: gsnap_p2}},
                self.tmp / "r2b.opju",
                {},
                base_inv=cand_r1,
                plan=pl_d4,
                base_reconciled_axis_titles=rec_r1,
                out_reconciled=rec_r2,
            )
        self.assertTrue(aud_r2_carry["passed"], aud_r2_carry)
        self.assertTrue(aud_r2_carry["axis_title_reconciled"], aud_r2_carry)
        self.assertEqual(aud_r2_carry["axis_title_reconciled_details"], [{"page_short_name": p1_name, "page_index": 1, "inherited": True, "layers": [1]}])
        self.assertEqual(rec_r2, rec_r1)

        # 3. Second D3 limits edit from r1 (where base_inv already has drifted -2.062) preserves original 11.333 baseline
        pl_d3_second = {
            "target": {"kind": "axis", "page_index": 1, "layer_num": 1, "axis": "x"},
            "changes": [{"property": "limits", "expected": [0.5, 5.5], "value": [1.0, 4.0]}],
        }
        rec_r2b: dict = {}
        with unittest.mock.patch("validator.audit_rendered_deliverables", side_effect=_fake_overflow_audit):
            aud_r2b = ono._edit_audit_reopened(
                cand_r1,
                {"graph_snaps": {p1_name: gsnap_p1_phantom, p2_name: gsnap_p2}},
                self.tmp / "r2c.opju",
                {},
                base_inv=cand_r1,
                plan=pl_d3_second,
                base_reconciled_axis_titles=rec_r1,
                out_reconciled=rec_r2b,
            )
        self.assertTrue(aud_r2b["passed"], aud_r2b)
        self.assertEqual(rec_r2b[p1_name]["1"]["YL"]["x"], 11.333)
        self.assertEqual(rec_r2b[p1_name]["1"]["XB"]["x"], 52.0)

        # 4. Genuinely oversized XB (width=110%) still fails ERR_VISUAL_TEXT_OVERFLOW even with reconciled anchor
        gsnap_wide = json.loads(json.dumps(gsnap_p1_phantom))
        gsnap_wide["layers"][0]["visual_objects"][1]["bbox_page_pct"] = [24.271, 90.11, 134.271, 94.78]
        with unittest.mock.patch("validator.audit_rendered_deliverables", side_effect=_fake_overflow_audit):
            aud_wide = ono._edit_audit_reopened(
                cand_r1,
                {"graph_snaps": {p1_name: gsnap_wide, p2_name: gsnap_p2}},
                self.tmp / "r2d.opju",
                {},
                base_inv=cand_r1,
                plan=pl_d4,
                base_reconciled_axis_titles=rec_r1,
            )
        self.assertFalse(aud_wide["passed"])
        self.assertEqual(aud_wide["blocking_errors"][0]["code"], "ERR_VISUAL_TEXT_OVERFLOW")
        self.assertEqual(aud_wide["blocking_errors"][0]["object_name"], "XB")

        # 5. Early-return error branches in _edit_audit_reopened include axis_title_reconciled=False
        with unittest.mock.patch("validator.audit_rendered_deliverables", side_effect=RuntimeError("boom")):
            aud_err = ono._edit_audit_reopened(cand_r1, {"graph_snaps": {p1_name: gsnap_p1_phantom}}, self.tmp / "r2e.opju", {})
        self.assertFalse(aud_err["passed"])
        self.assertIn("axis_title_reconciled", aud_err)
        self.assertFalse(aud_err["axis_title_reconciled"])

        # 6. Full edit_apply_plan -> undo_edit chain persists audit_reconciled_axis_titles across r1->r2 and drops on undo->r0
        ws_full, _ = fx.make_workspace(
            self.tmp / "ws_full",
            pages=2,
            axes_editable=True,
            xlim=(0.0, 10.0),
            workspace_id="wsfull",
        )
        ws_fm = ono.pio.edit_ws_load(ws_full)
        r0_man_p = ws_full / "revisions" / "r0" / "manifest.json"
        r0_man = json.loads(r0_man_p.read_text("utf-8"))
        f_p1_name = r0_man["inventory"]["pages"][0]["short_name"]
        f_p2_name = r0_man["inventory"]["pages"][1]["short_name"]
        r0_man["inventory"]["pages"][0]["layers"][0]["visual_objects"] = json.loads(json.dumps(p1_vo_init))
        r0_sha = ono.pio.edit_ws_atomic_write_json(r0_man_p, r0_man)
        ws_fm["revisions"]["r0"]["manifest_sha256"] = r0_sha
        ono.pio.edit_ws_atomic_write_json(ono.pio.edit_ws_paths(ws_full)["workspace_json"], ws_fm)

        pl1_res = ono.edit_plan_change(
            ws_full, "r0", fx.axis_ref(ws_full, "r0", 1, 1, "x"), [{"property": "limits", "expected": [0.0, 10.0], "value": [0.5, 5.5]}]
        )
        self.assertEqual(pl1_res["status"], "success", pl1_res)

        def _stub_chain(*, ws_root, ws, base_manifest, plan, new_rev, staged_proj):
            staged_dir = Path(staged_proj).parent
            b_inv = base_manifest.get("inventory") or {}
            c_inv = json.loads(json.dumps(b_inv))
            c_inv["revision"] = new_rev
            tgt = plan.get("target") or {}
            pv_dir = staged_dir / "previews" / "_qa_previews"
            pv_dir.mkdir(parents=True, exist_ok=True)
            previews_out = {}
            base_previews_m = base_manifest.get("previews") or {}
            old_rev_s = str(base_manifest.get("revision") or "r0")
            for pg in c_inv.get("pages") or []:
                pidx = int(pg["page_index"])
                gname = pg["short_name"]
                pv_file = pv_dir / f"0{pidx}_{gname}_preview.jpg"
                if pidx == int(tgt.get("page_index") or 0):
                    fx.write_preview(pv_file, draw_band=True)
                else:
                    src_pv = ws_root / "revisions" / old_rev_s / base_previews_m[gname]["preview_rel"]
                    shutil.copy2(src_pv, pv_file)
                previews_out[gname] = {
                    "page_index": pidx,
                    "preview_rel": f"previews/_qa_previews/0{pidx}_{gname}_preview.jpg",
                    "preview_sha256": ono.tc.sha256_file(pv_file),
                }
            if tgt.get("kind") == "axis":
                ly = c_inv["pages"][0]["layers"][0]
                ly["xlim"] = [0.5, 5.5]
                ly["axis_objects"]["x"]["limits"] = [0.5, 5.5]
                ly["visual_objects"] = json.loads(json.dumps(p1_vo_phantom))
            else:
                pl_obj = c_inv["pages"][1]["layers"][0]["plots"][0]
                pl_obj["line_color"] = "#174A83"
                pl_obj["primary_color"] = "#174A83"
                pl_obj["solid_color_hex"] = "#174A83"
            scope_s = str(c_inv.get("scope_token") or "")
            old_px = f"{scope_s}-{old_rev_s}-g" if scope_s else f"{old_rev_s}-g"
            new_px = f"{scope_s}-{new_rev}-g" if scope_s else f"{new_rev}-g"
            _reroute_s = lambda v: (new_px + v[len(old_px):]) if isinstance(v, str) and v.startswith(old_px) else v
            c_inv["refs"] = {
                _reroute_s(rk): ({**rv, "revision": new_rev} if isinstance(rv, dict) else rv)
                for rk, rv in (c_inv.get("refs") or {}).items()
            }
            for pg_c in c_inv.get("pages") or []:
                pg_c["ref"] = _reroute_s(pg_c.get("ref"))
                for ly_c in pg_c.get("layers") or []:
                    if isinstance(ly_c.get("legend"), dict) and "ref" in ly_c["legend"]:
                        ly_c["legend"]["ref"] = _reroute_s(ly_c["legend"]["ref"])
                    if isinstance(ly_c.get("axis_objects"), dict):
                        for ax_c in ly_c["axis_objects"].values():
                            if isinstance(ax_c, dict) and "ref" in ax_c:
                                ax_c["ref"] = _reroute_s(ax_c["ref"])
                    for pl_c in ly_c.get("plots") or []:
                        pl_c["ref"] = _reroute_s(pl_c.get("ref"))
            c_inv["content_sha256"] = ono._edit_sha(ono._edit_comparable(c_inv))
            Path(staged_proj).write_bytes(Path(staged_proj).read_bytes() + b"-cand")
            snaps = {
                f_p1_name: {"graph_name": f_p1_name, "short_name": f_p1_name, "layers": c_inv["pages"][0]["layers"]},
                f_p2_name: {"graph_name": f_p2_name, "short_name": f_p2_name, "layers": c_inv["pages"][1]["layers"]},
            }
            rec_out: dict = {}
            with unittest.mock.patch("validator.audit_rendered_deliverables", side_effect=_fake_overflow_audit):
                aud = ono._edit_audit_reopened(
                    c_inv,
                    {"graph_snaps": snaps},
                    staged_proj,
                    previews_out,
                    base_inv=b_inv,
                    plan=plan,
                    base_reconciled_axis_titles=base_manifest.get("audit_reconciled_axis_titles"),
                    out_reconciled=rec_out,
                )
            return {
                "ok": True,
                "candidate_inventory": c_inv,
                "candidate_previews": previews_out,
                "audit": aud,
                "audit_reconciled_axis_titles": rec_out,
                "diff": [],
            }

        with unittest.mock.patch.object(ono, "_edit_execute_staged_change", _stub_chain):
            ap1 = ono.edit_apply_plan(ws_full, pl1_res["plan_id"], "req-chain-1")
            self.assertEqual(ap1["status"], "success", ap1)
            self.assertEqual(ap1["revision"], "r1")
            man_r1 = ono.pio.edit_ws_read_revision_manifest(ws_full, ono.pio.edit_ws_load(ws_full), "r1")
            self.assertEqual(man_r1.get("audit_reconciled_axis_titles", {}).get(f_p1_name, {}).get("1", {}).get("YL"), {"x": 11.333})

            pl2_res = ono.edit_plan_change(
                ws_full,
                "r1",
                fx.plot_ref(ws_full, "r1", 2, 1, 1),
                [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
            )
            self.assertEqual(pl2_res["status"], "success", pl2_res)
            ap2 = ono.edit_apply_plan(ws_full, pl2_res["plan_id"], "req-chain-2")
            self.assertEqual(ap2["status"], "success", ap2)
            self.assertEqual(ap2["revision"], "r2")
            self.assertTrue(ap2["audit"]["axis_title_reconciled"])
            man_r2 = ono.pio.edit_ws_read_revision_manifest(ws_full, ono.pio.edit_ws_load(ws_full), "r2")
            self.assertEqual(man_r2.get("audit_reconciled_axis_titles"), man_r1.get("audit_reconciled_axis_titles"))

        un = ono.edit_undo_change(ws_full, "r2", "req-undo-2-to-1")
        self.assertEqual(un["status"], "success", un)
        un2 = ono.edit_undo_change(ws_full, "r1", "req-undo-1-to-0")
        self.assertEqual(un2["status"], "success", un2)
        man_r0_after = ono.pio.edit_ws_read_revision_manifest(ws_full, ono.pio.edit_ws_load(ws_full), "r0")
        self.assertNotIn("audit_reconciled_axis_titles", man_r0_after)

        # 7. Real validator.audit_rendered_deliverables (unmocked):
        #    (a) fails ERR_VISUAL_TEXT_OVERFLOW without carried baselines, passes with rec_r1
        #    (b) directional slight-overflow (right edge 103.0 > 102.5 while left edge 1.0 > -2.5) still fails
        #    (c) zero-delta anchor sets axis_title_reconciled=False while keeping rec_r1
        real_opju = self.tmp / "real_header.opju"
        real_opju.write_bytes(b"CPYUA\x00" * 200)
        pv1 = self.tmp / "01_p1_preview.jpg"
        pv2 = self.tmp / "02_p2_preview.jpg"
        fx.write_preview(pv1, draw_band=True)
        fx.write_preview(pv2, draw_band=True)
        real_pvs = {
            p1_name: {"page_index": 1, "preview": str(pv1)},
            p2_name: {"page_index": 2, "preview": str(pv2)},
        }
        gsnap_p1_real = {
            "graph_name": p1_name,
            "short_name": p1_name,
            "layers": [
                {
                    "layer_num": 1,
                    "rect_page_pct": [17.92, 11.58, 68.17, 71.83],
                    "xlim": [0.5, 5.5],
                    "ylim": [0.0, 10.0],
                    "plots": [{"plot_num": 1, "kind": "line", "point_count": 10}],
                    "visual_objects": json.loads(json.dumps(p1_vo_phantom)),
                }
            ],
        }
        gsnap_p2_real = {
            "graph_name": p2_name,
            "short_name": p2_name,
            "layers": [
                {
                    "layer_num": 1,
                    "rect_page_pct": [17.92, 11.58, 68.17, 71.83],
                    "xlim": [0.0, 10.0],
                    "ylim": [0.0, 10.0],
                    "plots": [{"plot_num": 1, "kind": "line", "point_count": 10}],
                    "visual_objects": json.loads(json.dumps(p2_vo_init)),
                }
            ],
        }
        aud_real_fail = ono._edit_audit_reopened(
            cand_r1,
            {"graph_snaps": {p1_name: gsnap_p1_real, p2_name: gsnap_p2_real}},
            real_opju,
            real_pvs,
            base_inv=cand_r1,
            plan=pl_d4,
        )
        self.assertFalse(aud_real_fail["passed"])
        self.assertEqual(aud_real_fail["blocking_errors"][0]["code"], "ERR_VISUAL_TEXT_OVERFLOW")

        aud_real_ok = ono._edit_audit_reopened(
            cand_r1,
            {"graph_snaps": {p1_name: gsnap_p1_real, p2_name: gsnap_p2_real}},
            real_opju,
            real_pvs,
            base_inv=cand_r1,
            plan=pl_d4,
            base_reconciled_axis_titles=rec_r1,
        )
        self.assertTrue(aud_real_ok["passed"], aud_real_ok)
        self.assertTrue(aud_real_ok["axis_title_reconciled"], aud_real_ok)

        # (b) Directional slight overflow: XB width=102.0% shifted from 79.271 -> 52.0 gives [1.0, 103.0] (right > 102.5)
        gsnap_slight = json.loads(json.dumps(gsnap_p1_real))
        gsnap_slight["layers"][0]["visual_objects"][1]["bbox_page_pct"] = [28.271, 90.11, 130.271, 94.78]
        aud_slight = ono._edit_audit_reopened(
            cand_r1,
            {"graph_snaps": {p1_name: gsnap_slight, p2_name: gsnap_p2_real}},
            real_opju,
            real_pvs,
            base_inv=cand_r1,
            plan=pl_d4,
            base_reconciled_axis_titles=rec_r1,
        )
        self.assertFalse(aud_slight["passed"])
        self.assertEqual(aud_slight["blocking_errors"][0]["code"], "ERR_VISUAL_TEXT_OVERFLOW")
        self.assertEqual(aud_slight["blocking_errors"][0]["object_name"], "XB")

        # (c) Zero-delta anchor (already at 11.333 / 52.0): axis_title_reconciled is False while rec_zero retains rec_r1
        gsnap_zero = json.loads(json.dumps(gsnap_p1_real))
        gsnap_zero["layers"][0]["visual_objects"] = json.loads(json.dumps(p1_vo_init))
        rec_zero: dict = {}
        aud_zero = ono._edit_audit_reopened(
            cand_r1,
            {"graph_snaps": {p1_name: gsnap_zero, p2_name: gsnap_p2_real}},
            real_opju,
            real_pvs,
            base_inv=cand_r1,
            plan=pl_d4,
            base_reconciled_axis_titles=rec_r1,
            out_reconciled=rec_zero,
        )
        self.assertTrue(aud_zero["passed"], aud_zero)
        self.assertFalse(aud_zero["axis_title_reconciled"], aud_zero)
        self.assertEqual(rec_zero, rec_r1)

    def test_96_layer_qualified_legend_swatch_allows_legend_region(self):
        leg_raw = "\\l(1.1) Sample\\-(A)\r\n\\l(1.2) Sample\\-(B)"
        self.assertTrue(ono._edit_legend_has_plot_swatch(leg_raw, 1, 2))
        self.assertFalse(ono._edit_legend_has_plot_swatch(leg_raw, 2, 2))
        self.assertFalse(ono._edit_legend_has_plot_swatch(leg_raw, 1, 12))
        self.assertTrue(ono._edit_legend_has_plot_swatch("\\l(1.2, M) Sample B", 1, 2))

        ws_dir, _refs = fx.make_workspace(self.tmp / "ws_layer_sw", xlim=(0.0, 10.0), workspace_id="layersw")
        man = ono.pio.edit_ws_read_revision_manifest(ws_dir, ono.pio.edit_ws_load(ws_dir), "r0")
        inv = man["inventory"]
        page = inv["pages"][0]
        layer = page["layers"][0]
        layer["legend"]["show"] = True
        layer["legend"]["raw_text"] = leg_raw
        layer["legend"]["lt_bbox_pct"] = [23.264, 15.346, 47.146, 30.375]
        layer["legend"]["bbox_page_pct"] = [23.264, 14.624, 42.507, 26.654]
        layer["legend"]["attach"] = 1
        # Simulate inventory produced from layer-qualified swatch token (\l(1.1))
        p1 = layer["plots"][0]
        p1["legend_swatch"] = ono._edit_legend_has_plot_swatch(leg_raw, 1, 1)
        self.assertTrue(p1["legend_swatch"])

        regions, rerr = ono._edit_target_page_allowed_regions(
            page,
            layer,
            p1,
            [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
        )
        self.assertIsNone(rerr)
        self.assertIsNotNone(regions)
        self.assertEqual(len(regions), 2, regions)

        # Also verify plan_edit_change linked_objects includes legend_line_swatch for \l(1.1)
        man_p = ws_dir / "revisions" / "r0" / "manifest.json"
        man_p.write_text(json.dumps(man, indent=2), encoding="utf-8")
        ws_meta = ono.pio.edit_ws_load(ws_dir, verify_files=False)
        ws_meta["revisions"]["r0"]["manifest_sha256"] = ono.tc.sha256_file(man_p)
        ono.pio.edit_ws_atomic_write_json(ws_dir / "workspace.json", ws_meta)

        pl = ono.edit_plan_change(
            ws_dir,
            "r0",
            p1["ref"],
            [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
        )
        self.assertEqual(pl["status"], "success", pl)
        self.assertTrue(
            any(lo.get("type") == "legend_line_swatch" and "\\l(1.1)" in str(lo.get("note")) for lo in pl.get("linked_objects") or []),
            pl.get("linked_objects"),
        )

        # S5 & Round-2 Blocker #2: Cross-layer shared legend MUST require layer prefix (\l(L.p)), never unqualified \l(p)
        self.assertFalse(ono._edit_legend_has_plot_swatch("\\l(1) Sample A", 2, 1, require_layer_prefix=True))
        self.assertTrue(ono._edit_legend_has_plot_swatch("\\l(2.1) Right Y", 2, 1, require_layer_prefix=True))

        layer2 = json.loads(json.dumps(layer))
        layer2["layer_num"] = 2
        layer2["legend"] = {"show": False, "present": False, "raw_text": ""}
        layer2_plot1 = json.loads(json.dumps(p1))
        layer2_plot1["plot_num"] = 1
        layer2_plot1["legend_swatch"] = False

        # Negative test: Layer 1 legend has ONLY unqualified \l(1) (belongs strictly to Layer 1, NOT Layer 2)
        layer["legend"]["raw_text"] = "\\l(1) Sample A"
        page_unshared = dict(page, layers=[layer, layer2])
        regions_unshared, uerr = ono._edit_target_page_allowed_regions(
            page_unshared,
            layer2,
            layer2_plot1,
            [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
        )
        self.assertIsNone(uerr)
        self.assertIsNotNone(regions_unshared)
        self.assertEqual(len(regions_unshared), 1, regions_unshared)

        # Positive test: Layer 1 legend explicitly references \l(2.1) -> Layer 1 legend region included
        layer["legend"]["raw_text"] = "\\l(1.1) Sample A\r\n\\l(2.1) Right Y"
        page_shared = dict(page, layers=[layer, layer2])
        regions_shared, serr = ono._edit_target_page_allowed_regions(
            page_shared,
            layer2,
            layer2_plot1,
            [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
        )
        self.assertIsNone(serr)
        self.assertIsNotNone(regions_shared)
        self.assertEqual(len(regions_shared), 2, regions_shared)


if __name__ == "__main__":
    unittest.main(verbosity=2)
